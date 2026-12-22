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
a live one only when the deployment record (or, before the first record, the
--previous manifest) declares that triple, and no more copies of it than that
count: what an earlier sync deployed, never what the current manifest newly
declares. A record always wins over --previous. Copies identical to what the
manifest writes go first, so a personal copy with its own settings stays. Everything else is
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
                   once, while no deployment record exists yet (ignored after)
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
        payload = json.loads(text)
        if not isinstance(payload, dict):
            raise ValueError(f"{p} hooks.json is not an object")
        hook_wiring_state.check_hooks(payload.get("hooks", {}), f"{p} hooks.json")
        for event, blocks in payload.get("hooks", {}).items():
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
        path = f"plugins/{p}/hooks/hooks.json"
        if not git("ls-tree", "--name-only", rev, path).strip():
            return None  # this plugin had no hooks at that revision
        return git("show", f"{rev}:{path}")  # present, so a failure to read it stops the sync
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


# Only these executables are ever named in output; every other command is masked whole.
SHOWN = {"bash", "sh", "zsh", "dash", "python", "python3", "node", "perl", "ruby"}
SHOWN_DIRS = ("", "/bin/", "/usr/bin/", "/usr/local/bin/", "/opt/homebrew/bin/")
HARNESS_SHAPE_RE = re.compile(r"HARNESS_HOOK_DISPATCHER_ID|harness-hook|\.claude/hooks/|plugins/harness-")


def masked(command):
    """Describe an external command without any word that could hold a secret."""
    if not isinstance(command, str):
        return "<not a command>"  # shlex.split(None) would read standard input before Python 3.12
    try:
        words = shlex.split(command)
    except ValueError:
        return "<unparsed command>"
    while words and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words = words[1:]
    if not words:
        return "<empty command>"
    name, rest = os.path.basename(words[0]), len(words) - 1
    if name in SHOWN and words[0] in {d + name for d in SHOWN_DIRS}:
        return f"{name} [{rest} argument{'s' if rest != 1 else ''} masked]"
    return f"<command> [{len(words)} word{'s' if len(words) != 1 else ''} masked]"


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
    if not isinstance(live, dict):
        raise ValueError(f"{LIVE_SETTINGS} is not an object")
    hook_wiring_state.check_hooks(live.get("hooks", {}), LIVE_SETTINGS)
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
    # Provably written by an earlier sync: the record, or before any record --previous,
    # as many times as that says. A new declaration proves nothing about a live registration.
    owned = record if record is not None else (previous or Counter())
    budget = owned.copy()
    # Spend the budget on copies shaped exactly as the manifest writes them first.
    shapes = {}
    for event, blocks in merged.items():
        for block in blocks:
            for h in block["hooks"]:
                shapes.setdefault((event, block.get("matcher") or "", h["command"]), []).append(h)
    entries = [((event, i, j), (event, block.get("matcher") or "", h.get("command")), h)
               for event, blocks in live.get("hooks", {}).items()
               for i, block in enumerate(blocks) for j, h in enumerate(block.get("hooks", []))]
    live_count = Counter(key for _, key, _ in entries)
    removed = set()
    for exact_shape_only in (True, False):
        for position, key, h in entries:
            # With more live copies than the record owns, which one is ours is doubtful:
            # only a copy shaped exactly as the manifest writes it is removed, nothing by order.
            doubtful = live_count[key] > owned[key]
            if (isinstance(key[2], str) and position not in removed and budget[key] > 0
                    and (h in shapes.get(key, []) if exact_shape_only or doubtful else True)):
                removed.add(position)
                budget[key] -= 1
    final = {}
    kept = Counter()
    for event, blocks in live.get("hooks", {}).items():
        external = []
        for i, block in enumerate(blocks):
            hooks = []
            for j, h in enumerate(block.get("hooks", [])):
                key = (event, block.get("matcher") or "", h.get("command"))
                if (event, i, j) in removed:
                    continue
                hooks.append(h)
                if isinstance(key[2], str):  # a prompt hook or other non-command entry is never ours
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


def _stage(directory, data):
    fd, tmp = tempfile.mkstemp(prefix=".harness-sync_", dir=directory)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return tmp


def record_bytes(deployed):
    rows = [[*key, count] for key, count in sorted(deployed.items())]
    return (json.dumps({"version": 1, "registrations": rows}, indent=2) + "\n").encode()


def commit(previous, record):
    """Replace the settings and the record together, by renames in their own directories.

    The settings are read again just before the replace, so a change made while
    sync ran is kept. Every byte to write, and a copy of what it replaces, is
    staged first; recovery is a rename of a staged copy, never the write that
    failed. The result is read back and checked.
    """
    target, record_target = os.path.realpath(LIVE_SETTINGS), os.path.realpath(RECORD)
    for path in (target, record_target):
        hook_wiring_state.check_target(path)  # before any temporary file exists
    for _ in range(5):
        raw, live = read_settings()
        built = build_settings(previous, record, live)
        new_settings = json.dumps(built[0], indent=2).encode()
        new_record = record_bytes(built[3])
        old_record = open(record_target, "rb").read() if os.path.exists(record_target) else None
        staged = []
        try:
            staged += [_stage(os.path.dirname(target), raw), _stage(os.path.dirname(target), new_settings),
                       _stage(os.path.dirname(record_target), new_record)]
            if old_record is not None:
                staged.append(_stage(os.path.dirname(record_target), old_record))
            if open(LIVE_SETTINGS, "rb").read() != raw:
                continue  # changed meanwhile: rebuild from the new content
            os.replace(staged[1], target)
            try:
                os.replace(staged[2], record_target)
                if (open(target, "rb").read() != new_settings
                        or read_record() != built[3]):
                    raise RuntimeError("settings or record do not read back as written")
            except BaseException:
                os.replace(staged[0], target)
                if old_record is None:
                    if os.path.lexists(record_target):
                        os.unlink(record_target)
                elif os.path.lexists(staged[3]):
                    os.replace(staged[3], record_target)
                raise
            return built
        finally:
            for tmp in staged:
                if os.path.lexists(tmp):
                    os.unlink(tmp)
    raise RuntimeError(f"{LIVE_SETTINGS} kept changing while sync ran; nothing written")


def main():
    dry, ts, rev = _parse_argv(sys.argv[1:])
    # Read and check every input before anything is written.
    try:
        root, plugins = plugin_layout()
        previous = previous_registrations(rev) if rev else None
        record = read_record()
        if record is not None and previous is not None:
            print("note: --previous is ignored: the deployment record says what the last sync deployed",
                  file=sys.stderr)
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
        try:
            hook_wiring_state.check_target(LIVE_HOOKS)
            os.makedirs(LIVE_HOOKS, exist_ok=True)  # a new install may have settings but no hooks yet
            copy_hooks(hook_files)
            new, preserved, changes, deployed = commit(previous, record)
        except BaseException as exc:
            state = hook_wiring_state.read_state(Path(bk))
            hook_wiring_state._put(Path(bk), {"hooks": state["hooks"]})
            print(f"error: {type(exc).__name__}: {exc}; hooks put back, settings and record "
                  f"unchanged (backup {bk})", file=sys.stderr)
            sys.exit(2)
    print(f"{'would copy' if dry else 'copied'} {len(hook_files)} hook files -> {LIVE_HOOKS}")
    print(f"registrations ({'would change' if dry else 'changed'}: + added, - removed, = external kept):")
    print("\n".join(changes) if changes else "  (none)")
    print(f"{'would write' if dry else 'wrote'} settings.json  (preserved live-only events: {preserved})")
    print("done." + ("  run check_hook_wiring_drift.py to confirm." if not dry else ""))

if __name__ == "__main__":
    main()
