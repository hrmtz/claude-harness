#!/usr/bin/env python3
"""Detect drift between installed agy plugin hooks and this checkout (gh #407).

agy runs hooks from the copy that `agy plugin install` writes, so an updated
checkout has no effect there until the plugin is installed again. This only
reports. A plugin that is not installed is skipped silently.

Exit 0 in sync or not installed, 1 drift, 2 checker error.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INSTALLED = Path.home() / ".gemini" / "config" / "plugins"
PLUGINS = ("harness-core", "harness-rails")


def hook_tree(root: Path) -> dict[str, bytes]:
    # agy converts hooks/hooks.json into its own manifest and drops the original.
    # ponytail: a manifest-only change is not seen; compare the converted
    # manifest too if agy ever documents its mapping.
    return {
        name: path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
        and "__pycache__" not in path.parts
        and (name := path.relative_to(root).as_posix()) != "hooks.json"
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", type=Path, default=DEFAULT_INSTALLED)
    parser.add_argument("--plugins", type=Path, default=ROOT / "plugins")
    args = parser.parse_args(argv)
    drifted = False
    try:
        for plugin in PLUGINS:
            copy = args.installed / plugin
            if not copy.is_dir():
                continue
            source = hook_tree(args.plugins / plugin / "hooks")
            if not source:
                raise ValueError(f"no hooks for {plugin} under {args.plugins}")
            installed = hook_tree(copy / "hooks")
            # A native manifest (.antigravity-plugin) is installed as is, so it can be
            # compared; this also reports a copy still converted from hooks/hooks.json.
            native = args.plugins / plugin / "hooks.json"
            if native.is_file():
                source["/hooks.json"] = native.read_bytes()
                if (copy / "hooks.json").is_file():
                    installed["/hooks.json"] = (copy / "hooks.json").read_bytes()
            changes = [
                (name, "missing" if name not in installed
                 else "removed from checkout" if name not in source else "differs")
                for name in sorted(source.keys() | installed.keys())
                if source.get(name) != installed.get(name)
            ]
            if not changes:
                print(f"agy {plugin}: IN SYNC")
                continue
            drifted = True
            print(f"agy {plugin}: DRIFT")
            for name, reason in changes:
                print(f"  {name} ({reason})")
            print(f'  fix: agy plugin install "{args.plugins / plugin}"')
    except (OSError, ValueError) as exc:
        print(f"AGY PLUGIN CHECK ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return int(drifted)


if __name__ == "__main__":
    raise SystemExit(main())
