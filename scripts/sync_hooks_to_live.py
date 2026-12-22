#!/usr/bin/env python3
"""Deploy the claude-harness plugin hooks as the canonical live artifact (gh #30).

plugin (SoT) -> live ~/.claude/:
  1. backup live settings.json + ~/.claude/hooks/ to ~/sanada_backup_persistent/
  2. syntax-gate every plugin hook (bash -n / py_compile)
  3. copy all plugin hook files and the core portable helper -> ~/.claude/hooks/
  4. rebuild settings.json hooks = plugin hooks.json union (paths rewritten to
     $HOME/.claude/hooks/), preserving external hooks in shared events,
     live-only events (e.g. SessionEnd) and all non-hooks keys.
  5. record the deployed registrations in ~/.claude/harness-hooks-deployed.json

A registration is (event, matcher, exact command) with a count. Sync removes
a live one only when the deployment record or the --previous manifest declares
that triple, and no more copies of it than that count: what an earlier sync
deployed, never what the current manifest newly declares. Everything else is
external and kept. Without a record or --previous, sync refuses while any live
registration looks like a harness hook; a host with none is a new install.
The settings and the record are replaced together: if a write fails, the
hooks, the settings and the record are put back. Settings are read again just
before the write, so a change made while sync runs is kept. Both modes print
the difference per registration; arguments of external commands are masked.

Idempotent. --dry-run prints the plan without writing. Pairs with
check_hook_wiring_drift.py (run that after to confirm in-sync).
"""
import json, os, glob, subprocess, sys, shutil, datetime, shlex, tempfile, re
from collections import Counter
from functools import cache
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import hook_wiring_state  # noqa: E402

HOME = os.path.expanduser("~")
LIVE_SETTINGS = f"{HOME}/.claude/settings.json"
LIVE_HOOKS = f"{HOME}/.claude/hooks"
RECORD = f"{HOME}/.claude/{hook_wiring_state.RECORD_NAME}"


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


USAGE = """usage: sync_hooks_to_live.py [--dry-run] [--ts YYYYmmdd_HHMMSS] [--previous REV]

Deploy the plugin hooks as the canonical live artifact.

  --dry-run        print the plan, write nothing
  --ts TS          backup directory timestamp (default: now)
  --previous REV   git revision whose manifests were deployed last; needed
                   once, while no deployment record exists yet
  -h, --help       show this message and exit

This writes to ~/.claude/hooks/ and ~/.claude/settings.json, which every
session loads. Run check_hook_wiring_drift.py afterwards to confirm.
"""


def _parse_argv(argv):
    """Reject unknown flags instead of running the deploy anyway (gh #243).

    argv was previously read with membership tests, so `--help` matched
    nothing, fell through, and performed the live deploy. Two people hit that
    in one day; one of them wired an unmerged hook into every session.
    """
    dry, ts, previous = False, None, None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            print(USAGE, end="")
            sys.exit(0)
        elif arg == "--dry-run":
            dry = True
        elif arg in ("--ts", "--previous"):
            # A flag-shaped value means the value was omitted. Swallowing
            # it would drop the *next* flag: `--ts --dry-run` consumed
            # --dry-run and deployed for real — the same defect this fix is
            # for, reintroduced one argument over.
            if i + 1 >= len(argv):
                print(f"error: {arg} requires a value\n", file=sys.stderr)
                print(USAGE, end="", file=sys.stderr)
                sys.exit(2)
            value = argv[i + 1]
            if value.startswith("-") or not value.strip():
                print(f"error: {arg} requires a value, got {value!r}\n", file=sys.stderr)
                print(USAGE, end="", file=sys.stderr)
                sys.exit(2)
            if arg == "--ts":
                ts = value
            else:
                previous = value
            i += 1
        else:
            print(f"error: unknown argument {arg!r}\n", file=sys.stderr)
            print(USAGE, end="", file=sys.stderr)
            sys.exit(2)
        i += 1
    return dry, ts or datetime.datetime.now().strftime("%Y%m%d_%H%M%S"), previous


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
    """Parse only [NAME=value ...] [bash|sh] script [args ...]."""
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
        if target in ("bash", "sh"):
            start = lexer.instream.tell()
            target = lexer.get_token()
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
            _, _, hook_names = plugin_wiring()
        root = plugins_root or plugin_layout()[0]
        # An assignment matters only when it hands a hook to some other program.
        words = args if managed_path(target, root) else args + assignments
        if any(hook_argument(word, hook_names, root) for word in words):
            return None
    return target


def is_harness_command(command, plugin_commands, hook_names=None):
    # Exact manifest commands are matched as whole triples in build_settings.
    if not isinstance(command, str):
        return False
    target = script_target(command, hook_names)
    if target is None:
        return False
    if managed_path(target, plugin_layout()[0]):
        return True
    # Another clone's copy of an entry point declared here would run beside ours.
    entry = checkout_entry(target)
    return entry is not None and entry in plugin_commands.values()


def manifest_wiring(read, root, plugins):
    """Expanded hooks, command names per event and hook names of the given manifests."""
    merged = {}
    plugin_commands = {}
    hook_names = set()
    for p in plugins:
        text = read(p)
        if text is None: continue
        for event, blocks in json.loads(text).get("hooks", {}).items():
            commands = plugin_commands.setdefault(event, {})
            for blk in blocks:
                nb = dict(blk, hooks=[])
                for h in blk.get("hooks", []):
                    name = hook_name(h["command"])
                    if name:
                        hook_names.add(name)
                    command = expand_command(h["command"], f"{root}/{p}")
                    commands[command] = name
                    nb["hooks"].append(dict(h, command=command))
                merged.setdefault(event, []).append(nb)
    return merged, plugin_commands, hook_names


def plugin_wiring():
    root, plugins = plugin_layout()

    def read(p):
        hj = f"{root}/{p}/hooks/hooks.json"
        return open(hj).read() if os.path.exists(hj) else None
    return manifest_wiring(read, root, plugins)


def registrations(hooks):
    """Count each (event, matcher, command); an absent matcher equals the empty one."""
    return hook_wiring_state._blocks(hooks)


def previous_registrations(rev):
    """The registrations that the manifests at git revision rev would deploy."""
    root = plugin_layout()[0]
    repo = os.path.dirname(root)

    def git(*args):
        result = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
        return result.stdout
    git("rev-parse", "--verify", f"{rev}^{{commit}}")
    paths = git("ls-tree", "--name-only", f"{rev}", "plugins/").split()
    plugins = sorted(os.path.basename(p) for p in paths if os.path.basename(p).startswith("harness-"))
    if not plugins:
        raise RuntimeError(f"no plugins at revision {rev}")

    def read(p):
        try:
            return git("show", f"{rev}:plugins/{p}/hooks/hooks.json")
        except RuntimeError:
            return None
    return registrations(manifest_wiring(read, root, plugins)[0])


def read_record():
    """The registrations the last sync deployed, or None before the first record."""
    if not os.path.lexists(RECORD):
        return None
    try:
        return hook_wiring_state.registrations(hook_wiring_state.RECORD_NAME, Path(RECORD))
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise RuntimeError(f"deployment record {RECORD} is unreadable ({type(exc).__name__}); "
                           "restore it with scripts/lib/hook_wiring_state.py") from exc


def write_record(deployed):
    rows = [[*key, count] for key, count in sorted(deployed.items())]
    fd, tmp = tempfile.mkstemp(prefix=".harness-hooks-deployed_", dir=os.path.dirname(RECORD))
    with os.fdopen(fd, "w") as f:
        json.dump({"version": 1, "registrations": rows}, f, indent=2)
        f.write("\n")
    hook_wiring_state.check_target(RECORD)
    os.replace(tmp, RECORD)


SHELLS = {"bash", "sh", "/bin/bash", "/bin/sh", "/usr/bin/bash", "/usr/bin/sh"}
HARNESS_SHAPE_RE = re.compile(r"HARNESS_HOOK_DISPATCHER_ID|harness-hook|\.claude/hooks/|plugins/harness-")


def exec_word(command):
    """The word a command executes and the number of words after it, or None.

    Only known positions count: after leading NAME=value words, after nohup,
    exec or command with no option, and the script of a plain bash or sh.
    Anything else is the program itself, whose arguments stay unnamed.
    """
    if not isinstance(command, str):
        return None  # shlex.split(None) reads standard input before Python 3.12
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    while words and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words = words[1:]
    while len(words) > 1 and words[0] in ("nohup", "exec", "command") and not words[1].startswith("-"):
        words = words[1:]
    # Only the shells themselves, never a program of another name that happens to end in sh.
    if (len(words) > 1 and words[0] in SHELLS
            and re.fullmatch(r"[\w$~{}./-]+", words[1]) and not words[1].startswith("-")):
        words = words[1:]
    return (words[0], len(words) - 1) if words else None


def masked(command):
    """Name an external command without any of its arguments (they can hold secrets)."""
    found = exec_word(command)
    if found is None:
        return "<unparsed command>"
    name, rest = os.path.basename(found[0]), found[1]
    return f"{name} [{rest} argument{'s' if rest != 1 else ''} masked]" if rest else name


def unproven(live_hooks, deployed, plugin_commands, hook_names):
    """Live registrations that look like harness hooks, declared now or not."""
    return Counter({
        key: n for key, n in registrations(live_hooks).items()
        if key in deployed or hook_name(key[2]) in hook_names or HARNESS_SHAPE_RE.search(key[2])
        or is_harness_command(key[2], plugin_commands.get(key[0], {}), hook_names)
    })


def read_settings():
    """The live settings as bytes and as an object with a hooks mapping."""
    raw = open(LIVE_SETTINGS, "rb").read()
    live = json.loads(raw)
    if not isinstance(live, dict) or not isinstance(live.get("hooks", {}), dict):
        raise ValueError(f"{LIVE_SETTINGS} has no hooks object")
    return raw, live


def build_settings(previous=None, record=None, live=None):
    """Return the new settings, the live-only events, the change list and the deployed registrations."""
    merged, plugin_commands, hook_names = plugin_wiring()
    if live is None:
        live = read_settings()[1]
    deployed = registrations(merged)
    if previous is None and record is None:
        doubtful = unproven(live.get("hooks", {}), deployed, plugin_commands, hook_names)
        if doubtful:
            raise Unproven(doubtful)
    # Provably written by an earlier sync: recorded, or in --previous, as many times
    # as that says. A new declaration proves nothing about a registration already live.
    owned = (record or Counter()) | (previous or Counter())
    budget = owned.copy()
    final = {}
    kept = Counter()
    for event, blocks in live.get("hooks", {}).items():
        external = []
        for block in blocks:
            hooks = []
            for h in block.get("hooks", []):
                key = (event, block.get("matcher") or "", h.get("command"))
                if not isinstance(key[2], str):
                    hooks.append(h)  # a prompt hook or other non-command entry: never ours
                    continue
                if budget[key] > 0:
                    budget[key] -= 1
                    continue
                hooks.append(h)
                kept[key] += 1
            if hooks:
                external.append(dict(block, hooks=hooks))
        # An emptied event keeps its key, so a later re-add lands in the same place.
        final[event] = merged.get(event, []) + external
    for event, blocks in merged.items():
        final.setdefault(event, blocks)
    new = dict(live); new["hooks"] = final
    before, after = registrations(live.get("hooks", {})), registrations(final)
    changes = []
    for sign, diff in (("+", after - before), ("-", before - after), ("=", kept)):
        for (event, matcher, command), count in sorted(diff.items(), key=lambda kv: kv[0][:2]):
            text = command if sign != "=" and ((event, matcher, command) in owned or (event, matcher, command) in deployed) else masked(command)
            label = "external " if sign == "=" else ""
            changes.append(f"  {sign} {label}[{event}] matcher={matcher!r} {text}" + (f" (x{count})" if count > 1 else ""))
    return new, sorted(set(live.get("hooks", {})) - set(merged)), changes, deployed


class Unproven(Exception):
    pass


def copy_hooks(hook_files):
    for f in hook_files:
        dst = f"{LIVE_HOOKS}/{os.path.basename(f)}"
        # skip if src and dst are the same file (hardlink/symlink/identical path)
        if os.path.exists(dst) and os.path.samefile(f, dst): continue
        hook_wiring_state.check_target(dst)
        if os.path.islink(dst):
            # Replace the link itself, never write through it to a different or missing target.
            with tempfile.TemporaryDirectory(dir=LIVE_HOOKS) as stage:
                os.replace(shutil.copy2(f, stage), dst)
        else:
            shutil.copy2(f, dst)


def roll_back(bk, replaced):
    """Put the hooks and the record back from the backup, and the settings as last read."""
    state = hook_wiring_state.read_state(bk)
    hook_wiring_state._put(bk, {name: state[name] for name in ("hooks", hook_wiring_state.RECORD_NAME)})
    if replaced is not None:  # the bytes read just before the replace, with any change made meanwhile
        target = os.path.realpath(LIVE_SETTINGS)
        fd, tmp = tempfile.mkstemp(prefix=".settings_", dir=os.path.dirname(target))
        with os.fdopen(fd, "wb") as f:
            f.write(replaced)
        hook_wiring_state.check_target(target)
        os.replace(tmp, target)


def write_settings(previous, record):
    """Rebuild from the settings as they are now and replace them, unless they change meanwhile."""
    target = os.path.realpath(LIVE_SETTINGS)  # write through a link, as before
    for _ in range(5):
        raw, live = read_settings()
        built = build_settings(previous, record, live)
        fd, tmp = tempfile.mkstemp(prefix=".settings_", dir=os.path.dirname(target))
        with os.fdopen(fd, "w") as f:
            json.dump(built[0], f, indent=2)
        if open(LIVE_SETTINGS, "rb").read() == raw:
            hook_wiring_state.check_target(target)
            os.replace(tmp, target)
            return raw, built
        os.unlink(tmp)
    raise RuntimeError(f"{LIVE_SETTINGS} kept changing while sync ran; nothing written")


def main():
    dry, ts, rev = _parse_argv(sys.argv[1:])
    # Read and check every input before anything is written.
    try:
        root, plugins = plugin_layout()
        previous = previous_registrations(rev) if rev else None
        record = read_record()
        new, preserved, changes, deployed = build_settings(previous, record)
    except Unproven as exc:
        print("error: no deployment record and no --previous REV, but these live registrations look "
              "like harness hooks; their origin is unknown:", file=sys.stderr)
        for (event, matcher, command), count in sorted(exc.args[0].items()):
            print(f"  ? [{event}] matcher={matcher!r} {masked(command)}" + (f" (x{count})" if count > 1 else ""),
                  file=sys.stderr)
        print("Name the revision whose manifests deployed them with --previous REV. Nothing was written.",
              file=sys.stderr)
        sys.exit(2)
    except (RuntimeError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    hook_files = [f for p in plugins for ext in ("sh", "py")
                  for f in glob.glob(f"{root}/{p}/hooks/*.{ext}")]
    hook_files.append(f"{root}/harness-core/lib/portable.sh")
    gate(hook_files)
    bk = f"{HOME}/sanada_backup_persistent/hooks_sync_{ts}"
    if not dry:
        os.makedirs(os.path.dirname(bk), exist_ok=True)
        if os.path.lexists(bk):
            bk = tempfile.mkdtemp(prefix=os.path.basename(bk) + "_", dir=os.path.dirname(bk))
            os.rmdir(bk)
        # Restorable with scripts/lib/hook_wiring_state.py restore; includes the record or its absence.
        hook_wiring_state.save(Path(bk), hook_wiring_state.CLAUDE_ITEMS)
    print(f"backup -> {bk}{' (dry-run, skipped)' if dry else ''}")

    if not dry:
        replaced = None
        try:
            copy_hooks(hook_files)
            replaced, (new, preserved, changes, deployed) = write_settings(previous, record)
            write_record(deployed)
        except BaseException as exc:
            roll_back(Path(bk), replaced)
            print(f"error: {type(exc).__name__}: {exc}; hooks, settings and record put back "
                  f"(backup {bk})", file=sys.stderr)
            sys.exit(2)
    print(f"{'would copy' if dry else 'copied'} {len(hook_files)} hook files -> {LIVE_HOOKS}")
    print(f"registrations ({'would change' if dry else 'changed'}: + added, - removed, = external kept):")
    print("\n".join(changes) if changes else "  (none)")
    print(f"{'would write' if dry else 'wrote'} settings.json  (preserved live-only events: {preserved})")
    print("done." + ("  run check_hook_wiring_drift.py to confirm." if not dry else ""))

if __name__ == "__main__":
    main()
