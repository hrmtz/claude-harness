#!/usr/bin/env python3
"""#538 deploy gate. Run python3 -IB plugins/harness-formation/tests/bench_route_lock.py.

Requires the #597 merge and its first parent in local git history. Only private
tmux servers, fixture homes and versions extracted from this repository are used.
"""
import collections
import contextlib
import fcntl
import importlib.util
import json
import os
import shlex
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve()
PLUGIN = Path("plugins/harness-formation")
MERGE = "baffac929d6f4a75cd6855ba701255da881223c9"
N = 50
PYTHON = [sys.executable, "-IB", str(HERE)]
LOCKS = ("formation", "formation/registry.lock", "requests/events.jsonl.lock", "mailbox/log.jsonl.lock")
WRITES = ("before.json", "pending", "option1", "option2", "registry.jsonl",
          "remote_registry.jsonl", "log.jsonl", "log.jsonl.seq", "events.jsonl", "plan.json", "clear")


def module_at(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def extract(directory, ref):
    git = ["git", "-C", str(HERE.parents[3])]
    sha = subprocess.check_output([*git, "rev-parse", "--verify", ref], text=True).strip()
    directory.mkdir()
    paths = [PLUGIN / "bin/formation", PLUGIN / "lib"]
    if ref == MERGE:
        paths.append(PLUGIN / "tests/test_reparent.py")
    archive = subprocess.check_output([*git, "archive", sha, "--", *paths])
    subprocess.run(["tar", "-xf", "-", "-C", directory], input=archive, check=True)
    return sha, directory / PLUGIN / "bin/formation"


def worker(parent, before, after, name):
    root = Path(os.environ["HOME"])
    for label, cli in (("before", before), ("after", after)):
        trial = root / label
        env = dict(os.environ, FORMATION_BIN=cli, FORMATION_HOME=str(trial),
                   FORMATION_SELF=name, FORMATION_SESSION_ID="sid-" + name,
                   FORMATION_PARENT="old", FORMATION_PARENT_PANE=parent)
        with (trial / "gate").open() as gate:
            (trial / (name + ".ready")).write_text("1")
            fcntl.flock(gate, fcntl.LOCK_SH)
        # The driver bounds the wait. A subprocess timeout can quantize short timings.
        with (trial / (name + ".err")).open("wb") as err:
            start = time.monotonic_ns()
            result = subprocess.run([cli, "report", "measurement"], env=env,
                                    stdout=subprocess.DEVNULL, stderr=err)
            end = time.monotonic_ns()
        (trial / name).write_text(json.dumps([start, end, result.returncode]))
    # Keep the pane population constant until the last report completes.
    with (root / (name + ".fifo")).open() as release:
        release.readline()


def measure(f, fixture, before, after):
    names = [f"meter-{n:02d}" for n in range(N)]
    failures = []
    f.driver = f.root / "meter"
    args = shlex.join([*PYTHON, "worker", f.panes["old"], str(before[1]), str(after[1])])
    f.driver.write_text('exec ' + args + ' "$1"\n')
    with contextlib.ExitStack() as stack:
        gates = {}
        for label in ("before", "after"):
            trial = f.root / label
            (trial / "formation").mkdir(parents=True)
            gates[label] = stack.enter_context((trial / "gate").open("w"))
            fcntl.flock(gates[label], fcntl.LOCK_EX)
        template = fixture.load(f.registry)[0]
        rows = []
        for name in names:
            f.add_pane(name)
            f.option(name, "parent_id", "old")
            f.option(name, "parent_pane", f.panes["old"])
            rows.append(dict(template, id=name, pane_id=f.panes[name], session_id="sid-" + name,
                             relay_state="DEAD", relay_pid=None))

        for label, (sha, _) in (("before", before), ("after", after)):
            trial = f.root / label
            fixture.dump(trial / "formation/registry.jsonl", rows)
            for name in names:
                fixture.wait_for(trial / (name + ".ready"))
            fcntl.flock(gates[label], fcntl.LOCK_UN)
            for name in names:
                fixture.wait_for(trial / name)
            samples = [json.loads((trial / name).read_text()) for name in names]
            counts = collections.Counter(rc for _, _, rc in samples)
            counts.setdefault(75, 0)
            elapsed = [(end - start) / 1e6 for start, end, _ in samples]
            last_start = max(start for start, _, _ in samples)
            overlap = sum(end > last_start for _, end, _ in samples)
            log = trial / "mailbox/log.jsonl"
            mail = fixture.load(log) if log.exists() else []
            delivered = [r["from"] for r in mail if r["to"] == "old"
                         and r["session_id"] == "sid-" + r["from"]]
            print(f"{label}={sha} n={N} median_ms={statistics.median(elapsed):.3f} "
                  f"max_ms={max(elapsed):.3f} exits={dict(sorted(counts.items()))} "
                  f"overlap={overlap}/{N} delivered={len(set(delivered))}/{N}", flush=True)
            for name, (_, _, code) in zip(names, samples):
                if code:
                    detail = (trial / (name + ".err")).read_text(errors="replace")
                    print(f"{label} {name} exit={code} {detail[:250]}", flush=True)
            if (overlap != N or counts[0] != N or sorted(delivered) != names or
                    sorted(r["seq"] for r in mail) != list(range(1, N + 1))):
                failures.append(label)
        for name in names:
            os.write(f.fifos[name], b"exit\n")
    if not failures:
        print(f"PASS {2*N}/{2*N} reports delivered once, 0/{2*N} busy exits", flush=True)
    return failures


def blocked(path):
    # Every probe opens a separate description and makes a single nonblocking attempt.
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def kill_owner(command, env, expected):
    paths = [Path(env["FORMATION_HOME"]) / lock for lock in LOCKS]
    with subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as owner:
        try:
            deadline = time.monotonic() + 15
            while True:
                pid, status = os.waitpid(owner.pid, os.WNOHANG | os.WUNTRACED)
                if pid:
                    if os.WIFSTOPPED(status) and os.WSTOPSIG(status) == signal.SIGSTOP:
                        break
                    owner.returncode = os.waitstatus_to_exitcode(status)
                    raise AssertionError(f"owner exited before stop ({owner.returncode})")
                if time.monotonic() > deadline:
                    raise AssertionError("owner did not reach lock checkpoint")
                time.sleep(.005)
            held = [blocked(p) for p in paths]
        finally:
            owner.kill()
        rc = owner.wait()
        remaining = [blocked(p) for p in paths]
    if rc != -signal.SIGKILL or held != [n < expected for n in range(len(LOCKS))] or any(remaining):
        raise AssertionError(f"signal={rc} held={held} remaining={remaining}")


def stop_at_write(cli, stage, pane, hid):
    """Instrument only this private foreground owner, like test_reparent.fault."""
    home = Path(os.environ["FORMATION_HOME"])
    handoff = module_at(Path(cli).parents[1] / "lib/reparent.py")
    lock, replace, tmux, clear = handoff.locked, handoff.replace, handoff.tmux, handoff.clear_pending

    def checkpoint(point):
        if point == stage:
            os.kill(os.getpid(), signal.SIGSTOP)

    @contextlib.contextmanager
    def locked(path, directory=False):
        with lock(path, directory):
            checkpoint(str(path.relative_to(home)))
            yield

    def publish(path, data):
        replace(path, data)
        checkpoint(path.name)

    def options(*args):
        if args[0] == "set-option" and stage in ("option1", "option2"):
            tmux(*(args[:args.index(";")] if stage == "option1" else args))
            checkpoint(stage)
        return tmux(*args)

    def complete(path):
        clear(path)
        checkpoint("clear")

    handoff.locked, handoff.replace, handoff.tmux, handoff.clear_pending = locked, publish, options, complete
    sys.argv = ["reparent", str(home), "old", pane, "--apply", hid]
    return handoff.main()


def stop_report(cli):
    # The real CLI takes the shared directory lock just before dispatch.
    hook = Path(os.environ["HOME"]) / "stop-report.sh"
    hook.write_text("""trap 'if [[ "$BASH_COMMAND" == cmd_report\\ * ]]; then kill -STOP "$$"; fi' DEBUG\n""")
    kill_owner([cli, "report", "interrupt"], dict(os.environ, BASH_ENV=str(hook)), 1)


def crashes(f, cli):
    stages = (*LOCKS, *WRITES, "report")
    for i, stage in enumerate(stages, 1):
        f.seed()
        f.option("worker", "parent_id", "old")
        f.option("worker", "parent_pane", f.panes["old"])
        if stage == "report":
            f.call("worker", "stop-report")
        else:
            hid = f.receipt(f.call("old", "reparent", "--approve", "old", "new", "worker", "remote"))
            kill_owner([*PYTHON, "apply", cli, stage, f.panes["old"], hid], f.env, min(i, len(LOCKS)))
        status = f.call("old", "status")
        if not {"worker", "sibling", "remote"} <= {s.split()[0] for s in status.splitlines() if s.strip()}:
            raise AssertionError(f"incomplete status after {stage}")
        if stage == "report":
            f.call("worker", "report", "after kill")
        else:
            f.call("old", "reparent", "--apply", hid)
            f.assertFalse((f.journal / "pending").exists())
            f.assertEqual(f.option("worker", "parent_id"), "new")
        print(f"PASS {i}/{len(stages)} SIGKILL {stage}: ownership, immediate exclusive locks, status, retry",
              flush=True)


def main():
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="route-lock-") as directory:
        root = Path(directory).resolve()
        before = extract(root / "before", MERGE + "^1")
        after = extract(root / "after", MERGE)
        cli = after[1]
        fixture = module_at(cli.parents[1] / "tests/test_reparent.py")
        # Run the report kill probe inside a registered pane with its own supervisor.
        adapter = root / "driver-cli"
        adapter.write_text('#!/bin/bash\nif [[ "$1" == stop-report ]]; then exec ' +
                           shlex.join([*PYTHON, "stop-report", str(cli)]) +
                           '; fi\nexec ' + shlex.quote(str(cli)) + ' "$@"\n')
        adapter.chmod(0o700)
        fixture.CLI = adapter
        f = fixture.Handoff()
        try:
            f.setUp()
            failures = measure(f, fixture, before, after)
            crashes(f, cli)
            if failures:
                sys.exit(f"report gate failed for {', '.join(failures)}")
        finally:
            f.doCleanups()


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    else:
        if (os.environ.get("FORMATION_TEST_FIXTURE") != "1" or
                os.environ.get("TMUX_TMPDIR") != os.environ["HOME"] or
                os.environ.get("FORMATION_HOME") != str(Path.home() / "state")):
            sys.exit("internal mode requires the private test fixture")
        sys.exit({"worker": worker, "apply": stop_at_write, "stop-report": stop_report}[sys.argv[1]](*sys.argv[2:]))
