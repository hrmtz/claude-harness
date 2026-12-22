#!/usr/bin/env python3
"""Save, restore and verify the hook wiring of every CLI on this host.

  hook_wiring_state.py save DIR      copy the current state into a new DIR
  hook_wiring_state.py restore DIR   put the state saved in DIR back
  hook_wiring_state.py verify DIR    exit 0 if the live state equals DIR

The state is the Claude settings, ~/.claude/hooks/, the sync deployment record,
and the hook configuration of Kimi, Grok, Codex and agy. An item that did not
exist at save time is recorded as absent, and restore removes it again: a
deployment record written after the save would otherwise make the next sync
treat the restored registrations as external.

verify compares hook registrations as (event, matcher, command) with counts,
and directories byte for byte. It prints item names and counts, never commands.
Restore first saves the state it replaces under ~/sanada_backup_persistent/.
"""
from __future__ import annotations

from collections import Counter
import datetime
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import tomllib

RECORD_NAME = "harness-hooks-deployed.json"
CLAUDE_ITEMS = ("settings.json", "hooks", RECORD_NAME)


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


def save(dest: Path, names=None) -> Path:
    """Copy each item into dest, which must not exist yet; record absent ones."""
    live = items()
    dest.mkdir(parents=True)
    state = {}
    for name in names or live:
        path = live[name]
        if path.is_dir() and not path.is_symlink():
            shutil.copytree(path, dest / name, symlinks=True)
            state[name] = "dir"
        elif path.exists():
            # Content, not a link: sync writes settings.json through a link too.
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest / name)
            state[name] = "file"
        else:
            state[name] = "absent"
    (dest / "state.json").write_text(json.dumps({"version": 1, "items": state}, indent=2) + "\n")
    return dest


def read_state(src: Path) -> dict[str, str]:
    state = json.loads((src / "state.json").read_text())["items"]
    unknown = set(state) - set(items())
    if unknown or set(state.values()) - {"dir", "file", "absent"}:
        raise ValueError(f"unrecognised saved state in {src}: {sorted(unknown)}")
    return state


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def restore(src: Path, safety: Path) -> None:
    state = read_state(src)
    live = items()
    save(safety, state)  # the state about to be replaced
    for name, kind in state.items():
        path = live[name]
        if kind == "absent":
            _remove(path)
            continue
        if kind == "file" and path.is_symlink():
            path = path.resolve()  # write through the link, as save read through it
        path.parent.mkdir(parents=True, exist_ok=True)
        # Stage beside the target so the final step is a rename on one filesystem.
        stage = Path(tempfile.mkdtemp(prefix=f".{path.name}.restore_", dir=path.parent))
        try:
            staged = stage / path.name
            if kind == "dir":
                shutil.copytree(src / name, staged, symlinks=True)
                _remove(path)
            else:
                shutil.copy2(src / name, staged)
            os.replace(staged, path)
        finally:
            shutil.rmtree(stage, ignore_errors=True)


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


def registrations(name: str, path: Path) -> Counter:
    """The hook registrations an item wires, as (event, matcher, command) counts."""
    if name in ("settings.json", "grok/harness.json"):
        return _blocks(json.loads(path.read_text()).get("hooks"))
    if name == RECORD_NAME:
        return Counter({(e, m, c): n for e, m, c, n in json.loads(path.read_text())["registrations"]})
    if name == "codex/config.toml":
        return _blocks(tomllib.loads(path.read_text()).get("hooks"))
    if name == "kimi/config.toml":
        hooks = tomllib.loads(path.read_text()).get("hooks", [])
        return Counter((h.get("event"), h.get("matcher") or "", h.get("command"))
                       for h in (hooks if isinstance(hooks, list) else []) if isinstance(h, dict))
    raise KeyError(name)


def _tree(path: Path) -> dict[str, bytes]:
    return {
        p.relative_to(path).as_posix(): (os.readlink(p).encode() if p.is_symlink() else p.read_bytes())
        for p in sorted(path.rglob("*")) if p.is_symlink() or p.is_file()
    }


def differences(src: Path) -> dict[str, str]:
    """Items whose live state differs from the saved one, with a safe summary."""
    found = {}
    for name, kind in read_state(src).items():
        path = items()[name]
        now = "dir" if path.is_dir() and not path.is_symlink() else (
            "file" if path.exists() else "absent")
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
            except (KeyError, ValueError, TypeError, AttributeError, tomllib.TOMLDecodeError):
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
            root.mkdir(parents=True, exist_ok=True)
            safety = Path(tempfile.mkdtemp(prefix=f"hook_wiring_restore_{stamp}_", dir=root))
            safety.rmdir()  # save() creates it, and refuses an existing directory
            restore(target, safety)
            print(f"restored hook wiring state from {target} (replaced state saved -> {safety})")
        found = differences(target)
    except (OSError, ValueError, KeyError, tomllib.TOMLDecodeError, json.JSONDecodeError) as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    for name, summary in sorted(found.items()):
        print(f"DIFFERS {name}: {summary}")
    if not found:
        print(f"live hook wiring equals {target}")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
