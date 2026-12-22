#!/usr/bin/env python3
"""Detect drift between live Claude hook wiring and the plugin hook union.

ORPHAN hooks are live but absent from every plugin. DORMANT hooks are declared
by a plugin but absent from live wiring; each (event, matcher, hook) is counted,
so one missing matcher of a hook declared under two is drift too. DUPLICATE hooks repeat a harness
target in one event beyond its declared matchers. UNRESOLVED commands use
unsupported syntax or depend on an unknown working directory. Any drift exits 1.
Unreadable or malformed inputs exit 2 so a cron observer can distinguish a
broken check from a confirmed mismatch.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import glob
import json
import os
import sys
from pathlib import Path
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sync_hooks_to_live import PLUGIN_ENTRY_RE, checkout_entry, expand_command, hook_name, script_target


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LIVE = Path.home() / ".claude" / "settings.json"
DEFAULT_PLUGINS = ROOT / "plugins"

# Live-only integrations that deliberately do not belong to claude-harness.
ALLOW_LIVE_ONLY = {
    ("SessionEnd", "session_end_ingest.sh"),  # hippocampus ingest integration
}
SESSION_END_INGEST = (
    "nohup bash $HOME/projects/hippocampus-mcp/scripts/session_end_ingest.sh "
    "</dev/null >/dev/null 2>&1 & disown; exit 0"
)


def hook_entries(hooks: Any) -> Iterator[tuple[str, str, str]]:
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
                if "command" not in hook:
                    continue
                command = hook["command"]
                if not isinstance(command, str):
                    raise ValueError(f"{event} hook command must be a string")
                yield event, matcher or "", command


def read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def compare(
    live_path: Path, plugins_root: Path, *, unchecked: Counter[str] | None = None
) -> tuple[
    Counter[tuple[str, str]],
    Counter[tuple[str, str]],
    set[tuple[str, str]],
    set[tuple[str, str, str]],
    set[tuple[str, str]],
    set[tuple[str, str, int]],
    dict[str, Counter[str]],
]:
    live_payload = read_json(live_path)
    if not isinstance(live_payload, dict):
        raise ValueError("live settings must be an object")
    plugin: Counter[tuple[str, str]] = Counter()
    plugin_triples: Counter[tuple[str, str, str]] = Counter()
    declared = defaultdict(set)
    exact = {}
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
        for event, matcher, command in hook_entries(payload.get("hooks", {})):
            name = hook_name(command)
            expanded = expand_command(command, hook_file.parent.parent)
            exact[event, expanded] = name
            if name:
                plugin[event, name] += 1
                plugin_triples[event, matcher, name] += 1
                declared[event, name].add(matcher)
                if f"${{CLAUDE_PLUGIN_ROOT}}/hooks/{name}" in command:
                    for root in (DEFAULT_LIVE.parent / "hooks", live_path.parent / "hooks", hook_file.parent):
                        managed[event, os.path.realpath(root / name)] = name
                else:
                    target = script_target(expanded, (), plugins_root)
                    if target and os.path.isabs(target):
                        managed[event, os.path.realpath(target)] = name

    live: Counter[tuple[str, str]] = Counter()
    live_triples: Counter[tuple[str, str, str]] = Counter()
    hook_names = {name for _, name in plugin}
    unresolved = set()
    problems: dict[str, Counter[str]] = defaultdict(Counter)
    targets = defaultdict(list)
    for event, matcher, command in hook_entries(live_payload.get("hooks", {})):
        if (event, command) in exact:
            name = label = exact[event, command]
        elif event == "SessionEnd" and command == SESSION_END_INGEST:
            name, label = "session_end_ingest.sh", None
        else:
            target = script_target(command, hook_names, plugins_root)
            if "${CLAUDE_PLUGIN_ROOT}" in command:
                # Never take a diagnostic name from unrelated command arguments.
                entry = PLUGIN_ENTRY_RE.search(command)
                unresolved.add((event, entry[1] if entry else "<unknown>"))
            if target is None:
                problems["unparsed command"][event] += 1
                continue
            if not os.path.isabs(target):
                problems["relative path"][event] += 1
                continue
            label = managed.get((event, os.path.realpath(target)))
            if label is None and (event, checkout_entry(target)) in declared:
                label = checkout_entry(target)  # Same entry point from another clone.
            name = label or hook_name(target)
        if name:
            live[event, name] += 1
            live_triples[event, matcher, name] += 1
        elif unchecked is not None:
            unchecked[event] += 1  # Arguments can contain secrets.
        if label:
            targets[event, label].append(matcher)

    duplicates = set()
    for (event, label), matchers in targets.items():
        if len(matchers) < 2:
            continue
        # The same guard may intentionally serve distinct matchers in one event.
        if len(declared[event, label].intersection(matchers)) < len(matchers):
            duplicates.add((event, label, len(matchers)))
    orphan = live.keys() - plugin.keys() - ALLOW_LIVE_ONLY
    dormant = {(event, name, matcher) for event, matcher, name in plugin_triples - live_triples}
    return live, plugin, orphan, dormant, unresolved, duplicates, problems


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--live", type=Path, default=DEFAULT_LIVE)
    result.add_argument("--plugins", type=Path, default=DEFAULT_PLUGINS)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    unchecked: Counter[str] = Counter()
    try:
        live, plugin, orphan, dormant, unresolved, duplicates, problems = compare(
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
        for event, name, matcher in sorted(dormant):
            print(f"  [{event}] {name}" + (f" (matcher {matcher})" if matcher else ""))
    if duplicates:
        print("\nDUPLICATE (extra live registrations in the same event):")
        for event, name, count in sorted(duplicates):
            print(f"  [{event}] {name} (live={count}, plugin={plugin[event, name]})")
    if unresolved:
        print("\nUNRESOLVED_PLUGIN_ROOT (invalid outside plugin expansion context):")
        for event, name in sorted(unresolved):
            print(f"  [{event}] {name}")
    for reason, counts in sorted(problems.items()):
        print(f"\nUNRESOLVED ({reason}):")
        for event, count in sorted(counts.items()):
            print(f"  [{event}] {count}")
    if orphan or dormant or duplicates or unresolved or problems:
        return 1
    print("\nIN SYNC ✓ (recognized live wiring == plugin union, modulo allowlisted live-only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
