"""Local Claude account setup and fixed role selection for Formation."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import tempfile


HOME = Path.home()
PRIMARY = HOME / ".claude"
CONFIG = HOME / ".config/harness/claude_accounts.json"
ROLES = ("orchestrator", "worker")


def refuse(message):
    print(f"formation: claude-account: {message}", file=sys.stderr)
    raise SystemExit(2)


def check_label(label):
    if not isinstance(label, str) or not re.fullmatch(r"[a-z0-9-]{1,32}", label):
        refuse("label must match [a-z0-9-]{1,32}")


def directory(value):
    if not isinstance(value, str) or not value.startswith("/") or not value.isprintable():
        refuse("config_dir must be an absolute path without control characters")
    return Path(value)


def unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def read_object(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                refuse(f"{path.name} must be a regular file without aliases")
            data = json.load(stream, object_pairs_hook=unique_keys)
    except FileNotFoundError:
        if path == CONFIG:
            return None
        refuse(f"missing {path.name}, complete /login first")
    except OSError:
        refuse(f"cannot read {path.name} (regular files only, no symlinks)")
    except (ValueError, RecursionError):
        refuse(f"invalid JSON in {path.name}")
    if not isinstance(data, dict):
        refuse(f"expected an object in {path.name}")
    return data


def write_object(path, data):
    # Same-directory replacement keeps readers on a complete, mode-0600 file.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def load_config():
    data = read_object(CONFIG)
    if data is None:
        return None, {}
    if not isinstance(data.get("accounts"), list):
        refuse("claude_accounts.json requires an accounts array")
    accounts = {}
    for entry in data["accounts"]:
        if not isinstance(entry, dict):
            refuse("expected an account object")
        label = entry.get("label")
        check_label(label)
        if label in accounts:
            refuse(f"duplicate label {label}")
        accounts[label] = directory(entry.get("config_dir"))
    roles = data.get("roles", {})
    if not isinstance(roles, dict) or any(
        role not in ROLES or not isinstance(label, str) or label not in accounts
        for role, label in roles.items()
    ):
        refuse("roles must map orchestrator or worker to a known account label")
    return data, accounts


def selected(accounts, label):
    check_label(label)
    if label not in accounts:
        refuse(f"unknown Claude account {label}")
    path = accounts[label]
    if not path.is_dir():
        refuse(f"missing config_dir for {label}")
    if (path / ".claude.json").is_symlink():
        refuse(f"{label} must have its own .claude.json")
    return path


def oauth_account_present(path):
    # Presence only. A decode error can quote the file, so never print it.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return False
            data = json.load(stream)
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(data, dict):
        return False
    account = data.get("oauthAccount")
    return isinstance(account, dict) and len(account) > 0


def has_login(path):
    marker = path / ".credentials.json"
    try:
        info = marker.lstat()
    except FileNotFoundError:
        return oauth_account_present(path / ".claude.json")
    except OSError:
        return False
    # A symlink, directory or other node is present, so it is not a Keychain-only login.
    return stat.S_ISREG(info.st_mode)


def resolve(role, explicit):
    data, accounts = load_config()
    if data is None and not explicit:
        return  # Preserve the original pane environment on unconfigured hosts.
    label = explicit or data.get("roles", {}).get(role, "")
    path = ""
    if label:
        path = selected(accounts, label)
        if not has_login(path):
            quoted = shlex.quote(str(path))
            refuse(f"{label} is not logged in (run /login with CLAUDE_CONFIG_DIR={quoted})")
        if path.resolve() == PRIMARY.resolve():
            path = ""
    # Only the label is split off. Paths may contain spaces and colons.
    print(f"{label}:{path}")


def private(name):
    return (
        # Login, account metadata, backups and organization policy caches.
        name.startswith((".credentials", ".claude.json", ".env", "policy-limits", "remote-settings"))
        or name in {"backups", "security", "auth.json", "oauth.json"}
        # Process ownership, local sockets and shell state belong to one runtime.
        or name.startswith("daemon") or name.endswith((".lock", ".sock"))
        or name in {"jobs", "sessions", "session-env", "shell-snapshots", "state", "ide"}
        # Account-specific diagnostics, usage and cached server responses.
        or name in {"debug", "telemetry", "stats-cache.json", "usage-audits", "cache"}
    )


def link_harness(path):
    if path.exists():
        if not path.is_dir() or path.stat().st_uid != os.getuid():
            refuse("expected an owned config directory")
        if any(private(p.name) and p.is_symlink() for p in path.iterdir()):
            refuse("private account and runtime files must not be symlinks")
    links = []
    for source in PRIMARY.iterdir():
        if private(source.name):
            continue
        dest = path / source.name
        if dest.is_symlink() and os.readlink(dest) == str(source):
            continue
        if dest.is_symlink() or dest.exists():
            refuse(f"refusing to overwrite {dest.name}")
        links.append((source, dest))
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    for source, dest in links:
        dest.symlink_to(source)


def init(label, path, role):
    check_label(label)
    primary, target = PRIMARY.resolve(), path.resolve()
    if not PRIMARY.is_dir():
        refuse("set up ~/.claude first")
    if path.is_symlink() or any(
        target == other or other in target.parents or target in other.parents
        for other in (primary, CONFIG.resolve())
    ):
        refuse("use a separate directory outside ~/.claude and the account config file")
    CONFIG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Serialize the read-modify-write even when init creates the first config.
    lock = os.open(CONFIG.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data, accounts = load_config()
        if data is None:
            data = {"accounts": [], "roles": {}}
        link_harness(path)
        changed = accounts.get(label) != path
        if label not in accounts:
            data["accounts"].append({"label": label, "config_dir": str(path)})
        elif changed:
            entry = next(row for row in data["accounts"] if row["label"] == label)
            entry["config_dir"] = str(path)
        if role and data.get("roles", {}).get(role) != label:
            data.setdefault("roles", {})[role] = label
            changed = True
        if changed:
            write_object(CONFIG, data)
    finally:
        os.close(lock)
    print(f"Run CLAUDE_CONFIG_DIR={shlex.quote(str(path))} claude and sign in with /login.")
    option_end = "-- " if label.startswith("-") else ""
    print(f"Then close Claude and run formation claude-account sync-mcp {option_end}{label}")


def sync_mcp(accounts, label):
    path = selected(accounts, label)
    if path.resolve() in (PRIMARY.resolve(), HOME.resolve()):
        refuse("sync-mcp requires a separate account directory")
    dest = path / ".claude.json"
    data = read_object(dest)
    # A fresh install with no user-scope servers has no key: sync it as empty.
    servers = read_object(HOME / ".claude.json").get("mcpServers", {})
    if not isinstance(servers, dict):
        refuse("user-scope mcpServers is not an object")
    data["mcpServers"] = servers
    write_object(dest, data)


def main():
    if sys.argv[1:2] == ["--resolve"] and len(sys.argv) == 4:
        return resolve(*sys.argv[2:])
    parser = argparse.ArgumentParser(prog="formation claude-account", allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    setup = commands.add_parser("init", allow_abbrev=False)
    setup.add_argument("label")
    setup.add_argument("config_dir", type=directory)
    setup.add_argument("--role", choices=ROLES)
    commands.add_parser("sync-mcp").add_argument("label")
    commands.add_parser("list")
    args = parser.parse_args()
    if args.action == "init":
        return init(args.label, args.config_dir, args.role)
    data, accounts = load_config()
    if args.action == "sync-mcp":
        return sync_mcp(accounts, args.label)
    print("label\tconfig_dir\tlogged-in\trole")
    roles_map = data.get("roles", {}) if isinstance(data, dict) else {}
    logged = {}
    for label, path in accounts.items():
        logged[label] = has_login(path)
        roles = [key for key, value in roles_map.items() if value == label]
        print(f"{label}\t{path}\t{'yes' if logged[label] else 'no'}\t{','.join(roles) or '-'}")
    assigned = [label for label in roles_map.values() if label in logged]
    if assigned and not any(logged[label] for label in assigned):
        print(
            "every launch through the harness will be refused on this host",
            file=sys.stderr,
        )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        # Errors from account JSON must never include its contents.
        refuse(f"cannot access or update account files ({type(exc).__name__})")
