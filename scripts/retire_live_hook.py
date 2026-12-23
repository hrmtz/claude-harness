#!/usr/bin/env python3
"""Remove one retired hook registration from a live CLI config, or put it back (#497).

    retire_live_hook.py remove   --cli claude|kimi --hook <plugin>/hooks/<file> --rev <git rev> [--dry-run]
    retire_live_hook.py reinsert --backup <dir printed by remove> [--dry-run]
    retire_live_hook.py compare  OLD NEW [--expect-removed <file name>]...

`remove` rebuilds the exact entry that sync (Claude) or install-kimi-hooks.sh
(Kimi) wrote from the manifests at --rev, every attribute included. It changes
the file only when exactly one registration equals that entry, backs the file
up first into ~/sanada_backup_persistent/, re-checks the file's hash right
before the atomic rename, and then requires that the parsed file lost exactly
that one registration and nothing else. `reinsert` adds the recorded entry
back to the file as it is now and requires that it gained exactly that one
registration. Neither runs sync or an installer. `compare` reads two configs
(or two Codex plugin hooks.json) and lists the registrations that differ by
event and hook name, never the command text.

Exit: 0 done (or nothing to do), 1 refused with nothing changed, 2 usage or
input error.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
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
    return json.dumps(value, sort_keys=True)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git_show(repo: str, rev: str, path: str) -> str:
    result = subprocess.run(["git", "-C", repo, "show", f"{rev}:{path}"],
                            capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f"git show {rev}:{path}: {result.stderr.strip()}")
    return result.stdout


def default_file(cli: str) -> Path:
    if cli == "claude":
        return Path(sync.LIVE_SETTINGS)
    return Path(os.environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code") / "config.toml"


# ---- what was written -------------------------------------------------------

def claude_entries(repo: str, rev: str, hook: str) -> list[dict]:
    """Every (event, block attributes, hook entry) sync wrote for `hook` at rev."""
    plugin, _, rel = hook.partition("/")
    manifest = json.loads(git_show(repo, rev, f"plugins/{plugin}/hooks/hooks.json"))
    name = os.path.basename(rel)
    found = []
    for event, blocks in manifest.get("hooks", {}).items():
        for block in blocks:
            attrs = {k: v for k, v in block.items() if k != "hooks"}
            for entry in block.get("hooks", []):
                if sync.hook_name(entry["command"]) == name:
                    command = sync.expand_command(entry["command"], f"{repo}/plugins/{plugin}")
                    found.append({"event": event, "attrs": attrs, "hook": dict(entry, command=command)})
    return found


def kimi_entries(repo: str, rev: str, hook: str) -> list[dict]:
    """The [[hooks]] tables install-kimi-hooks.sh wrote for `hook` at rev."""
    overlay = json.loads(git_show(repo, rev, "plugins/cross_cli_hooks.json"))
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
        if render_kimi_hooks.owned_path(str(entry["command"])) != hook:
            continue
        entry = {k: v for k, v in entry.items() if v is not None}  # render_block omits a null matcher
        entry["command"] = str(entry["command"]).replace(prefix, f"{repo}/plugins/")
        found.append(entry)
    return found


# ---- registrations, for the before/after comparison -------------------------

def claude_parts(doc: dict) -> tuple[str, list[str]]:
    rest = {k: v for k, v in doc.items() if k != "hooks"}
    rest["hooks"] = sorted(doc.get("hooks", {}))  # event keys stay, even when emptied
    regs = [canon([event, {k: v for k, v in b.items() if k != "hooks"}, h])
            for event, blocks in doc.get("hooks", {}).items() for b in blocks for h in b.get("hooks", [])]
    return canon(rest), regs


def kimi_parts(doc: dict) -> tuple[str, list[str]]:
    return canon({k: v for k, v in doc.items() if k != "hooks"}), [canon(h) for h in doc.get("hooks", [])]


def require_one_changed(before, after, reg: str, removed: bool) -> None:
    """after equals before with exactly one occurrence of reg removed (or added)."""
    (rest_b, regs_b), (rest_a, regs_a) = before, after
    longer, shorter = (regs_b, regs_a) if removed else (regs_a, regs_b)
    if rest_b != rest_a or reg not in longer:
        raise Refused("something other than the one registration would change")
    trimmed = list(longer)
    trimmed.remove(reg)
    if trimmed != shorter:
        raise Refused("something other than the one registration would change")


# ---- files ------------------------------------------------------------------

def new_backup(path: Path, data: bytes, label: str) -> Path:
    root = Path.home() / "sanada_backup_persistent"
    root.mkdir(exist_ok=True)
    bk = Path(tempfile.mkdtemp(prefix=f"{label}_", dir=root))
    (bk / "original").write_bytes(data)
    if (bk / "original").read_bytes() != data:
        raise Refused(f"backup does not read back equal: {bk}")
    (bk / "path").write_text(f"{path}\n")
    (bk / "sha256").write_text(sha256(data) + "\n")
    return bk


def replace(path: Path, expected_sha: str, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp, path.stat().st_mode & 0o777)
        if sha256(path.read_bytes()) != expected_sha:
            raise Refused("the file changed while this ran; nothing changed")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def drift(repo: str, path: Path) -> str:
    result = subprocess.run([sys.executable, "-B", f"{repo}/scripts/check_hook_wiring_drift.py", "--live", str(path),
                             "--plugins", f"{repo}/plugins"], capture_output=True, text=True)
    return f"{result.stdout}{result.stderr}exit {result.returncode}\n"


# ---- Claude -----------------------------------------------------------------

def claude_remove(doc: dict, wanted: list[dict]) -> tuple[dict, dict]:
    hits = []
    for want in wanted:
        for bi, block in enumerate(doc.get("hooks", {}).get(want["event"], [])):
            attrs = {k: v for k, v in block.items() if k != "hooks"}
            for hi, hook in enumerate(block.get("hooks", [])):
                if canon(attrs) == canon(want["attrs"]) and canon(hook) == canon(want["hook"]):
                    hits.append(dict(want, block=bi, index=hi))
    same_command = sum(h.get("command") == w["hook"]["command"]
                       for w in wanted for b in doc.get("hooks", {}).get(w["event"], []) for h in b.get("hooks", []))
    print(f"entries with this command: {same_command}, equal to what sync wrote: {len(hits)}")
    if len(hits) != 1:
        raise Refused("not exactly one entry equals what sync wrote; nothing changed")
    hit = hits[0]
    new = copy.deepcopy(doc)
    blocks = new["hooks"][hit["event"]]
    del blocks[hit["block"]]["hooks"][hit["index"]]
    new["hooks"][hit["event"]] = [b for b in blocks if b.get("hooks")]
    return new, hit


def claude_reinsert(doc: dict, rec: dict) -> dict:
    new = copy.deepcopy(doc)
    blocks = new.setdefault("hooks", {}).setdefault(rec["event"], [])
    same = [i for i, b in enumerate(blocks) if canon({k: v for k, v in b.items() if k != "hooks"}) == canon(rec["attrs"])]
    if not same:
        blocks.append({**rec["attrs"], "hooks": [rec["hook"]]})
    else:
        target = rec["block"] if rec["block"] in same else same[0]
        hooks = blocks[target].setdefault("hooks", [])
        hooks.insert(min(rec["index"], len(hooks)), rec["hook"])
    return new


def claude_dump(doc: dict) -> bytes:
    return json.dumps(doc, indent=2).encode()  # the form sync writes


def claude_reg(rec: dict) -> str:
    return canon([rec["event"], rec["attrs"], rec["hook"]])


# ---- Kimi -------------------------------------------------------------------

def kimi_sections(text: str):
    """(start, end, index) of each [[hooks]] table inside the generated block."""
    begin, end = render_kimi_hooks._validate_markers(text)
    if begin is None:
        raise Refused("no harness-kimi marker block; nothing changed")
    headers = list(render_kimi_hooks.HOOK_HEADER.finditer(text))
    for index, match in enumerate(headers):
        if not begin < match.start() < end:
            continue
        nxt = render_kimi_hooks.TABLE_HEADER.search(text, match.end())
        stop = min(nxt.start() if nxt else len(text), end)
        yield match.start(), stop, index


def kimi_remove(text: str, wanted: list[dict]) -> tuple[str, dict]:
    hooks = tomllib.loads(text).get("hooks", [])
    keys = {canon(w) for w in wanted}
    equal = [i for i, h in enumerate(hooks) if canon(h) in keys]
    print(f"registrations equal to what the installer wrote: {len(equal)}")
    if len(equal) != 1:
        raise Refused("not exactly one registration equals what the installer wrote; nothing changed")
    for start, stop, index in kimi_sections(text):
        if index == equal[0]:
            # A key outside the section (e.g. below the end marker) fails the full comparison after.
            return text[:start] + text[stop:], {"section": text[start:stop], "hook": hooks[index]}
    raise Refused("that registration is outside the generated block; nothing changed")


def kimi_reinsert(text: str, rec: dict) -> str:
    _, end = render_kimi_hooks._validate_markers(text)
    if end is None:
        raise Refused("no harness-kimi marker block; nothing changed")
    section = rec["section"] if rec["section"].endswith("\n") else rec["section"] + "\n"
    return text[:end] + section + text[end:]


# ---- commands ---------------------------------------------------------------

def remove(args) -> None:
    repo = args.repo or sync.resolve_canonical_repo(sync.INVOKED_REPO)
    path = Path(os.path.realpath(args.file or default_file(args.cli)))
    data = path.read_bytes()
    label = f"hook_removal_{os.path.basename(args.hook)}_{args.cli}"
    if args.cli == "claude":
        wanted = claude_entries(repo, args.rev, args.hook)
        if not wanted:
            raise ValueError(f"{args.hook} is not registered at {args.rev}")
        before = json.loads(data)
        after, rec = claude_remove(before, wanted)
        out = claude_dump(after)
        require_one_changed(claude_parts(before), claude_parts(json.loads(out)), claude_reg(rec), removed=True)
    else:
        wanted = kimi_entries(repo, args.rev, args.hook)
        if not wanted:
            raise ValueError(f"{args.hook} is not in the Kimi overlay at {args.rev}")
        text = data.decode()
        new_text, rec = kimi_remove(text, wanted)
        out = new_text.encode()
        require_one_changed(kimi_parts(tomllib.loads(text)), kimi_parts(tomllib.loads(new_text)),
                            canon(rec["hook"]), removed=True)
    if args.dry_run:
        print("dry run: would remove 1 registration; nothing changed")
        return
    bk = new_backup(path, data, label)
    print(f"backup ok: {bk}")
    if args.cli == "claude":
        (bk / "drift.before").write_text(drift(repo, path))
    (bk / "entry.json").write_text(json.dumps({"cli": args.cli, "target": args.hook, "rev": args.rev, **rec}, indent=2))
    replace(path, sha256(data), out)
    print(f"removed 1 registration from {path}")
    if args.cli == "claude":
        (bk / "drift.after").write_text(drift(repo, path))
        diff = subprocess.run(["diff", str(bk / "drift.before"), str(bk / "drift.after")], capture_output=True, text=True)
        print("drift before -> after:\n" + (diff.stdout or "(no difference)\n"), end="")


def reinsert(args) -> None:
    bk = Path(args.backup)
    rec = json.loads((bk / "entry.json").read_text())
    path = Path((bk / "path").read_text().strip())
    data = path.read_bytes()
    if rec["cli"] == "claude":
        before = json.loads(data)
        reg = claude_reg(rec)
        if reg in claude_parts(before)[1]:
            print("already present; nothing changed")
            return
        out = claude_dump(claude_reinsert(before, rec))
        require_one_changed(claude_parts(before), claude_parts(json.loads(out)), reg, removed=False)
    else:
        text = data.decode()
        reg = canon(rec["hook"])
        if reg in kimi_parts(tomllib.loads(text))[1]:
            print("already present; nothing changed")
            return
        new_text = kimi_reinsert(text, rec)
        out = new_text.encode()
        require_one_changed(kimi_parts(tomllib.loads(text)), kimi_parts(tomllib.loads(new_text)), reg, removed=False)
    if args.dry_run:
        print("dry run: would add 1 registration; nothing changed")
        return
    own = new_backup(path, data, f"hook_reinsert_{os.path.basename(rec['target'])}_{rec['cli']}")
    print(f"backup ok: {own}")
    replace(path, sha256(data), out)
    print(f"reinserted 1 registration into {path}")


def compare(args) -> int:
    """Which registrations differ between two configs, by event and hook name only."""
    def parts(path: Path):
        text = path.read_text()
        if not text.lstrip().startswith("{"):
            doc = tomllib.loads(text)
            rest, regs = kimi_parts(doc)
            return rest, [(h["event"], sync.hook_name(h.get("command", "")) or "<unnamed>")
                          for h in map(json.loads, regs)]
        rest, regs = claude_parts(json.loads(text))
        return rest, [(e, sync.hook_name(h.get("command", "")) or "<unnamed>") for e, _, h in map(json.loads, regs)]
    (rest_old, old), (rest_new, new) = parts(Path(args.old)), parts(Path(args.new))
    removed, added = list(old), list(new)
    for reg in new:
        if reg in removed:
            removed.remove(reg)
            added.remove(reg)
    for label, regs in (("removed", removed), ("added", added)):
        print(f"{label}: {len(regs)}")
        for event, name in sorted(regs):
            print(f"  [{event}] {name}")
    print(f"other keys equal: {'yes' if rest_old == rest_new else 'no'}")
    ok = rest_old == rest_new and not added and sorted(n for _, n in removed) == sorted(args.expect_removed)
    print("ok: only the expected registrations were removed" if ok else "NOT OK")
    return 0 if ok else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    rm = sub.add_parser("remove")
    rm.add_argument("--cli", choices=("claude", "kimi"), required=True)
    rm.add_argument("--hook", required=True, help="e.g. harness-core/hooks/code_review_suggest.sh")
    rm.add_argument("--rev", required=True, help="a revision whose manifests still register the hook")
    rm.add_argument("--repo", help="checkout that sync or the installer ran from (default: canonical)")
    rm.add_argument("--file", help="config file (default: the CLI's live config)")
    rm.add_argument("--dry-run", action="store_true")
    ri = sub.add_parser("reinsert")
    ri.add_argument("--backup", required=True)
    ri.add_argument("--dry-run", action="store_true")
    cmp = sub.add_parser("compare", help="old and new config: JSON (Claude, Codex) or TOML (Kimi)")
    cmp.add_argument("old")
    cmp.add_argument("new")
    cmp.add_argument("--expect-removed", action="append", default=[], metavar="HOOK_FILE_NAME")
    args = parser.parse_args(argv)
    if args.cmd == "remove" and not re.fullmatch(r"harness-[a-z-]+/hooks/[A-Za-z0-9_.-]+", args.hook):
        parser.error("--hook must look like harness-core/hooks/<file>")
    try:
        if args.cmd == "compare":
            return compare(args)
        (remove if args.cmd == "remove" else reinsert)(args)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, RuntimeError, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
