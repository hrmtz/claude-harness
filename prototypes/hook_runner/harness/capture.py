"""Shim for the 7a test copy only. Return only the original guard's answer."""
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bindings import dump, fault_env, prepare
from faults import SYSTEM_DIRS

def plan_root(script):
    """<root>/runner/harness/capture.py, kept logical: the plan never sees a resolved root."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(script)))).rstrip("/")


ROOT = plan_root(__file__)


def guard_bash(prefix):
    """/bin/bash in containers. Natively the runner's recorded hook-PATH bash, read from
    <root>/runner/bash: the host writes it before the sandbox starts, and the sandbox
    cannot write below runner. Guard tests may clear the environment, so not from there."""
    if not prefix:
        return "/bin/bash"
    bash = Path(prefix + "/runner/bash").read_text()
    if not (bash.startswith("/") and os.path.isfile(bash) and os.access(bash, os.X_OK)):
        raise ValueError("capture-bash")
    return bash


def main():
    root = Path(ROOT + "/work/capture")
    d = root / f"{time.time_ns()}-{os.getpid()}"
    d.mkdir()
    test = (root / ".current_test").read_text()
    bash = guard_bash(ROOT)
    with (root / "started.tsv").open("a") as f:
        f.write(f"{d.name}\t{test}\n")
    env = dict(os.environ)
    first = env["PATH"].split(":", 1)[0]
    stubs = first if first not in SYSTEM_DIRS else None
    data = sys.stdin.buffer.read()
    prepare(d, data, env, os.getcwd(), test, stubs)

    # The kill test kills the original process group. Keep its waiter outside
    # that group so -SIGKILL is measured, never inferred from a missing file.
    pgid = os.getpgrp()
    waiter = os.fork()
    if not waiter:
        os.setpgid(0, 0)
        real = Path(sys.argv[1]).with_name("bash_command_guard.real.sh")
        proc = subprocess.run([bash, str(real), *sys.argv[2:]], input=data,
                              capture_output=True, env=env, process_group=pgid, timeout=30)
        dump(d, "old", proc)
        os._exit(0)

    # A replayed hang can take two deadlines (guard and explain). The tests
    # time the old guard alone, so finish the twin in its own session.
    if not os.fork():
        os.setsid()
        with open(os.devnull, "r+b") as null:
            for fd in (0, 1, 2):
                os.dup2(null.fileno(), fd)

        def answer(side, environ):
            def run(mode):
                return subprocess.run([ROOT + "/work/bin/harness-check", mode], input=data,
                                      capture_output=True, env=environ, timeout=30)
            dump(d, side, run("bash-guard"), run("explain"))

        answer("new", env)
        if stubs:
            answer("new_fault", fault_env(d, env))
        os._exit(0)

    if os.waitpid(waiter, 0)[1]:
        sys.exit(125)
    sys.stdout.buffer.write((d / "old.out").read_bytes())
    sys.stderr.buffer.write((d / "old.err").read_bytes())
    sys.exit(int((d / "old.rc").read_text()))


if __name__ == "__main__":
    main()
