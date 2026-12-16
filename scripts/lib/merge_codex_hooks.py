#!/usr/bin/env python3
"""Merge the claude-harness Codex hook block without deleting other owners."""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path


BEGIN = "# BEGIN claude-harness managed hooks"
END = "# END claude-harness managed hooks"
HEADER = re.compile(r"(?m)^\s*(\[\[?[^\n]+\]\]?)\s*$")
PARENT = re.compile(r"^\[\[hooks\.([^.\]]+)\]\]$")
CHILD = re.compile(r"^\[\[hooks\.([^.\]]+)\.hooks\]\]$")
COMMAND = re.compile(r'^\s*command\s*=\s*"(.*)"\s*$', re.MULTILINE)
# Commands only claude-harness installers ever wrote into config.toml: a hook
# script under plugins/harness-*/hooks/ (direct, or through the harness-hook
# dispatcher), or the hippocampus companion adapter it wired at the default
# path. Native plugins never write config.toml, so any match there is legacy.
HARNESS_COMMAND = re.compile(
    r"/plugins/harness-[a-z0-9-]+/hooks/[A-Za-z0-9_.-]+"
    r'|harness-hook(?:\\")?\s+harness-[a-z0-9-]+\s+hooks/'
    r"|/hippocampus-mcp/scripts/hooks/codex_session_start\.sh"
)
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


def is_harness_command(command: str) -> bool:
    return bool(HARNESS_COMMAND.search(command))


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


def unmarked_harness_commands(content: str) -> list[str]:
    """Harness commands outside any marker block: pre-marker installer output."""
    outside, _ = _remove_managed_blocks(content)
    return [c for c in COMMAND.findall(outside) if is_harness_command(c)]


def remove_legacy_hooks(content: str) -> tuple[str, int]:
    """Remove the marker block and pre-marker harness hooks; keep other owners."""
    count = 1 if managed_block(content) is not None else 0
    count += len(unmarked_harness_commands(content))
    if not count:
        return content, 0
    cleaned, _ = _remove_managed_blocks(content)
    cleaned = _migrate_legacy(cleaned, is_harness_command)
    return cleaned.rstrip("\n") + "\n", count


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
