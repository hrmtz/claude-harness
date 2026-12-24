"""Resolve plugin and external hooks from cross_cli_hooks.json for one CLI.

Externals in the overlay carry NO machine-specific absolute paths. Instead they
reference portable tokens the installer expands at wire time:

  ${HARNESS_DIR}  -> the cloned claude-harness repo root (wherever it lives)
  ${HOME}         -> the installing user's home directory
  ${HIPPOCAMPUS_HOME} -> companion repo root, default $HOME/projects/hippocampus-mcp

An entry marked "optional": true is skipped when its target script is absent.
That is for cross-repo hooks (e.g. the companion hippocampus-mcp ghost-context
injector) which only exist on machines where that other project is installed —
a standalone claude-harness install silently ignores them instead of wiring a
dead path.

This module is the SINGLE SOURCE OF TRUTH for "the external set" shared by
install-grok-hooks.sh and scripts/check_cross_cli_hooks.sh
(the drift test). If each re-implemented the token expansion + optional filter,
those copies could disagree — and the drift test, which exists to catch exactly
that kind of divergence, would be diffing against its own hand-rolled variant.
"""
from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path


DISPATCHER = "harness-core/bin/harness-hook"
# Grok can prompt on the dispatcher's #651 ask. Keep other decisions and exit 2 intact.
GROK_SIZE_DENY = (
    '"$@" | LC_ALL=C sed '
    """'/so no guard checked it (#651)/s/^{"decision":"ask","reason":/{"decision":"deny","reason":/'"""
)


def plugin_hooks(overlay_path: Path, cli: str, harness_dir: Path) -> list[dict]:
    """Resolve selected plugin scripts by path and event before applying matcher overrides."""
    selected = json.loads(overlay_path.read_text(encoding="utf-8"))[cli]["hooks"]
    plugins_dir = harness_dir / "plugins"
    dispatcher = (plugins_dir / DISPATCHER).absolute()
    gated = set(dispatcher.with_name("harness-hook-gated").read_text(encoding="utf-8").splitlines())
    lookup: dict[str, dict[str, tuple]] = {}
    plugins = sorted(
        {
            (item if isinstance(item, str) else item["path"]).split("/")[0]
            for item in selected
        }
    )
    for plugin in plugins:
        hooks_json = json.loads(
            (plugins_dir / plugin / "hooks/hooks.json").read_text(
                encoding="utf-8"
            )
        )
        for event, blocks in hooks_json.get("hooks", {}).items():
            for block in blocks:
                matcher = block.get("matcher")
                for hook in block.get("hooks", []):
                    tail = hook["command"].rsplit(";", 1)[-1]
                    try:
                        tokens = shlex.split(tail)
                    except ValueError:
                        continue
                    hook_tokens = [
                        token
                        for token in tokens
                        if token.startswith("hooks/") or "/hooks/" in token
                    ]
                    if not hook_tokens:
                        continue
                    token = hook_tokens[0]
                    name = (
                        token.split("/hooks/", 1)[1]
                        if "/hooks/" in token
                        else token[len("hooks/") :]
                    )
                    lookup.setdefault(f"{plugin}/hooks/{name}", {})[event] = (
                        matcher, hook.get("timeout", 5)
                    )

    result = []
    for item in selected:
        entry = {"path": item} if isinstance(item, str) else item
        path = entry["path"]
        try:
            path_token = shlex.split(path)[0]
        except (ValueError, IndexError) as exc:
            raise ValueError(f"invalid hook path in {cli} overlay: {path}") from exc
        events = lookup.get(path_token, {})
        event = entry.get("event")
        if not events:
            raise ValueError(f"{path}: not registered in its plugin hooks.json")
        if event is None and len(events) == 1:
            event = next(iter(events))
        if event not in events:
            raise ValueError(f"{path}: expected a registered event in {cli} overlay, got {event!r}")
        matcher, timeout = events[event]
        if event == "PreToolUse" and path_token in gated:
            # A checkout can lose the executable bit on the dispatcher.
            argv = ["bash", str(dispatcher), *path_token.split("/", 1)]
            if cli == "grok":
                argv = ["bash", "-o", "pipefail", "-c", GROK_SIZE_DENY, "--", *argv]
            command = shlex.join(argv) + path[len(path_token):]
        else:
            runner = "python3" if path_token.endswith(".py") else "bash"
            command = f"{runner} {plugins_dir}/{path}"
        if entry.get("matcher") is not None:
            matcher = entry["matcher"]
        result.append({"event": event, "matcher": matcher,
                       "command": command, "timeout": timeout})
    return result


def _expand(cmd: str, harness_dir: str) -> str:
    home = os.environ.get("HOME", os.path.expanduser("~"))
    hippocampus_home = os.environ.get("HIPPOCAMPUS_HOME", f"{home}/projects/hippocampus-mcp")
    return (cmd.replace("${HARNESS_DIR}", harness_dir)
               .replace("$HARNESS_DIR", harness_dir)
               .replace("${HIPPOCAMPUS_HOME}", hippocampus_home)
               .replace("$HIPPOCAMPUS_HOME", hippocampus_home)
               .replace("${HOME}", home)
               .replace("$HOME", home))


def _target_script(cmd: str):
    """Best-effort path of the script an external runs, for existence checks:
    the first argument after a leading interpreter, else the first token."""
    try:
        parts = shlex.split(cmd)
    except ValueError:
        return None
    if not parts:
        return None
    if parts[0] in ("bash", "sh", "python3", "python") and len(parts) > 1:
        return parts[1]
    return parts[0]


def resolve(
    overlay_path: str,
    cli: str,
    harness_dir: str,
    enabled_native_hooks: set[str] | frozenset[str] = frozenset(),
) -> list:
    """External hooks for `cli` with tokens expanded and optional-absent entries
    dropped. Each item: {event, matcher, command, timeout}. Order preserved."""
    section = json.loads(Path(overlay_path).read_text(encoding="utf-8")).get(cli, {})
    out = []
    for ext in section.get("external", []):
        if ext.get("unless_native_hook") in enabled_native_hooks:
            continue
        cmd = _expand(ext["command"], harness_dir)
        if ext.get("optional"):
            tgt = _target_script(cmd)
            if tgt and not os.path.exists(tgt):
                continue
        out.append({
            "event": ext["event"],
            "matcher": ext.get("matcher"),
            "command": cmd,
            "timeout": ext.get("timeout", 10),
        })
    return out


if __name__ == "__main__":
    # CLI: cross_cli_externals.py <overlay> <cli> <harness_dir>
    # Compare events too. Two copies on success do not cover failures (#556).
    overlay_arg, cli_arg, hd_arg = sys.argv[1], sys.argv[2], sys.argv[3]
    plugins = plugin_hooks(Path(overlay_arg), cli_arg, Path(hd_arg))
    for entry in plugins + resolve(overlay_arg, cli_arg, hd_arg):
        print(entry["command"], entry["event"], sep="\t")
