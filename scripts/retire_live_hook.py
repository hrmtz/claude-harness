#!/usr/bin/env python3
"""Remove one retired hook registration from a live CLI config (#497).

    retire_live_hook.py --cli claude|kimi --hook <plugin>/hooks/<file> --rev <git rev> [--file PATH] [--dry-run]

It rebuilds the exact entry that sync (Claude) or install-kimi-hooks.sh (Kimi)
wrote from the manifests at --rev: event, the block's attributes (the matcher
key present or absent) and every attribute of the entry. It stops before any
write when the file is a symlink or not a plain file, holds a duplicate key or a
non-finite number, has not exactly one registration equal to that entry, or
(Claude) when the drift check cannot read the file before or after. Otherwise
it removes only that registration (and its block, only if that block becomes
empty), checks that the parsed result equals the original without it, copies
the original into ~/sanada_backup_persistent/, re-checks the file's content and
renames the new file into place. `removed.json` in the backup directory is
written only after the rename succeeded (with `section.toml` for Kimi); the
runbook puts the entry back by hand from them. Never runs sync or an installer.

Exit: 0 removed (or --dry-run ok), 1 refused with nothing changed, 2 usage or
input error with nothing changed, 3 removed but a later step failed.
"""
from __future__ import annotations

import argparse
import copy
import datetime
import difflib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import tomllib

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True  # no .pyc in the canonical checkout
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "lib"))
import render_kimi_hooks  # noqa: E402
import sync_hooks_to_live as sync  # noqa: E402


class Refused(Exception):
    """Nothing was changed."""


def canon(value) -> str:
    # JSON text, because Python equality conflates true/1 and false/0.
    return json.dumps(value, sort_keys=True, allow_nan=False)


def strict_json(text: str):
    def unique(pairs):
        if len({k for k, _ in pairs}) != len(pairs):
            raise Refused("duplicate key in JSON; nothing changed")
        return dict(pairs)

    def finite(token):
        value = float(token)
        if not math.isfinite(value):
            raise Refused(f"non-finite number {token} in JSON; nothing changed")
        return value

    def constant(token):
        raise Refused(f"non-JSON constant {token}; nothing changed")

    return json.loads(text, object_pairs_hook=unique, parse_float=finite, parse_constant=constant)


def git_show(repo: str, rev: str, path: str) -> str:
    result = subprocess.run(["git", "-C", repo, "show", f"{rev}:{path}"], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f"git show {rev}:{path}: {result.stderr.strip()}")
    return result.stdout


def read_plain(path: Path) -> bytes:
    """The file's bytes, refusing a symlink, a non-regular file and a hard-linked one."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise Refused(f"cannot open {path} as a plain file (symlinks are refused): {exc}") from exc
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Refused(f"{path} is not a regular file with one link; nothing changed")
        return handle.read()


# ---- the entry as it was written ----------------------------------------------

def claude_wanted(repo: str, rev: str, hook: str) -> list[dict]:
    plugin, _, rel = hook.partition("/")
    manifest = strict_json(git_show(repo, rev, f"plugins/{plugin}/hooks/hooks.json"))
    name = os.path.basename(rel)
    found = []
    for event, blocks in manifest.get("hooks", {}).items():
        for block in blocks:
            attrs = {k: v for k, v in block.items() if k != "hooks"}
            for entry in block.get("hooks", []):
                if sync.hook_name(entry["command"]) == name:
                    command = sync.expand_command(entry["command"], f"{repo}/plugins/{plugin}")
                    found.append({"event": event, "block_attributes": attrs, "hook": dict(entry, command=command)})
    return found


def kimi_wanted(repo: str, rev: str, hook: str) -> list[dict]:
    overlay = strict_json(git_show(repo, rev, "plugins/cross_cli_hooks.json"))
    with tempfile.TemporaryDirectory() as tmp:
        plugins = Path(tmp) / "plugins"
        for item in overlay["kimi"]["hooks"]:
            plugin = (item if isinstance(item, str) else item["path"]).split("/")[0]
            target = plugins / plugin / "hooks/hooks.json"
            if not target.exists():
                target.parent.mkdir(parents=True)
                target.write_text(git_show(repo, rev, f"plugins/{plugin}/hooks/hooks.json"))
        (plugins / "cross_cli_hooks.json").write_text(json.dumps(overlay))
        rendered = render_kimi_hooks.entries(plugins / "cross_cli_hooks.json", Path(tmp))
        prefix = f"{plugins}/"
    found = []
    for entry in rendered:
        if render_kimi_hooks.owned_path(str(entry["command"])) == hook:
            entry = {k: v for k, v in entry.items() if v is not None}  # render_block omits a null matcher
            entry["command"] = str(entry["command"]).replace(prefix, f"{repo}/plugins/")
            found.append(entry)
    return found


# ---- removal --------------------------------------------------------------------

def claude_remove(data: bytes, wanted: list[dict]) -> tuple[bytes, dict]:
    doc = strict_json(data.decode())
    hits = []
    for want in wanted:
        for bi, block in enumerate(doc.get("hooks", {}).get(want["event"], [])):
            attrs = {k: v for k, v in block.items() if k != "hooks"}
            if canon(attrs) != canon(want["block_attributes"]):
                continue
            for hi, hook in enumerate(block.get("hooks", [])):
                if canon(hook) == canon(want["hook"]):
                    hits.append(dict(want, block_index=bi, hook_index=hi))
    print(f"entries equal to what sync wrote: {len(hits)}")
    if len(hits) != 1:
        raise Refused("not exactly one entry equals what sync wrote; nothing changed")
    hit = hits[0]
    after = copy.deepcopy(doc)
    blocks = after["hooks"][hit["event"]]
    del blocks[hit["block_index"]]["hooks"][hit["hook_index"]]
    hit["block_removed"] = not blocks[hit["block_index"]]["hooks"]
    if hit["block_removed"]:
        del blocks[hit["block_index"]]  # only the block that held the entry
    out = json.dumps(after, indent=2, allow_nan=False).encode()  # the form sync writes
    if canon(strict_json(out.decode())) != canon(after):
        raise Refused("the new file does not read back equal; nothing changed")
    return out, hit


def kimi_remove(data: bytes, wanted: list[dict]) -> tuple[bytes, dict]:
    text = data.decode()
    doc = tomllib.loads(text)  # tomllib already refuses duplicate keys
    hooks = doc.get("hooks", [])
    keys = {canon(w) for w in wanted}
    equal = [i for i, h in enumerate(hooks) if canon(h) in keys]
    print(f"registrations equal to what the installer wrote: {len(equal)}")
    if len(equal) != 1:
        raise Refused("not exactly one registration equals what the installer wrote; nothing changed")
    begin, end = render_kimi_hooks._validate_markers(text)
    if begin is None:
        raise Refused("no harness-kimi marker block; nothing changed")
    for index, match in enumerate(render_kimi_hooks.HOOK_HEADER.finditer(text)):
        if index != equal[0]:
            continue
        if not begin < match.start() < end:
            raise Refused("that registration is outside the generated block; nothing changed")
        nxt = render_kimi_hooks.TABLE_HEADER.search(text, match.end())
        stop = min(nxt.start() if nxt else len(text), end)
        new_text = text[:match.start()] + text[stop:]
        expected = copy.deepcopy(doc)
        del expected["hooks"][index]
        # A key outside the section (e.g. below the end marker) makes this differ.
        if canon(tomllib.loads(new_text)) != canon(expected):
            raise Refused("more than that one registration would change; nothing changed")
        return new_text.encode(), {"hook": hooks[index], "section": text[match.start():stop]}
    raise Refused("cannot locate that registration's table; nothing changed")


def drift(repo: str, path: Path) -> str:
    result = subprocess.run([sys.executable, "-B", f"{repo}/scripts/check_hook_wiring_drift.py", "--live", str(path),
                             "--plugins", f"{repo}/plugins"], capture_output=True, text=True)
    if result.returncode not in (0, 1):
        raise Refused(f"the drift check cannot read {path} (exit {result.returncode}); nothing changed")
    return f"{result.stdout}exit {result.returncode}\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cli", choices=("claude", "kimi"), required=True)
    parser.add_argument("--hook", required=True, help="e.g. harness-core/hooks/code_review_suggest.sh")
    parser.add_argument("--rev", required=True, help="a revision whose manifests still register the hook")
    parser.add_argument("--repo", help="checkout that sync or the installer ran from (default: canonical)")
    parser.add_argument("--file", help="config file (default: the CLI's live config)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"harness-[a-z-]+/hooks/[A-Za-z0-9_.-]+", args.hook):
        parser.error("--hook must look like harness-core/hooks/<file>")
    try:
        repo = args.repo or sync.resolve_canonical_repo(sync.INVOKED_REPO)
        if args.file:
            path = Path(os.path.abspath(args.file))
        elif args.cli == "claude":
            path = Path(sync.LIVE_SETTINGS)
        else:
            path = Path(os.environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code") / "config.toml"
        data = read_plain(path)
        wanted = (claude_wanted if args.cli == "claude" else kimi_wanted)(repo, args.rev, args.hook)
        if not wanted:
            raise ValueError(f"{args.hook} is not registered for {args.cli} at {args.rev}")
        out, record = (claude_remove if args.cli == "claude" else kimi_remove)(data, wanted)
        diff = ""
        if args.cli == "claude":
            with tempfile.TemporaryDirectory() as tmp:
                candidate = Path(tmp) / "settings.json"
                candidate.write_bytes(out)
                before, after = drift(repo, path), drift(repo, candidate)
            diff = "".join(line for line in difflib.unified_diff(
                before.splitlines(keepends=True), after.splitlines(keepends=True), "before", "after", n=0))
            print("drift check, lines that change:\n" + (diff or "(none)\n"), end="")
        if args.dry_run:
            print("dry run: would remove 1 registration; nothing changed")
            return 0
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        root = Path.home() / "sanada_backup_persistent"
        root.mkdir(exist_ok=True)
        bk = Path(tempfile.mkdtemp(prefix=f"hook_removal_{args.cli}_{stamp}_", dir=root))
        (bk / "original").write_bytes(data)
        if (bk / "original").read_bytes() != data:
            raise Refused(f"backup does not read back equal ({bk}); nothing changed")
        print(f"backup of the original: {bk}/original")
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(out)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, os.stat(path, follow_symlinks=False).st_mode & 0o777)
            if read_plain(path) != data:
                raise Refused("the file changed while this ran; nothing changed")
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, RuntimeError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        print(f"error: {type(exc).__name__}: {exc}; nothing changed", file=sys.stderr)
        return 2
    print(f"removed 1 registration from {path}")
    try:
        record.update(cli=args.cli, target=args.hook, rev=args.rev, path=str(path),
                      sha256_before=hashlib.sha256(data).hexdigest(), sha256_after=hashlib.sha256(out).hexdigest())
        (bk / "removed.json").write_text(json.dumps(record, indent=2) + "\n")
        if "section" in record:
            (bk / "section.toml").write_text(record["section"])  # the Kimi table as it was, to paste back
        if diff:
            (bk / "drift.diff").write_text(diff)
    except OSError as exc:
        print(f"error after the removal (it is applied; the original is {bk}/original): {exc}", file=sys.stderr)
        return 3
    print(f"record: {bk}/removed.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
