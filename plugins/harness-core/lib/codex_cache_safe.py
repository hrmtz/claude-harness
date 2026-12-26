"""Verify local Codex generations on launch. Publish only in a host deployment."""

import ctypes
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone


def refuse(message):
    print(f"codex-cache-safe: {message} "
          "Stop. Report this block to your own parent. Deploy owner: fm-orch on yoichi. "
          "Do not bypass the launcher or repair the cache.", file=sys.stderr)
    raise SystemExit(70)


if not os.environ.get("HOME"):
    refuse("HOME is required")
HOME = Path(os.environ["HOME"])
STATE = HOME / ".local/state/harness"
DEPLOY = STATE / "codex-deploy.lock"
LEDGER = STATE / "codex-generations"
READER = Path(__file__).with_name("codex_local_inventory.sh")
CURATED = ("openai-curated", "openai-curated-remote")
RECOVERY = "See docs/codex_plugins.md#recover-a-stale-generation"
CLOSED = HOME / ".formation/codex-closed-until"
NO_MODEL = ("-V", "--version", "help", "completion", "doctor", "update", "features")


def select_home(home):
    # The host deployer serially visits every home under the same deploy lock.
    global CODEX, PLUGINS, CACHE, SNAPSHOT
    CODEX = Path(home).absolute()
    PLUGINS = CODEX / "plugins"
    CACHE = PLUGINS / "cache"
    SNAPSHOT = PLUGINS / "harness-local-inventory.json"


select_home(os.environ.get("CODEX_HOME") or HOME / ".codex")


def plain(path):
    if path.is_symlink():
        refuse(f"symlink refused: {path}")
    return path


def segment(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._+-]+", value)
            or value in (".", "..")):
        refuse("invalid cache path segment")
    return value


def deploy(command):
    if not command:
        refuse("usage: codex-cache-safe --with-deploy-lock COMMAND [ARG ...]")
    plain(STATE).mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(DEPLOY, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        refuse("unsafe host deploy lock")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        refuse("host deploy lock already held")
    owner = dict(uid=os.getuid(), pid=os.getpid(), acquired_at=int(time.time()))
    os.ftruncate(fd, 0)
    os.write(fd, (json.dumps(owner) + "\n").encode())
    os.set_inheritable(fd, True)
    os.environ["CODEX_DEPLOY_LOCK_FD"] = str(fd)
    os.execvp(command[0], command)


def require_deploy_lock():
    error = "publication requires the host deploy lock (use --with-deploy-lock)"
    try:
        fd = int(os.environ.get("CODEX_DEPLOY_LOCK_FD", "-1"))
        with plain(DEPLOY).open("rb") as probe:
            info = os.fstat(fd)
            if (not os.path.samestat(info, os.fstat(probe.fileno())) or info.st_uid != os.getuid()
                    or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                refuse(error)
            # A separate open must be excluded, while the inherited description
            # must already own the lock. A stale owner record proves neither.
            try:
                fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                refuse(error)
            owner = json.load(probe)
            if (owner["uid"] != os.getuid() or owner["pid"] not in (os.getpid(), os.getppid())
                    or not 0 < owner["acquired_at"] <= time.time()):
                refuse(error)
    except (OSError, ValueError, OverflowError, TypeError, KeyError):
        refuse(error)


def lock_cache(mutation=False):
    # Also serialize the first publication, before the legacy lock file exists.
    # New fds close at exec, except for the native plugin mutation lock.
    if not plain(PLUGINS).is_dir():
        refuse("local inventory snapshot missing; run install-cache-safe-entrypoints first")
    directory = os.open(PLUGINS, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    locks = [directory]
    previous = plain(plain(CACHE) / ".harness-generation.lock")
    if mutation:
        CACHE.mkdir(exist_ok=True)
        fd = os.open(previous, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.set_inheritable(fd, True)
        locks.append(fd)
    elif previous.exists():
        locks.append(os.open(previous, os.O_RDONLY | os.O_NOFOLLOW))
    deadline = time.monotonic() + 30
    for fd in locks:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    refuse("could not acquire plugin generation lock within 30s")
                time.sleep(.05)


def local_plugin(market, name, plugin_id, path):
    if (plugin_id != f"{segment(name)}@{segment(market)}"
            or not isinstance(path, str) or not os.path.isabs(path)):
        refuse("invalid local plugin inventory row")
    return market, name, Path(path)


def snapshot():
    if not plain(SNAPSHOT).is_file():
        refuse("local inventory snapshot missing; run install-cache-safe-entrypoints first")
    rows = json.loads(SNAPSHOT.read_bytes())
    if not isinstance(rows, list):
        refuse("local inventory snapshot is malformed")
    result = {}
    for row in rows:
        item = local_plugin(row["marketplace"], row["plugin_name"], row["plugin_id"], row["source_path"])
        if item[0] in CURATED:
            continue
        if row["plugin_id"] in result:
            refuse("duplicate local inventory row")
        result[row["plugin_id"]] = item
    return result


def inventory(real, phase, pending=()):
    # Even a list can mutate CODEX_HOME. Let Codex select among empty version
    # directories. Never link any cached generation or copy user credentials.
    with tempfile.TemporaryDirectory(prefix="codex-inventory-") as tmp:
        view = Path(tmp)
        if (CODEX / "config.toml").is_file():
            (view / "config.toml").symlink_to(CODEX / "config.toml")
        # Git marketplace discovery resolves these manifests relative to CODEX_HOME.
        # Copy only regular manifests so a probe cannot write into a live checkout.
        home = CODEX.resolve()
        for name in (".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json"):
            for manifest in home.glob(f".tmp/marketplaces/*/{name}"):
                if not manifest.is_file() or manifest.resolve() != manifest:
                    continue
                target = view / manifest.relative_to(home)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(manifest, target)
        if plain(CACHE).is_dir():
            for market in CACHE.iterdir():
                if market.name in CURATED or market.is_symlink() or not market.is_dir():
                    continue
                for plugin in market.iterdir():
                    if plugin.is_symlink() or not plugin.is_dir():
                        continue
                    for generation in plugin.iterdir():
                        if not generation.is_symlink() and generation.is_dir():
                            (view / generation.relative_to(CODEX)).mkdir(parents=True)
        for market, name, generation in pending:
            (view / "plugins/cache" / segment(market) / segment(name) / segment(generation)).mkdir(
                parents=True, exist_ok=True)
        result = subprocess.run(["bash", READER, real], env=dict(os.environ, CODEX_HOME=tmp),
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode == 64:
        refuse("CODEX_CACHE_SAFE_TIMEOUT_SECONDS must be an integer from 1 to 3600")
    if result.returncode in (124, 137, -9):
        refuse(f"timed out waiting to {phase} Codex plugin inventory")
    if result.returncode:
        refuse(f"could not {phase} Codex plugin inventory")
    for row in json.loads(result.stdout)["installed"]:
        if not row["installed"] or not row["enabled"]:
            continue
        if row["marketplaceSource"]["sourceType"] != "local" or row["marketplaceName"] in CURATED:
            continue
        market, name, source = local_plugin(row["marketplaceName"], row["name"],
                                            row["pluginId"], row["source"]["path"])
        yield market, name, source, segment(row["version"])


def snapshot_json(real):
    return json.dumps([
        dict(plugin_id=f"{name}@{market}", marketplace=market, plugin_name=name, source_path=str(source))
        for market, name, source, _ in inventory(real, "read")
    ]) + "\n"


def version(root, name):
    for folder in (".codex-plugin", ".claude-plugin"):
        manifest = plain(plain(root / folder) / "plugin.json")
        if manifest.is_file():
            data = json.loads(manifest.read_bytes())
            if data.get("name") != name:
                refuse(f"invalid source manifest name for {name}")
            return segment(data.get("version", "local"))
    refuse(f"source manifest missing for {name}")


def file_entry(mode, data):
    return ("x" if mode & 0o111 else "f", hashlib.sha256(data).hexdigest())


def launch_paths(source):
    # Hooks create ignored bytecode in the checkout. Keep tracked paths and
    # non-ignored additions visible, even when the cache has no ledger yet.
    try:
        names = subprocess.check_output(
            ["git", "--no-optional-locks", "-C", source, "ls-files", "-z",
             "--cached", "--others", "--exclude-standard", "--", "."],
            stderr=subprocess.DEVNULL)
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None  # A non-Git marketplace must match the full source tree.
    paths = set()
    for name in names.split(b"\0"):
        if name:
            path = Path(os.fsdecode(name))
            paths.add(path)
            paths.update(path.parents)
    paths.discard(Path("."))
    return paths


def tree_entries(root, *, source=False, paths=None):
    entries = {}

    def visit(folder):
        for path in folder.iterdir():
            # A plugin can itself be the repository root. Git metadata is never payload.
            if source and folder == root and path.name == ".git":
                continue
            relative = path.relative_to(root)
            if paths is not None and relative not in paths:
                continue
            if (path.name in (".pytest_cache", "__pycache__", ".venv")
                    or path.name.endswith((".pyc", ".pyo", ".egg-info"))):
                refuse(f"test residue in plugin tree: {path.name}")
            mode = path.lstat().st_mode
            key = str(relative)
            if stat.S_ISDIR(mode):
                entries[key] = ("d", "")
                visit(path)
            elif stat.S_ISREG(mode):
                entries[key] = file_entry(mode, path.read_bytes())
            else:
                refuse(f"unsupported plugin entry: {path.name}")

    visit(plain(root))
    if paths is not None and len(entries) != len(paths):
        refuse("registered source has missing files")
    return entries


def digest(entries):
    return hashlib.sha256(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def locations(market, name, expected):
    def bundle(root):
        directory = plain(root / market)
        return plain(directory / name)

    return plain(bundle(CACHE) / expected), plain(bundle(plain(LEDGER)) / (expected + ".sha256"))


def verify(market, name, source, active=None):
    expected = version(plain(source), name)
    target, record = locations(market, name, expected)
    label = f"{name}@{market} source={expected}"
    if not target.is_dir():
        refuse(f"{label} missing generation. Deploy the reviewed commit under the host lock. {RECOVERY}")
    if active is not None and active != expected:
        refuse(f"{name}@{market} did not converge: source={expected} active={active}. {RECOVERY}")
    checksum = digest(tree_entries(source, source=True, paths=launch_paths(source)))
    if digest(tree_entries(target)) != checksum or (record.exists() and record.read_text().strip() != checksum):
        refuse(f"{label} same version, different bytes. Use a fresh generation. {RECOVERY}")


def preflight(real):
    if plain(DEPLOY).exists():
        fd = os.open(DEPLOY, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            refuse("host deploy lock held")
    for market, name, source in snapshot().values():
        # Keep tolerating an uninstalled plugin whose checkout was removed.
        if source.exists():
            verify(market, name, source)
    for phase in ("read", "verify"):
        for market, name, source, active in inventory(real, phase):
            verify(market, name, source, active)


def archive_bundle(source, commit, stage):
    """Extract the named Git tree independently of the registered working tree."""
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        refuse("--publish expects a full commit ID, never a working tree")

    def git(directory, *args):
        return subprocess.check_output(["git", "--no-replace-objects", "-C", directory, *args],
                                       stderr=subprocess.DEVNULL)

    root = Path(os.fsdecode(git(source, "rev-parse", "--show-toplevel")).rstrip("\n"))
    if git(root, "cat-file", "-t", commit) != b"commit\n":
        refuse("expected a commit object")
    prefix = source.resolve().relative_to(root)
    tree = commit if prefix == Path(".") else f"{commit}:{prefix}"
    archive = git(root, "archive", "--format=tar", tree)
    entries = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
        for member in tar:
            rel = Path(member.name)
            if (rel.is_absolute() or ".." in rel.parts or str(rel) != member.name
                    or member.name in entries):
                refuse("invalid Git archive path")
            path = stage / rel
            if member.isdir():
                path.mkdir()
                entries[member.name] = ("d", "")
            elif member.isfile():
                data = tar.extractfile(member).read()
                with path.open("xb") as out:
                    out.write(data)
                path.chmod(0o755 if member.mode & 0o111 else 0o644)
                entries[member.name] = file_entry(member.mode, data)
            else:
                refuse(f"unsupported Git archive entry: {member.name}")
    if tree_entries(stage) != entries:
        refuse("staging tree differs from the Git archive manifest")
    return digest(entries)


def stage_archive(source, commit, stage):
    checksum = archive_bundle(source, commit, stage)
    if digest(tree_entries(source, source=True)) != checksum:
        refuse("registered source differs from the Git archive (modified or untracked files)")
    return checksum


def rename_exclusive(source, target):
    # os.rename can replace an empty directory, and mv can nest inside it.
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(target)
    if sys.platform == "darwin":
        result = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
    elif hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        refuse("atomic no-replace rename unavailable")
    if result != 0:
        raise OSError(ctypes.get_errno(), "cannot publish without overwriting", target)


def check_destination(market, name, expected, checksum):
    target, record = locations(market, name, expected)
    if record.exists() and record.read_text().strip() != checksum:
        refuse(f"{name}@{market} {expected}: recorded version has different bytes")
    if target.exists() and (not target.is_dir() or digest(tree_entries(target)) != checksum):
        refuse(f"{name}@{market} {expected}: existing generation has different bytes")
    return target, record


def install_bundle(market, name, stage, checksum, commit):
    require_deploy_lock()
    expected = version(stage, name)
    if digest(tree_entries(stage)) != checksum:
        refuse("staged generation changed")
    target, record = check_destination(market, name, expected, checksum)
    if target.exists():
        refuse(f"{name}@{market} {expected}: generation already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not record.exists():
        record.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=record.parent) as record_dir:
            staged = Path(record_dir) / record.name
            staged.write_text(checksum + "\n")
            rename_exclusive(staged, record)
    rename_exclusive(stage, target)
    print(f"published {name}@{market} {expected} commit={commit} sha256={checksum}")


def publish(plugin_id, commit):
    require_deploy_lock()
    lock_cache()
    item = snapshot().get(plugin_id)
    if item is None:
        refuse("plugin is not in the registered local inventory")
    market, name, source = item
    with tempfile.TemporaryDirectory(prefix=".codex-stage-", dir=PLUGINS) as temp:
        stage = Path(temp) / "tree"
        stage.mkdir()
        checksum = stage_archive(plain(source), commit, stage)
        install_bundle(market, name, stage, checksum, commit)


def native_binary():
    default = HOME / ".local/libexec/claude-harness-codex-real"
    if not os.access(default, os.X_OK):
        default = HOME / ".codex/packages/standalone/current/bin/codex"
    real = os.environ.get("CODEX_REAL_BIN") or str(default)
    if not os.access(real, os.X_OK):
        refuse(f"real Codex binary not found at {real}")
    return real


def formation_queue(real, args):
    # The parent withholds the message until this preflight and its own binding checks pass.
    if len(args) != 3 or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", args[1]):
        refuse("invalid Formation queue request")
    with socket.socket(fileno=int(args[2])) as channel:
        channel.set_inheritable(False)
        channel.settimeout(20)
        channel.sendall(b"R")
        try:
            data = channel.makefile("rb").read(1024 * 1024)
            if not data.endswith(b"\0") or len(data) < 2 or b"\0" in data[:-1]:
                raise ValueError("incomplete Formation queue message")
            os.execv(real, [real, "queue", "--thread", args[1], "--message", data[:-1].decode()])
        except (OSError, ValueError):
            # Only the wrapper can report a failed exec. A real queue exit code is ambiguous.
            channel.sendall(b"!")
            raise


def check_closed(args):
    # Starts in NO_MODEL, help and login status never reach the model.
    flags = args[:args.index("--")] if "--" in args else args
    if (args[:1] and args[0] in NO_MODEL) or "-h" in flags or "--help" in flags \
            or args[:2] == ["login", "status"]:
        return
    try:
        text = CLOSED.read_text().strip()
    except FileNotFoundError:
        return
    except (OSError, UnicodeError):
        refuse(f"cannot read {CLOSED}")
    try:
        until = datetime.fromisoformat(text)
        if until.tzinfo is None:
            raise ValueError
    except ValueError:
        refuse(f"{CLOSED} is not an ISO-8601 timestamp with an offset")
    if until > datetime.now(timezone.utc):
        print(f"codex-cache-safe: Codex is closed until {text}; use Kimi or Grok instead.",
              file=sys.stderr)
        raise SystemExit(75)


def update(real, args):
    # The native updater recreates ~/.local/bin/codex as a link to its own binary (#889).
    core = Path(__file__).resolve().parent.parent
    wrapper = (core / "bin/codex-cache-safe").resolve()
    link = HOME / ".local/bin/codex"
    was_wrapper = link.resolve() == wrapper
    rc = subprocess.run([real, *args], close_fds=False).returncode
    if was_wrapper and link.resolve() != wrapper:
        fixed = subprocess.run([str(core / "bin/install-cache-safe-entrypoints"), "--replace"]).returncode == 0
        if fixed and link.resolve() == wrapper:
            print(f"codex-cache-safe: restored {link} to the wrapper after the update.", file=sys.stderr)
        else:
            print(f"codex-cache-safe: {link} no longer starts the wrapper; run "
                  f"{core / 'bin/install-cache-safe-entrypoints'} --replace", file=sys.stderr)
    raise SystemExit(rc if rc >= 0 else 128 - rc)


def launch(args):
    check_only = os.environ.get("CODEX_CACHE_SAFE_CHECK_ONLY") == "1"
    arg = args[0] if args else ""
    if arg in ("--with-deploy-lock", "--publish"):
        if check_only:
            refuse("deployment refused during check-only preflight")
        if arg == "--with-deploy-lock":
            deploy(args[1:])
        if len(args) != 3:
            refuse("usage: codex-cache-safe --publish PLUGIN@MARKETPLACE FULL_COMMIT_ID")
        publish(args[1], args[2])
        return

    check_closed(args)
    real = native_binary()
    if check_only or arg not in NO_MODEL:
        lock_cache(not check_only and arg == "plugin" and args[1:2] != ["help"])
        preflight(real)
        if check_only:
            return
    if arg == "--formation-queue":
        formation_queue(real, args)
        return
    if arg == "update":
        update(real, args)
        return
    if args[:2] in (["plugin", "add"], ["plugin", "remove"]) or args[:3] == ["plugin", "marketplace", "remove"]:
        # The next launch must not require a generation the operator just removed.
        rc = subprocess.run([real, *args], close_fds=False).returncode
        if rc:
            raise SystemExit(rc if rc > 0 else 128 - rc)
        rows = snapshot_json(real)
        with tempfile.TemporaryDirectory(dir=PLUGINS) as temp:
            stage = Path(temp) / SNAPSHOT.name
            stage.write_text(rows)
            stage.chmod(0o600)
            os.replace(stage, SNAPSHOT)
        return
    os.execv(real, [real, *args])


if __name__ == "__main__":
    try:
        if sys.argv[1] == "inventory":
            sys.stdout.write(snapshot_json(sys.argv[2]))
        else:
            launch(sys.argv[2:])
    except subprocess.CalledProcessError:
        refuse("cannot read the named Git commit from the registered source")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, tarfile.TarError) as exc:
        refuse(f"cannot validate plugin generation: {exc}")
