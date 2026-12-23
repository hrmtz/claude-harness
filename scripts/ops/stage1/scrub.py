"""Mac-only import eligibility. Ordinary age backup never depends on this pass."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess as sp
import sys
import tempfile
import time

from run import CONF, HOME, MACS, PATH, SOURCES, require

# Only the inputs the five staged adapters consume. No salts, catalogs or paths travel.
INPUTS = {
    "claude": r"(?!_history/|subagents/)[^/]+/[^/]+\.jsonl",
    "codex": r"(?:[^/]+/)*rollout-[^/]+-[0-9a-f-]{36}\.jsonl",
    "grok": r"[^/]+/[^/]+/(?:chat_history\.jsonl|summary\.json)",
    "kimi": r"(?:session_index\.jsonl|sessions/[^/]+/[^/]+/(?:agents/main/wire\.jsonl|state\.json))",
    "agy": r"brain/[^/]+/\.system_generated/logs/transcript\.jsonl",
}
FIX = "9d62465a9f5221cc2e7aa0c946d9f8cc1cdfae6e"  # claude-harness #559
MERGE = "e23d01d50c373b7abf20ca3c3b3a0d54cd74f5c9"


def active():
    dispatcher = (HOME / ".local/bin/harness-hook").resolve(strict=True)
    repo = dispatcher.parents[3]
    require(dispatcher == repo / "plugins/harness-core/bin/harness-hook"
            and os.access(dispatcher, os.X_OK), "scrubber-dispatch")
    git = ["git", "-C", repo]
    env = {"PATH": PATH, "HOME": str(HOME)}
    head = sp.check_output([*git, "rev-parse", "HEAD"], env=env, text=True, stderr=sp.DEVNULL).strip()
    for commit, ref in ((FIX, head), (MERGE, "origin/dev")):
        sp.run([*git, "merge-base", "--is-ancestor", commit, ref], env=env, check=True, capture_output=True)
    sp.run([*git, "diff", "--quiet", head, "--", "plugins/harness-core/hooks",
            "plugins/harness-core/bin/harness-hook", "plugins/harness-kimi/kimi_session_scrub.py"],
           env=env, check=True, capture_output=True)
    return head, repo / "plugins/harness-core/hooks"


def rules(hooks):
    sys.path.insert(0, str(hooks))
    import credential_scrub as cs
    require(Path(cs.__file__).resolve() == hooks / "credential_scrub.py", "scrubber-path")
    salt = cs.load_salt()
    lengths, algorithm = cs.load_manifests()
    require(salt and lengths and cs.algorithm_available(algorithm), "scrub-rules")
    shapes = sp.check_output(["/bin/bash", "-c", 'source "$1" && credential_shape_patterns',
                              "shapes", hooks / "credential_patterns.sh"], env={"PATH": PATH}, stderr=sp.DEVNULL)
    require(shapes.strip(), "scrub-catalog")
    return cs, (lengths, salt, algorithm), shapes


def clean(data, scanner, *, jsonl=True):
    cs, config, shapes = scanner
    # Check decoded JSON strings too, including escaped values and tool payloads.
    decoded = bytearray()
    for line in data.split(b"\n") if jsonl else (data,):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            return False
        corpus = "\n".join(node for node in cs.credential_value_scrub.nodes(row)
                            if isinstance(node, str)).encode("utf-8")
        decoded.extend(corpus + b"\n")
        cursor = cs.ScanCursor()
        while True:
            previous = cursor.windows
            hits, complete = cs.scan_output(corpus, *config, cursor)
            if hits:
                return False
            if complete:
                break
            if not cursor.windows or cursor.windows <= (previous or 0):
                return False
    # grep 1 alone means no catalog match. Never run the live PostToolUse hook.
    return sp.run(["grep", "-qE", "-e", shapes.rstrip(b"\n")], input=data + b"\n" + decoded,
                  env={"PATH": PATH, "LC_ALL": "C"}, capture_output=True).returncode == 1


def snapshot(path, mtime, size):
    def stamp(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or path.resolve() != path
            or info.st_mtime_ns != mtime or info.st_size != size):
        return None
    if path.name == "wire.jsonl":
        if time.time() - info.st_mtime < 120:
            return None
        probe = sp.run(["lsof", "-nP", "-t", "--", path], env={"PATH": PATH}, capture_output=True, timeout=5)
        if probe.returncode != 1 or probe.stdout or probe.stderr:
            return None
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        data = stream.read()
        if len(data) == size and stamp(info) == stamp(os.fstat(stream.fileno())) == stamp(path.lstat()):
            return data
    return None


def uploads(host, source):
    tsv = HOME / ".local/state/agent-session-backup" / host / source / "manifest.tsv"
    for row in tsv.read_text().splitlines():
        path, mt, size, *proof = row.split("\t")
        if not re.fullmatch(INPUTS[source], path):
            continue
        require(all(part not in ("", ".", "..") for part in path.split("/")), "scrub-path")
        require(not proof or (len(proof) == 1 and re.fullmatch("[a-f0-9]{64}", proof[0])), "scrub-digest")
        yield path, int(mt), int(size), proof[0] if proof else None


def publish(profile, env, *, enroll=None):
    host = profile["host"]
    require(host in MACS, "scrub-host")
    with (CONF / "scrub.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        publish_locked(profile, env, host, enroll)


def publish_locked(profile, env, host, enroll):
    head, hooks = active()
    cache = CONF / "scrubbed.json"
    if enroll is not None:
        require(enroll == head and not cache.exists(), "scrub-enrollment")
    proof = CONF / "manual-ok" if enroll is not None else cache
    info = proof.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == (0o400 if enroll is not None else 0o600), "scrub-proof")
    known = json.loads(proof.read_bytes())
    require(isinstance(known, list) and all(re.fullmatch("[a-f0-9]{64}", d) for d in known), "scrub-proof")
    known = set(known)
    scanner = None
    checked = set()
    retained = set()
    pending = 0
    for source in INPUTS:
        root = HOME / SOURCES[source]
        if source == "kimi":
            root = root.parent
        for path, mt, size, uploaded in uploads(host, source):
            if uploaded in known:
                retained.add(uploaded)
            try:
                data = snapshot(root / path, mt, size)
                prefix = f"{host}\0{source}\0{path}\0".encode()
                if data is not None and hashlib.sha256(prefix + data).hexdigest() == uploaded:
                    if uploaded in known:
                        checked.add(uploaded)
                        continue
                    scanner = scanner or rules(hooks)
                    if clean(data, scanner, jsonl=path.endswith(".jsonl")):
                        checked.add(uploaded)
                        continue
            except FileNotFoundError:
                # An archived original needs an exact prior proof as well as its upload row.
                if uploaded in known and not os.path.lexists(root / path):
                    checked.add(uploaded)
                    continue
            except (OSError, ValueError, sp.TimeoutExpired):
                pass
            pending += 1
    require(active()[0] == head, "scrubber-drift")
    with tempfile.NamedTemporaryFile(dir=CONF, mode="w", delete=False) as out:
        json.dump(sorted(checked | retained), out)
    os.replace(out.name, cache)
    receipt = json.dumps(dict(host=host, active=head, checked=sorted(checked))).encode()
    args = [arg for recipient in profile["recipients"].split() for arg in ("-r", recipient)]
    with tempfile.TemporaryDirectory() as tmp:
        cipher = Path(tmp) / "checked.age"
        sp.run(["age", *args, "-o", cipher], input=receipt, env={"PATH": PATH}, check=True, capture_output=True)
        sp.run(["rclone", "copyto", cipher, f'{profile["base"]}/{host}/_scrub.age'],
               env=env, check=True, capture_output=True, timeout=120)
    print(f"scrub=published checked={len(checked)} pending={pending}", flush=True)
