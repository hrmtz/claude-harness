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
# A table or array-table header, optionally followed by a TOML comment. Keys
# are bare or quoted; a quoted key may hold brackets ("/tmp/[x]/config.toml").
_KEY = r"""(?:[A-Za-z0-9_-]+|"(?:[^"\\\n]|\\.)*"|'[^'\n]*')"""
_DOTTED = rf"\s*{_KEY}(?:\s*\.\s*{_KEY})*\s*"
HEADER = re.compile(rf"(?m)^\s*(\[\[{_DOTTED}\]\]|\[{_DOTTED}\])\s*(?:#.*)?$")
PARENT = re.compile(r"^\[\[hooks\.([^.\]]+)\]\]$")
CHILD = re.compile(r"^\[\[hooks\.([^.\]]+)\.hooks\]\]$")
# A one-line basic or literal string token, optionally followed by a TOML
# comment; _toml_string decodes it. A reformatter may turn "x" into 'x'.
_STRING = r"""("(?:[^"\\\n]|\\.)*"|'[^'\n]*')"""
COMMAND = re.compile(rf"^\s*command\s*=\s*{_STRING}\s*(?:#.*)?$", re.MULTILINE)
LEGACY_REGISTRATIONS_PATH = Path(__file__).with_name("codex_legacy_registrations.json")
# Anything that runs harness code but matches no known registration is reported.
HARNESS_LOOKING = re.compile(
    r"/plugins/harness-[a-z0-9-]+/hooks/|harness-hook|/scripts/hooks/codex_session_start\.sh"
)
MATCHER = re.compile(rf"^\s*matcher\s*=\s*{_STRING}\s*(?:#.*)?$", re.MULTILINE)


def _template_regex(command: str) -> re.Pattern[str]:
    pattern = re.escape(command)
    # The installer wrote resolved paths, so only literal path characters count:
    # `/opt/$CHECKOUT/...` or a quoted or substituted path is the user's own.
    # Any character the shell takes literally inside a word counts (`,` `=` `%`
    # `:` `^`, non-ASCII such as `/repos/開発`); whitespace, quotes, `$`, globs,
    # braces and other metacharacters do not.
    literal = r"/(?:[A-Za-z0-9._/@+~,=%:^-]|[^\x00-\x7f\s])+"
    pattern = pattern.replace(re.escape("${ROOT}"), literal)
    pattern = pattern.replace(re.escape("${HIPPOCAMPUS}"), f"(?P<hc>{literal})")
    return re.compile(f"^{pattern}$")


def _legacy_registrations() -> list[tuple[str, str, re.Pattern[str]]]:
    data = json.loads(LEGACY_REGISTRATIONS_PATH.read_text())
    return [(r["event"], r["matcher"], _template_regex(r["command"]))
            for r in data["registrations"]]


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
    return {_toml_string(match.group(1)) for match in COMMAND.finditer(block)}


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

    owned_commands is a set of exact commands, or a predicate called with
    (event, matcher, command) where matcher is "" when the parent has none.
    """
    if callable(owned_commands):
        owns = owned_commands
    else:
        owns = lambda _event, _matcher, command: command in owned_commands  # noqa: E731
    matcher_of: dict[int, str] = {}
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
            found = MATCHER.search(body)
            matcher_of[index] = _toml_string(found.group(1)) if found else ""
            continue
        child = CHILD.match(header)
        if not child:
            continue
        event = child.group(1)
        parent_index = current_parent.get(event)
        command = COMMAND.search(body)
        if command and owns(event, matcher_of.get(parent_index, ""), _toml_string(command.group(1))):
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


def classify_unmarked(content: str) -> tuple[set[tuple[str, str, str]], list[str]]:
    """Return (owned legacy (event, matcher, command)s, commands left for review).

    Only hooks outside the marker block are considered. A hook is owned only
    when its event, matcher and whole command match a registration the old
    installer wrote (codex_legacy_registrations.json); anything else that runs
    harness code stays in place and is reported. Hooks are read by parsing TOML
    (Python 3.11+), so table text inside a string is not a hook.
    """
    outside, _ = _remove_managed_blocks(content)
    try:
        tomllib = _tomllib()
    except ValueError:
        if HARNESS_LOOKING.search(outside):
            raise  # there may be unmarked legacy hooks we cannot read safely
        return set(), []
    known = _legacy_registrations()
    companion = _companion_root()
    home = os.environ.get("HOME", os.path.expanduser("~"))
    owned: set[tuple[str, str, str]] = set()
    review: list[str] = []
    seen: dict[str, int] = {}
    for event, matcher, command in _hook_entries(tomllib.loads(outside)):
        seen[event] = seen.get(event, 0) + 1
        key = (event, matcher or "", command)
        for known_event, known_matcher, regex in known:
            if (known_event, known_matcher) != key[:2]:
                continue
            match = regex.match(command)
            if not match:
                continue
            root = match.groupdict().get("hc")
            if root is None or root.replace("${HOME}", home).rstrip("/") == companion:
                owned.add(key)
                break
        else:
            if HARNESS_LOOKING.search(command):
                # Name the entry, not its command: arguments can carry secrets.
                where = f"hooks.{event} entry {seen[event]}"
                review.append(f"{where} (matcher {matcher!r})" if matcher else where)
    return owned, review


def _without(data: dict, owned: set[tuple[str, str, str]], keep_hooks_table: bool = False) -> dict:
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
            kept = [h for h in entries
                    if (event, group.get("matcher") or "", h.get("command")) not in owned]
            if entries and not kept:
                continue  # every child was ours: the parent table goes too
            group["hooks"] = kept
            kept_groups.append(group)
        if kept_groups or len(kept_groups) == len(groups):
            hooks[event] = kept_groups  # an event that was already empty stays
        else:
            del hooks[event]
    if "hooks" in result and not result["hooks"] and data.get("hooks") and not keep_hooks_table:
        del result["hooks"]  # removing our tables emptied an implicit [hooks]
    return result


def _tomllib():
    try:
        import tomllib
    except ImportError as exc:  # Python < 3.11
        raise ValueError(
            "needs Python 3.11+ (tomllib) to find legacy hooks outside the marker block"
        ) from exc
    return tomllib


def _toml_string(token: str) -> str | None:
    """Decode a one-line TOML string token ("basic" or 'literal'); None if invalid."""
    if token.startswith("'"):
        return token[1:-1]
    if "\\" not in token:
        return token[1:-1]
    try:
        return _tomllib().loads(f"v = {token}")["v"]
    except ValueError:  # no tomllib (Python 3.10), or not a valid string
        try:
            value = json.loads(token)  # TOML basic escapes are JSON's, plus \U and \e
        except ValueError:
            return None
        return value if isinstance(value, str) else None


def remove_legacy_hooks(content: str) -> tuple[str, int, list[str]]:
    """Remove the marker block and pre-marker harness hooks; keep other owners.

    Returns (new content, number removed, commands left for review). The
    rewrite is checked against the parsed original and refused (ValueError)
    if it would change anything beyond the legacy hooks.
    """
    removed = 1 if managed_block(content) is not None else 0
    cleaned, _ = _remove_managed_blocks(content)
    owned, review = classify_unmarked(content)  # without tomllib: raises only if needed
    if owned:
        tomllib = _tomllib()
        # An explicit `[hooks]` header survives the text rewrite even when empty.
        explicit = re.search(r"(?m)^\s*\[hooks\]\s*(?:#.*)?$", cleaned) is not None
        expected = _without(tomllib.loads(cleaned), owned, keep_hooks_table=explicit)
        cleaned = _migrate_legacy(
            cleaned,
            lambda event, matcher, command: (event, matcher, command) in owned,
        )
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
