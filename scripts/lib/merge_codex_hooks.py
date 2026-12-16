#!/usr/bin/env python3
"""Merge the claude-harness Codex hook block without deleting other owners."""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path


BEGIN = "# BEGIN claude-harness managed hooks"
END = "# END claude-harness managed hooks"
HEADER = re.compile(r"(?m)^\s*(\[\[?[^\n]+\]\]?)\s*$")
PARENT = re.compile(r"^\[\[hooks\.([^.\]]+)\]\]$")
CHILD = re.compile(r"^\[\[hooks\.([^.\]]+)\.hooks\]\]$")
COMMAND = re.compile(r'^\s*command\s*=\s*"(.*)"\s*$', re.MULTILINE)
# The exact command shapes a pre-marker install-codex-hooks.sh rendered: a hook
# script under <root>/plugins/harness-*/hooks/ run by bash or python3 (with the
# overlay's fixed arguments), optionally with the #177 chassis stamp, and the
# hippocampus companion adapter. Matching whole commands, not substrings, keeps
# a user-written hook that merely calls a harness script out of scope.
_STAMP = r"(?:export HARNESS_CHASSIS=codex; )?"
LEGACY_SCRIPT = re.compile(
    rf"^{_STAMP}(?:bash|python3) /\S+?/plugins/"
    r"(?P<rel>harness-[a-z0-9-]+/hooks/[A-Za-z0-9_.-]+)"
    r"(?: --hook)?(?: 2>/dev/null \|\| exit 0)?$"
)
LEGACY_COMPANION = re.compile(
    rf"^{_STAMP}bash (?P<root>/\S+)/scripts/hooks/codex_session_start\.sh$"
)
LEGACY_REGISTRATIONS_PATH = Path(__file__).with_name("codex_legacy_registrations.json")


def _legacy_registrations() -> set[tuple[str, str, str]]:
    data = json.loads(LEGACY_REGISTRATIONS_PATH.read_text())
    return {(r["event"], r["matcher"], r["script"]) for r in data["registrations"]}


LEGACY_COMMENT = re.compile(
    r"^\s*#\s*(?:harness hooks —|plugins/cross_cli_hooks\.json|"
    r"Do not edit this block by hand|To trust: open Codex).*$",
    re.MULTILINE,
)


def _sections(content: str) -> list[tuple[str | None, str]]:
    matches = list(HEADER.finditer(content))
    result: list[tuple[str | None, str]] = []
    if not matches:
        return [(None, content)]
    result.append((None, content[: matches[0].start()]))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(content)
        result.append((match.group(1).strip(), content[match.start() : end]))
    return result


def _commands(block: str) -> set[str]:
    return {match.group(1) for match in COMMAND.finditer(block)}


def _non_hook_tables(block: str) -> str:
    """Keep TOML tables that Codex inserted inside our marker range."""
    kept = []
    for header, body in _sections(block):
        if header is None:
            continue
        if PARENT.match(header) or CHILD.match(header):
            continue
        kept.append(body)
    return "".join(kept).strip()


def _remove_managed_blocks(content: str) -> tuple[str, bool]:
    if BEGIN not in content and END not in content:
        return content, False
    if content.count(BEGIN) != content.count(END):
        raise ValueError("unbalanced claude-harness managed hook markers")
    pattern = re.compile(
        rf"(?ms)^\s*{re.escape(BEGIN)}\n(.*?)^\s*{re.escape(END)}\s*\n?"
    )

    def preserve_inserted_tables(match: re.Match[str]) -> str:
        preserved = _non_hook_tables(match.group(1))
        return preserved + "\n" if preserved else ""

    cleaned, count = pattern.subn(preserve_inserted_tables, content)
    if count != content.count(BEGIN):
        raise ValueError("invalid claude-harness managed hook marker order")
    return cleaned, True


def managed_block(content: str) -> str | None:
    """Return this installer's block, or None; reject ambiguous markers."""
    if BEGIN not in content and END not in content:
        return None
    if content.count(BEGIN) != 1 or content.count(END) != 1:
        raise ValueError("expected exactly one claude-harness managed hook block")
    match = re.search(
        rf"(?ms)^\s*{re.escape(BEGIN)}\n(.*?)^\s*{re.escape(END)}\s*$",
        content,
    )
    if not match:
        raise ValueError("invalid claude-harness managed hook marker order")
    return match.group(1)


def remove_managed_block(content: str) -> tuple[str, bool]:
    """Remove only this installer's marker block after validating ownership."""
    if managed_block(content) is None:
        return content, False
    cleaned, removed = _remove_managed_blocks(content)
    return cleaned.rstrip("\n") + "\n", removed


def _migrate_legacy(content: str, owned_commands) -> str:
    """Remove only legacy leaf tables whose command is owned by this installer.

    owned_commands is a set of exact commands or a predicate over a command.
    """
    owns = owned_commands if callable(owned_commands) else owned_commands.__contains__
    sections = _sections(content)
    keep = [True] * len(sections)
    current_parent: dict[str, int] = {}
    owned_removed: set[int] = set()
    unowned_child: set[int] = set()

    for index, (header, body) in enumerate(sections):
        if header is None:
            continue
        parent = PARENT.match(header)
        if parent:
            current_parent[parent.group(1)] = index
            continue
        child = CHILD.match(header)
        if not child:
            continue
        event = child.group(1)
        parent_index = current_parent.get(event)
        command = COMMAND.search(body)
        if command and owns(command.group(1)):
            keep[index] = False
            if parent_index is not None:
                owned_removed.add(parent_index)
        elif parent_index is not None:
            unowned_child.add(parent_index)

    for parent_index in owned_removed - unowned_child:
        keep[parent_index] = False

    migrated = "".join(body for flag, (_, body) in zip(keep, sections) if flag)
    return LEGACY_COMMENT.sub("", migrated)


def _companion_root() -> str:
    """The companion checkout the native adapter runs (codex_hippocampus_session_start.sh)."""
    home = os.environ.get("HOME", os.path.expanduser("~"))
    root = (os.environ.get("HARNESS_HIPPOCAMPUS_HOME") or os.environ.get("HIPPOCAMPUS_HOME")
            or f"{home}/projects/hippocampus-mcp")
    return root.rstrip("/")


def _hook_entries(data: dict):
    for event, groups in (data.get("hooks") or {}).items():
        if not isinstance(groups, list):  # [hooks.state] and other tables
            continue
        for group in groups:
            for hook in group.get("hooks", []) if isinstance(group, dict) else []:
                if isinstance(hook, dict):
                    yield event, group.get("matcher"), hook.get("command", "")


def classify_unmarked(content: str) -> tuple[set[str], list[str]]:
    """Return (owned legacy commands, harness-looking commands left for review).

    Only hooks outside the marker block are considered. A hook is owned only
    when its whole command has the installer's shape and its (event, matcher,
    script) is one the installer registered; anything else that runs a harness
    script stays in place and is reported. Needs tomllib (Python 3.11+) to see
    real tables rather than text inside strings.
    """
    import tomllib

    outside, _ = _remove_managed_blocks(content)
    known = _legacy_registrations()
    companion = _companion_root()
    owned: set[str] = set()
    review: list[str] = []
    for event, matcher, command in _hook_entries(tomllib.loads(outside)):
        script = LEGACY_SCRIPT.match(command)
        if script and (event, matcher or "", script.group("rel")) in known:
            owned.add(command)
            continue
        other = LEGACY_COMPANION.match(command)
        if other and event == "SessionStart" and not matcher and other.group("root").rstrip("/") == companion:
            owned.add(command)
        elif other or re.search(r"/plugins/harness-[a-z0-9-]+/hooks/|harness-hook", command):
            review.append(command)
    return owned, review


def _without(data: dict, owned: set[str]) -> dict:
    """data with the owned hook commands removed, as the rewrite should leave it."""
    import copy

    result = copy.deepcopy(data)
    hooks = result.get("hooks") or {}
    for event in list(hooks):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        kept_groups = []
        for group in groups:
            entries = group.get("hooks", [])
            kept = [h for h in entries if h.get("command") not in owned]
            if entries and not kept:
                continue  # every child was ours: the parent table goes too
            group["hooks"] = kept
            kept_groups.append(group)
        if kept_groups:
            hooks[event] = kept_groups
        else:
            del hooks[event]
    if "hooks" in result and not result["hooks"]:
        del result["hooks"]
    return result


def _toml_basic_string(raw: str) -> str | None:
    """Decode the body of a one-line TOML basic string; None if it is not one."""
    import tomllib

    try:
        return tomllib.loads(f'v = "{raw}"')["v"]
    except tomllib.TOMLDecodeError:
        return None


def remove_legacy_hooks(content: str) -> tuple[str, int, list[str]]:
    """Remove the marker block and pre-marker harness hooks; keep other owners.

    Returns (new content, number removed, companion commands left for review).
    Without tomllib only the marker block is removed. The rewrite is checked
    against the parsed original and refused if it would change anything else.
    """
    removed = 1 if managed_block(content) is not None else 0
    cleaned, _ = _remove_managed_blocks(content)
    try:
        import tomllib
    except ImportError:
        return (cleaned.rstrip("\n") + "\n" if removed else content), removed, []
    owned, review = classify_unmarked(content)
    if owned:
        expected = _without(tomllib.loads(cleaned), owned)
        cleaned = _migrate_legacy(cleaned, lambda raw: _toml_basic_string(raw) in owned)
        try:
            actual = tomllib.loads(cleaned)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"refusing: rewrite would not parse ({exc})") from exc
        if actual != expected:
            raise ValueError("refusing: rewrite would change config beyond legacy harness hooks")
        removed += len(owned)
    if not removed:
        return content, 0, review
    return cleaned.rstrip("\n") + "\n", removed, review


def merge(content: str, block: str) -> str:
    content, had_markers = _remove_managed_blocks(content)
    if not had_markers:
        content = _migrate_legacy(content, _commands(block))
    content = content.rstrip("\n")
    managed = f"{BEGIN}\n{block.strip()}\n{END}\n"
    return (content + "\n\n" if content else "") + managed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    parser.add_argument("block", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    result = merge(args.config.read_text(), args.block.read_text())
    args.output.write_text(result)
    os.replace(args.output, args.config)


if __name__ == "__main__":
    main()
