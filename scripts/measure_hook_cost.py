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
EVENTS = ("PreToolUse", "PostToolUse")
TOOL = "Bash"
DISPATCHER_ID = "# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1"
FALLBACK_EXIT = 97
# The fallback branch of a dispatcher command, up to the dispatcher call.
FALLBACK = re.compile(r'(2>/dev/null \|\| ).*?(; (?:exec )?"\$\{HOME\}/\.local/bin/harness-hook" )')
DISPATCHER_SHAPE = re.compile(
    r'(test -z "\$\{ANTIGRAVITY_CONVERSATION_ID:-\}" && )?'
    r'test -x "\$\{HOME\}/\.local/bin/harness-hook" && '
    r"grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "
    r'"\$\{HOME\}/\.local/bin/harness-hook" 2>/dev/null \|\| exit 97; '
    r'(exec )?"\$\{HOME\}/\.local/bin/harness-hook" harness-[a-z-]+ hooks/[\w.-]+'
    r'( --hook)?( 2>/dev/null)?( \|\| exit 0)?')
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

    A trailing `|| exit 0` is dropped: live it hides a failing hook from
    Claude Code, here it would hide a broken trial."""
    cmd = FALLBACK.sub(rf"\g<1>exit {FALLBACK_EXIT}\g<2>", cmd, count=1)
    if not trust and not DISPATCHER_SHAPE.fullmatch(cmd):
        # the command itself is not printed: settings may carry arguments not meant for logs
        die(f"refusing a settings command outside the dispatcher shape ({where or 'unnamed'}; "
            "it could act outside the scratch HOME; --trust-commands overrides)")
    return re.sub(r" \|\| exit 0$", "", cmd)


def load_wiring(spec: str, trust: bool = False) -> dict:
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
                        # only the hooks a Bash call runs are checked and run
                        if event in EVENTS and matches(block.get("matcher"), TOOL):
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
    body = {
        "session_id": "00000000-0000-4000-8000-000000000000",
        "transcript_path": str(scratch / "transcript.jsonl"),
        "cwd": str(scratch / "work"),
        "permission_mode": "default",
        "hook_event_name": event,
        "tool_name": tool,
        "tool_input": {"command": command, "description": "sample"},
        "tool_use_id": tool_use_id,
    }
    if event == "PostToolUse":
        body["tool_response"] = {"stdout": "", "stderr": "", "interrupted": False, "isImage": False}
    return json.dumps(body).encode()


def make_shims(directory: Path, log: Path, real_path: str) -> None:
    directory.mkdir(parents=True)
    for name in SHIM_COMMANDS:
        real = shutil.which(name, path=real_path)
        if real:
            shim = directory / name
            shim.write_text(f'#!/bin/sh\necho "${{MEASURE_HOOK:-?}} {name}" >> "{log}"\nexec "{real}" "$@"\n')
            shim.chmod(0o755)


def scratch_home(root: Path, repo: Path, transcript: Path | None) -> Path:
    home = Path(tempfile.mkdtemp(prefix="trial.", dir=root))
    (home / ".local/bin").mkdir(parents=True)
    (home / ".local/bin/harness-hook").symlink_to(repo / "plugins/harness-core/bin/harness-hook")
    (home / "work").mkdir()
    (home / "tmp").mkdir()
    if transcript:
        shutil.copyfile(transcript, home / "transcript.jsonl")
    else:
        (home / "transcript.jsonl").touch()
    return home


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
    hooks, seen = [], set()
    for e in entries:  # Claude Code runs identical commands of one event once
        if e[0] == event and matches(e[1], tool) and e[2] not in seen:
            seen.add(e[2])
            hooks.append(e)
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
        env = dict(base_env, MEASURE_HOOK=f"{event}:{hook_label(cmd)}")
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
                          "exit": code, "stdout_bytes": len(out)}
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
    return {"event": event, "wait_ms": wait, "cpu_ms": cpu, "hooks": results, "threads": len(threads)}


def last_pid() -> int | None:
    try:
        return int(Path("/proc/sys/kernel/ns_last_pid").read_text())
    except (OSError, ValueError):
        return None


def trial(wiring: dict, tool: str, command: str, root: Path, transcript, shim: bool) -> dict:
    tool_use_id = "toolu_measure_" + uuid.uuid4().hex[:20]
    home = scratch_home(root, wiring["repo"], transcript)
    base_env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    base_env.update(HOME=str(home), TMPDIR=str(home / "tmp"), XDG_RUNTIME_DIR=str(home / "tmp"),
                    SHELL="/bin/bash", PYTHONDONTWRITEBYTECODE="1",
                    PATH=clean_path(home), CLAUDE_PROJECT_DIR=str(home / "work"))
    log = home / "shim.log"
    if shim:
        make_shims(home / "shims", log, base_env["PATH"])
        base_env["PATH"] = f"{home / 'shims'}{os.pathsep}{base_env['PATH']}"
    pid0 = last_pid() if os.getpid() == 1 else None
    # Without a PID namespace, count PIDs under strace in the untimed shim trial only.
    trace = shim and pid0 is None and platform.system() == "Linux" and shutil.which("strace") is not None
    events = []
    for ev in EVENTS:
        events.append(run_event(wiring["entries"], ev, tool, command, home, base_env, tool_use_id, trace))
        if any("failure" in h for h in events[-1]["hooks"]):
            break  # a denied or failed PreToolUse ends the call, as in Claude Code
    pid1 = last_pid() if pid0 is not None else None
    hooks = [h for ev in events for h in ev["hooks"]]
    row = {
        "hooks": len(hooks),
        "sum_ms": sum(h["ms"] for h in hooks),
        "wait_ms": sum(ev["wait_ms"] for ev in events),
        "cpu_ms": sum(ev["cpu_ms"] for ev in events),
        # the runner's own threads take PIDs in the namespace; they are not hook cost
        "pids": pid1 - pid0 - sum(ev["threads"] for ev in events) if pid0 is not None else (sum(h["pids"] for h in hooks) if trace else None),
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
    shutil.rmtree(home, ignore_errors=True)
    return row


def run_trial(spec: str, args, root: Path, shim: bool) -> dict:
    """Run one trial; afterwards the temporary root must be empty again, as the
    trial removed its HOME and trials never overlap."""
    row = one_trial(spec, args, root, shim)
    TRIALS_DONE.append(spec)
    if any(root.iterdir()):
        RECREATED.append(len(TRIALS_DONE))
    return row


def one_trial(spec: str, args, root: Path, shim: bool) -> dict:
    """Run one trial, in a fresh PID namespace when the host allows it."""
    if args.pid_namespace:
        cmd = [*args.pid_namespace, sys.executable, os.path.abspath(__file__), "--inner",
               spec, "--command", args.command, "--root", str(root)]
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
    return trial(load_wiring(spec, args.trust_commands), TOOL, args.command, root, args.transcript, shim)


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
    else:
        q1 = q3 = values[0]
    return {"median": statistics.median(values), "p25": q1, "p75": q3,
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
    ap.add_argument("--inner", help=argparse.SUPPRESS)
    ap.add_argument("--root", help=argparse.SUPPRESS)
    ap.add_argument("--shim", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(signum, on_signal)
    if args.inner:  # one trial inside the PID namespace; JSON to stdout
        row = trial(load_wiring(args.inner, args.trust_commands), TOOL, args.command, Path(args.root),
                    args.transcript, args.shim)
        print(json.dumps(row))
        return 0
    if not args.a:
        die("--a is required")
    for spec in filter(None, (args.a, args.b)):
        load_wiring(spec, args.trust_commands)  # validate before any trial
    args.pid_namespace = None if args.no_namespace else detect_namespace()

    # a signal between creating the root and arming the finally below would leave it behind
    stoppers = {signal.SIGTERM, signal.SIGHUP, signal.SIGINT}
    signal.pthread_sigmask(signal.SIG_BLOCK, stoppers)
    root = Path(tempfile.mkdtemp(prefix="measure_hook_cost."))
    result = {"host": platform.node().split(".")[0], "load_start": load_average(),
              "pid_namespace": bool(args.pid_namespace), "tool": TOOL, "command": args.command,
              "order": []}
    specs = {"a": args.a, **({"b": args.b} if args.b else {})}
    completed = False
    try:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, stoppers)  # one held back is handled here
        for name, spec in specs.items():
            result[name] = {"spec": spec, "shim": run_trial(spec, args, root, shim=True), "trials": [],
                            "warmup": []}
            for _ in range(args.warmup):
                row = run_trial(spec, args, root, shim=False)
                result[name]["warmup"].append({"failures": row["failures"]})
        for i in range(args.pairs):
            order = list(specs) if i % 2 == 0 else list(reversed(specs))
            result["order"].append("".join(order))
            for name in order:
                result[name]["trials"].append(run_trial(specs[name], args, root, shim=False))
        completed = True
    finally:
        stop_all()  # nothing this runner started may write into root while it is removed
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
