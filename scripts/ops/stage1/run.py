#!/usr/bin/env python3
"""One approved operation per invocation. Scheduled jobs append diagnostics to their logs."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess as sp
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
HOME = Path.home()
CONF = HOME / ".config/agent-session-backup/stage1"
CREDS = HOME / "projects/creds-migration/secrets-template"
HIPPO = HOME / "projects/hippocampus-mcp"
STAGE = HOME / ".local/share/agent-session-backup/hippocampus-stage1"
BACKUPS = HOME / "sanada_backup_persistent"
CRON = ["/bin/bash", str(HIPPO / "scripts/cron_ingest.sh")]
DATABASE = [str(HIPPO / ".venv/bin/python3"), str(HERE / "database.py")]
JST = timezone(timedelta(hours=9))
INGEST_HOURS = (3, 13, 19)
MACS = ("yoichi", "laddie")
HOSTS = ("chichibu", *MACS)
MAC_ACTIONS = ("receipts", "smoke", "inventory", "full", "cron", "reclassify")
READER = CONF / "receiver.enc.yaml"
IDENTITY = "HIPPOCAMPUS_BACKUP_IDENTITY_FILE"
PATH = f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
SOURCES = {"claude": ".claude/projects", "codex": ".codex/sessions", "grok": ".grok/sessions",
           "kimi": ".kimi-code/sessions", "agy": ".gemini/antigravity-cli"}
R2_KEYS = ("ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "ENDPOINT")
PUBLIC_KEY = r"age1[a-z0-9]{58,2048}"


def require(ok, code):
    if not ok:
        raise SystemExit("STOP " + code)


def metadata(file):
    """Accept only the flat, encrypted scalar subset used by these SOPS files."""
    require(file.is_absolute() and not file.is_symlink() and file.is_file(), "sops-target")
    fields = set()
    recipients = {}
    in_meta = False
    with file.open() as lines:
        for line in lines:
            if line.rstrip() == "sops:":
                require(not in_meta, "duplicate-metadata")
                in_meta = True
            elif in_meta:
                require(not line.strip() or line[0].isspace() or line.startswith("#"), "not-flat")
                m = re.fullmatch(rf"\s*-?\s*recipient:\s*({PUBLIC_KEY})\s*", line)
                if m:
                    key = m[1]
                    recipients[hashlib.sha256(key.encode()).hexdigest()] = key
            elif line.strip() and not line.lstrip().startswith("#"):
                m = re.fullmatch(r"([A-Za-z_][A-Za-z_0-9]*): +ENC\[[^\r\n\]]+\]\s*", line)
                require(m and m[1] not in fields, "not-flat")
                fields.add(m[1])
    require(fields and recipients, "metadata")
    return fields, recipients


def configure(host, base, own, receiver, recovery, *peer):
    require(host in HOSTS, "host")
    require(re.fullmatch(r"r2:[a-z0-9.-]+/agent-sessions-enc", base), "base")
    require((host == "chichibu") == (sys.platform == "linux"), "platform")
    if host != "chichibu":
        require(os.uname().nodename.split(".")[0].lower() == host, "host-mismatch")
    keys = {}
    for name in ("r2", "hippocampus", "llm"):
        file = CREDS / (name + ".enc.yaml")
        found = metadata(file)[1] if file.exists() else {}
        keys.update(found)
        print(name, "recipient" if own in found else "unavailable")
    require({own, receiver, recovery, *peer} <= keys.keys(), "public-key-missing")
    recipients = [keys[receiver], keys[recovery]]
    if host == "chichibu":
        recipients = (CONF.parent / "recipients").read_text().split()
        require(own == receiver and len(peer) == 1, "legacy-reader")
        print("legacy-local", keys[own] in recipients, "legacy-peer", keys[peer[0]] in recipients)
    require(len(set(recipients)) >= 2 and all(re.fullmatch(PUBLIC_KEY, k)
                                               for k in recipients), "recipients")
    CONF.mkdir(mode=0o700, parents=True)
    (CONF / ".sops.yaml").write_text(
        "creation_rules:\n  - path_regex: '^(writer|receiver)\\.enc\\.yaml$'\n    age: " + keys[own] + "\n")
    (CONF / "profile.json").write_text(json.dumps(
        dict(host=host, base=base, own=own, recipients=" ".join(recipients))))
    print("profile=ok")


def grant(mode):
    require(mode in ("existing", "owner"), "binding")
    return CREDS / "r2.enc.yaml" if mode == "existing" else CONF / "writer.enc.yaml"


def protected(profile, files, command, *, stderr=sp.PIPE, budget=None):
    # Keep each consumer a single quoted argument even when files are nested.
    for file in reversed(files):
        fields, keys = metadata(file)
        require(profile["own"] in keys, "recipient")
        if file.parent == CONF:
            require(len(keys) == 1, "local-recipients")
            expected = {IDENTITY} if file == READER else {"RCLONE_CONFIG_R2_" + k for k in R2_KEYS}
            require(fields == expected, "local-fields")
        command = ["sops", "exec-env", str(file), shlex.join(command)]
    if budget is not None:
        command = ["/usr/bin/timeout", "--kill-after=30s", str(budget), *command]
    clean = dict(HOME=str(HOME), PATH=PATH, SOPS_AGE_KEY_FILE=str(HOME / ".config/sops/age/keys.txt"))
    result = sp.run(command, env=clean, stderr=stderr)
    if result.returncode:
        # Only an inner require() code may cross the captured stderr boundary.
        lines = (result.stderr or b"").splitlines()
        if lines and re.fullmatch(rb"STOP [a-z0-9-]+", lines[-1]):
            raise SystemExit(lines[-1].decode("ascii"))
        raise SystemExit(f"STOP operation-exit={result.returncode}")


def rclone_env(profile, mode):
    if mode == "existing":
        require(os.environ["PAPERS_R2_BUCKET"] == profile["base"].split("/")[0][3:], "bucket")
    prefix = "PAPERS_R2_" if mode == "existing" else "RCLONE_CONFIG_R2_"
    require(all(os.environ.get(prefix + k) for k in R2_KEYS), "grant-empty")
    require(re.fullmatch(r"https://[A-Za-z0-9.-]+/?", os.environ[prefix + "ENDPOINT"]), "endpoint")
    env = dict(HOME=str(HOME), PATH=PATH, RCLONE_CONFIG="/dev/null", RCLONE_CONFIG_R2_TYPE="s3",
               RCLONE_CONFIG_R2_PROVIDER="Cloudflare", RCLONE_CONFIG_R2_REGION="auto",
               RCLONE_CONFIG_R2_NO_CHECK_BUCKET="true")
    env.update({"RCLONE_CONFIG_R2_" + k: os.environ[prefix + k] for k in R2_KEYS})
    return env


def identity():
    path = Path(os.environ[IDENTITY])
    st = path.lstat()
    require(path.is_absolute() and stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid()
            and stat.S_IMODE(st.st_mode) in (0o400, 0o600), "identity-unsafe")
    return path


def reader_check(profile):
    own = metadata(READER)[1][profile["own"]]
    groups = [[own]]
    if profile["host"] == "chichibu":
        groups.append(profile["recipients"].split())
    for group in groups:
        with tempfile.TemporaryDirectory() as tmp, identity().open("rb") as key:
            cipher = Path(tmp) / "canary.age"
            args = [arg for recipient in group for arg in ("-r", recipient)]
            nonce = os.urandom(32)
            sp.run(["age", *args, "-o", cipher], input=nonce, check=True, capture_output=True, env={"PATH": PATH})
            result = sp.run(["age", "-d", "-i", "-", cipher], stdin=key, check=True,
                            capture_output=True, env={"PATH": PATH})
            require(result.stdout == nonce, "recipient-check")
    print("reader=ok")


def backup(profile, env, source):
    host = profile["host"]
    require(source in (*SOURCES, "all"), "source")
    manual = CONF / "manual-ok"
    first = source == "all" and not manual.exists()
    capture = first and host in MACS and not any((CONF / name).exists() for name in ("schedule", "scrubbed.json"))
    if capture:
        # Retain successful PUTs across a partial manual retry, never trust a pre-existing TSV alone.
        journal = CONF / "manual-uploads"
        if not journal.exists():
            journal.touch(mode=0o600, exist_ok=False)
        info = journal.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1, "initial-uploads")
        completed = SOURCES.keys() & journal.read_text().splitlines()
        eligible = set()
    env.update(HARNESS_JSONL_BACKUP_HOST=host, HARNESS_JSONL_BACKUP_DEST=profile["base"],
               HARNESS_JSONL_BACKUP_LEGACY=str(int(host == "chichibu")),
               HARNESS_JSONL_BACKUP_MTIME_NS=str(int(host in MACS)),
               HARNESS_JSONL_BACKUP_RECIPIENT=profile["recipients"])
    print(f"{host} started={int(time.time())}", flush=True)
    for name in SOURCES if source == "all" else [source]:
        root = HOME / SOURCES[name]
        require(root.is_dir() and not root.is_symlink(), "source-root")
        cmd = [HERE.parents[1] / "agent-session-backup", name]
        if host == "chichibu":
            # The installed wrapper may still point to the pre-#523 script.
            cmd = ["/usr/bin/flock", "-n", f"/tmp/agent-session-backup-{name}.lock", *cmd]
        capture_source = capture and name not in completed
        child_env = dict(env, HARNESS_JSONL_BACKUP_INITIAL=str(journal)) if capture_source else env
        result = sp.run(cmd, env=child_env, stdout=sp.PIPE)
        summary = re.fullmatch(rb"[\dTZ:-]+ backup: total=(\d+) uploaded=(\d+) skipped=(\d+) failed=0 "
                               rb"bytes=\d+ unmatched=\d+ excluded=\d+ symlinks=\d+\n", result.stdout)
        require(result.returncode == 0 and summary, name + "-backup")
        total, uploaded, skipped = map(int, summary.groups())
        require(total == uploaded + skipped and total > 0, name + "-empty")
        print(name, summary[0].decode().strip(), flush=True)
        if capture_source:
            with journal.open("a") as stream:
                print(name, file=stream)
        if capture:
            import scrub
            eligible.update(hashlib.sha256(f"{host}\0{name}\0{path}\0".encode()).hexdigest()
                            for path, _, _, digest in scrub.uploads(host, name) if digest)
    if first and host == "chichibu":
        manual.touch(exist_ok=False)
    if capture:
        # A retry cannot extend a completed source or replace a path's first successful copy.
        initial = set()
        for row in journal.read_text().splitlines():
            if row in SOURCES:
                continue
            require(re.fullmatch(r"[a-f0-9]{64}\t[a-f0-9]{64}", row), "initial-uploads")
            binding, digest = row.split("\t")
            if binding in eligible:
                initial.add(digest)
                eligible.remove(binding)
        # Publish the complete first set once, without replacing an earlier run.
        with tempfile.NamedTemporaryFile(dir=CONF, mode="w") as out:
            json.dump(sorted(initial), out)
            out.flush()
            os.fchmod(out.fileno(), 0o400)
            os.link(out.name, manual)
        journal.chmod(0o400)
        print(f"initial-eligible={len(initial)}", flush=True)
    if source == "all" and host in MACS and (CONF / "scrubbed.json").is_file():
        # An unavailable sender check must not invalidate the five successful backups.
        try:
            import scrub
            scrub.publish(profile, env)
        except (Exception, SystemExit):
            print("scrub=unavailable", file=sys.stderr, flush=True)


def read_object(env, *args):
    return sp.run(["rclone", *args], env=env, check=True, stdout=sp.PIPE, stderr=sp.DEVNULL).stdout


def decrypt_check(env, remote, expected_size):
    with tempfile.TemporaryDirectory() as tmp, identity().open("rb") as key, tempfile.TemporaryFile() as plain:
        cipher = Path(tmp) / "object.age"
        with cipher.open("xb") as out:
            sp.run(["rclone", "cat", remote], stdout=out, stderr=sp.DEVNULL, env=env, check=True)
        require(cipher.stat().st_size == expected_size, "size")
        args = ["age", "-d", "-i", "-", str(cipher)]
        sp.run(args, stdin=key, stdout=plain, stderr=sp.DEVNULL, check=True, env={"PATH": PATH})
        require(plain.tell() > 0, "empty-restore")
        # Damage only the throwaway local copy. The receiver must reject it.
        with cipher.open("r+b") as out:
            out.truncate(expected_size - 1)
        key.seek(0)
        bad = sp.run(args, stdin=key, stdout=sp.DEVNULL, stderr=sp.DEVNULL, env={"PATH": PATH})
        require(bad.returncode != 0, "truncation-accepted")


def verify(profile, env, sender, since, *sources):
    require(sender != profile["host"] and sender in HOSTS, "independent-receiver")
    require(not sources or set(sources) <= SOURCES.keys(), "source")
    root = profile["base"] + ("" if sender == "chichibu" else "/" + sender)
    for source in sources or SOURCES:
        prefix = f"{root}/{source}"
        report = json.loads(read_object(env, "cat", prefix + "/_manifest.json"))
        require(report["updated_epoch"] >= int(since) and report["failed"] == 0
                and report["total_files"] == report["uploaded_this_run"] + report["skipped"] > 0, "manifest")
        rows = json.loads(read_object(env, "lsjson", "--recursive", "--files-only", "--hash", prefix))
        files = {r["Path"]: r["Size"] for r in rows if r["Path"].endswith(".age")}
        require(len(files) >= report["total_files"], "short-list")
        paths = [p for p in files if not p.startswith("_history/") and files[p] > 0]
        if source == "claude":
            paths = [p for p in paths if re.fullmatch(r"[^/]+/[^/]+\.jsonl\.age", p)]
            require("_history/history.jsonl.age" in files, "history")
            decrypt_check(env, prefix + "/_history/history.jsonl.age", files["_history/history.jsonl.age"])
        require(paths, "empty-prefix")
        # The smallest encrypted file can be an empty log.
        path = min((p for p in paths if files[p] >= 1024), key=files.get, default=max(paths, key=files.get))
        require(all(p not in ("", ".", "..") for p in path.split("/")), "object-path")
        decrypt_check(env, prefix + "/" + path, files[path])
        print(sender, source, "listed", len(files), "restore=ok truncated=rejected", flush=True)
    if profile["host"] == "chichibu" and sender in MACS and not sources:
        (CONF / ("verified-" + sender)).touch()


def oracle(profile, env, mode, project):
    root = HOME / ".local/share/agent-session-backup/oracle"
    require(re.fullmatch(r"-[A-Za-z0-9_-]+", project), "reader-target")
    latest = (HOME / ".local/log/agent-session-backup-claude.log").read_text().splitlines()[-1]
    require(" backup: total=" in latest and " failed=0 " in latest, "last-backup")
    prefix = profile["base"] + "/claude"
    for folder, suffix in [(project, ".jsonl.age"), ("_history", "history.jsonl.age")]:
        directory = prefix + "/" + folder
        rows = json.loads(read_object(env, "lsjson", "--files-only", directory))
        file = min((r for r in rows if r["Name"].endswith(suffix) and r["Size"] >= 1024),
                   key=lambda r: r["Size"])
        require("/" not in file["Name"], "reader-path")
        decrypt_check(env, directory + "/" + file["Name"], file["Size"])
    with tempfile.TemporaryDirectory() as cache:
        env.update(CAPACITY_HISTORY_CACHE_HOME=cache, CAPACITY_R2_SOPS_FILE=str(grant(mode)),
                   CAPACITY_R2_AGE_IDENTITY=str(identity()), SOPS_AGE_KEY_FILE=os.environ["SOPS_AGE_KEY_FILE"],
                   PATH=f"{HOME}/projects/capacity-oracle-mcp/.venv/bin:{PATH}")
        sp.run([root / "scripts/import_r2_history.sh", "180", "--source", "encrypted"],
               env=env, check=True, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    print("project=ok history=ok encrypted-import=ok")


def db_seconds(now, scheduled):
    # Leave half an hour before the next primary cron plus a minute for timeout cleanup.
    require(scheduled or now.hour >= 20 or now.hour < 3, "db-window")
    next_run = next((h for h in INGEST_HOURS if h > now.hour), 24 + INGEST_HOURS[0])
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    cutoff = midnight + timedelta(hours=next_run, minutes=-31)
    seconds = int((cutoff - now).total_seconds())
    require(seconds > 0, "db-window")
    return min(seconds, 90 * 60) if scheduled else seconds


def pins():
    def git(root, *args):
        return sp.check_output(["git", "-C", root, *args], stderr=sp.DEVNULL, text=True).strip()

    helpers = HERE.parents[2]
    for root in (helpers, STAGE):
        require(git(root, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
                and not git(root, "status", "--porcelain"), "pin-drift")
    hip = git(STAGE, "rev-parse", "HEAD")
    git(HIPPO, "diff", "--quiet", hip, "--", "config/diary_formation.env", "pyproject.toml",
        "src/hippocampus/config.py", "migrations", "packages/mafutsu-embed")
    git(HIPPO, "diff", "--quiet", "HEAD", "--", "scripts/cron_ingest.sh")
    return [git(helpers, "rev-parse", "HEAD"), hip, git(HIPPO, "rev-parse", "HEAD")]


def keep(dest, *, create=False):
    marker = dest / ".keep"
    if create:
        marker.touch(mode=0o600, exist_ok=False)
    require(not dest.is_symlink() and dest.is_dir() and dest.stat().st_uid == os.getuid()
            and not dest.stat().st_mode & 0o077 and not marker.is_symlink() and marker.is_file()
            and marker.stat().st_uid == os.getuid() and stat.S_IMODE(marker.stat().st_mode) == 0o600,
            "retention")


def restore_receipt(point):
    fields = ("sha256", "window", "target.json", "counts.json", "pins.json", "isolated.json",
              "topics", "exclusions")
    data = [point.name, *((point / name).read_text() for name in fields)]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def mac_scope():
    result = sp.run([DATABASE[0], STAGE / "scripts/session_fetch.py", "--check-scope"],
                    env={"HOME": str(HOME), "PATH": PATH}, capture_output=True, timeout=15)
    if result.returncode == 78 and not result.stdout and result.stderr == b"backup error=mac-withdrawn-507\n":
        raise SystemExit("STOP mac-withdrawn-507")
    require(result.returncode == 0 and result.stdout == b"mac-scope=cleared\n" and not result.stderr, "scope-probe")


def database(profile, action, *args):
    if action in MAC_ACTIONS:
        mac_scope()
    if action in ("restore", "close", "quarantine"):
        seconds = db_seconds(datetime.now(JST), False)
        sp.run(["/usr/bin/timeout", "--kill-after=30s", str(seconds), *DATABASE, action, *args],
               env={"HOME": str(HOME), "PATH": PATH}, check=True)
        return
    files = [CREDS / "hippocampus.enc.yaml"]
    if action in ("smoke", "full", "cron", "reclassify"):
        files.append(CREDS / "llm.enc.yaml")
    if action == "gate" or action in MAC_ACTIONS:
        files.append(READER)
    scheduled = action == "cron"
    protected(profile, files, [*DATABASE, action, *args], budget=db_seconds(datetime.now(JST), scheduled),
              stderr=None if scheduled else sp.PIPE)


def cron():
    # Check only the primary job's own SOPS inputs before running it independently of the Mac reader.
    for name in ("hippocampus", "llm"):
        metadata(CREDS / (name + ".enc.yaml"))
    env = os.environ.copy()
    env.pop(IDENTITY, None)
    env["HIPPOCAMPUS_MAC_INGEST"] = "0"
    local = sp.run(CRON, env=env).returncode
    print(f"stage1-local=exit-{local}", flush=True)
    os.umask(0o077)
    try:
        dest = BACKUPS / (CONF / "schedule").read_text()
        keep(dest)
        require(pins() == json.loads((dest / "pins.json").read_bytes()), "pin-drift")
    except (Exception, SystemExit):
        print("mac=skipped reason=pin-drift", file=sys.stderr, flush=True)
        raise
    with tempfile.TemporaryDirectory() as tmp:
        started = Path(tmp) / "started"
        try:
            profile = json.loads((CONF / "profile.json").read_text())
            require(profile["host"] == "chichibu", "coordinator")
            grant((CONF / "binding").read_text())
            database(profile, "cron", str(started))
            require(started.exists(), "reader-start")
            print("stage1-mac=ok", flush=True)
        except (Exception, SystemExit) as exc:
            if isinstance(exc, SystemExit) and exc.code == "STOP mac-withdrawn-507":
                print("mac=skipped reason=scope", file=sys.stderr, flush=True)
                if local:
                    raise SystemExit(local)
                return
            if not started.exists():
                print("mac=skipped reason=reader", file=sys.stderr, flush=True)
            raise
    if local:
        raise SystemExit(local)


def alert():
    try:
        result = sp.run(["discord-bot", "post", "hippocampus-mcp", "Stage 1 scheduled ingest failed"],
                        env={"HOME": str(HOME), "PATH": PATH}, capture_output=True, timeout=15)
        if result.returncode == 0:
            return
    except (OSError, sp.TimeoutExpired):
        pass
    print("stage1-alert=failed", file=sys.stderr, flush=True)


def main(action, *args):
    if action == "cron":
        require(not args and sys.platform == "linux", "coordinator")
        try:
            return cron()
        except (Exception, SystemExit):
            print("stage1-cron=failed", file=sys.stderr, flush=True)
            alert()
            raise
    os.umask(0o077)
    os.environ["PATH"] = PATH
    if action == "configure":
        return configure(*args)
    profile = json.loads((CONF / "profile.json").read_text())
    require(profile["host"] in HOSTS, "host")
    if action == "scrubber":
        import scrub
        require(not args and profile["host"] in MACS, "scrub-host")
        head, hooks = scrub.active()
        scrub.rules(hooks)
        print("scrubber-active=" + head)
        return
    if action == "bind":
        mode, = args
        protected(profile, [grant(mode)], [str(HERE / "run.py"), "_bind", mode])
        with (CONF / "binding").open("x") as out:
            out.write(mode)
        print("binding=ok")
        return
    if action == "_bind":
        rclone_env(profile, args[0])
        return
    if action == "reader":
        return protected(profile, [READER], [str(HERE / "run.py"), "_reader"])
    if action == "_reader":
        return reader_check(profile)
    mode = (CONF / "binding").read_text()
    if action in ("backup", "verify", "transfer", "dated", "oracle", "enroll", "publish"):
        files = [grant(mode)]
        if action in ("verify", "oracle"):
            files.append(READER)
        return protected(profile, files, [str(HERE / "run.py"), "_" + action, *args],
                         stderr=None if action == "backup" else sp.PIPE)
    if action.startswith("_"):
        env = rclone_env(profile, mode)
        if action == "_backup":
            return backup(profile, env, *args)
        if action in ("_enroll", "_publish"):
            import scrub
            require((action == "_enroll" and len(args) == 1 and re.fullmatch("[a-f0-9]{40}", args[0]))
                    or (action == "_publish" and not args), "scrub-arguments")
            return scrub.publish(profile, env, enroll=args[0] if args else None)
        if action == "_verify":
            return verify(profile, env, *args)
        if action == "_oracle":
            return oracle(profile, env, mode, *args)
        if action == "_transfer":
            require(args[:-1] in (("cat",), ("lsjson", "--recursive", "--files-only", "--hash"))
                    and args[-1].startswith(profile["base"] + "/")
                    and all(p not in ("", ".", "..") for p in args[-1].split("/")), "read")
            os.execvpe("rclone", ["rclone", *args], env)
        if action == "_dated":
            day, = args
            require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", day), "day")
            path = profile["base"].split("/")[0] + "/claude-sessions/_encrypted-history/" + day
            rows = json.loads(read_object(env, "lsjson", "--files-only", path))
            require(any(r["Path"] == "history.jsonl.gz.enc" and r["Size"] > 0 for r in rows), "dated")
            lines = (HOME / ".local/log/claude_session_backup.log").read_text().splitlines()
            start = max(i for i, line in enumerate(lines) if line.startswith("[" + day)
                        and line.endswith("Claude prompt history R2 backup start"))
            require(f"encrypted prompt history: {path}/history.jsonl.gz.enc" in lines[start + 1:]
                    and lines[-1].endswith("Claude prompt history R2 backup complete"), "dated-run")
            print("dated-object=present")
            return
    require(profile["host"] == "chichibu", "coordinator")
    require(action in ("seed", "gate", "snapshot", "retire", "restore", "close", "quarantine", "counts", "revert",
                       *MAC_ACTIONS), "action")
    require((not args and action != "close")
            or (action == "close" and len(args) == 1 and re.fullmatch(r"logs_stage1_\d{8}_\d{6}", args[0]))
            or (action in ("smoke", "full") and args == ("--resume",))
            or (action == "revert" and args == ("--apply",)), "arguments")
    database(profile, action, *args)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception as error:
        sys.exit("STOP " + type(error).__name__)
