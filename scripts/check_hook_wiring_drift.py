#!/usr/bin/env python3
"""Detect drift between live Claude hook wiring and the plugin hook union.

ORPHAN hooks are live but absent from every plugin. DORMANT hooks are declared
by a plugin but absent from live wiring. DUPLICATE hooks repeat a harness
target in one event beyond its declared matchers. Relative script paths
outside .claude/hooks/ are unresolved because the hook's working directory
is unknown. Any drift exits 1.
Unreadable or malformed inputs exit 2 so a cron observer can distinguish a
broken check from a confirmed mismatch.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import glob
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any, Iterator


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LIVE = Path.home() / ".claude" / "settings.json"
DEFAULT_PLUGINS = ROOT / "plugins"

# Live-only integrations that deliberately do not belong to claude-harness.
ALLOW_LIVE_ONLY = {
    ("SessionEnd", "session_end_ingest.sh"),  # hippocampus ingest integration
}

HOOK_SCRIPT_RE = re.compile(r"/([A-Za-z0-9_]+\.(?:sh|py))")
HOOK_ENTRYPOINT_RE = re.compile(
    r"/bin/([A-Za-z0-9][A-Za-z0-9_.-]*)(?=[\s\"';]|$)"
)


def hook_entries(hooks: Any) -> Iterator[tuple[str, str, str, str | None]]:
    if not isinstance(hooks, dict):
        raise ValueError("hooks must be an object")
    for event, blocks in hooks.items():
        if not isinstance(event, str) or not isinstance(blocks, list):
            raise ValueError("hook events must map to arrays")
        for block in blocks:
            if not isinstance(block, dict):
                raise ValueError(f"{event} hook block must be an object")
            matcher = block.get("matcher")
            if matcher is not None and not isinstance(matcher, str):
                raise ValueError(f"{event} hook matcher must be a string")
            entries = block.get("hooks", [])
            if not isinstance(entries, list):
                raise ValueError(f"{event} hooks must be an array")
            for hook in entries:
                if not isinstance(hook, dict):
                    raise ValueError(f"{event} hook entry must be an object")
                command = hook.get("command", "")
                if not isinstance(command, str):
                    raise ValueError(f"{event} hook command must be a string")
                # Dispatcher commands mention ~/.local/bin/harness-hook before
                # the actual script. Prefer a script whenever one is present;
                # only use an extensionless bin entrypoint as the fallback.
                match = HOOK_SCRIPT_RE.search(command) or HOOK_ENTRYPOINT_RE.search(command)
                yield event, matcher or "", command, match.group(1) if match else None


def script_target(command: str) -> str | None:
    """Group aliases by path without conflating unrelated scripts with the same name."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if words[:1] == ["test"] and "||" in words:
        words = words[words.index("||") + 1:]
    args = iter(words)
    path = next(args, "")
    while path in ("exec", "{", "env", "/usr/bin/env", "/bin/env") or re.match(r"[A-Za-z_]\w*=", path):
        path = next(args, "")
    runner = os.path.basename(path)
    if re.fullmatch(r"python3\.\d+", runner):
        runner = "python3"
    # Inline code, stdin and named modules have no script operand.
    no_script = {"bash": "cs", "sh": "cs", "python": "cm", "python3": "cm", "node": "ep"}.get(runner)
    if no_script:
        for path in args:
            if not path.startswith("-"):
                break
            if path in ("-", "--eval", "--print") or re.match(rf"-[A-Za-z]*[{no_script}]", path):
                return None
        else:
            return None
    elif "/" not in path:
        return None  # A bare executable is looked up on PATH.
    path = path.removesuffix(";")
    prefix, _, rest = path.partition("/")
    if prefix in ("~", "$HOME", "${HOME}"):
        path = f"{Path.home()}/{rest}"
    elif os.path.normpath(path).startswith(".claude/hooks/"):
        path = str(Path.home() / os.path.normpath(path))
    if os.path.isabs(path):
        return os.path.realpath(path)
    return path


def read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def compare(
    live_path: Path, plugins_root: Path, *, unchecked: Counter[str] | None = None
) -> tuple[
    Counter[tuple[str, str]],
    Counter[tuple[str, str]],
    set[tuple[str, str]],
    set[tuple[str, str]],
    set[tuple[str, str]],
    set[tuple[str, str, int]],
    Counter[str],
]:
    live_payload = read_json(live_path)
    if not isinstance(live_payload, dict):
        raise ValueError("live settings must be an object")
    live: Counter[tuple[str, str]] = Counter()
    unresolved = set()
    relative_paths: Counter[str] = Counter()
    targets = defaultdict(list)
    for event, matcher, command, name in hook_entries(live_payload.get("hooks", {})):
        target = script_target(command)
        if "${CLAUDE_PLUGIN_ROOT}" in command:
            unresolved.add((event, name or "<unknown>"))
        elif target and not os.path.isabs(target):
            relative_paths[event] += 1
            continue
        elif command and not name and unchecked is not None:
            unchecked[event] += 1  # Arguments can contain secrets.
        if name:
            live[event, name] += 1
        if target:
            targets[event, target].append(matcher)

    plugin: Counter[tuple[str, str]] = Counter()
    declared = defaultdict(set)
    managed = {}
    hook_files = sorted(
        Path(path)
        for path in glob.glob(str(plugins_root / "harness-*" / "hooks" / "hooks.json"))
    )
    if not hook_files:
        raise ValueError(f"no plugin hooks.json files found under {plugins_root}")
    for hook_file in hook_files:
        payload = read_json(hook_file)
        if not isinstance(payload, dict):
            raise ValueError(f"{hook_file} must contain an object")
        for event, matcher, command, name in hook_entries(payload.get("hooks", {})):
            if name:
                plugin[event, name] += 1
                declared[event, name].add(matcher)
                target = script_target(command)
                if not target:
                    continue
                # A checked settings file can be a snapshot outside the live directory.
                if target.startswith("${CLAUDE_PLUGIN_ROOT}/hooks/"):
                    relative = target.removeprefix("${CLAUDE_PLUGIN_ROOT}/")
                    for root in (DEFAULT_LIVE.parent, live_path.parent):
                        managed[event, os.path.realpath(root / relative)] = name
                source = target.replace("${CLAUDE_PLUGIN_ROOT}", str(hook_file.parent.parent))
                managed[event, os.path.realpath(source)] = name

    duplicates = set()
    for (event, target), matchers in targets.items():
        label = managed.get((event, target))
        if not label or len(matchers) < 2:
            continue
        # The same guard may intentionally serve distinct matchers in one event.
        if len(declared[event, label].intersection(matchers)) < len(matchers):
            duplicates.add((event, label, len(matchers)))
    orphan = live.keys() - plugin.keys() - ALLOW_LIVE_ONLY
    dormant = plugin.keys() - live.keys()
    return live, plugin, orphan, dormant, unresolved, duplicates, relative_paths


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--live", type=Path, default=DEFAULT_LIVE)
    result.add_argument("--plugins", type=Path, default=DEFAULT_PLUGINS)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    unchecked: Counter[str] = Counter()
    try:
        live, plugin, orphan, dormant, unresolved, duplicates, relative_paths = compare(
            args.live.expanduser().resolve(),
            args.plugins.expanduser().resolve(),
            unchecked=unchecked,
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"HOOK WIRING CHECK ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    print(f"live-wired: {sum(live.values())}  plugin-wired: {sum(plugin.values())}")
    if unchecked:
        print("\nUNCHECKED (allowed live commands without a script or bin match):")
        for event, count in sorted(unchecked.items()):
            print(f"  [{event}] {count}")
    if orphan:
        print("\nORPHAN (live-wired, in NO plugin):")
        for event, name in sorted(orphan):
            print(f"  [{event}] {name}")
    if dormant:
        print("\nDORMANT (plugin-wired, not live — guard does not fire):")
        for event, name in sorted(dormant):
            print(f"  [{event}] {name}")
    if duplicates:
        print("\nDUPLICATE (extra live registrations in the same event):")
        for event, name, count in sorted(duplicates):
            print(f"  [{event}] {name} (live={count}, plugin={plugin[event, name]})")
    if unresolved:
        print("\nUNRESOLVED_PLUGIN_ROOT (invalid outside plugin expansion context):")
        for event, name in sorted(unresolved):
            print(f"  [{event}] {name}")
    if relative_paths:
        print("\nUNRESOLVED (relative path):")
        for event, count in sorted(relative_paths.items()):
            print(f"  [{event}] {count}")
    if orphan or dormant or duplicates or unresolved or relative_paths:
        return 1
    print("\nIN SYNC ✓ (recognized live wiring == plugin union, modulo allowlisted live-only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
