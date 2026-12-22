#!/usr/bin/env python3
"""Detect drift between live Claude hook wiring and the plugin hook union.

ORPHAN hooks are live but absent from every plugin. DORMANT hooks are declared
by a plugin but absent from live wiring: each (event, matcher, expanded
command) is counted, so a missing matcher, a changed argument or a same-named
file elsewhere is drift too. UNDECLARED hooks run a harness hook with a command
no manifest declares. DUPLICATE hooks repeat a harness target in one event
beyond its declared registrations. UNRESOLVED commands use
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
import re
import sys
from pathlib import Path
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sync_hooks_to_live import (
    checkout_entry, expand_command, hook_name, resolve_canonical_repo, script_target,
)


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


# Only these whole-command shapes may name an entry point; anything else is <unknown>.
ENTRY_SHAPES = (
    re.compile(r'(?:(?:bash|sh|python3) )?"?\$\{CLAUDE_PLUGIN_ROOT\}/(?:hooks|bin)/([A-Za-z0-9_.-]+)"?'),
    re.compile(r'(?:test -z "\$\{ANTIGRAVITY_CONVERSATION_ID:-\}" && )?test -x "\$\{HOME\}/\.local/bin/harness-hook"'
               r'(?: && grep -Fqx \'# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1\' "\$\{HOME\}/\.local/bin/harness-hook"'
               r' 2>/dev/null)? \|\| exec (?:bash|python3) "\$\{CLAUDE_PLUGIN_ROOT\}/hooks/([A-Za-z0-9_.-]+)"; '
               r'(?:exit 0|exec "\$\{HOME\}/\.local/bin/harness-hook" harness-[a-z-]+ hooks/\1)'),
)


def executed_entry(command: str) -> str | None:
    """The plugin entry point of a command in a known shape, else None (never an argument)."""
    for shape in ENTRY_SHAPES:
        match = shape.fullmatch(command)
        if match:
            return match[1]
    return None


def expansion_root(plugins_root: Path) -> Path:
    """Sync expands plugin paths against the primary checkout, never a worktree."""
    try:
        canonical = Path(resolve_canonical_repo(str(plugins_root.parent))) / "plugins"
    except RuntimeError:
        return plugins_root
    return canonical if canonical.is_dir() else plugins_root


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
    set[tuple[str, str, str]],
]:
    live_payload = read_json(live_path)
    if not isinstance(live_payload, dict):
        raise ValueError("live settings must be an object")
    plugin: Counter[tuple[str, str]] = Counter()
    plugin_exact: Counter[tuple[str, str, str]] = Counter()
    declared: defaultdict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    exact = {}
    managed = {}
    # Every plugin hooks directory must hold a readable manifest: a missing or unreadable one is
    # an error, never "this plugin declares nothing".
    hook_files = sorted(
        Path(path) / "hooks.json"
        for path in glob.glob(str(plugins_root / "harness-*" / "hooks"))
    )
    if not hook_files:
        raise ValueError(f"no plugin hooks.json files found under {plugins_root}")
    base = expansion_root(plugins_root)
    for hook_file in hook_files:
        payload = read_json(hook_file)
        if not isinstance(payload, dict):
            raise ValueError(f"{hook_file} must contain an object")
        if not any(entry for entry in hook_entries(payload.get("hooks", {}))):
            raise ValueError(f"{hook_file} declares no hooks")
        for event, matcher, command in hook_entries(payload.get("hooks", {})):
            name = hook_name(command)
            expanded = expand_command(command, base / hook_file.parent.parent.name)
            exact[event, expanded] = name
            plugin_exact[event, matcher, expanded] += 1
            if name:
                plugin[event, name] += 1
                declared[event, name][matcher] += 1
                if f"${{CLAUDE_PLUGIN_ROOT}}/hooks/{name}" in command:
                    for root in (DEFAULT_LIVE.parent / "hooks", live_path.parent / "hooks", hook_file.parent):
                        managed[event, os.path.realpath(root / name)] = name
                else:
                    target = script_target(expanded, (), plugins_root)
                    if target and os.path.isabs(target):
                        managed[event, os.path.realpath(target)] = name

    live: Counter[tuple[str, str]] = Counter()
    live_exact: Counter[tuple[str, str, str]] = Counter()
    undeclared = set()
    hook_names = {name for _, name in plugin}
    unresolved = set()
    problems: dict[str, Counter[str]] = defaultdict(Counter)
    targets = defaultdict(list)
    for event, matcher, command in hook_entries(live_payload.get("hooks", {})):
        live_exact[event, matcher, command] += 1
        if (event, command) in exact:
            name = label = exact[event, command]
        elif event == "SessionEnd" and command == SESSION_END_INGEST:
            name, label = "session_end_ingest.sh", None
        else:
            target = script_target(command, hook_names, plugins_root)
            if "${CLAUDE_PLUGIN_ROOT}" in command:
                # Name only the executed word, never one from the arguments.
                unresolved.add((event, executed_entry(command) or "<unknown>"))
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
        if (label or (event, command) in exact) and (event, matcher, command) not in plugin_exact:
            undeclared.add((event, label or name or "<unnamed>", matcher))  # declared, but not here
        if name:
            live[event, name] += 1
        elif unchecked is not None:
            unchecked[event] += 1  # Arguments can contain secrets.
        if label:
            targets[event, label].append(matcher)

    duplicates = set()
    for (event, label), matchers in targets.items():
        if len(matchers) < 2:
            continue
        # The same guard may intentionally serve distinct matchers, or one matcher twice.
        if Counter(matchers) - declared[event, label]:
            duplicates.add((event, label, len(matchers)))
    # Extra copies of a declared registration no hook name can be taken from (named ones are above).
    for (event, matcher, command), count in live_exact.items():
        if 0 < plugin_exact[event, matcher, command] < count and not exact[event, command]:
            duplicates.add((event, "<unnamed>", count))
    orphan = live.keys() - plugin.keys() - ALLOW_LIVE_ONLY
    dormant = {(event, exact[event, command] or "<unnamed>", matcher)
               for event, matcher, command in plugin_exact - live_exact}
    return live, plugin, orphan, dormant, unresolved, duplicates, problems, undeclared


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--live", type=Path, default=DEFAULT_LIVE)
    result.add_argument("--plugins", type=Path, default=DEFAULT_PLUGINS)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    unchecked: Counter[str] = Counter()
    try:
        live, plugin, orphan, dormant, unresolved, duplicates, problems, undeclared = compare(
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
    if undeclared:
        print("\nUNDECLARED (a harness hook run by a command no manifest declares):")
        for event, name, matcher in sorted(undeclared):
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
    if orphan or dormant or undeclared or duplicates or unresolved or problems:
        return 1
    print("\nIN SYNC ✓ (recognized live wiring == plugin union, modulo allowlisted live-only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
