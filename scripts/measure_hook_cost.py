#!/usr/bin/env python3
"""Measure what one tool call costs in harness hooks, alone or as an A/B pair.

A wiring is a claude-harness checkout plus the hook registrations to run:

    REPO                  the four plugin manifests of REPO
    REPO=SETTINGS.json    the "hooks" of a Claude settings file (live shape)

For one sample Bash call (default `git status --short`) the script runs the
matching hooks of PreToolUse, then of PostToolUse, the way Claude Code does:
every matching command through `/bin/sh -c`, the hooks of one event in
parallel, the JSON payload on stdin; PreToolUse and PostToolUse share one
tool_use_id. Each trial gets a fresh scratch HOME whose
`~/.local/bin/harness-hook` links to REPO's dispatcher; the environment is
reduced to a fixed allowlist and PATH loses every entry under the real HOME.
No live settings, mailbox, memory or log is read or written, and hooks write
no .pyc (PYTHONDONTWRITEBYTECODE).

Settings commands are checked before any trial. Only the dispatcher shape of
the live settings is accepted: its fallback branch (taken when the dispatcher
check fails, and pointing outside the scratch HOME) is replaced by `exit 97`,
and any other command is refused with exit 2. `--trust-commands` runs the
commands as written; use it only for fixtures you wrote.

A trial is valid when every hook exits 0 within its timeout and no PreToolUse
hook denies or asks (exit 2, permissionDecision deny/ask, decision block,
continue false) and every JSON output is well formed (an object, with an object
as hookSpecificOutput); plain text output is fine. As
in Claude Code, PostToolUse is not run after a PreToolUse denial. Invalid
trials are listed under "failures", left out of every summary, and void their
pair; the script then exits 3.

Per trial it reports hooks started, summed wall time of the hooks, the
parallel wait (sum over events of the event's wall time), CPU time of the hook
processes, and per-hook wall times. Two counts:

    pids   process IDs consumed, Linux only: the trial runs as PID 1 of a new
           PID namespace (`unshare --user --pid --fork --mount-proc`) and reads
           /proc/sys/kernel/ns_last_pid. Exact and repeatable on a busy host.
           Where unprivileged user namespaces are refused (Ubuntu AppArmor),
           each hook of the untimed shim trial runs under `strace -f` and every
           process or thread exit is counted instead. Threads consume PIDs too.
    shims  calls to the common commands in SHIM_COMMANDS that resolve through
           PATH. Counted in a separate untimed trial per wiring, because the
           shim log write would distort the timing.

Paired mode (`--a W --b W --pairs N`) runs A and B alternately, swapping the
order every pair, and reports the median paired difference B - A with its
interquartile range and range. A change "wins" on a time metric when the
median difference is below zero by more than the IQR of the differences (the
plan's criterion), and clearly when every paired difference is below zero.

`--steps` widens the call beyond Bash: PreToolUse and PostToolUse of Bash,
Edit, Write or Read, and UserPromptSubmit, Stop and SessionStart (source
startup), each with a payload of the Claude Code shape; Edit, Write and Read
name a sample file in the scratch HOME: `Edit` a Python module, `Edit.sh` a
shell script (likewise Write and Read). Per hook it reports median and p90.
`--transcript-bytes N` writes a synthetic transcript of about N bytes (Claude
record shape, made-up content) for every trial; the report names the
transcript kind and size, "empty" when neither option is given.

`--loo` (leave-one-out, --a only) ranks hooks by what they add to the wait:
per step, `--aa` pairs of the full wiring against itself give the noise floor
(IQR of the A/A differences), then per hook `--pairs` pairs of the step's
wait with and without that hook, in alternating order. A hook whose median
difference lies within twice the A/A IQR gets pairs up to `--loo-extend`; a
difference within the A/A IQR is marked "within A/A" and does not count.
These trials run in this process, without a PID namespace; process counts
come from one shim trial over all steps. `--max-load L` holds each step
while the 1-minute load is at or above L; past `--max-load-wait` seconds, or
when the load cannot be read, the run stops with exit 3.

Exit 0 on success, 2 on unusable input, 3 if any trial was invalid, 4 if the
temporary root could not be cleanly removed: a hook process group this run
started still has a member (zombies do not count), or a process that left its
group recreated a removed trial HOME or the directory; what this run did not
make is left in place. Only children this script started are ever signalled.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

PLUGINS = ("harness-core", "harness-formation", "harness-magi-codex", "harness-rails")
EVENTS = ("PreToolUse", "PostToolUse")  # the tool events; one step each per tool
TOOL = "Bash"
# --steps: a tool event names its tool; SessionStart matchers see the source.
KNOWN_EVENTS = (*EVENTS, "UserPromptSubmit", "Stop", "SessionStart")
ALL_STEPS = ("SessionStart,UserPromptSubmit,PreToolUse:Bash,PostToolUse:Bash,PreToolUse:Edit,"
             "PostToolUse:Edit,PreToolUse:Edit.sh,PostToolUse:Edit.sh,PreToolUse:Write,PostToolUse:Write,"
             "PreToolUse:Write.sh,PostToolUse:Write.sh,PreToolUse:Read,PostToolUse:Read,Stop")
# Sample files for Edit, Write and Read: a tool "Edit" uses .py, "Edit.sh" the
# shell one. Realistic enough that the content-scanning hooks do their full
# work (a psycopg execute call, a shell script without a bash shebang) without
# tripping a denial. Per sample: text, then the edited line before and after.
SAMPLES = {
    "py": ('''"""Load daily counts into the report table."""

from __future__ import annotations

import argparse
import datetime as dt

import psycopg2

QUERY = """
    SELECT day, source, count(*)
    FROM events
    WHERE day >= %s AND day < %s
    GROUP BY day, source
    ORDER BY day, source
"""


def fetch(conn, start: dt.date, end: dt.date) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(QUERY, (start, end))
        return cur.fetchall()


def store(conn, rows: list[tuple]) -> int:
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO report (day, source, n) VALUES (%s, %s, %s) "
            "ON CONFLICT (day, source) DO UPDATE SET n = EXCLUDED.n",
            rows,
        )
    conn.commit()
    return len(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn-env", default="REPORT_DSN")
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    end = dt.date.today()
    start = end - dt.timedelta(days=args.days)
    with psycopg2.connect("") as conn:
        print(store(conn, fetch(conn, start, end)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
''', '''        cur.executemany(
            "INSERT INTO report (day, source, n) VALUES (%s, %s, %s) "
            "ON CONFLICT (day, source) DO UPDATE SET n = EXCLUDED.n",
            rows,
        )''', '''        cur.executemany(
            "INSERT INTO report (day, source, n) VALUES (%s, %s, %s) "
            "ON CONFLICT (day, source) DO UPDATE SET n = report.n + EXCLUDED.n",
            rows,
        )'''),
    "sh": ('''#!/bin/sh
# Rotate the nightly export and keep the last seven copies.
set -eu

src_dir=${EXPORT_DIR:-/var/lib/export}
dest_dir=${ARCHIVE_DIR:-/var/backups/export}
keep=7
stamp=$(date +%Y%m%d)

log() {
  printf '%s %s\\n' "$(date +%H:%M:%S)" "$*" >&2
}

mkdir -p "$dest_dir"
if [ ! -d "$src_dir" ]; then
  log "no export directory: $src_dir"
  exit 0
fi

archive="$dest_dir/export-$stamp.tar.gz"
tar -C "$src_dir" -czf "$archive.tmp" .
mv "$archive.tmp" "$archive"
log "wrote $archive"

count=0
for f in $(ls -1t "$dest_dir"/export-*.tar.gz 2>/dev/null); do
  count=$((count + 1))
  if [ "$count" -gt "$keep" ]; then
    rm -f -- "$f"
    log "removed $f"
  fi
done

result=$?
if [ "$result" -ne 0 ]; then
  log "rotation failed with $result"
  exit "$result"
fi
log "done, $count archives seen"
''', '''for f in $(ls -1t "$dest_dir"/export-*.tar.gz 2>/dev/null); do
  count=$((count + 1))
  if [ "$count" -gt "$keep" ]; then''', '''for f in $(ls -1t "$dest_dir"/export-*.tar.gz 2>/dev/null); do
  count=$((count + 1))
  if [ "$count" -ge "$keep" ]; then'''),
}
DISPATCHER_ID = "# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1"
FALLBACK_EXIT = 97
# The fallback branch of a dispatcher command, up to the dispatcher call.
FALLBACK = re.compile(r'(2>/dev/null \|\| ).*?(; (?:exec )?"\$\{HOME\}/\.local/bin/harness-hook" )')
FAIL_OPEN = r' \|\| (?:exit 0|\[ "\$\?" -ne 2 \] \|\| exit 2)'
DISPATCHER_SHAPE = re.compile(
    r'(test -z "\$\{ANTIGRAVITY_CONVERSATION_ID:-\}" && )?'
    r'test -x "\$\{HOME\}/\.local/bin/harness-hook" && '
    r"grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "
    r'"\$\{HOME\}/\.local/bin/harness-hook" 2>/dev/null \|\| exit 97; '
    r'(exec )?"\$\{HOME\}/\.local/bin/harness-hook" harness-[a-z-]+ hooks/[\w.-]+'
    rf'( --hook)?( 2>/dev/null)?({FAIL_OPEN})?')
DEFAULT_COMMAND = "git status --short"
ENV_KEEP = ("LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME", "TERM")
# Common external commands seen in hook bodies. A call through an absolute
# path, a shell builtin or a command not listed here is not counted.
SHIM_COMMANDS = (
    "awk basename bash cat chmod cksum cp cut date dirname env expr find flock "
    "git grep gzip head hostname id jq ln ls mkdir mktemp mv nohup od perl "
    "printf ps python3 readlink realpath rm sed seq sh sha256sum shasum sleep "
    "sort stat tail tee timeout touch tr uname uniq wc whoami xargs"
).split()


# Children this runner started and that still run, for stop_all():
# hooks lead their own process group; namespace trials do not.
LIVE: dict = {}
LIVE_LOCK = threading.Lock()
GROUPS: list = []  # every hook process group started in this run
PROC = "/proc"
TRIALS_DONE: list = []  # one entry per completed trial, in order (shim and warm-up included)
RECREATED: list = []  # numbers of the trials after which the temporary root was not empty


def spawn(argv, group: bool, **kw) -> subprocess.Popen:
    with LIVE_LOCK:
        proc = subprocess.Popen(argv, start_new_session=group, **kw)
        LIVE[proc] = group
        if group:
            GROUPS.append(proc.pid)
    return proc


def forget(proc: subprocess.Popen) -> None:
    with LIVE_LOCK:
        LIVE.pop(proc, None)


def close_pipes(proc: subprocess.Popen) -> None:
    """Stop reading: a descendant outside the group may hold the pipes open."""
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        try:
            if pipe:
                pipe.close()
        except (OSError, ValueError):
            pass


def stop_all() -> None:
    """Kill only what this runner started: each running hook's own process
    group, and each namespace trial (unshare --kill-child takes its namespace
    with it). A hook descendant that left its group outside a namespace is not
    looked for and not killed."""
    with LIVE_LOCK:
        procs = list(LIVE.items())
    for proc, group in procs:
        try:
            (os.killpg if group else os.kill)(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        close_pipes(proc)
    for proc, _ in procs:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def group_alive(pgid: int) -> bool:
    """False only when the group is gone, or (Linux) holds nothing but
    zombies in two scans in a row. Anything else counts as alive: a live
    task seen once, a member that cannot be read, or members that change
    between scans (one may fork a successor and exit while it is scanned)."""
    try:
        os.killpg(pgid, 0)  # signal 0 only checks; nothing is sent
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if not os.path.isdir(f"{PROC}/self"):
        return True  # no /proc: a zombie cannot be told apart
    previous = None
    for _ in range(3):
        members = zombie_members(pgid)
        if members is None:
            return True
        if members and members == previous:
            return False
        if not members:  # the last zombies were reaped meanwhile, or the scan missed a member
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return False
        previous = members
    return True


def proc_stat(path: str):
    """(state, pgrp, num_threads) from a Linux /proc stat file, None if the
    task is gone, False if it cannot be read. Bytes: the command name may be
    any bytes."""
    try:
        fields = Path(path).read_bytes().rsplit(b")", 1)[1].split()
        return fields[0], int(fields[2]), int(fields[17])  # fields 3, 5 and 20 of stat
    except (FileNotFoundError, ProcessLookupError):
        return None
    except (OSError, IndexError, ValueError):
        return False


def zombie_members(pgid: int) -> frozenset | None:
    """The PIDs of the group's members if every task (thread) of each is a
    zombie, else None: a live task (a member whose main thread exited shows
    Z while its other threads run), a listed task that vanished meanwhile
    (a thread may hand over to a successor), a task list shorter or longer
    than the member's thread count, or anything that cannot be read or
    listed."""
    members = set()
    try:
        names = os.listdir(PROC)
    except OSError:
        return None
    for name in names:
        if not name.isdigit():
            continue
        stat = proc_stat(f"{PROC}/{name}/stat")
        if stat is False:
            return None
        if stat is None or stat[1] != pgid:
            continue
        if stat[0] != b"Z":
            return None
        try:
            tasks = os.listdir(f"{PROC}/{name}/task")
        except FileNotFoundError:
            continue  # reaped while scanned
        except OSError:
            return None
        if len(tasks) != stat[2]:
            return None  # a running thread can be missing from the list while it hands over
        for tid in tasks:
            task = proc_stat(f"{PROC}/{name}/task/{tid}/stat")
            if task is None or task is False or task[0] != b"Z":
                return None
        members.add(int(name))
    return frozenset(members)


def remove_root(root: Path, completed: bool) -> str | None:
    """Remove the run's temporary root. None on success, else why not: a
    process group this run started still has a member, a removed trial
    HOME came back, or the directory is still there.

    After a completed run every trial removed its own HOME, so the root must
    be empty and goes by rmdir alone: whatever is in it, or whatever appears
    at its path afterwards, was not made by this run and is left in place.
    After an interrupted run the root, with the HOME of the trial in
    progress, is removed recursively.
    shortcut: a descendant that left its group outside a PID namespace and
    writes only after this check is not seen; run on Linux with a namespace
    when that matters."""
    with LIVE_LOCK:
        running = [g for g in GROUPS if group_alive(g)]
    if completed:
        try:
            root.rmdir()
        except FileNotFoundError:
            pass
        except OSError:
            if RECREATED[-1:] != [len(TRIALS_DONE)]:  # came back after the last trial's check
                RECREATED.append(len(TRIALS_DONE))
    else:
        shutil.rmtree(root, ignore_errors=True)
    if running:
        return f"{len(running)} hook process group(s) it started still run"
    if RECREATED:
        return (f"a removed trial HOME came back after trial(s) {', '.join(map(str, RECREATED))} "
                "(a process that left its hook's process group writes into it); left in place")
    if root.exists():
        return "it is still being written to by a process that left its hook's process group"
    return None


def on_signal(signum, _frame) -> None:
    # a second signal must not cut short the cleanup the first one starts
    for other in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(other, signal.SIG_IGN)
    sys.exit(128 + signum)


def positive(text: str) -> int:
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {value}")
    return value


def die(message: str) -> None:
    print(f"measure_hook_cost: {message}", file=sys.stderr)
    sys.exit(2)


def guard_command(cmd: str, trust: bool, where: str = "") -> str:
    """Neutralize the dispatcher fallback; refuse any other settings command.

    Drop both fail-open suffixes so a hook error cannot hide a broken trial."""
    cmd = FALLBACK.sub(rf"\g<1>exit {FALLBACK_EXIT}\g<2>", cmd, count=1)
    if not trust and not DISPATCHER_SHAPE.fullmatch(cmd):
        # the command itself is not printed: settings may carry arguments not meant for logs
        die(f"refusing a settings command outside the dispatcher shape ({where or 'unnamed'}; "
            "it could act outside the scratch HOME; --trust-commands overrides)")
    return re.sub(FAIL_OPEN + r"$", "", cmd)


def parse_steps(text: str) -> tuple:
    """"PreToolUse:Bash,Stop" -> (("PreToolUse", "Bash"), ("Stop", None))."""
    steps = []
    for part in filter(None, (p.strip() for p in text.split(","))):
        event, _, tool = part.partition(":")
        name, dot, ext = tool.partition(".")
        if (event not in KNOWN_EVENTS or (event in EVENTS) != bool(tool)
                or (dot and (ext not in SAMPLES or name not in ("Edit", "Write", "Read")))):
            die(f"bad step {part!r}: a tool event needs :TOOL (Edit, Write and Read may add "
                f".{'/.'.join(SAMPLES)}), other events take none")
        steps.append((event, tool or ("startup" if event == "SessionStart" else None)))
    if not steps:
        die("no steps")
    return tuple(steps)


def default_steps(tool: str = TOOL) -> tuple:
    return tuple((event, tool) for event in EVENTS)


def step_label(event: str, tool: str | None) -> str:
    """A Bash step keeps the bare event name of earlier results; other tools add [TOOL]."""
    return f"{event}[{tool}]" if event in EVENTS and tool != TOOL else event


def runs_in(event: str, matcher: str | None, step: tuple) -> bool:
    """Claude Code ignores the matcher of UserPromptSubmit and Stop."""
    return event == step[0] and (step[1] is None or matches(matcher, tool_parts(step[1])[0]))


def tool_parts(tool: str) -> tuple:
    """"Edit.sh" -> ("Edit", "sh"); a bare tool uses the .py sample."""
    name, _, ext = tool.partition(".")
    return name, ext or "py"


def sample_path(scratch: Path, ext: str) -> Path:
    return scratch / "work" / f"sample.{ext}"


def step_hooks(entries, event: str, tool: str | None) -> list:
    hooks, seen = [], set()
    for e in entries:  # Claude Code runs identical commands of one event once
        if runs_in(e[0], e[1], (event, tool)) and e[2] not in seen:
            seen.add(e[2])
            hooks.append(e)
    return hooks


def load_wiring(spec: str, trust: bool = False, steps: tuple | None = None) -> dict:
    """Return {"repo": Path, "source": str, "entries": [(event, matcher, cmd, timeout, plugin_root)]}."""
    repo_text, _, settings = spec.partition("=")
    repo = Path(repo_text).expanduser().resolve()
    dispatcher = repo / "plugins/harness-core/bin/harness-hook"
    if not dispatcher.is_file():
        die(f"{repo} has no plugins/harness-core/bin/harness-hook")
    if DISPATCHER_ID not in dispatcher.read_text(errors="replace").splitlines():
        die(f"{dispatcher} lacks {DISPATCHER_ID!r}; every hook would take its fallback")
    entries = []
    if settings:
        try:
            hooks = json.loads(Path(settings).expanduser().read_text())["hooks"]
        except (OSError, ValueError, KeyError) as exc:
            die(f"cannot read hooks from {settings} ({type(exc).__name__})")
        sources = [(hooks, None)]
    else:
        sources = []
        for plugin in PLUGINS:
            path = repo / "plugins" / plugin / "hooks/hooks.json"
            if path.is_file():
                sources.append((json.loads(path.read_text())["hooks"], repo / "plugins" / plugin))
    for hooks, plugin_root in sources:
        for event, blocks in hooks.items():
            for b, block in enumerate(blocks):
                for h, hook in enumerate(block.get("hooks", [])):
                    if hook.get("type", "command") == "command":
                        cmd = hook["command"]
                        # only the hooks the measured steps run are checked and run
                        if any(runs_in(event, block.get("matcher"), st) for st in steps or default_steps()):
                            cmd = guard_command(cmd, trust or plugin_root is not None,
                                                f"{event}[{b}].hooks[{h}]")
                        entries.append((event, block.get("matcher"), cmd,
                                        hook.get("timeout", 600), plugin_root))
    return {"repo": repo, "source": settings or "manifests", "entries": entries}


def matches(matcher: str | None, tool: str) -> bool:
    """Claude Code: empty or "*" matches all; names joined by | match exactly;
    anything else is an unanchored regular expression."""
    if matcher in (None, "", "*"):
        return True
    if re.fullmatch(r"[A-Za-z0-9_|]+", matcher):
        return tool in matcher.split("|")
    try:
        return re.search(matcher, tool) is not None
    except re.error:
        return False


def hook_label(command: str) -> str:
    found = re.findall(r"[\w.-]+\.(?:sh|py)\b", command)
    return found[-1] if found else command.split()[0]


def payload(event: str, tool: str, command: str, scratch: Path, tool_use_id: str) -> bytes:
    """The stdin of one hook, in the shape Claude Code sends for this event."""
    body = {
        "session_id": "00000000-0000-4000-8000-000000000000",
        "transcript_path": str(scratch / "transcript.jsonl"),
        "cwd": str(scratch / "work"),
        "permission_mode": "default",
        "hook_event_name": event,
    }
    if event == "SessionStart":
        del body["permission_mode"]
        body["source"] = tool or "startup"
    elif event == "UserPromptSubmit":
        body["prompt"] = "Please run the tests and summarize the result."
    elif event == "Stop":
        body["stop_hook_active"] = False
    else:
        name, ext = tool_parts(tool)
        path = str(sample_path(scratch, ext))
        text, old, new = SAMPLES[ext]
        edited = text.replace(old, new, 1)
        start = text[:text.index(old)].count("\n") + 1
        patch = [{"oldStart": start, "oldLines": old.count("\n") + 1, "newStart": start,
                  "newLines": new.count("\n") + 1,
                  "lines": [f"-{x}" for x in old.split("\n")] + [f"+{x}" for x in new.split("\n")]}]
        lines = text.count("\n")
        tool_input, tool_response = {
            "Bash": ({"command": command, "description": "sample"},
                     {"stdout": "", "stderr": "", "interrupted": False, "isImage": False}),
            "Edit": ({"file_path": path, "old_string": old, "new_string": new, "replace_all": False},
                     {"filePath": path, "oldString": old, "newString": new, "originalFile": text,
                      "structuredPatch": patch, "userModified": False, "replaceAll": False}),
            "Write": ({"file_path": path, "content": edited},
                      {"type": "update", "filePath": path, "content": edited, "structuredPatch": patch,
                       "originalFile": text}),
            # key shapes as in yoichi transcripts (input: command, description, timeout_ms)
            "Monitor": ({"command": command, "description": "sample watch", "timeout_ms": 300000},
                        {"taskId": "b0000001", "timeoutMs": 300000, "persistent": False}),
            "Read": ({"file_path": path},
                     {"type": "text", "file": {"filePath": path, "content": text, "numLines": lines,
                                               "startLine": 1, "totalLines": lines}}),
        }.get(name, ({}, {}))
        body.update(tool_name=name, tool_input=tool_input, tool_use_id=tool_use_id)
        if event == "PostToolUse":
            body["tool_response"] = tool_response
    return json.dumps(body).encode()


def make_shims(directory: Path, log: Path, real_path: str) -> None:
    directory.mkdir(parents=True)
    for name in SHIM_COMMANDS:
        real = shutil.which(name, path=real_path)
        if real:
            shim = directory / name
            shim.write_text(f'#!/bin/sh\necho "${{MEASURE_HOOK:-?}} {name}" >> "{log}"\nexec "{real}" "$@"\n')
            shim.chmod(0o755)


def synthetic_transcript(path: Path, size: int) -> None:
    """Write a made-up Claude transcript of at least `size` bytes: turns of a
    user prompt, an assistant tool_use, its tool_result and a Japanese
    assistant reply, in the record shape of ~/.claude/projects/*.jsonl. No
    content comes from a real session, and nothing in it looks like a credential."""
    sid = "00000000-0000-4000-8000-000000000000"
    out = path.open("w", encoding="utf-8")
    parent, n, written = None, 0, 0

    def record(kind: str, message: dict, **extra) -> None:
        nonlocal parent, n, written
        n += 1
        uid = str(uuid.UUID(int=n, version=4))
        line = json.dumps({"parentUuid": parent, "isSidechain": False, "userType": "external",
                           "cwd": "/work/project", "sessionId": sid, "version": "2.1.0",
                           "gitBranch": "dev", "type": kind, "message": message, "uuid": uid,
                           "timestamp": f"2026-12-24T01:{n // 60 % 60:02d}:{n % 60:02d}.000Z", **extra},
                          ensure_ascii=False, separators=(",", ":")) + "\n"  # compact, as Claude writes it
        out.write(line)
        written += len(line.encode())
        parent = uid

    def reply(content: list, stop: str, tokens: int) -> None:
        mid = f"{n:024x}"
        record("assistant", {"id": f"msg_{mid}", "type": "message", "role": "assistant",
                             "model": "claude-opus-5-5", "content": content, "stop_reason": stop,
                             "usage": {"input_tokens": 6, "cache_creation_input_tokens": 400,
                                       "cache_read_input_tokens": tokens, "output_tokens": 80}},
               requestId=f"req_{mid}")

    listing = "".join(f"-rw-r--r--  1 user  staff  {1000 + i * 37:6d} Dec 24 09:{i % 60:02d} file_{i:03d}.py\n"
                      for i in range(60))
    with out:
        while written < size:
            tid = f"toolu_{n:024d}"
            record("user", {"role": "user", "content": "テストを実行して、失敗した箇所をまとめて。"})
            reply([{"type": "tool_use", "id": tid, "name": "Bash",
                    "input": {"command": "ls -l src", "description": "List source files"}}], "tool_use", 20000 + n)
            record("user", {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": listing, "is_error": False}]},
                toolUseResult={"stdout": listing, "stderr": "", "interrupted": False, "isImage": False})
            reply([{"type": "text", "text": "ドーモ。src 配下 60 file 確認。失敗 test なし、全件 pass。次は lint を回す。"}],
                  "end_turn", 20000 + n)


def scratch_home(root: Path, repo: Path, transcript: Path | None) -> Path:
    home = Path(tempfile.mkdtemp(prefix="trial.", dir=root))
    (home / ".local/bin").mkdir(parents=True)
    (home / ".local/bin/harness-hook").symlink_to(repo / "plugins/harness-core/bin/harness-hook")
    (home / "work").mkdir()
    for ext, (text, _, _) in SAMPLES.items():
        sample_path(home, ext).write_text(text)
    (home / "tmp").mkdir()
    if transcript:
        shutil.copyfile(transcript, home / "transcript.jsonl")
    else:
        (home / "transcript.jsonl").touch()
    if MAILBOX[0]:  # a private Formation home: the repo's CLI and a synthetic mailbox
        (home / ".formation/mailbox").mkdir(parents=True)
        shutil.copyfile(MAILBOX[0], home / ".formation/mailbox/log.jsonl")
        cli = repo / "plugins/harness-formation/bin/formation"
        if MAILBOX[2]:
            # --mailbox-proof: mailbox_read leaves nothing behind, so record each `inbox --count`
            # that answered in its success shape (the count path runs mailbox_read or fails).
            # Costs one extra sh per CLI call: use it to verify the path, not for timing.
            wrapper = home / ".local/bin/formation"
            wrapper.write_text(
                "#!/bin/sh\n"
                f'out=$("{cli}" "$@"); rc=$?\n'
                'case "$*:$rc:$out" in\n'
                '  "inbox --count:0:"[0-9]*) echo scanned >> "$HOME/.formation/probe.log" ;;\n'
                '  *) echo "other $rc" >> "$HOME/.formation/probe.log" ;;\n'
                'esac\n'
                '[ -n "$out" ] && printf "%s\\n" "$out"\n'
                'exit "$rc"\n')
            wrapper.chmod(0o755)
        else:
            (home / ".local/bin/formation").symlink_to(cli)
        if MAILBOX[1] == "throttled":
            # mailbox_unread_advisor's state: a probe just ran in this session, so PostToolUse skips it
            state = home / "tmp/claude-mailbox-advisor"
            state.mkdir(parents=True)
            sid = "00000000-0000-4000-8000-000000000000"
            (state / sid).write_text(f"0 0 {int(time.time())}\n")
    return home


MAILBOX: list = [None, "unread", False]  # synthetic mailbox template (--mailbox-rows), --mailbox-case, --mailbox-proof
MAILBOX_CASES = ("unread", "empty", "throttled")
MAILBOX_SELF = "measure-self"


def synthetic_mailbox(path: Path, rows: int, unread: int = 2) -> None:
    """Write `rows` made-up Formation mailbox rows in the live shape (about 84%
    plain reports, 16% DONE rows with a row_id; about 545 bytes a row). The
    last `unread` rows go to MAILBOX_SELF, so `formation inbox --count` finds
    unread mail and the advisor takes its full path."""
    peers = [f"peer-{c}" for c in "abcdefgh"]
    body = ("progress: step {i} done, tests green, next step queued; counts only, no paths. " * 5)[:400]
    with path.open("w", encoding="utf-8") as out:
        for i in range(1, rows + 1):
            row = {"seq": i, "ts": f"2026-12-24T00:{i // 60 % 60:02d}:{i % 60:02d}Z",
                   "from": peers[i % 8], "to": MAILBOX_SELF if i > rows - unread else peers[(i + 3) % 8],
                   "session_id": f"{i % 40:08d}-0000-4000-8000-000000000000", "body": body.format(i=i)}
            if i % 6 == 0:
                row.update(kind="done", row_id=f"row-{i:06d}")
            out.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def clean_path(home: Path) -> str:
    real_home = os.path.realpath(os.path.expanduser("~"))
    keep = [p for p in os.environ.get("PATH", "/usr/bin:/bin").split(os.pathsep)
            if p and not os.path.realpath(p).startswith(real_home + os.sep)]
    return os.pathsep.join([str(home / ".local/bin"), *keep])


def denial(code, out: bytes) -> str | None:
    """Why Claude Code would treat this hook result as a failed or blocked call."""
    if code == "timeout":
        return "timeout"
    if code == 2:
        return "exit 2 (block)"
    if code == FALLBACK_EXIT:
        return f"exit {FALLBACK_EXIT} (dispatcher fallback taken)"
    if code != 0:
        return f"exit {code}"
    text = out.strip()
    if not text.startswith((b"{", b"[")):
        return None  # plain stdout
    try:
        body = json.loads(text)
    except ValueError:
        return "malformed JSON output"
    if not isinstance(body, dict):
        return "malformed JSON output (not an object)"
    if body.get("continue") is False:
        return "continue false"
    if body.get("decision") == "block":
        return "decision block"
    if "hookSpecificOutput" not in body:
        return None
    specific = body["hookSpecificOutput"]
    if not isinstance(specific, dict):  # null included
        return "malformed hookSpecificOutput"
    decision = specific.get("permissionDecision")
    if decision in ("deny", "ask"):
        return f"permissionDecision {decision}"
    return None


def run_event(entries, event, tool, command, home, base_env, tool_use_id, trace: bool = False) -> dict:
    hooks = step_hooks(entries, event, tool)
    label = step_label(event, tool)
    data = payload(event, tool, command, home, tool_use_id)
    results = [None] * len(hooks)

    def one(index, entry):
        try:
            run_one(index, entry)
        except Exception as exc:  # a runner fault fails the hook, never passes it
            results[index] = {"hook": hook_label(entry[2]), "ms": 0, "exit": None, "stdout_bytes": 0,
                              "pids": 0, "failure": f"runner error ({type(exc).__name__})"}

    def run_one(index, entry):
        _, _, cmd, timeout, plugin_root = entry
        env = dict(base_env, MEASURE_HOOK=f"{label}:{hook_label(cmd)}")
        if plugin_root:
            env["CLAUDE_PLUGIN_ROOT"] = str(plugin_root)
        argv = ["/bin/sh", "-c", cmd]
        trace_file = home / f"trace.{event}.{index}"
        if trace:  # one exit line per process or thread the hook creates
            argv = ["strace", "-f", "-o", str(trace_file), "-e", "trace=none", "-e", "signal=none", *argv]
        start = time.perf_counter()
        proc = spawn(argv, True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     cwd=home / "work", env=env)
        try:
            out, _ = proc.communicate(data, timeout=timeout)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            close_pipes(proc)
            proc.wait()
            out, code = b"", "timeout"
        finally:
            forget(proc)
        results[index] = {"hook": hook_label(cmd), "ms": (time.perf_counter() - start) * 1000,
                          "exit": code, "stdout_bytes": len(out),
                          # a member left running in its group after the hook answered (background work)
                          "left_group": group_alive(proc.pid)}
        if not results[index]["left_group"]:
            # gone for good: a long run wraps PIDs, and a reused ID must not read as this group later
            with LIVE_LOCK:
                GROUPS.remove(proc.pid)
        reason = denial(code, out)
        if reason:
            results[index]["failure"] = reason
        if trace:
            results[index]["pids"] = sum(" +++ " in line for line in trace_file.read_text().splitlines())

    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.perf_counter()
    # daemon: on a signal the runner exits without waiting for a read in progress
    threads = [threading.Thread(target=one, args=(i, e), daemon=True) for i, e in enumerate(hooks)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wait = (time.perf_counter() - start) * 1000
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime - before.ru_utime + after.ru_stime - before.ru_stime) * 1000
    return {"event": label, "wait_ms": wait, "cpu_ms": cpu, "hooks": results, "threads": len(threads)}


def last_pid() -> int | None:
    try:
        return int(Path("/proc/sys/kernel/ns_last_pid").read_text())
    except (OSError, ValueError):
        return None


def trial(wiring: dict, tool: str, command: str, root: Path, transcript, shim: bool,
          steps: tuple | None = None) -> dict:
    ids: dict = {}  # PreToolUse and PostToolUse of one tool share its tool_use_id
    home = scratch_home(root, wiring["repo"], transcript)
    base_env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    base_env.update(HOME=str(home), TMPDIR=str(home / "tmp"), XDG_RUNTIME_DIR=str(home / "tmp"),
                    SHELL="/bin/bash", PYTHONDONTWRITEBYTECODE="1", HISTFILE="/dev/null",
                    TMUX_TMPDIR=str(home / "tmp"),  # a tmux call finds no server, never the user's
                    PATH=clean_path(home), CLAUDE_PROJECT_DIR=str(home / "work"))
    if MAILBOX[0]:
        # FORMATION_TEST_FIXTURE keeps the CLI on this FORMATION_HOME, never the canonical one
        base_env.update(FORMATION_HOME=str(home / ".formation"), FORMATION_TEST_FIXTURE="1",
                        FORMATION_SELF=MAILBOX_SELF)
    log = home / "shim.log"
    if shim:
        make_shims(home / "shims", log, base_env["PATH"])
        base_env["PATH"] = f"{home / 'shims'}{os.pathsep}{base_env['PATH']}"
    pid0 = last_pid() if os.getpid() == 1 else None
    # Without a PID namespace, count PIDs under strace in the untimed shim trial only.
    trace = shim and pid0 is None and platform.system() == "Linux" and shutil.which("strace") is not None
    events = []
    denied: set = set()
    for ev, step_tool in steps or default_steps(tool):
        if ev == "PostToolUse" and step_tool in denied:
            continue  # a denied or failed PreToolUse ends that call, as in Claude Code
        tool_use_id = ids.setdefault(step_tool, "toolu_measure_" + uuid.uuid4().hex[:20])
        events.append(run_event(wiring["entries"], ev, step_tool, command, home, base_env, tool_use_id, trace))
        if ev == "PreToolUse" and any("failure" in h for h in events[-1]["hooks"]):
            denied.add(step_tool)
    pid1 = last_pid() if pid0 is not None else None
    hooks = [h for ev in events for h in ev["hooks"]]
    row = {
        "hooks": len(hooks),
        "sum_ms": sum(h["ms"] for h in hooks),
        "wait_ms": sum(ev["wait_ms"] for ev in events),
        "cpu_ms": sum(ev["cpu_ms"] for ev in events),
        # the runner's own threads take PIDs in the namespace; they are not hook cost
        "pids": pid1 - pid0 - sum(ev["threads"] for ev in events) if pid0 is not None else (sum(h["pids"] for h in hooks) if trace else None),
        "event_wait_ms": {ev["event"]: ev["wait_ms"] for ev in events},
        "per_hook": [dict(h, event=ev["event"]) for ev in events for h in ev["hooks"]],
        "failures": [f'{ev["event"]}:{h["hook"]}: {h["failure"]}' for ev in events
                     for h in ev["hooks"] if "failure" in h],
    }
    if shim:
        calls = [line.split() for line in log.read_text().splitlines()] if log.exists() else []
        row["shims"] = len(calls)
        row["shim_by_command"] = {}
        row["shim_by_hook"] = {}
        for hook, name in calls:
            row["shim_by_command"][name] = row["shim_by_command"].get(name, 0) + 1
            per = row["shim_by_hook"].setdefault(hook, {})
            per[name] = per.get(name, 0) + 1
    if MAILBOX[0]:  # the CLI creates its registry on every run: proof that a probe executed
        # the CLI creates its registry before the identity gate: this only says it started
        row["cli_started"] = (home / ".formation/formation/registry.jsonl").exists()
        if MAILBOX[2]:
            probes = (home / ".formation/probe.log")
            lines = probes.read_text().split("\n") if probes.exists() else []
            row["scanned"] = lines.count("scanned")
            row["cli_other"] = sum(1 for x in lines if x.startswith("other"))
    shutil.rmtree(home, ignore_errors=True)
    return row


def run_trial(spec: str, args, root: Path, shim: bool, wiring: dict | None = None,
              steps: tuple | None = None) -> dict:
    """Run one trial; afterwards the temporary root must be empty again, as the
    trial removed its HOME and trials never overlap. With a wiring (leave-one-out)
    the trial runs in this process, never in a PID namespace."""
    if wiring:
        row = trial(wiring, TOOL, args.command, root, args.transcript, shim, steps or args.steps)
    else:
        row = one_trial(spec, args, root, shim)
    TRIALS_DONE.append(spec)
    if any(root.iterdir()):
        RECREATED.append(len(TRIALS_DONE))
    return row


def one_trial(spec: str, args, root: Path, shim: bool) -> dict:
    """Run one trial, in a fresh PID namespace when the host allows it."""
    if args.pid_namespace:
        cmd = [*args.pid_namespace, sys.executable, os.path.abspath(__file__), "--inner",
               spec, "--command", args.command, "--root", str(root), "--steps", args.steps_text]
        if MAILBOX[0]:
            cmd += ["--mailbox-template", str(MAILBOX[0]), "--mailbox-case", MAILBOX[1]] + (["--mailbox-proof"] if MAILBOX[2] else [])
        if args.trust_commands:
            cmd.append("--trust-commands")
        if args.transcript:
            cmd += ["--transcript", args.transcript]
        if shim:
            cmd.append("--shim")
        proc = spawn(cmd, False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        stdout, _ = proc.communicate()
        forget(proc)
        done = subprocess.CompletedProcess(cmd, proc.returncode, stdout)
        if done.returncode != 0:
            die(f"namespace trial failed with exit {done.returncode}")
        return json.loads(done.stdout)
    return trial(load_wiring(spec, args.trust_commands, args.steps), TOOL, args.command, root,
                 args.transcript, shim, args.steps)


def detect_namespace() -> list[str] | None:
    if platform.system() != "Linux" or not shutil.which("unshare"):
        return None
    for flags in (["--map-current-user"], ["--map-root-user"]):
        # --kill-child: if this runner dies, the namespace and all its hooks die with it
        cmd = ["unshare", "--user", *flags, "--pid", "--fork", "--kill-child", "--mount-proc"]
        probe = subprocess.run([*cmd, "cat", "/proc/sys/kernel/ns_last_pid"],
                               capture_output=True, text=True)
        if probe.returncode == 0 and probe.stdout.strip().isdigit():
            return cmd
    return None


def spread(values: list[float]) -> dict:
    values = sorted(values)
    if len(values) >= 2:
        q1, _, q3 = statistics.quantiles(values, n=4, method="inclusive")
        p90 = statistics.quantiles(values, n=10, method="inclusive")[8]
    else:
        q1 = q3 = p90 = values[0]
    return {"median": statistics.median(values), "p25": q1, "p75": q3, "p90": p90,
            "min": values[0], "max": values[-1]}


METRICS = ("hooks", "pids", "sum_ms", "wait_ms", "cpu_ms")


def summarize(rows: list[dict]) -> dict:
    rows = [r for r in rows if not r["failures"]]
    out = {"valid_trials": len(rows)}
    for m in METRICS:
        vals = [r[m] for r in rows if r.get(m) is not None]
        if vals:
            out[m] = spread(vals)
    per_hook: dict[str, list[float]] = {}
    for r in rows:
        for h in r["per_hook"]:
            per_hook.setdefault(f'{h["event"]}:{h["hook"]}', []).append(h["ms"])
    out["per_hook_median_ms"] = {k: statistics.median(v) for k, v in per_hook.items()}
    out["per_hook_ms"] = {k: spread(v) for k, v in per_hook.items()}
    waits: dict[str, list[float]] = {}
    for r in rows:
        for k, v in r["event_wait_ms"].items():
            waits.setdefault(k, []).append(v)
    out["event_wait_ms"] = {k: spread(v) for k, v in waits.items()}
    return out


def loo_step(wiring: dict, step: tuple, args, root: Path) -> dict:
    """Leave-one-out for one step: an A/A pass of the full wiring against
    itself, then for each hook the step's wait with and without it, in pairs
    of alternating order. diff = with - without: what the hook adds to the
    wait. A hook's own times come from the A/A trials. A pair with an invalid
    trial is voided."""
    hooks = step_hooks(wiring["entries"], *step)
    out = {"hooks": [], "invalid": 0, "registered": len(hooks)}
    if not hooks:
        return out

    def pairs(a: dict, b: dict, n: int, rows: list, diffs: list) -> None:
        for i in range(n):
            order = (("a", a), ("b", b)) if (len(diffs) + out["invalid"]) % 2 == 0 else (("b", b), ("a", a))
            got = {name: run_trial("", args, root, False, w, (step,)) for name, w in order}
            rows += [got["a"], got["b"]]
            if got["a"]["failures"] or got["b"]["failures"]:
                out["invalid"] += 1
                out.setdefault("failures", []).extend(got["a"]["failures"] + got["b"]["failures"])
                continue
            diffs.append(got["a"]["wait_ms"] - got["b"]["wait_ms"])

    aa_rows, aa = [], []
    pairs(wiring, wiring, args.aa, aa_rows, aa)
    if not aa:
        return out
    summary = summarize(aa_rows)
    out["wait_all"] = spread([r["wait_ms"] for r in aa_rows if not r["failures"]])
    out["aa"] = spread(aa)
    noise = out["aa_iqr"] = out["aa"]["p75"] - out["aa"]["p25"]
    if MAILBOX[0]:  # A/A trials in which the formation CLI ran, out of the valid ones
        valid = [r for r in aa_rows if not r["failures"]]
        out["cli_started"] = [sum(1 for r in valid if r.get("cli_started")), len(valid)]
        if MAILBOX[2]:  # CLI calls that scanned the log / that answered otherwise (refused, failed)
            out["scanned"] = [sum(r.get("scanned", 0) for r in valid), sum(r.get("cli_other", 0) for r in valid)]
    for entry in hooks:
        name = f'{step_label(*step)}:{hook_label(entry[2])}'
        rest = dict(wiring, entries=[e for e in wiring["entries"] if e[2] != entry[2] or e[0] != step[0]])
        diffs: list = []
        pairs(wiring, rest, args.pairs, [], diffs)
        if diffs and abs(statistics.median(diffs)) <= 2 * noise and args.loo_extend > len(diffs):
            pairs(wiring, rest, args.loo_extend - len(diffs), [], diffs)
        row = {"hook": name, "own_ms": summary["per_hook_ms"].get(name), "pairs": len(diffs),
               # A/A trials where the hook printed something: proof it took its output path
               "emitted": sum(1 for r in aa_rows if not r["failures"] for h in r["per_hook"]
                              if f'{h["event"]}:{h["hook"]}' == name and h.get("stdout_bytes")),
               "left_group": sum(1 for r in aa_rows if not r["failures"] for h in r["per_hook"]
                                 if f'{h["event"]}:{h["hook"]}' == name and h.get("left_group"))}
        if diffs:
            row["diff"] = spread(diffs)
            row["within_noise"] = abs(row["diff"]["median"]) <= noise
        out["hooks"].append(row)
    out["hooks"].sort(key=lambda h: -h.get("diff", {}).get("median", float("-inf")))
    return out


def load_average() -> list[float] | None:
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except OSError:
        return None


def fmt(x) -> str:
    return "-" if x is None else (f"{x:.0f}" if isinstance(x, float) else str(x))


def report(result: dict) -> None:
    print(f'host={result["host"]} load_start={result["load_start"]} load_end={result["load_end"]} '
          f'pid_count={"namespace" if result["pid_namespace"] else "strace in the shim trial, if installed"}')
    if "transcript" in result:
        print(f'transcript={result["transcript"]["kind"]} bytes={result["transcript"]["bytes"]}')
    if "mailbox" in result:
        print(f'mailbox=synthetic rows={result["mailbox"]["rows"]} bytes={result["mailbox"]["bytes"]} '
              f'case={result["mailbox"]["case"]}{" proof-wrapper (not for timing)" if result["mailbox"]["proof"] else ""}')
        if result["mailbox"]["case"] == "throttled":
            print("  throttled: the advisor's probe stamp is set at trial start; only PostToolUse is throttled "
                  "(SessionStart and UserPromptSubmit always probe), and Stop is not measurable in this case")
    if "load_failure" in result:
        print(f'INVALID: stopped before {result["load_failure"]}')
    if "loo" in result:
        shim = result["shim"]
        for failure in shim["failures"]:
            print(f"  INVALID shim trial: {failure}")
        print(f'shim trial: shims={shim["shims"]} pids={fmt(shim["pids"])}')
        for label, s in result["loo"].items():
            if "wait_all" not in s:
                print(f"\n[{label}] {s['registered']} hooks, no valid A/A pair" if s["registered"]
                      else f"\n[{label}] no hooks")
            else:
                w, aa = s["wait_all"], s["aa"]
                print(f'\n[{label}] wait with all hooks median {w["median"]:.1f} p90 {w["p90"]:.1f} ms; '
                      f'A/A diff median {aa["median"]:+.1f} IQR {s["aa_iqr"]:.1f} ms; invalid pairs {s["invalid"]}')
            print(f'  load wait {s["load_wait_s"]} s, load at end {s["load_end"]}')
            if "cli_started" in s:
                print(f'  formation CLI started in {s["cli_started"][0]} of {s["cli_started"][1]} A/A trials'
                      ' (started, not proof of a scan)')
            if "scanned" in s:
                print(f'  inbox scans {s["scanned"][0]}, other CLI answers (refused or failed) {s["scanned"][1]}')
            for failure in s.get("failures", []) + s["warmup_failures"]:
                print(f"  INVALID: {failure}")
            for h in s["hooks"]:
                if "diff" not in h:
                    print(f'  no valid pair  {h["hook"]}')
                    continue
                own, d = h["own_ms"] or {"median": 0, "p90": 0}, h["diff"]
                calls = shim.get("shim_by_hook", {}).get(h["hook"], {})
                print(f'  adds {d["median"]:+7.1f} ms (IQR {d["p25"]:+.1f}..{d["p75"]:+.1f}, {h["pairs"]} pairs)'
                      f'{"  within A/A" if h["within_noise"] else ""}  own median {own["median"]:.1f} '
                      f'p90 {own["p90"]:.1f}  shims {sum(calls.values())}  output in {h.get("emitted", 0)} A/A trials'
                      f'  left a running group in {h.get("left_group", 0)}'
                      f'  {h["hook"]}')
    for name in ("a", "b"):
        if name not in result:
            continue
        w = result[name]
        s = w["summary"]
        print(f'\n[{name}] {w["spec"]}  trials={len(w["trials"])} valid={s["valid_trials"]}  '
              f'shims={w["shim"]["shims"]}  shim-trial pids={fmt(w["shim"]["pids"])}')
        for i, row in enumerate(w.get("warmup", [])):
            for failure in row["failures"]:
                print(f'  INVALID warm-up {i + 1}: {failure}')
        for i, row in enumerate([w["shim"], *w["trials"]]):
            for failure in row["failures"]:
                print(f'  INVALID {"shim trial" if i == 0 else f"trial {i}"}: {failure}')
        for m in METRICS:
            if m in s:
                print(f'  {m:8} median {fmt(s[m]["median"]):>6}  range {fmt(s[m]["min"])}-{fmt(s[m]["max"])}')
        by_hook = w["shim"]["shim_by_hook"]
        for hook, ms in sorted(s["per_hook_median_ms"].items(), key=lambda kv: -kv[1]):
            calls = by_hook.get(hook, {})
            print(f"  {ms:7.1f} ms  shims {sum(calls.values()):3}  grep {calls.get('grep', 0):3}  {hook}")
        top = sorted(w["shim"]["shim_by_command"].items(), key=lambda kv: -kv[1])[:8]
        print("  shim top: " + ", ".join(f"{k} {v}" for k, v in top))
    if "paired" in result:
        print(f'\n[b - a] paired differences over {result["valid_pairs"]} valid pairs '
              f'({result["invalid_pairs"]} voided by an invalid trial)')
        for m, d in result["paired"].items():
            if d["max"] < 0:
                verdict = "B lower in every pair"
            elif d["median"] < 0 and -d["median"] > d["p75"] - d["p25"]:
                verdict = "B lower beyond IQR only (check against an A/A run)"
            else:
                verdict = "no clear difference"
            print(f'  {m:8} median {d["median"]:+.0f}  IQR {d["p25"]:+.0f}..{d["p75"]:+.0f}  '
                  f'range {d["min"]:+.0f}..{d["max"]:+.0f}  {verdict if m.endswith("_ms") else ""}')


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--a", help="wiring A: REPO or REPO=SETTINGS.json")
    ap.add_argument("--b", help="wiring B for paired mode")
    ap.add_argument("--pairs", type=positive, default=7, help="timed trials per wiring (default 7)")
    ap.add_argument("--warmup", type=int, default=1, help="untimed trials per wiring first (default 1)")
    ap.add_argument("--command", default=DEFAULT_COMMAND, help="tool_input.command of the sample call")
    ap.add_argument("--transcript", help="sample transcript copied into each scratch HOME")
    ap.add_argument("--json", help="write the full result here")
    ap.add_argument("--no-namespace", action="store_true", help="skip the Linux PID namespace")
    ap.add_argument("--trust-commands", action="store_true",
                    help="run settings commands as written (fixtures you wrote only)")
    ap.add_argument("--steps", default="PreToolUse:Bash,PostToolUse:Bash",
                    help=f"events to run, in order (default PreToolUse:Bash,PostToolUse:Bash; all: {ALL_STEPS})")
    ap.add_argument("--loo", action="store_true",
                    help="leave-one-out on --a: per step an A/A pass, then each hook's wait with and without it")
    ap.add_argument("--aa", type=positive, default=20, help="A/A pairs per step in --loo (default 20)")
    ap.add_argument("--loo-extend", type=int, default=40,
                    help="--loo: total pairs for a hook whose difference is within 2x the A/A IQR (default 40)")
    ap.add_argument("--max-load", type=float, default=0,
                    help="--loo: before each step wait while the 1-minute load is at or above this (0: no wait)")
    ap.add_argument("--max-load-wait", type=int, default=1800,
                    help="--max-load: seconds to wait per step before the run fails with exit 3 (default 1800)")
    ap.add_argument("--transcript-bytes", type=positive,
                    help="generate a synthetic transcript of about this size instead of --transcript")
    ap.add_argument("--mailbox-rows", type=positive,
                    help="give each scratch HOME the repo's formation CLI and a synthetic mailbox of this many rows "
                         "(run outside any tmux ancestry, or formation refuses the caller and hooks exit early)")
    ap.add_argument("--mailbox-case", choices=MAILBOX_CASES, default="unread",
                    help="--mailbox-rows: unread (2 rows to this worker), empty (none), or throttled "
                         "(mailbox_unread_advisor's state, stamped at trial start, says a probe just ran; only "
                         "PostToolUse honours it, and Stop cannot be measured: the stop gate blocks on the unread rows)")
    ap.add_argument("--mailbox-proof", action="store_true",
                    help="--mailbox-rows: wrap the CLI to count inbox scans and refused calls (adds a shell; "
                         "verification only, not timing)")
    ap.add_argument("--mailbox-template", help=argparse.SUPPRESS)
    ap.add_argument("--inner", help=argparse.SUPPRESS)
    ap.add_argument("--root", help=argparse.SUPPRESS)
    ap.add_argument("--shim", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    args.steps_text, args.steps = args.steps, parse_steps(args.steps)
    MAILBOX[:] = [None, "unread", False]  # set below for --mailbox-rows; main may run more than once in a process
    if args.max_load < 0:
        die("--max-load must be 0 (off) or positive")
    if args.transcript_bytes and args.transcript:
        die("--transcript and --transcript-bytes exclude each other")

    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(signum, on_signal)
    if args.inner:  # one trial inside the PID namespace; JSON to stdout
        MAILBOX[:] = [Path(args.mailbox_template) if args.mailbox_template else None, args.mailbox_case, args.mailbox_proof]
        row = trial(load_wiring(args.inner, args.trust_commands, args.steps), TOOL, args.command,
                    Path(args.root), args.transcript, args.shim, args.steps)
        print(json.dumps(row))
        return 0
    if not args.a:
        die("--a is required")
    if args.loo and args.b:
        die("--loo takes --a only")
    for spec in filter(None, (args.a, args.b)):
        load_wiring(spec, args.trust_commands, args.steps)  # validate before any trial
    args.pid_namespace = None if args.no_namespace else detect_namespace()

    # a signal between creating the root and arming the finally below would leave it behind
    stoppers = {signal.SIGTERM, signal.SIGHUP, signal.SIGINT}
    signal.pthread_sigmask(signal.SIG_BLOCK, stoppers)
    root = Path(tempfile.mkdtemp(prefix="measure_hook_cost."))
    result = {"host": platform.node().split(".")[0], "load_start": load_average(),
              "pid_namespace": bool(args.pid_namespace), "tool": TOOL, "command": args.command,
              "steps": args.steps_text, "order": []}
    specs = {"a": args.a, **({"b": args.b} if args.b else {})}
    completed = False
    try:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, stoppers)  # one held back is handled here
        if args.transcript_bytes:
            synthetic = Path(tempfile.mkdtemp(prefix="measure_hook_transcript.")) / "transcript.jsonl"
            args.transcript = str(synthetic)  # set first: the finally below removes it
            synthetic_transcript(synthetic, args.transcript_bytes)
        if args.mailbox_rows:
            MAILBOX[0] = Path(tempfile.mkdtemp(prefix="measure_hook_mailbox.")) / "log.jsonl"
            MAILBOX[1:] = [args.mailbox_case, args.mailbox_proof]
            synthetic_mailbox(MAILBOX[0], args.mailbox_rows, 0 if args.mailbox_case == "empty" else 2)
            result["mailbox"] = {"rows": args.mailbox_rows, "bytes": MAILBOX[0].stat().st_size,
                                 "case": args.mailbox_case, "proof": args.mailbox_proof}
        result["transcript"] = (
            {"kind": "synthetic" if args.transcript_bytes else "file",
             "bytes": os.path.getsize(args.transcript)} if args.transcript else {"kind": "empty", "bytes": 0})
        if args.loo:
            wiring = load_wiring(args.a, args.trust_commands, args.steps)
            result["shim"] = run_trial(args.a, args, root, True, wiring)
            result["loo"] = {}
            for step in args.steps:
                waited, busy = 0, None
                while args.max_load:  # each step starts on a quiet host
                    load = load_average()
                    if load is None:
                        busy = "the load average cannot be read"
                    elif load[0] < args.max_load:
                        break
                    elif waited >= args.max_load_wait:
                        busy = f"1-minute load {load[0]} stayed at or above {args.max_load} for {waited} s"
                    if busy:
                        break
                    time.sleep(15)
                    waited += 15
                if busy:
                    result["load_failure"] = f"{step_label(*step)}: {busy}"
                    break
                warm = [run_trial("", args, root, False, wiring, (step,)) for _ in range(args.warmup)]
                result["loo"][step_label(*step)] = loo_step(wiring, step, args, root)
                result["loo"][step_label(*step)].update(
                    warmup_failures=[f for r in warm for f in r["failures"]], load_wait_s=waited,
                    load_end=load_average())
            specs = {}
        for name, spec in specs.items():
            result[name] = {"spec": spec, "shim": run_trial(spec, args, root, shim=True), "trials": [],
                            "warmup": []}
            for _ in range(args.warmup):
                row = run_trial(spec, args, root, shim=False)
                result[name]["warmup"].append({"failures": row["failures"]})
        for i in range(args.pairs if specs else 0):
            order = list(specs) if i % 2 == 0 else list(reversed(specs))
            result["order"].append("".join(order))
            for name in order:
                result[name]["trials"].append(run_trial(specs[name], args, root, shim=False))
        completed = True
    finally:
        stop_all()  # nothing this runner started may write into root while it is removed
        if args.transcript_bytes and args.transcript:
            shutil.rmtree(Path(args.transcript).parent, ignore_errors=True)
        if MAILBOX[0]:
            shutil.rmtree(MAILBOX[0].parent, ignore_errors=True)
        why = remove_root(root, completed)
        if why:
            print(f"measure_hook_cost: {root} not removed: {why}; nothing was killed. "
                  "Stop it and remove the directory.", file=sys.stderr)
            result["left_running"] = True
    result["load_end"] = load_average()
    for name in specs:
        result[name]["summary"] = summarize(result[name]["trials"])
    invalid = any(r["failures"] for name in specs
                  for r in [result[name]["shim"], *result[name]["warmup"], *result[name]["trials"]])
    if "loo" in result:
        invalid = bool(result["shim"]["failures"]) or "load_failure" in result or any(
            s["invalid"] or s["warmup_failures"] for s in result["loo"].values())
    if "b" in specs:
        pairs = [(a, b) for a, b in zip(result["a"]["trials"], result["b"]["trials"])
                 if not a["failures"] and not b["failures"]]
        result["valid_pairs"], result["invalid_pairs"] = len(pairs), args.pairs - len(pairs)
        result["paired"] = {}
        for m in METRICS:
            diffs = [b[m] - a[m] for a, b in pairs
                     if a.get(m) is not None and b.get(m) is not None]
            if diffs:
                result["paired"][m] = spread(diffs)
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=1))
    report(result)
    if result.get("left_running"):
        return 4
    if invalid:
        print("\nINVALID trials above: the run does not measure the wiring as given", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
