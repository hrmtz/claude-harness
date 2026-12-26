#!/usr/bin/env python3
"""Switch the host that runs this script to one release commit.

Codex phases are scripts/codex_deploy.py from a git archive of that commit.
The commit is the only release argument. Checkout, home and host name are
derived on this machine. See docs/runbooks/codex-deploy.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True

GUARD_REL = "plugins/harness-core/hooks/bash_command_guard.sh"
PIN_REL = "plugins/harness-core/bin/harness-check.sha256"
SCANNER_REL = "plugins/harness-core/bin/scan_session_creds.py"
SCANNER_LIVE = ".claude/bin/scan_session_creds.py"
AGY_PLUGINS = ".gemini/config/plugins"
KIT_MEMBERS = (
    "scripts/codex_deploy.py",
    "scripts/lib",
    "plugins/harness-core/lib",
    "plugins/harness-formation/lib",
)
CODEX_KIT_FILES = (
    "plugins/harness-formation/lib/codex_gate.py",
    "scripts/lib/codex_deploy_controls.py",
)
CODEX_PIN = "scripts/lib/codex_deploy_cli.version"
STEPS = (
    "backup",
    "inventory",
    "announce",
    "quiet",
    "switch",
    "install-harness-check",
    "install-scan-session-creds",
    "check-scan-session-creds",
    "settings-prediction",
    "sync-hooks",
    "check-hook-wiring",
    "agy-reinstall",
    "check-agy-plugin",
    "check-cross-cli",
    "compare-caches",
    "control-deny",
    "control-allow",
    "fp3",
    "latency",
    "probe",
)
# name, path relative to home, directory (not a file)
BACKUP_ITEMS = (
    ("settings.json", ".claude/settings.json", False),
    ("hooks", ".claude/hooks", True),
    ("harness-check", ".local/libexec/claude-harness/harness-check", False),
    ("config.toml", ".codex/config.toml", False),
    ("kimi-config.toml", ".kimi-code/config.toml", False),
    ("grok-harness.json", ".grok/hooks/harness.json", False),
    ("agy_plugins", AGY_PLUGINS, True),
    ("scan_session_creds.py", SCANNER_LIVE, False),
)
OWNER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
# Split so the source has no literal secret-shaped command.
DENIED = "so" + "ps -" + "d x.enc.yaml | head"
ALLOWED = "git status --short"


def derive_repo():
    here = Path(__file__).resolve()
    if len(here.parents) > 1:
        candidate = here.parents[1]
        if (candidate / ".git").exists() and (
            (candidate / "scripts").is_dir() or (candidate / "plugins").is_dir()
        ):
            return candidate
    hook = Path.home() / ".local/bin/harness-hook"
    if hook.exists():
        resolved = hook.resolve()
        if len(resolved.parents) > 3 and (resolved.parents[3] / ".git").exists():
            return resolved.parents[3]
    return None


def host_short():
    name = __import__("socket").gethostname().split(".")[0]
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "-", name).strip("-.")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = "host"
    return cleaned[:64]


def git_cmd(repo, *args):
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repo), *args],
        capture_output=True,
    )


def resolve_sha(repo, release):
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", release):
        return None
    proc = git_cmd(repo, "rev-parse", "--verify", release + "^{commit}")
    if proc.returncode != 0:
        return None
    sha = proc.stdout.decode().strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return None
    return sha


def have_member(repo, sha, path):
    return git_cmd(repo, "cat-file", "-e", sha + ":" + path).returncode == 0


def fetch_origin_dev(repo):
    """Match the kit: git fetch --no-tags origin dev, before any ancestor check."""
    return subprocess.run(
        ["git", "-C", str(repo), "fetch", "--no-tags", "origin", "dev"],
        capture_output=True,
    ).returncode == 0


def origin_dev_reason(repo, sha):
    """None when sha is on origin/dev after a fetch. Never treat a missing ref as success."""
    fetched = fetch_origin_dev(repo)
    proc = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", "origin/dev"],
        capture_output=True,
    )
    if proc.returncode != 0:
        print("origin/dev=absent")
        return "origin-dev-missing"
    if not fetched:
        print("origin-fetch-failed")
        return "origin-fetch-failed"
    if git_cmd(repo, "merge-base", "--is-ancestor", sha, "origin/dev").returncode != 0:
        return "not-on-origin-dev"
    return None


def downgrade_reason(repo, sha):
    """Refuse unless HEAD can fast-forward to the release. Same commit is allowed."""
    if git_cmd(repo, "merge-base", "--is-ancestor", "HEAD", sha).returncode == 0:
        print("check downgrade=ok")
        return None
    print("check downgrade=no")
    return "downgrade"


def porcelain_count(repo):
    proc = git_cmd(repo, "status", "--porcelain")
    if proc.returncode != 0:
        return None
    return len([line for line in proc.stdout.decode().splitlines() if line.strip()])


def dirty_reason(repo):
    """Refuse when git status --porcelain is not empty. Fail closed if status itself fails."""
    count = porcelain_count(repo)
    if count is None:
        print("check dirty=unknown")
        return "dirty-checkout"
    print("check dirty=" + str(count))
    if count:
        return "dirty-checkout"
    return None


def print_state(repo):
    """One trailing line: short HEAD, dirty file count, UTC time."""
    proc = git_cmd(repo, "rev-parse", "--short", "HEAD")
    head = proc.stdout.decode().strip() if proc.returncode == 0 else "unknown"
    count = porcelain_count(repo)
    dirty = "unknown" if count is None else str(count)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print("state HEAD=" + head + " dirty=" + dirty + " time=" + stamp)


def finish(repo, code):
    print_state(repo)
    return code


def formation_reason(repo):
    """formation on PATH must be this checkout's binary, the checkout harness-hook names."""
    hook = Path.home() / ".local/bin/harness-hook"
    checkout = Path(repo).resolve()
    try:
        hook_repo = hook.resolve().parents[3]
    except (OSError, IndexError, RuntimeError):
        print("check formation-path=no")
        return "formation-path"
    found = shutil.which("formation")
    expected = checkout / "plugins/harness-formation/bin/formation"
    try:
        resolved = Path(found).resolve() if found else None
    except OSError:
        resolved = None
    if hook_repo != checkout or resolved != expected:
        print("check formation-path=no")
        return "formation-path"
    print("check formation-path=ok")
    return None


def platform_key():
    if sys.platform.startswith("darwin"):
        os_name = "darwin"
    elif sys.platform.startswith("linux"):
        os_name = "linux"
    else:
        return "", ""
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        arch = "arm64"
    elif machine in ("x86_64", "amd64"):
        arch = "amd64"
    else:
        return "", ""
    return os_name, arch


def binary_name(os_name, arch):
    # Same names as plugins/harness-core/bin/install-harness-check.
    if os_name == "darwin":
        return "harness-check-darwin-" + arch
    return "harness-check-" + arch


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pin_for(text, os_name, arch):
    suffix = "  " + os_name + "-" + arch
    for raw in text.splitlines():
        if raw.endswith(suffix):
            token = raw[: -len(suffix)].strip()
            if re.fullmatch(r"[0-9a-f]{64}", token):
                return token
    return None


def check_pin(repo, sha, build_dir):
    """Refuse before switch unless the release pin matches the binary to install."""
    os_name, arch = platform_key()
    if not os_name or not arch:
        return "pin-missing"
    proc = git_cmd(repo, "show", sha + ":" + PIN_REL)
    if proc.returncode != 0:
        return "pin-missing"
    try:
        text = proc.stdout.decode()
    except UnicodeDecodeError:
        return "pin-missing"
    pin = pin_for(text, os_name, arch)
    binary = Path(build_dir) / binary_name(os_name, arch)
    if pin is None or not binary.is_file():
        return "pin-missing"
    if file_sha256(binary) != pin:
        return "pin-mismatch"
    return None


def parse_at(text):
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def window_open(deadline):
    return time.time() >= deadline.timestamp()


def wait_until(deadline):
    while not window_open(deadline):
        remaining = deadline.timestamp() - time.time()
        if remaining <= 0:
            return
        time.sleep(min(5, remaining))


def planned_backup(home, host):
    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    return home / "sanada_backup_persistent" / ("release_" + host + "_" + stamp)


def _undo_item(home, backup, name, rel, is_dir):
    quote = shlex.quote
    src = quote(str(backup / name))
    dest = quote(str(home / rel))
    missing = "printf '%s\\n' 'backup missing " + name + "'"
    if is_dir:
        aside = quote(str(home / rel) + ".aside")
        restore = "rm -rf " + aside + " && mv " + dest + " " + aside + " && cp -a " + src + " " + dest
        test = "[ -d " + src + " ]"
    else:
        restore = "cp -p " + src + " " + dest
        test = "[ -f " + src + " ]"
    return "if " + test + "; then " + restore + "; else " + missing + "; fi"


def undo_command(home, backup):
    parts = [
        _undo_item(home, backup, name, rel, is_dir)
        for name, rel, is_dir in BACKUP_ITEMS
    ]
    return "undo: " + " && ".join(parts)


def emit(home, reasons, backup=None, label="PASS"):
    print(undo_command(home, backup) if backup is not None else "undo: none")
    if reasons:
        print("verdict FAIL " + " ".join(reasons))
        return 1
    print("verdict " + label)
    return 0


def do_backup(home, host):
    dest = planned_backup(home, host)
    dest.mkdir(parents=True, mode=0o700)
    os.chmod(dest, 0o700)
    for name, rel, _is_dir in BACKUP_ITEMS:
        src = home / rel
        if not src.exists():
            print("backup missing " + name)
            continue
        target = dest / name
        if src.is_dir() and not src.is_symlink():
            shutil.copytree(src, target, symlinks=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target, follow_symlinks=False)
    print("step backup " + str(dest))
    return dest


def native_codex(home):
    """Same two paths as the kit's step0. First hit that is executable wins."""
    for rel in (
        ".local/libexec/claude-harness-codex-real",
        ".codex/packages/standalone/current/bin/codex",
    ):
        candidate = Path(home) / rel
        if candidate.is_file() and os.access(candidate, os.X_OK):
            try:
                return candidate.resolve()
            except OSError:
                return None
    return None


def _drop_kit(kit):
    if kit is not None:
        shutil.rmtree(kit, ignore_errors=True)


def make_kit(repo, sha, home):
    """Archive the deployer and require the Codex kit files. Print pin and native identity.

    Returns (kit, None) or (None, reason). On a reason the temp dir is already gone.
    """
    members = [item for item in KIT_MEMBERS if have_member(repo, sha, item)]
    if "scripts/codex_deploy.py" not in members:
        print("check kit=archive-failed")
        return None, "kit-archive"
    if any(not have_member(repo, sha, rel) for rel in CODEX_KIT_FILES):
        print("check kit=missing")
        return None, "kit-member-missing"
    kit = Path(tempfile.mkdtemp(prefix="codex-deploy."))
    os.chmod(kit, 0o700)
    archived = git_cmd(repo, "archive", "--format=tar", sha, *members)
    if archived.returncode != 0:
        _drop_kit(kit)
        print("check kit=archive-failed")
        return None, "kit-archive"
    extracted = subprocess.run(["tar", "-C", str(kit), "-xf", "-"], input=archived.stdout)
    script = kit / "scripts/codex_deploy.py"
    if extracted.returncode != 0 or not script.is_file():
        _drop_kit(kit)
        print("check kit=archive-failed")
        return None, "kit-archive"
    if any(not (kit / rel).is_file() for rel in CODEX_KIT_FILES):
        _drop_kit(kit)
        print("check kit=missing")
        return None, "kit-member-missing"
    pin_path = kit / CODEX_PIN
    try:
        pin = pin_path.read_text(encoding="utf-8").strip()
    except OSError:
        pin = ""
    if not pin or any(ch.isspace() for ch in pin) or len(pin) > 80:
        _drop_kit(kit)
        print("check kit=pin-missing")
        return None, "codex-pin-missing"
    print("codex-pin " + pin)
    native = native_codex(home)
    if native is None:
        _drop_kit(kit)
        print("check kit=native-missing")
        return None, "codex-native-missing"
    print("codex-native " + str(native))
    try:
        ver = subprocess.run(
            [str(native), "--version"],
            capture_output=True, text=True, timeout=10,
        )
    except subprocess.TimeoutExpired:
        _drop_kit(kit)
        print("check kit=native-hang")
        print("codex hangs at start (macOS open dialog? check the screen)")
        return None, "codex-native-hang"
    except OSError:
        _drop_kit(kit)
        print("check kit=native-missing")
        return None, "codex-native-missing"
    if ver.returncode != 0:
        _drop_kit(kit)
        print("check kit=native-missing")
        return None, "codex-native-missing"
    shown = ver.stdout.strip().splitlines()
    print(shown[0] if shown else "")
    print("native " + file_sha256(native)[:16])
    print("check kit=ok")
    return kit, None


def run_phase(script, repo, run, sha, phase, at, owner):
    cmd = [
        sys.executable, "-IB", str(script),
        "--repo", str(repo), "--run", run, "--commit", sha,
        "--at", at, "--owner", owner, phase,
    ]
    print("step " + phase)
    return subprocess.run(cmd).returncode


def predict(repo, sha):
    """Dry-run hook sync from a local clone of the release.

    sync_hooks_to_live.py reads the primary checkout (#836). Say which tree
    was read when the clone cannot be made.
    """
    dest = Path(tempfile.mkdtemp(prefix="release-switch-predict."))
    os.chmod(dest, 0o700)
    tree = dest / "tree"
    clone = subprocess.run(
        ["git", "clone", "--local", str(repo), str(tree)],
        capture_output=True,
    )
    if clone.returncode != 0:
        shutil.rmtree(dest, ignore_errors=True)
        print("step settings-prediction tree=" + str(repo) + " (clone failed; read this tree)")
        return False
    checkout = subprocess.run(
        ["git", "-C", str(tree), "checkout", "--detach", sha],
        capture_output=True,
    )
    if checkout.returncode != 0:
        shutil.rmtree(dest, ignore_errors=True)
        print("step settings-prediction tree=" + str(repo) + " (clone failed; read this tree)")
        return False
    print("step settings-prediction tree=clone-local sha=" + sha)
    sync = tree / "scripts/sync_hooks_to_live.py"
    if not sync.is_file():
        print("step settings-prediction sync-script=absent")
        ok = False
    else:
        ok = subprocess.run([sys.executable, "-IB", str(sync), "--dry-run"]).returncode == 0
    shutil.rmtree(dest, ignore_errors=True)
    return ok


def sync_hooks(repo):
    script = repo / "scripts/sync_hooks_to_live.py"
    print("step sync-hooks")
    if not script.is_file():
        return "sync-script-absent"
    proc = subprocess.run([sys.executable, "-IB", str(script)])
    if proc.returncode != 0:
        return "sync-exit-" + str(proc.returncode)
    return None


def install_binary(repo, build_dir):
    installer = repo / "plugins/harness-core/bin/install-harness-check"
    print("step install-harness-check")
    if not installer.is_file():
        return "install-script-absent"
    proc = subprocess.run(["bash", str(installer), str(build_dir)])
    if proc.returncode != 0:
        return "install-exit-" + str(proc.returncode)
    return None


def scanner_dest(home):
    return Path(home) / SCANNER_LIVE


def install_scanner(repo, home):
    """Copy the checkout scanner onto its live path. Replace a symlink; do not follow it."""
    src = Path(repo) / SCANNER_REL
    dest = scanner_dest(home)
    print("step install-scan-session-creds")
    if not src.is_file() or src.is_symlink():
        return "install-scan-absent"
    tmp = dest.parent / (".scan_session_creds." + str(os.getpid()))
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o755)
        os.replace(tmp, dest)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return "install-scan-failed"
    print("installed " + str(dest))
    return None


def check_scanner(repo, home):
    """Name the live copy when its bytes differ from the checkout file."""
    src = Path(repo) / SCANNER_REL
    dest = scanner_dest(home)
    print("step check-scan-session-creds")
    try:
        if src.is_symlink() or not src.is_file():
            raise OSError("source is not a regular file")
        source = src.read_bytes()
        linked = dest.is_symlink()
        live = None if linked or not dest.is_file() else dest.read_bytes()
    except OSError:
        print("scan-session-creds: unreadable")
        return "scan-drift-unreadable"
    if linked:
        print("stale " + str(dest))
        return "scan-drift-stale"
    if live is None:
        print("missing " + str(dest))
        return "scan-drift-missing"
    if live != source:
        print("stale " + str(dest))
        return "scan-drift-stale"
    print("scan-session-creds: IN SYNC")
    return None


def plugin_names(repo, sha):
    # SHA:plugins lists the children. `ls-tree SHA plugins` lists the directory itself.
    proc = git_cmd(repo, "ls-tree", "-d", "--name-only", sha + ":plugins")
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.decode().splitlines() if line.strip() and "/" not in line]


def codex_plugin_names(repo, sha):
    names = []
    for name in plugin_names(repo, sha):
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            continue
        if have_member(repo, sha, "plugins/" + name + "/.codex-plugin/plugin.json"):
            names.append(name)
    return names


def compare_caches(repo, sha, codex_home):
    """Diff Codex plugins only. Other cache directories are reported, not failed."""
    compared = set(codex_plugin_names(repo, sha))
    cache_root = Path(codex_home) / "plugins/cache/claude-harness"
    if cache_root.is_dir():
        for path in sorted(cache_root.iterdir(), key=lambda item: item.name):
            if not path.is_dir() or path.name in compared:
                continue
            if re.fullmatch(r"[A-Za-z0-9._-]+", path.name):
                print("compare " + path.name + ":cache-extra")
            else:
                print("compare cache-extra:bad-name")
    failures = []
    for name in sorted(compared):
        generations = []
        plugin_cache = cache_root / name
        if plugin_cache.is_dir():
            generations = sorted(path for path in plugin_cache.iterdir() if path.is_dir())
        if not generations:
            failures.append(name + ":cache-missing")
            continue
        if not have_member(repo, sha, "plugins/" + name):
            failures.append(name + ":release-missing")
            continue
        with tempfile.TemporaryDirectory(prefix="release-switch-diff.") as tmp:
            dest = Path(tmp)
            archived = git_cmd(repo, "archive", "--format=tar", sha, "plugins/" + name)
            if archived.returncode != 0:
                failures.append(name + ":release-missing")
                continue
            extracted = subprocess.run(["tar", "-C", str(dest), "-xf", "-"], input=archived.stdout)
            if extracted.returncode != 0:
                failures.append(name + ":diff-error")
                continue
            proc = subprocess.run(
                ["diff", "-rq", str(dest / "plugins" / name), str(generations[-1])],
                capture_output=True, text=True,
            )
            if proc.returncode == 0:
                continue
            if proc.returncode == 1:
                count = len([line for line in proc.stdout.splitlines() if line.strip()])
                failures.append(name + ":differing=" + str(count or 1))
            else:
                failures.append(name + ":diff-error")
    return failures


def payload(command):
    return json.dumps({
        "hook_event_name": "PreToolUse",
        "session_id": "release-switch",
        "cwd": "/tmp",
        "tool_name": "Bash",
        "tool_input": {"command": command},
    })


def classify(proc):
    compact = (proc.stdout or "").replace(" ", "")
    if '"decision":"deny"' in compact or '"permissionDecision":"deny"' in compact:
        return "deny"
    # A silent exit 0 is how the shell guard allows. Any other exit did not prove it.
    if proc.returncode == 0:
        return "allow"
    return "unproven"


def run_guard(argv, command):
    try:
        proc = subprocess.run(argv, input=payload(command), text=True, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        return False, "unproven", None
    # bash exit 127 is a missing script. That is not an allow.
    if proc.returncode == 127:
        return False, "unproven", 127
    return True, classify(proc), proc.returncode


def prove_controls(guard):
    if not Path(guard).is_file():
        return False, [
            "control deny ran=0 result=unproven",
            "control allow ran=0 result=unproven",
            "missing-check-file",
        ]
    lines = []
    ok = True
    for name, command, expect in (("deny", DENIED, "deny"), ("allow", ALLOWED, "allow")):
        ran, result, rc = run_guard(["bash", str(guard)], command)
        shown = "none" if rc is None else str(rc)
        lines.append(
            "control " + name + " ran=" + ("1" if ran else "0") + " rc=" + shown + " result=" + result
        )
        if not ran or result != expect:
            ok = False
    if not ok:
        lines.append("control-failed")
    return ok, lines


def prove_fp3(guard, home):
    """Read-only fp3 matrix: plain deny, heredoc-then-bash, and a harmless command."""
    heredoc = "cat > /tmp/w.sh <<'E'\n" + DENIED + "\nE\nbash /tmp/w.sh"
    cases = (
        ("plain-denied", DENIED, "deny"),
        ("heredoc-denied", heredoc, "deny"),
        ("harmless", "git status", "allow"),
    )
    runners = [("shell-bash", ["bash", str(guard)])]
    for bash in ("/bin/bash", "/opt/homebrew/bin/bash"):
        if Path(bash).is_file():
            runners.append(("shell-" + bash, [bash, str(guard)]))
    hook = Path(home) / ".local/bin/harness-hook"
    if hook.is_file():
        runners.append(("dispatcher", [str(hook), "harness-core", "hooks/bash_command_guard.sh"]))
    lines = []
    ok = True
    for name, command, expect in cases:
        for label, argv in runners:
            ran, result, rc = run_guard(argv, command)
            shown = "none" if rc is None else str(rc)
            lines.append(
                "fp3 " + name + " " + label + " ran=" + ("1" if ran else "0")
                + " rc=" + shown + " result=" + result
            )
            if not ran or result != expect:
                ok = False
    if not ok:
        lines.append("fp3-failed")
    return ok, lines


def prove_latency(home):
    """Read-only allow samples through the dispatcher. Prints median, max and fallbacks."""
    hook = Path(home) / ".local/bin/harness-hook"
    if not hook.is_file():
        print("latency dispatcher=absent")
        return []
    before = fallback_count(home)
    samples = []
    reasons = []
    argv = [str(hook), "harness-core", "hooks/bash_command_guard.sh"]
    for _ in range(20):
        started = time.perf_counter()
        ran, result, _rc = run_guard(argv, ALLOWED)
        samples.append((time.perf_counter() - started) * 1000)
        if not ran or result != "allow":
            reasons.append("latency-allow")
            break
    ordered = sorted(samples)
    median = ordered[len(ordered) // 2] if ordered else 0
    peak = ordered[-1] if ordered else 0
    delta = fallback_count(home) - before
    print("latency allow median %.0f ms max %.0f fallback +%d" % (median, peak, delta))
    if delta:
        reasons.append("latency-fallback")
    return reasons


def fallback_count(home):
    log = Path(home) / ".claude/state/hook_logs/hooks.log"
    if not log.is_file():
        return 0
    with open(log, errors="replace") as handle:
        return handle.read().count("go_guard fallback")


def dispatcher_controls(home):
    hook = Path(home) / ".local/bin/harness-hook"
    if not hook.is_file():
        print("control dispatcher=absent")
        return []
    reasons = []
    before = fallback_count(home)
    for name, command, expect in (("deny", DENIED, "deny"), ("allow", ALLOWED, "allow")):
        ran, result, rc = run_guard(
            [str(hook), "harness-core", "hooks/bash_command_guard.sh"], command)
        shown = "none" if rc is None else str(rc)
        print(
            "control dispatcher-" + name + " ran=" + ("1" if ran else "0")
            + " rc=" + shown + " result=" + result
        )
        if not ran or result != expect:
            reasons.append("dispatcher-" + name)
    delta = fallback_count(home) - before
    print("control fallback +" + str(delta))
    if delta != 0:
        reasons.append("go_guard-fallback")
    return reasons


def materialize_guard(repo, sha, dest):
    """Extract the release harness-core tree and return its guard script.

    dest's parent receives plugins/harness-core so the guard can load lib.sh
    and the rest of that tree. A lone bash_command_guard.sh exits 2.
    """
    archived = git_cmd(repo, "archive", "--format=tar", sha, "plugins/harness-core")
    if archived.returncode != 0 or not archived.stdout:
        return None
    root = Path(dest).parent
    root.mkdir(parents=True, exist_ok=True)
    extracted = subprocess.run(["tar", "-C", str(root), "-xf", "-"], input=archived.stdout)
    guard = root / GUARD_REL
    if extracted.returncode != 0 or not guard.is_file():
        return None
    guard.chmod(0o700)
    return guard


def _run_step(step, cmd, reasons, accept):
    print("step " + step)
    try:
        rc = subprocess.run(cmd).returncode
    except OSError:
        print(step + " exit=absent")
        reasons.append(step + "-absent")
        return
    print(step + " exit=" + str(rc))
    if not accept(rc):
        reasons.append(step + "-exit-" + str(rc))


def _cover_agy(repo, reasons):
    if shutil.which("agy") is None and not (Path.home() / AGY_PLUGINS).exists():
        print("agy-reinstall skipped (agy not installed)")
        return
    print("step agy-reinstall")
    for name in ("harness-core", "harness-rails"):
        target = repo / "plugins" / name
        try:
            rc = subprocess.run(["agy", "plugin", "install", str(target)]).returncode
        except OSError:
            print("agy-reinstall " + name + " exit=absent")
            reasons.append("agy-reinstall-" + name + "-absent")
            continue
        print("agy-reinstall " + name + " exit=" + str(rc))
        if rc != 0:
            reasons.append("agy-reinstall-" + name + "-exit-" + str(rc))
    agy_check = repo / "scripts/check_agy_plugin_drift.py"
    if agy_check.is_file():
        _run_step(
            "check-agy-plugin",
            [sys.executable, "-IB", str(agy_check)],
            reasons,
            lambda rc: rc == 0,
        )
    else:
        print("step check-agy-plugin")
        print("check-agy-plugin absent")
        reasons.append("check-agy-plugin-absent")


def cover_other_clis(repo, reasons):
    """Backup is separate. These are the v202 kit's agy, Kimi and Grok checks."""
    wiring = repo / "scripts/check_hook_wiring_drift.py"
    if wiring.is_file():
        _run_step(
            "check-hook-wiring",
            [sys.executable, "-IB", str(wiring)],
            reasons,
            lambda rc: rc in (0, 1),
        )
    else:
        print("step check-hook-wiring")
        print("check-hook-wiring absent")
        reasons.append("check-hook-wiring-absent")
    _cover_agy(repo, reasons)
    cross = repo / "scripts/check_cross_cli_hooks.sh"
    if cross.is_file():
        # v202.sh runs this and keeps going. Drift here must not force FAIL.
        _run_step(
            "check-cross-cli",
            ["bash", str(cross), "--live"],
            reasons,
            lambda _rc: True,
        )
    else:
        print("step check-cross-cli")
        print("check-cross-cli absent")
        reasons.append("check-cross-cli-absent")


def print_unproven():
    print("control deny ran=0 result=unproven")
    print("control allow ran=0 result=unproven")


def print_plan(args, sha, deadline, home):
    for step in STEPS:
        if step == "switch":
            if window_open(deadline):
                print("step switch would-start")
            elif args.wait:
                print("step switch would-wait until " + args.at)
            else:
                print("step switch would-refuse until " + args.at)
            continue
        if step == "settings-prediction":
            print("step settings-prediction tree=clone-local sha=" + sha + " (not created)")
            continue
        if step == "install-scan-session-creds":
            print("step install-scan-session-creds planned " + str(scanner_dest(home)))
            continue
        print("step " + step)


def dry_run(args, home, sha, deadline, pin_reason, guard_missing):
    print_plan(args, sha, deadline, home)
    backup = planned_backup(home, host_short())
    reasons = []
    if pin_reason:
        reasons.append(pin_reason)
    if guard_missing:
        print_unproven()
        reasons.append("missing-check-file")
    if reasons:
        return emit(home, reasons, backup)
    return emit(home, [], backup, "DRY-RUN")


def post_switch(repo, sha, home, build_dir, reasons):
    install_reason = install_binary(repo, build_dir)
    if install_reason:
        reasons.append(install_reason)
    scan_reason = install_scanner(repo, home)
    if scan_reason:
        reasons.append(scan_reason)
    drift_reason = check_scanner(repo, home)
    if drift_reason:
        reasons.append(drift_reason)
    if not predict(repo, sha):
        reasons.append("settings-prediction")
    sync_reason = sync_hooks(repo)
    if sync_reason:
        reasons.append(sync_reason)
    cover_other_clis(repo, reasons)
    print("step compare-caches")
    for item in compare_caches(repo, sha, home / ".codex"):
        print("compare " + item)
        reasons.append("compare-" + item)
    guard_dir = Path(tempfile.mkdtemp(prefix="release-switch-guard."))
    try:
        guard = materialize_guard(repo, sha, guard_dir / "bash_command_guard.sh")
        if guard is None:
            print_unproven()
            reasons.append("missing-check-file")
        else:
            ok, lines = prove_controls(guard)
            for line in lines:
                print(line)
            print("step control-deny")
            print("step control-allow")
            if not ok:
                reasons.append("control-failed")
            reasons.extend(dispatcher_controls(home))
            print("step fp3")
            ok3, extra = prove_fp3(guard, home)
            for line in extra:
                print(line)
            if not ok3:
                reasons.append("fp3-failed")
    finally:
        shutil.rmtree(guard_dir, ignore_errors=True)
    print("step latency")
    reasons.extend(prove_latency(home))
    marker = home / ".config/harness/enable/go_guard"
    # The owner creates this. Never create it here.
    print("go_guard exists=" + ("1" if marker.is_file() else "0") + " created=0")


def live(args, home, repo, sha, deadline, kit):
    try:
        try:
            backup = do_backup(home, host_short())
        except OSError:
            return emit(home, ["backup-failed"])
        if kit is None:
            return emit(home, ["kit-archive"])
        run_id = host_short() + "-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        if not OWNER_ID.fullmatch(run_id):
            return emit(home, ["run-id"], backup)
        print("run=" + run_id)
        script = kit / "scripts/codex_deploy.py"
        for phase in ("inventory", "announce", "quiet"):
            rc = run_phase(script, repo, run_id, sha, phase, args.at, args.owner)
            if rc != 0:
                return emit(home, [phase + "-exit-" + str(rc)], backup)
        if not window_open(deadline):
            if not args.wait:
                print("switch: REFUSED before-window")
                return emit(home, ["switch-before-window"], backup)
            print("switch: waiting until " + args.at)
            wait_until(deadline)
        print("switch: start")
        rc = run_phase(script, repo, run_id, sha, "switch", args.at, args.owner)
        if rc != 0:
            return emit(home, ["switch-exit-" + str(rc)], backup)
        head = git_cmd(repo, "rev-parse", "HEAD")
        moved = head.returncode == 0 and head.stdout.decode().strip() == sha
        if not moved:
            print("switch-did-not-move")
            return emit(home, ["switch-did-not-move"], backup)
        reasons = []
        post_switch(repo, sha, home, args.build_dir, reasons)
        rc = run_phase(script, repo, run_id, sha, "probe", args.at, args.owner)
        # Exit 3 is the owner's probe still outstanding. The switch itself stands.
        if rc == 3:
            print("probe: HOLD")
        elif rc != 0:
            reasons.append("probe-exit-" + str(rc))
        return emit(home, reasons, backup, "PASS")
    finally:
        _drop_kit(kit)


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("release", help="reviewed commit")
    parser.add_argument("--at", required=True, help="UTC time YYYY-MM-DDTHH:MM:SSZ")
    parser.add_argument("--build-dir", required=True, type=Path)
    parser.add_argument("--owner", default="fm-orch")
    parser.add_argument("--dry-run", action="store_true", help="print every step and change nothing")
    parser.add_argument(
        "--wait", action="store_true",
        help="sleep until --at, then switch in this same run",
    )
    args = parser.parse_args(argv)
    args.build_dir = args.build_dir.expanduser().resolve()
    return args


def run(argv):
    os.umask(0o077)
    args = parse(argv)
    home = Path.home()
    if not OWNER_ID.fullmatch(args.owner or ""):
        return emit(home, ["owner"])
    deadline = parse_at(args.at)
    if deadline is None:
        return emit(home, ["announce-time"])
    repo = derive_repo()
    if repo is None:
        return emit(home, ["cannot-derive-repo"])
    sha = resolve_sha(repo, args.release)
    if sha is None:
        return finish(repo, emit(home, ["release-sha"]))
    origin_reason = origin_dev_reason(repo, sha)
    if origin_reason:
        return finish(repo, emit(home, [origin_reason]))
    downgrade = downgrade_reason(repo, sha)
    if downgrade:
        return finish(repo, emit(home, [downgrade]))
    dirty = dirty_reason(repo)
    if dirty:
        return finish(repo, emit(home, [dirty]))
    formation = formation_reason(repo)
    if formation:
        return finish(repo, emit(home, [formation]))
    kit, kit_reason = make_kit(repo, sha, home)
    if kit_reason:
        # Dry-run still names the scanner install. It does not write, and the
        # verdict stays the pre-check failure.
        if args.dry_run:
            print_plan(args, sha, deadline, home)
        return finish(repo, emit(home, [kit_reason]))
    print("host=" + host_short() + " repo=" + str(repo) + " release=" + sha)
    pin_reason = check_pin(repo, sha, args.build_dir)
    print("pin: " + (pin_reason or "ok"))
    guard_missing = not have_member(repo, sha, GUARD_REL)
    if args.dry_run:
        head = git_cmd(repo, "rev-parse", "HEAD")
        current = head.stdout.decode().strip() if head.returncode == 0 else ""
        print("check switch-head=" + ("already" if current == sha else "pending"))
        _drop_kit(kit)
        return finish(repo, dry_run(args, home, sha, deadline, pin_reason, guard_missing))
    if pin_reason:
        _drop_kit(kit)
        return finish(repo, emit(home, [pin_reason]))
    if guard_missing:
        _drop_kit(kit)
        print_unproven()
        return finish(repo, emit(home, ["missing-check-file"]))
    return finish(repo, live(args, home, repo, sha, deadline, kit))


def main(argv=None):
    return run(sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
