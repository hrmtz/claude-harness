#!/usr/bin/env python3
"""Deploy the claude-harness plugin hooks as the canonical live artifact (gh #30).

plugin (SoT) -> live ~/.claude/:
  1. backup live settings.json + ~/.claude/hooks/ to ~/sanada_backup_persistent/
  2. syntax-gate every plugin hook (bash -n / py_compile)
  3. copy all plugin hook files and the core portable helper -> ~/.claude/hooks/
  4. rebuild settings.json hooks = plugin hooks.json union (paths rewritten to
     $HOME/.claude/hooks/), replacing managed registrations under any matcher,
     removing the #648 hooks and preserving foreign entries and non-hooks keys.

Idempotent. --dry-run prints the plan without writing. Pairs with
check_hook_wiring_drift.py (run that after to confirm in-sync).
"""
import json, os, glob, subprocess, sys, shutil, datetime, shlex, tempfile, re
from functools import cache

HOME = os.path.expanduser("~")
LIVE_SETTINGS = f"{HOME}/.claude/settings.json"
LIVE_HOOKS = f"{HOME}/.claude/hooks"
RETIRED_CORE_HOOKS = {"check_early_check_timer.sh", "long_task_advisor.sh", "admission_reminder.sh"}
AGY_CHECK = 'test -z "${ANTIGRAVITY_CONVERSATION_ID:-}" && '
# The plugin fallback runs without writing bytecode into the plugin root (#615).
NO_BYTECODE = "env PYTHONDONTWRITEBYTECODE=1 "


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


PLUGIN_ENTRY_RE = re.compile(r"\$\{CLAUDE_PLUGIN_ROOT\}/(?:hooks|bin)/([A-Za-z0-9_.-]+)")
HOOK_SCRIPT_RE = re.compile(r"/([A-Za-z0-9_]+\.(?:sh|py))")
HOOK_ENTRYPOINT_RE = re.compile(
    r"/bin/([A-Za-z0-9][A-Za-z0-9_.-]*)(?=[\s\"';]|$)"
)


CHECKOUT_ENTRY_RE = re.compile(r"/plugins/harness-[^/]+/(?:bin|hooks)/([^/]+)$")
MANAGED_SHAPE_RE = re.compile(r"(?:^|/)(?:\.claude/hooks(?:/|$)|plugins/harness-)")


def checkout_entry(target):
    """Name the entry point if target sits in any harness checkout, even a deleted one."""
    match = CHECKOUT_ENTRY_RE.search(os.path.realpath(target)) if os.path.isabs(target) else None
    return match.group(1) if match else None


def hook_name(command):
    # Plugin dispatchers mention ~/.local/bin/harness-hook before the actual script.
    match = PLUGIN_ENTRY_RE.search(command) or HOOK_SCRIPT_RE.search(command) or HOOK_ENTRYPOINT_RE.search(command)
    return match.group(1) if match else None


def managed_path(target, plugins_root):
    if not os.path.isabs(target):
        return False
    # A retired link can point outside the managed directory, even through a directory alias.
    hooks = os.path.realpath(LIVE_HOOKS) + "/"
    parent = os.path.realpath(os.path.dirname(target)) + "/"
    if (os.path.normpath(target) + "/").startswith(os.path.normpath(LIVE_HOOKS) + "/") or parent.startswith(hooks):
        return True
    return (os.path.realpath(target) + "/").startswith((
        hooks,
        os.path.realpath(plugins_root) + "/harness-",
        os.path.realpath(f"{INVOKED_REPO}/plugins") + "/harness-",
    ))


def hook_argument(word, hook_names, plugins_root):
    # A wrapper may pass the script as a positional argument or as --file=PATH.
    path = re.sub(r"^[^/=]+=", "", word)
    if "${CLAUDE_PLUGIN_ROOT}" in path or os.path.basename(os.path.normpath(path)) in hook_names:
        return True
    prefix, _, rest = path.partition("/")
    if prefix in ("~", "$HOME", "${HOME}"):
        path = f"{HOME}/{rest}"
    if ("$" in path or path.startswith("~")) and MANAGED_SHAPE_RE.search(os.path.normpath(path)):
        return True  # Only the shell can expand this, so do not assume it is external.
    if os.path.isabs(path):
        return managed_path(path, plugins_root)
    return bool(re.match(r"(?:\.\./)*(?:\.claude/hooks(?:/|$)|plugins/harness-)", os.path.normpath(path)))


def script_target(command, hook_names=None, plugins_root=None):
    """Parse only [NAME=value ...] [bash|sh|python3] script [args ...]."""
    if any(mark in command for mark in ("\n", "\r", "`", "$(")):
        return None
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    assignments = []
    try:
        while True:
            start = lexer.instream.tell()
            target = lexer.get_token()
            if not target:
                return None
            if not re.match(r"[A-Za-z_][A-Za-z0-9_]*=", target):
                break
            assignments.append(target)
        if target in ("bash", "sh", "python3"):
            interpreter = target
            start = lexer.instream.tell()
            target = lexer.get_token()
            if interpreter == "python3" and not (target and "/" in target and target.endswith(".py")):
                return None
        elif "/" not in target or os.path.basename(target) in ("bash", "sh", "timeout", "env", "command", "exec"):
            return None
        args = list(lexer)
    except ValueError:
        return None
    if not target or target.startswith("-"):
        return None
    if any(re.fullmatch(r"[();<>|&]+", word) for word in (target, *args)):
        return None
    # shlex strips single quotes and escapes, so check the original script token too.
    raw = command[start:].lstrip()
    prefix, _, rest = target.partition("/")
    if "$" in target and (prefix not in ("$HOME", "${HOME}") or "$" in rest
                          or not raw.startswith((prefix, '"' + prefix))):
        return None
    if prefix == "~" and not raw.startswith("~"):
        return None
    if prefix in ("~", "$HOME", "${HOME}"):
        target = f"{HOME}/{rest}"
    elif not os.path.isabs(target):
        relative = os.path.normpath(target)
        if relative.startswith(".claude/hooks/"):
            target = os.path.join(HOME, relative)
    if args or assignments:
        if hook_names is None:
            _, _, scripts = plugin_wiring()
            hook_names = {os.path.basename(entry) for _, entry in scripts}
        root = plugins_root or plugin_layout()[0]
        # An assignment matters only when it hands a hook to some other program.
        words = args if managed_path(target, root) else args + assignments
        if any(hook_argument(word, hook_names, root) for word in words):
            return None
    return target


def plugin_wiring():
    root, plugins = plugin_layout()
    merged = {}
    commands = set()
    scripts = {("harness-core", f"hooks/{name}") for name in RETIRED_CORE_HOOKS}
    for p in plugins:
        hj = f"{root}/{p}/hooks/hooks.json"
        if not os.path.exists(hj): continue
        for event, blocks in json.load(open(hj)).get("hooks", {}).items():
            for blk in blocks:
                nb = dict(blk, hooks=[])
                for h in blk.get("hooks", []):
                    entry = PLUGIN_ENTRY_RE.search(h["command"])
                    if entry:
                        scripts.add((p, entry[0].removeprefix("${CLAUDE_PLUGIN_ROOT}/")))
                    command = expand_command(h["command"], f"{root}/{p}")
                    commands.add(command.removeprefix(AGY_CHECK))
                    # Settings synced before #615 hold the fallback without the bytecode switch.
                    commands.add(command.replace(NO_BYTECODE, "").removeprefix(AGY_CHECK))
                    nb["hooks"].append(dict(h, command=command))
                merged.setdefault(event, []).append(nb)
    return merged, commands, scripts


def retired_dispatchers():
    # Match the exact previous commands, without the optional AGY check.
    dispatcher = '"${HOME}/.local/bin/harness-hook"'
    for name in RETIRED_CORE_HOOKS:
        yield (f"test -x {dispatcher} && grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "
               f'{dispatcher} 2>/dev/null || exec bash "{LIVE_HOOKS}/{name}"; '
               f'exec {dispatcher} harness-core hooks/{name}')
    # Before #708 the three fabricated-turn registrations also swallowed status 2.
    name = "fabricated_user_turn_guard.py"
    yield (f"test -x {dispatcher} && grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "
           f'{dispatcher} 2>/dev/null || {{ python3 "{LIVE_HOOKS}/{name}" 2>/dev/null || exit 0; exit 0; }}; '
           f'{dispatcher} harness-core hooks/{name} 2>/dev/null || exit 0')


def build_settings(live=None):
    root, _ = plugin_layout()
    merged, commands, scripts = plugin_wiring()
    commands.update(retired_dispatchers())
    # A managed directory alone does not make a personal script ours (#496).
    bases = {os.path.realpath(root), os.path.realpath(f"{INVOKED_REPO}/plugins")}
    paths = {f"{base}/{plugin}/{entry}" for base in bases for plugin, entry in scripts}
    hooks_dir = os.path.realpath(LIVE_HOOKS)
    paths.update(f"{hooks_dir}/{os.path.basename(entry)}" for _, entry in scripts if entry.startswith("hooks/"))
    names = {os.path.basename(entry) for _, entry in scripts}

    def owned(hook):
        if not isinstance(hook, dict) or hook.get("type", "command") != "command":
            return False
        command = hook.get("command")
        if not isinstance(command, str):
            return False
        if command.removeprefix(AGY_CHECK) in commands:
            return True
        direct = re.fullmatch(r'(?:exec )?("[^"]+/harness-hook"|\S+/harness-hook) (\S+) (\S+)', command)
        if direct and (direct[2], direct[3]) in scripts:
            return script_target(direct[1], names, root) == f"{HOME}/.local/bin/harness-hook"
        target = script_target(command, names, root)
        if not target or not managed_path(target, root):
            return False
        # Resolve directory aliases even for a retired symlink pointing elsewhere.
        path = os.path.join(os.path.realpath(os.path.dirname(target)), os.path.basename(target))
        return path in paths or os.path.realpath(target) in paths

    if live is None:
        with open(LIVE_SETTINGS, encoding="utf-8") as source:
            live = json.load(source)
    final = {}
    for event, blocks in live.get("hooks", {}).items():
        external = []
        for block in blocks:
            hooks = block.get("hooks", [])
            kept = [h for h in hooks if not owned(h)]
            if len(kept) == len(hooks):
                external.append(block)
            elif kept:
                external.append(dict(block, hooks=kept))
        if external or not blocks or event in merged:
            final[event] = merged.get(event, []) + external
    for event, blocks in merged.items():
        final.setdefault(event, blocks)
    new = dict(live); new["hooks"] = final
    return new, sorted(set(final) - set(merged))


def block_spans(text, settings):
    """Locate hook blocks in already validated JSON, skipping strings and nested values intact."""
    decode = json.JSONDecoder().raw_decode
    separators = re.compile(r"[\s,:]*")

    def members(start):
        mapping = text[start] == "{"
        pos = start + 1
        while True:
            pos = separators.match(text, pos).end()
            if text[pos] in "]}":
                return
            key = None
            if mapping:
                key, pos = decode(text, pos)
                pos = separators.match(text, pos).end()
            _, end = decode(text, pos)
            yield key, (pos, end)
            pos = end

    if "hooks" in settings:
        root = dict(members(separators.match(text).end()))
        events = dict(members(root["hooks"][0]))
        for event, blocks in settings["hooks"].items():
            for block, (_, (start, end)) in zip(blocks, members(events[event][0])):
                yield id(block), start, end


def render_settings(source, live, new):
    # Only untouched blocks retain object identity, even if two blocks compare equal.
    original = {key: source[i:j] for key, i, j in block_spans(source, live)}
    rendered = json.dumps(new, indent=2)
    parts = []
    last = 0
    for key, start, end in block_spans(rendered, new):
        if key in original:
            parts.extend((rendered[last:start], original[key]))
            last = end
    parts.append(rendered[last:])
    result = "".join(parts)
    if json.dumps(json.loads(result), indent=2) != rendered:
        raise ValueError("refusing to write settings after a hook block changed during formatting")
    return result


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

    with open(LIVE_SETTINGS, encoding="utf-8", newline="") as handle:
        source = handle.read()
    live = json.loads(source)
    new, preserved = build_settings(live)
    if not dry:
        result = render_settings(source, live, new)
        with open(LIVE_SETTINGS, "w", encoding="utf-8", newline="") as handle:
            handle.write(result)
    print(f"{'would write' if dry else 'wrote'} settings.json  (preserved live-only events: {preserved})")
    print("done." + ("  run check_hook_wiring_drift.py to confirm." if not dry else ""))

if __name__ == "__main__":
    main()
