#!/usr/bin/env python3
"""Deploy the claude-harness plugin hooks as the canonical live artifact (gh #30).

plugin (SoT) -> live ~/.claude/:
  1. backup live settings.json + ~/.claude/hooks/ to ~/sanada_backup_persistent/
  2. syntax-gate every plugin hook (bash -n / py_compile)
  3. copy all plugin hook files and the core portable helper -> ~/.claude/hooks/
  4. rebuild settings.json hooks = plugin hooks.json union (paths rewritten to
     $HOME/.claude/hooks/), preserving external hooks in shared events,
     live-only events (e.g. SessionEnd) and all non-hooks keys.

Idempotent. --dry-run prints the plan without writing. Pairs with
check_hook_wiring_drift.py (run that after to confirm in-sync).
"""
import json, os, glob, subprocess, sys, shutil, datetime, shlex, tempfile, re
from functools import cache

HOME = os.path.expanduser("~")
LIVE_SETTINGS = f"{HOME}/.claude/settings.json"
LIVE_HOOKS = f"{HOME}/.claude/hooks"


def resolve_canonical_repo(invoked_repo):
    """Return the durable primary checkout, never a disposable worktree."""
    try:
        result = subprocess.run(
            ["git", "-C", invoked_repo, "worktree", "list", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise RuntimeError(f"cannot run git: {exc}") from exc
    if result.returncode:
        raise RuntimeError(
            f"cannot list worktrees from {invoked_repo}: {result.stderr.strip()}"
        )
    first_block = result.stdout.split("\n\n", 1)[0].splitlines()
    if "bare" in first_block:
        raise RuntimeError(
            f"canonical checkout is bare; no durable primary worktree: {invoked_repo}"
        )
    first = next(
        (line.removeprefix("worktree ") for line in first_block
         if line.startswith("worktree ")),
        "",
    )
    canonical = os.path.realpath(first)
    if not first or not os.path.isdir(canonical):
        raise RuntimeError(f"cannot resolve canonical checkout from {invoked_repo}")
    return canonical


INVOKED_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@cache
def plugin_layout():
    """Resolve the deploy source only when syncing, never on checker import."""
    root = f"{resolve_canonical_repo(INVOKED_REPO)}/plugins"
    plugins = sorted(
        os.path.basename(os.path.dirname(os.path.dirname(path)))
        for path in glob.glob(f"{root}/harness-*/hooks/hooks.json")
    )
    if not plugins:
        raise RuntimeError(f"no plugin hook manifests under canonical checkout: {root}")
    return root, plugins


USAGE = """usage: sync_hooks_to_live.py [--dry-run] [--ts YYYYmmdd_HHMMSS]

Deploy the plugin hooks as the canonical live artifact.

  --dry-run   print the plan, write nothing
  --ts TS     backup directory timestamp (default: now)
  -h, --help  show this message and exit

This writes to ~/.claude/hooks/ and ~/.claude/settings.json, which every
session loads. Run check_hook_wiring_drift.py afterwards to confirm.
"""


def _parse_argv(argv):
    """Reject unknown flags instead of running the deploy anyway (gh #243).

    argv was previously read with membership tests, so `--help` matched
    nothing, fell through, and performed the live deploy. Two people hit that
    in one day; one of them wired an unmerged hook into every session.
    """
    known = {"--dry-run", "--ts"}
    dry, ts = False, None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            print(USAGE, end="")
            sys.exit(0)
        elif arg == "--dry-run":
            dry = True
        elif arg == "--ts":
            # A flag-shaped value means the timestamp was omitted. Swallowing
            # it would drop the *next* flag: `--ts --dry-run` consumed
            # --dry-run and deployed for real — the same defect this fix is
            # for, reintroduced one argument over.
            if i + 1 >= len(argv):
                print("error: --ts requires a value\n", file=sys.stderr)
                print(USAGE, end="", file=sys.stderr)
                sys.exit(2)
            value = argv[i + 1]
            if value.startswith("-") or not value.strip():
                print(f"error: --ts requires a timestamp, got {value!r}\n", file=sys.stderr)
                print(USAGE, end="", file=sys.stderr)
                sys.exit(2)
            ts = value
            i += 1
        else:
            print(f"error: unknown argument {arg!r}\n", file=sys.stderr)
            print(USAGE, end="", file=sys.stderr)
            sys.exit(2)
        i += 1
    return dry, ts or datetime.datetime.now().strftime("%Y%m%d_%H%M%S"), known


def gate(hook_files):
    fail = []
    for f in hook_files:
        check = ["bash", "-n"] if f.endswith(".sh") else ["python3", "-m", "py_compile"]
        if subprocess.run([*check, f], capture_output=True).returncode:
            fail.append(f)
    if fail:
        print("SYNTAX GATE FAILED:", fail); sys.exit(1)
    print("syntax gate: OK")


def expand_command(command, plugin_root):
    return command.replace("${CLAUDE_PLUGIN_ROOT}/hooks/", f"{LIVE_HOOKS}/").replace(
        "${CLAUDE_PLUGIN_ROOT}/", f"{plugin_root}/")


def script_target(command):
    """Parse only [NAME=value ...] [bash|sh] script [args ...]."""
    if any(mark in command for mark in ("\n", "\r", "`", "$(")):
        return None
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        return None
    if any(re.fullmatch(r"[();<>|&]+", word) for word in words):
        return None
    args = iter(words)
    target = next((w for w in args if not re.match(r"[A-Za-z_][A-Za-z0-9_]*=", w)), "")
    if target in ("bash", "sh"):
        target = next(args, "")
    elif "/" not in target or os.path.basename(target) in ("bash", "sh", "timeout", "env", "command", "exec"):
        return None
    if not target or target.startswith("-"):
        return None
    prefix, _, rest = target.partition("/")
    if prefix in ("~", "$HOME", "${HOME}"):
        return f"{HOME}/{rest}"
    if not os.path.isabs(target):
        relative = os.path.normpath(target)
        if relative.startswith(".claude/hooks/"):
            return os.path.join(HOME, relative)
    return target


def is_harness_command(command, plugin_commands):
    if not isinstance(command, str):
        return False
    if command in plugin_commands:
        return True
    target = script_target(command)
    if target is None:
        return False
    if "${CLAUDE_PLUGIN_ROOT}" in command:
        return True
    if not os.path.isabs(target):
        return False
    # A retired link can point outside the managed directory, even through a directory alias.
    hooks = os.path.realpath(LIVE_HOOKS) + "/"
    parent = os.path.realpath(os.path.dirname(target)) + "/"
    if os.path.normpath(target).startswith(os.path.normpath(LIVE_HOOKS) + "/") or parent.startswith(hooks):
        return True
    return os.path.realpath(target).startswith((
        hooks,
        os.path.realpath(plugin_layout()[0]) + "/harness-",
        os.path.realpath(f"{INVOKED_REPO}/plugins") + "/harness-",
    ))


def build_settings():
    root, plugins = plugin_layout()
    live = json.load(open(LIVE_SETTINGS))
    merged = {}
    plugin_commands = {}
    for p in plugins:
        hj = f"{root}/{p}/hooks/hooks.json"
        if not os.path.exists(hj): continue
        for event, blocks in json.load(open(hj)).get("hooks", {}).items():
            commands = plugin_commands.setdefault(event, set())
            for blk in blocks:
                nb = dict(blk, hooks=[])
                for h in blk.get("hooks", []):
                    command = expand_command(h["command"], f"{root}/{p}")
                    commands.add(command)
                    nb["hooks"].append(dict(h, command=command))
                merged.setdefault(event, []).append(nb)
    final = dict(live.get("hooks", {}))
    for event, blocks in merged.items():
        external = []
        for block in final.get(event, []):
            kept = [h for h in block.get("hooks", [])
                    if not is_harness_command(h.get("command"), plugin_commands[event])]
            if kept:
                external.append(dict(block, hooks=kept))
        final[event] = blocks + external
    new = dict(live); new["hooks"] = final
    return new, sorted(set(live.get("hooks", {})) - set(merged))


def main():
    dry, ts, _ = _parse_argv(sys.argv[1:])
    try:
        root, plugins = plugin_layout()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    hook_files = [f for p in plugins for ext in ("sh", "py")
                  for f in glob.glob(f"{root}/{p}/hooks/*.{ext}")]
    hook_files.append(f"{root}/harness-core/lib/portable.sh")
    gate(hook_files)
    bk = f"{HOME}/sanada_backup_persistent/hooks_sync_{ts}"
    if not dry:
        try:
            os.makedirs(bk)
        except FileExistsError:
            bk = tempfile.mkdtemp(prefix=os.path.basename(bk) + "_", dir=os.path.dirname(bk))
        shutil.copy2(LIVE_SETTINGS, f"{bk}/settings.json")
        shutil.copytree(LIVE_HOOKS, f"{bk}/hooks", symlinks=True)
    print(f"backup -> {bk}{' (dry-run, skipped)' if dry else ''}")

    for f in hook_files:
        dst = f"{LIVE_HOOKS}/{os.path.basename(f)}"
        # skip if src and dst are the same file (hardlink/symlink/identical path)
        if os.path.exists(dst) and os.path.samefile(f, dst): continue
        if dry: continue
        if os.path.islink(dst):
            # Replace the link itself, never write through it to a different or missing target.
            with tempfile.TemporaryDirectory(dir=LIVE_HOOKS) as stage:
                os.replace(shutil.copy2(f, stage), dst)
        else:
            shutil.copy2(f, dst)
    print(f"{'would copy' if dry else 'copied'} {len(hook_files)} hook files -> {LIVE_HOOKS}")

    new, preserved = build_settings()
    if not dry:
        json.dump(new, open(LIVE_SETTINGS, "w"), indent=2)
    print(f"{'would write' if dry else 'wrote'} settings.json  (preserved live-only events: {preserved})")
    print("done." + ("  run check_hook_wiring_drift.py to confirm." if not dry else ""))

if __name__ == "__main__":
    main()
