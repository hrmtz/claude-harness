#!/usr/bin/env python3
"""Deploy the claude-harness plugin hooks as the canonical live artifact (gh #30).

plugin (SoT) -> live ~/.claude/:
  1. backup live settings.json + ~/.claude/hooks/ to ~/sanada_backup_persistent/,
     and copy the deployed-command record when it is a regular file.
  2. syntax-gate every plugin hook (bash -n / py_compile)
  3. copy all plugin hook files and the core portable helper -> ~/.claude/hooks/
  4. rebuild settings.json hooks = plugin hooks.json union (paths rewritten to
     $HOME/.claude/hooks/), replacing managed registrations under any matcher,
     removing the #648 hooks and preserving foreign entries and non-hooks keys.
     Record each command this sync deploys, with the manifest script it belongs
     to, in ~/.claude/state/harness-sync-deployed.json, not in settings.json.
     The next run drops that exact text only when the script is still declared
     and the text is a harness dispatcher, so a newer form is replaced instead
     of appended (#848). A hook removed from the manifest is no longer trusted.
     A missing or unreadable record drops nothing. Anything else stays.

Idempotent. --dry-run prints the plan without writing and names the
checkout path and commit it read. --source TREE with --dry-run reads
manifests from TREE and prints paths as they will be after the primary
checkout switches. --source without --dry-run is refused. Pairs with
check_hook_wiring_drift.py (run that after to confirm in-sync).
"""
import json, os, glob, subprocess, sys, shutil, datetime, shlex, tempfile, re
from functools import cache

HOME = os.path.expanduser("~")
LIVE_SETTINGS = f"{HOME}/.claude/settings.json"
LIVE_HOOKS = f"{HOME}/.claude/hooks"
RETIRED_CORE_HOOKS = {"check_early_check_timer.sh", "long_task_advisor.sh", "admission_reminder.sh"}
AGY_CHECK = 'test -z "${ANTIGRAVITY_CONVERSATION_ID:-}" && '
# Outside settings.json: Claude rejects or drops unknown keys, and other
# tools rewrite that file. This directory already holds harness state (#848).
DEPLOYED_PATH = f"{HOME}/.claude/state/harness-sync-deployed.json"
# Draft of #848 wrote this key. Remove it so a later sync does not leave it.
DEPLOYED_KEY = "harnessSyncDeployed"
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
# Set before any layout call. None means the primary checkout.
READ_REPO = None


def read_repo():
    """Checkout whose manifests are read. The primary unless --source."""
    if READ_REPO is not None:
        return READ_REPO
    return resolve_canonical_repo(INVOKED_REPO)


@cache
def canonical_plugins_root():
    """plugins/ directory stamped into settings. Always the primary checkout."""
    return f"{resolve_canonical_repo(INVOKED_REPO)}/plugins"


def tree_commit(repo):
    """Return (full sha, dirty) for the checkout whose manifests were read."""
    try:
        head = subprocess.run(
            ["git", "-C", repo, "rev-parse", "HEAD"],
            capture_output=True, text=True, check=False,
        )
        dirty = subprocess.run(
            ["git", "-C", repo, "status", "--porcelain"],
            capture_output=True, text=True, check=False,
        )
    except OSError as exc:
        raise RuntimeError(f"cannot run git: {exc}") from exc
    sha = head.stdout.strip()
    if head.returncode or not re.fullmatch(r"[0-9a-f]{40}", sha):
        detail = head.stderr.strip() or sha or "no commit"
        raise RuntimeError(f"cannot resolve commit for {repo}: {detail}")
    if dirty.returncode:
        raise RuntimeError(f"cannot read tree status for {repo}: {dirty.stderr.strip()}")
    return sha, bool(dirty.stdout.strip())


@cache
def plugin_layout():
    """Resolve the deploy source only when syncing, never on checker import."""
    root = f"{read_repo()}/plugins"
    plugins = sorted(
        os.path.basename(os.path.dirname(os.path.dirname(path)))
        for path in glob.glob(f"{root}/harness-*/hooks/hooks.json")
    )
    if not plugins:
        where = "source tree" if READ_REPO is not None else "canonical checkout"
        raise RuntimeError(f"no plugin hook manifests under {where}: {root}")
    return root, plugins


USAGE = """usage: sync_hooks_to_live.py [--dry-run] [--source TREE] [--ts YYYYmmdd_HHMMSS]

Deploy the plugin hooks as the canonical live artifact.

  --dry-run      print the plan and the tree it read, write nothing
  --source TREE  with --dry-run, read manifests from TREE. Paths in the
                 plan are the primary checkout after a switch. Refused
                 without --dry-run.
  --ts TS        backup directory timestamp (default: now)
  -h, --help     show this message and exit

This writes to ~/.claude/hooks/ and ~/.claude/settings.json, which every
session loads. Run check_hook_wiring_drift.py afterwards to confirm.
"""


def _parse_argv(argv):
    """Reject unknown flags instead of running the deploy anyway (gh #243).

    argv was previously read with membership tests, so `--help` matched
    nothing, fell through, and performed the live deploy. Two people hit that
    in one day; one of them wired an unmerged hook into every session.
    """
    dry, ts, source = False, None, None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            print(USAGE, end="")
            sys.exit(0)
        elif arg == "--dry-run":
            dry = True
        elif arg == "--source":
            # A flag-shaped value means the directory was omitted. Swallowing
            # it would drop the next flag: `--source --dry-run` would consume
            # --dry-run and could deploy for real.
            if i + 1 >= len(argv):
                print("error: --source requires a directory\n", file=sys.stderr)
                print(USAGE, end="", file=sys.stderr)
                sys.exit(2)
            value = argv[i + 1]
            if value.startswith("-") or not value.strip():
                print(f"error: --source requires a directory, got {value!r}\n", file=sys.stderr)
                print(USAGE, end="", file=sys.stderr)
                sys.exit(2)
            if source is not None:
                print("error: --source given twice\n", file=sys.stderr)
                print(USAGE, end="", file=sys.stderr)
                sys.exit(2)
            source = value
            i += 1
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
    if source is not None and not dry:
        print("error: --source requires --dry-run\n", file=sys.stderr)
        print(USAGE, end="", file=sys.stderr)
        sys.exit(2)
    return dry, ts or datetime.datetime.now().strftime("%Y%m%d_%H%M%S"), source


def gate(hook_files, dry=False):
    fail = []
    for f in hook_files:
        if f.endswith(".sh"):
            if subprocess.run(["bash", "-n", f], capture_output=True).returncode:
                fail.append(f)
            continue
        if dry:
            # py_compile writes a .pyc next to the source. A dry-run must not
            # dirty the tree it was asked only to read.
            with tempfile.TemporaryDirectory(prefix="sync-pycompile.") as stage:
                rc = subprocess.run(
                    ["python3", "-c",
                     "import py_compile, sys; py_compile.compile(sys.argv[1], cfile=sys.argv[2], doraise=True)",
                     f, os.path.join(stage, "check.pyc")],
                    capture_output=True,
                ).returncode
        else:
            rc = subprocess.run(["python3", "-m", "py_compile", f], capture_output=True).returncode
        if rc:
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
    read_root, plugins = plugin_layout()
    # Manifest text comes from the tree we were asked to read. Paths stamped
    # into the plan are the primary checkout, where they land after a switch.
    stamp_root = canonical_plugins_root()
    merged = {}
    commands = set()
    declared = set()
    rows = []
    scripts = {("harness-core", f"hooks/{name}") for name in RETIRED_CORE_HOOKS}
    for p in plugins:
        hj = f"{read_root}/{p}/hooks/hooks.json"
        if not os.path.exists(hj): continue
        for event, blocks in json.load(open(hj)).get("hooks", {}).items():
            for blk in blocks:
                nb = dict(blk, hooks=[])
                for h in blk.get("hooks", []):
                    entry = PLUGIN_ENTRY_RE.search(h["command"])
                    hook_id = None
                    if entry:
                        rel = entry[0].removeprefix("${CLAUDE_PLUGIN_ROOT}/")
                        scripts.add((p, rel))
                        hook_id = f"{p}/{rel}"
                    command = expand_command(h["command"], f"{stamp_root}/{p}")
                    if hook_id:
                        declared.add(hook_id)
                        rows.append((hook_id, command))
                    commands.add(command.removeprefix(AGY_CHECK))
                    # Settings synced before #615 hold the fallback without the bytecode switch.
                    commands.add(command.replace(NO_BYTECODE, "").removeprefix(AGY_CHECK))
                    nb["hooks"].append(dict(h, command=command))
                merged.setdefault(event, []).append(nb)
    return merged, commands, scripts, declared, rows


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


# Dispatcher path token. A user command that only borrows a script basename does not match.
_DISPATCHER_SHAPE = re.compile(r'(?:^|[/"\s])harness-hook(?:["\s]|$)')


def read_deployed(path=None):
    """(hook, text) rows. A missing or corrupt file is an empty record (#848).

    A bare list of strings is corrupt: that shape trusted any edited text.
    """
    try:
        with open(path or DEPLOYED_PATH, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return []
    if not isinstance(raw, list):
        return []
    rows = []
    for item in raw:
        if not isinstance(item, dict):
            return []
        text, hook = item.get("text"), item.get("hook")
        if (not isinstance(text, str) or text == ""
                or not isinstance(hook, str) or hook == ""
                or set(item) - {"text", "hook"}):
            return []
        rows.append((hook, text))
    return rows


def trusted_recorded(declared, path=None):
    """Recorded texts whose hook is still declared and whose text is a dispatcher.

    A declaration that disappeared is not trusted, so the live row stays for
    the drift check. A user command edited into the record has neither the
    harness-hook token nor the manifest script path, so it stays too.
    """
    texts = set()
    for hook, text in read_deployed(path):
        if hook not in declared:
            continue
        # Plain bin entrypoints have no harness-hook token. A hooks/ id inside a
        # comment is not that shape.
        if _DISPATCHER_SHAPE.search(text) or ("/bin/" in hook and hook in text):
            texts.add(text)
    return texts


def stage_deployed(rows, path=None):
    """Fsync the new record to a temp in its directory. Does not replace the live file."""
    path = path or DEPLOYED_PATH
    directory = os.path.dirname(path)
    created = not os.path.isdir(directory)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    if created:
        os.chmod(directory, 0o700)
    payload = json.dumps(
        [{"text": text, "hook": hook} for hook, text in sorted(set(rows))],
        indent=2,
    ) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".harness-sync-deployed.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        return tmp
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def commit_deployed(tmp, path=None):
    """Publish a staged record. A crash before this keeps the previous file."""
    path = path or DEPLOYED_PATH
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def build_settings(live=None):
    root = canonical_plugins_root()
    merged, commands, scripts, declared, rows = plugin_wiring()
    commands.update(retired_dispatchers())
    # A managed directory alone does not make a personal script ours (#496).
    bases = {os.path.realpath(root), os.path.realpath(f"{INVOKED_REPO}/plugins")}
    paths = {f"{base}/{plugin}/{entry}" for base in bases for plugin, entry in scripts}
    hooks_dir = os.path.realpath(LIVE_HOOKS)
    paths.update(f"{hooks_dir}/{os.path.basename(entry)}" for _, entry in scripts if entry.startswith("hooks/"))
    names = {os.path.basename(entry) for _, entry in scripts}
    remembered = set()

    def owned(hook):
        if not isinstance(hook, dict) or hook.get("type", "command") != "command":
            return False
        command = hook.get("command")
        if not isinstance(command, str):
            return False
        bare = command.removeprefix(AGY_CHECK)
        if bare in commands or command in remembered or bare in remembered:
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
    # Current manifest texts are already in `commands`, so a record that was
    # not published after settings.json was written does not append a second copy.
    remembered.update(trusted_recorded(declared))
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
    new = dict(live)
    new.pop(DEPLOYED_KEY, None)
    new["hooks"] = final
    # Exact texts written into hook entries, each tied to its manifest script.
    # Variants and retired strings stay in `commands` for this run, but recording
    # them would keep a removed script's name in the sidecar after it is gone.
    return new, sorted(set(final) - set(merged)), rows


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


def print_planned(merged):
    count = 0
    for event in sorted(merged):
        for block in merged[event]:
            for hook in block.get("hooks", []):
                command = hook.get("command")
                if isinstance(command, str):
                    count += 1
                    print(f"planned {event}: {command}")
    print(f"planned-commands: {count}")


def main():
    global READ_REPO
    dry, ts, source = _parse_argv(sys.argv[1:])
    if source is not None:
        READ_REPO = os.path.realpath(source)
        if not os.path.isdir(READ_REPO):
            print(f"error: --source is not a directory: {source}", file=sys.stderr)
            sys.exit(2)
    try:
        repo = read_repo()
        if dry:
            commit, dirty = tree_commit(repo)
            print(f"source-tree: {repo}")
            print(f"source-commit: {commit}")
            print(f"source-dirty: {int(dirty)}")
        # Resolve the stamp root before any later step so a bad checkout
        # exits here, with nothing written.
        canonical_plugins_root()
        root, plugins = plugin_layout()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    hook_files = [f for p in plugins for ext in ("sh", "py")
                  for f in glob.glob(f"{root}/{p}/hooks/*.{ext}")]
    hook_files.append(f"{root}/harness-core/lib/portable.sh")
    gate(hook_files, dry=dry)
    bk = f"{HOME}/sanada_backup_persistent/hooks_sync_{ts}"
    if not dry:
        try:
            os.makedirs(bk)
        except FileExistsError:
            bk = tempfile.mkdtemp(prefix=os.path.basename(bk) + "_", dir=os.path.dirname(bk))
        shutil.copy2(LIVE_SETTINGS, f"{bk}/settings.json")
        shutil.copytree(LIVE_HOOKS, f"{bk}/hooks", symlinks=True)
        if os.path.isfile(DEPLOYED_PATH) and not os.path.islink(DEPLOYED_PATH):
            shutil.copy2(DEPLOYED_PATH, f"{bk}/harness-sync-deployed.json")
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
    new, preserved, deployed = build_settings(live)
    if dry:
        # Manifest commands only. Foreign live commands stay out of stdout.
        print_planned(plugin_wiring()[0])
    if not dry:
        # Stage the record before settings.json. If publishing it fails after
        # the settings write, the next run still owns current manifest texts.
        try:
            staged = stage_deployed(deployed)
        except OSError as exc:
            print(f"error: cannot record deployed commands: {exc}", file=sys.stderr)
            sys.exit(1)
        result = render_settings(source, live, new)
        try:
            with open(LIVE_SETTINGS, "w", encoding="utf-8", newline="") as handle:
                handle.write(result)
        except OSError as exc:
            try:
                os.unlink(staged)
            except OSError:
                pass
            print(f"error: cannot write settings: {exc}", file=sys.stderr)
            sys.exit(1)
        try:
            commit_deployed(staged)
        except OSError as exc:
            try:
                os.unlink(staged)
            except OSError:
                pass
            print(f"error: cannot record deployed commands: {exc}", file=sys.stderr)
            sys.exit(1)
    print(f"{'would write' if dry else 'wrote'} settings.json  (preserved live-only events: {preserved})")
    print("done." + ("  run check_hook_wiring_drift.py to confirm." if not dry else ""))

if __name__ == "__main__":
    main()
