#!/usr/bin/env python3
"""Save, restore and verify the hook wiring of every CLI on this host.

  hook_wiring_state.py save DIR      copy the current state into a new DIR
  hook_wiring_state.py restore DIR   put the state saved in DIR back
  hook_wiring_state.py verify DIR    exit 0 if the live state equals DIR

The saved state is the Claude settings, ~/.claude/hooks/, the sync deployment
record, and the hook configuration of Kimi, Grok, Codex and agy; verify compares
all of it. restore puts back only settings.json and the deployment record (or
its absence): it never touches the hooks tree or another CLI's configuration.

verify compares hook registrations as (event, matcher, command) with counts,
and directories byte for byte. It prints item names and counts, never commands.
Restore first saves the two files it replaces under ~/sanada_backup_persistent/.
Every write is a temporary file in the target's own directory, renamed into
place, and only under $HOME.
"""
from __future__ import annotations

from collections import Counter
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

RECORD_NAME = "harness-hooks-deployed.json"
CLAUDE_ITEMS = ("settings.json", "hooks", RECORD_NAME)
RESTORED = ("settings.json", RECORD_NAME)  # the only items restore writes
DIRS = ("hooks", "codex/plugins", "agy/harness-core", "agy/harness-rails")


def items() -> dict[str, Path]:
    """Saved name -> live path, resolved from the environment at call time."""
    home = Path(os.environ.get("HOME") or os.path.expanduser("~"))
    kimi = Path(os.environ.get("KIMI_CODE_HOME") or home / ".kimi-code")
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    agy = home / ".gemini/config/plugins"
    return {
        "settings.json": home / ".claude/settings.json",
        "hooks": home / ".claude/hooks",
        RECORD_NAME: home / ".claude" / RECORD_NAME,
        "kimi/config.toml": kimi / "config.toml",
        "grok/harness.json": home / ".grok/hooks/harness.json",
        "codex/config.toml": codex / "config.toml",
        "codex/plugins": codex / "plugins",
        "agy/harness-core": agy / "harness-core",
        "agy/harness-rails": agy / "harness-rails",
    }


def allowed(name: str) -> set[str]:
    """The kinds an item may have: settings.json is always a file, the record a file or absent."""
    if name == "settings.json":
        return {"file"}
    return {"dir", "absent"} if name in DIRS else {"file", "absent"}


def save(dest: Path, names=None) -> Path:
    """Copy each item into dest, which must not exist yet; record absent ones."""
    live = items()
    state = {name: _kind(live[name]) for name in names or live}
    for name, kind in state.items():
        if kind not in allowed(name):
            raise ValueError(f"{name} is {kind}, expected {' or '.join(sorted(allowed(name)))}; nothing saved")
    check_target(dest)  # before the directory exists
    dest.mkdir(parents=True)
    for name, kind in state.items():
        path = live[name]
        if kind == "dir":
            # A linked directory is saved as its content, like a linked file.
            shutil.copytree(path, dest / name, symlinks=True)
        elif kind == "file":
            # Content, not a link: sync writes settings.json through a link too.
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest / name)
    digests = {name: _digest(dest / name, kind) for name, kind in state.items() if kind != "absent"}
    (dest / "state.json").write_text(
        json.dumps({"version": 1, "items": state, "digests": digests}, indent=2) + "\n")
    return dest


def _digest(path: Path, kind: str):
    if kind == "file":
        return hashlib.sha256(path.read_bytes()).hexdigest()
    return {name: hashlib.sha256(data).hexdigest() for name, data in _tree(path).items()}


def _state(src: Path) -> dict:
    try:
        payload = json.loads((src / "state.json").read_text())
        state, digests = payload["items"], payload["digests"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"saved state in {src} is unreadable: {type(exc).__name__}") from exc
    # A save holds every item, the Claude items a sync backs up, or the two files restore replaces.
    if not isinstance(state, dict) or set(state) not in (set(items()), set(CLAUDE_ITEMS), set(RESTORED)):
        raise ValueError(f"saved state in {src} is incomplete or has unknown items")
    if any(kind not in allowed(name) for name, kind in state.items()) or not isinstance(digests, dict) or (
            set(digests) != {name for name, kind in state.items() if kind != "absent"}):
        raise ValueError(f"saved state in {src} is malformed")
    return payload


def read_state(src: Path) -> dict[str, str]:
    return _state(src)["items"]


def check_target(path) -> None:
    """Refuse any write whose real path is outside $HOME (a link elsewhere included)."""
    home = os.path.realpath(os.environ.get("HOME") or os.path.expanduser("~"))
    if not (os.path.realpath(path) + os.sep).startswith(home + os.sep):
        raise PermissionError(f"refusing to write {path}: its real path is outside {home}")


def _kind(path: Path) -> str:
    if path.is_dir():
        return "dir"
    if path.is_file():
        return "file"
    return "other" if os.path.lexists(path) else "absent"


def check_saved(src: Path, state: dict[str, str] | None = None) -> None:
    """Refuse a saved state that cannot be put back whole, before anything changes.

    Every item must be present as saved, byte for byte (each file of a saved
    directory included), and the JSON items and the record must parse.
    """
    digests = _state(src)["digests"]
    for name, kind in (state or read_state(src)).items():
        if kind == "absent":
            continue
        saved = src / name
        if _kind(saved) != kind or saved.is_symlink() or _digest(saved, kind) != digests[name]:
            raise ValueError(f"saved {name} in {src} is missing or changed since it was saved")
        if kind == "file" and name in ("settings.json", "grok/harness.json", RECORD_NAME):
            try:
                if not isinstance(json.loads(saved.read_text()), dict):
                    raise TypeError("not an object")
                registrations(name, saved)
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                raise ValueError(f"saved {name} cannot be read: {type(exc).__name__}") from exc


def restore(src: Path, safety: Path) -> None:
    """Put settings.json and the record back as saved; on any failure put back what was replaced."""
    state = read_state(src)
    check_saved(src, state)
    if any(name not in state for name in RESTORED):
        raise ValueError(f"saved state in {src} has no settings.json or record")
    for path in _targets().values():
        check_target(path)  # nothing, not even the safety copy, before every target is allowed
    save(safety, RESTORED)  # the two files about to be replaced
    try:
        _put(src, {name: state[name] for name in RESTORED})
    except BaseException:
        _put(safety, read_state(safety))
        raise


def _targets() -> dict[str, Path]:
    """Where each restored file is written: through a link, as save read through it."""
    live = items()
    return {name: Path(os.path.realpath(live[name])) for name in RESTORED}


def _put(src: Path, state: dict[str, str]) -> None:
    """Write each saved file to a temporary file beside its target, then rename it into place."""
    targets = _targets()
    for path in targets.values():
        check_target(path)
    for name, kind in state.items():
        path = targets[name]
        if kind == "absent":
            if path.is_dir():
                raise IsADirectoryError(f"{path} is a directory")
            if os.path.lexists(path):
                path.unlink()
            continue
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.restore_", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write((src / name).read_bytes())
            os.chmod(tmp, (src / name).stat().st_mode & 0o7777)
            os.replace(tmp, path)
        finally:
            if os.path.lexists(tmp):
                os.unlink(tmp)


def _blocks(hooks) -> Counter:
    """Claude, Grok and Codex shape: {event: [{matcher, hooks: [{command}]}]}.

    Other values (a Codex config also keeps hook trust state under hooks) are skipped.
    """
    found = Counter()
    for event, blocks in (hooks or {}).items():
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if not isinstance(block, dict) or not isinstance(block.get("hooks"), list):
                continue
            for hook in block["hooks"]:
                if isinstance(hook, dict) and isinstance(hook.get("command"), str):
                    found[event, block.get("matcher") or "", hook["command"]] += 1
    return found


def _toml(path: Path) -> dict:
    import tomllib  # Python 3.11+; only reading a TOML item needs it

    return tomllib.loads(path.read_text())


def check_hooks(hooks, where) -> None:
    """Refuse anything but {event: [{matcher?: str, hooks: [{command?: str, ...}]}]}."""
    def fail(what):
        raise ValueError(f"{where}: {what}")
    if not isinstance(hooks, dict):
        fail("hooks is not an object")
    for event, blocks in hooks.items():
        if not isinstance(blocks, list):
            fail(f"{event} is not a list")
        for block in blocks:
            if not isinstance(block, dict) or not isinstance(block.get("hooks", []), list):
                fail(f"{event} has a malformed block")
            if not isinstance(block.get("matcher", ""), str):
                fail(f"{event} has a non-string matcher")
            for hook in block.get("hooks", []):
                if not isinstance(hook, dict) or not isinstance(hook.get("command", ""), str):
                    fail(f"{event} has a malformed hook")


def registrations(name: str, path: Path) -> Counter:
    """The hook registrations an item wires, as (event, matcher, command) counts."""
    if name in ("settings.json", "grok/harness.json"):
        payload = json.loads(path.read_text())
        if not isinstance(payload, dict):
            raise ValueError(f"{name} is not an object")
        check_hooks(payload.get("hooks", {}), name)
        return _blocks(payload.get("hooks"))
    if name == RECORD_NAME:
        payload = json.loads(path.read_text())
        if (not isinstance(payload, dict) or payload.get("version") != 1
                or not isinstance(payload.get("registrations"), list)):
            raise ValueError(f"{name} is not a version 1 record")
        found = Counter()
        for row in payload["registrations"]:
            if not isinstance(row, list) or len(row) != 4:
                raise ValueError(f"malformed registration in {path.name}")
            event, matcher, command, count = row
            if not (all(isinstance(v, str) for v in (event, matcher, command))
                    and type(count) is int and count > 0 and (event, matcher, command) not in found):
                raise ValueError(f"malformed registration in {path.name}")
            found[event, matcher, command] = count
        return found
    if name == "codex/config.toml":
        return _blocks(_toml(path).get("hooks"))
    if name == "kimi/config.toml":
        hooks = _toml(path).get("hooks", [])
        return Counter((h.get("event"), h.get("matcher") or "", h.get("command"))
                       for h in (hooks if isinstance(hooks, list) else []) if isinstance(h, dict))
    raise KeyError(name)


def _tree(path: Path) -> dict[str, bytes]:
    """Each file's content and permission bits, or a link's target: a lost exec bit is a change."""
    return {
        p.relative_to(path).as_posix(): (b"link:" + os.readlink(p).encode() if p.is_symlink()
                                         else b"mode:%o\0" % (p.stat().st_mode & 0o7777) + p.read_bytes())
        for p in sorted(path.rglob("*")) if p.is_symlink() or p.is_file()
    }


def differences(src: Path, names=None) -> dict[str, str]:
    """Items whose live state differs from the saved one, with a safe summary."""
    check_saved(src)
    found = {}
    for name, kind in read_state(src).items():
        if names is not None and name not in names:
            continue
        path = items()[name]
        now = _kind(path)
        if now != kind:
            found[name] = f"saved {kind}, live {now}"
        elif kind == "dir":
            saved, live = _tree(src / name), _tree(path)
            changed = sorted(k for k in saved.keys() | live.keys() if saved.get(k) != live.get(k))
            if changed:
                found[name] = f"{len(changed)} files differ"
        elif kind == "file" and (src / name).read_bytes() != path.read_bytes():
            try:
                saved, live = registrations(name, src / name), registrations(name, path)
                found[name] = (f"+{sum((live - saved).values())} -{sum((saved - live).values())}"
                               " registrations, content differs")
            except (KeyError, ValueError, TypeError, AttributeError, ImportError):
                found[name] = "content differs"
    return found


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("save", "restore", "verify"):
        print(__doc__, file=sys.stderr)
        return 2
    command, target = argv[0], Path(argv[1]).expanduser()
    try:
        if command == "save":
            save(target)
            print(f"saved hook wiring state -> {target}")
            return 0
        if command == "restore":
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            root = Path(os.environ.get("HOME") or os.path.expanduser("~")) / "sanada_backup_persistent"
            check_target(root)  # before it is created
            root.mkdir(parents=True, exist_ok=True)
            check_target(root)
            safety = Path(tempfile.mkdtemp(prefix=f"hook_wiring_restore_{stamp}_", dir=root))
            safety.rmdir()  # save() creates it, and refuses an existing directory
            restore(target, safety)
            print(f"restored settings.json and the deployment record from {target} "
                  f"(replaced files saved -> {safety})")
            found = differences(target, RESTORED)
        else:
            found = differences(target)
    except (OSError, ValueError, KeyError) as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    for name, summary in sorted(found.items()):
        print(f"DIFFERS {name}: {summary}")
    if not found:
        print(f"live hook wiring equals {target}")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
