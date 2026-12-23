"""Host 2 half of the Codex gate. Only a verified turn authorizes a briefing frame."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codex_gate as gate


def launch(sid, *args):
    # Login startup can select a different profile and PATH from the SSH helper.
    state = Path(os.environ["FORMATION_REMOTE_DIR"]) / "s" / sid
    server, pane = (state / "pane").read_text().split()
    launcher = (os.environ.get("CODEX_CACHE_SAFE_BIN") or shutil.which("codex-cache-safe")
                or str(Path(__file__).resolve().parents[2] / "harness-core/bin/codex-cache-safe"))
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    job = dict(id=os.environ["FORMATION_SELF"], parent_id=os.environ["FORMATION_PARENT"],
               parent_pane="", host=os.environ["FORMATION_HOST_LABEL"], session_id=sid,
               pane_id=pane, server=server, mux=os.environ["FORMATION_REMOTE_TMUX"],
               pid=str(os.getppid()), cli_pid=os.getpid(), home=str(home), launcher=launcher,
               path=os.environ["PATH"], real=os.environ.get("CODEX_REAL_BIN"))
    if not os.path.isabs(launcher) or gate.pane_check(job):
        raise ValueError
    with (state / "codex").open("x") as stream:
        json.dump(job, stream)
    os.environ["CODEX_HOME"] = str(home)
    os.execv(launcher, [launcher, *args, gate.prompt(sid)])


def owns_rollout(pid, path):
    # --no-daemon keeps the rollout open in the exact process exec'd in this pane.
    if sys.platform == "darwin":
        result = subprocess.run(
            ["/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), "-Fp", path],
            timeout=5, text=True, capture_output=True)
        return result.returncode == 0 and f"p{pid}" in result.stdout.splitlines()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            if fd.samefile(path):
                return True
        except FileNotFoundError:
            continue
    return False


def read_delivery(binding):
    frame = sys.stdin.buffer.read(1024 + 65536 + 262144 + 1)
    header, body = frame.split(b"\n\n", 1)
    version, target, sizes = header.split(b"\n", 2)
    if version != b"FORMATION-CODEX 1" or target != binding.encode():
        raise ValueError
    match = re.fullmatch(rb"len=([1-9][0-9]{0,4})\nblen=([1-9][0-9]{0,5})"
                         rb"\nsha256=([0-9a-f]{64})", sizes)
    if not match or b"\0" in body:
        raise ValueError
    size, length = int(match[1]), int(match[2])
    if (size > 65536 or length > 262144 or len(body) != size + length
            or hashlib.sha256(body[size:]).hexdigest().encode() != match[3]):
        raise ValueError
    return body[:size].decode(), body[size:]


@contextmanager
def queue_refusals(receipt):
    # Host 1 may retry after an explicit refusal only for this exact attempt.
    try:
        yield
    except gate.QueueRefused:
        print(receipt + " held=queue_refused")


def remote(verb, directory, mux, worker, sid, host, pane, parent, nonce, thread=None):
    root = Path(directory)
    state = root / "s" / sid
    pending = state / "codex"
    proof = state / "proof"
    if str(uuid.UUID(nonce)) != nonce:
        raise ValueError
    binding = f"worker={worker} host={host} spawn={sid} pane={pane} nonce={nonce}"
    receipt = f"ok verb={verb} {binding}"
    if verb == "deliver":
        receipt += f" thread={thread}"
    with pending.open() as stream, queue_refusals(receipt):
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        job = json.load(stream)
        if (not os.path.samefile(pending, stream.fileno()) or
                (worker, sid, host, pane, parent, mux) !=
                tuple(job[k] for k in ("id", "session_id", "host", "pane_id", "parent_id", "mux"))):
            raise ValueError
        os.environ["PATH"] = job["path"]
        os.environ.pop("CODEX_REAL_BIN", None)
        if job["real"]:
            os.environ["CODEX_REAL_BIN"] = job["real"]

        def lookup(home, spawn):
            if ((root / "w" / worker).read_text() != spawn + "\n" or (state / "exited").exists()
                    or (state / "pane").read_text() != f'{job["server"]} {pane}\n'):
                raise ValueError
            binding = gate.find_thread(home, spawn)
            if binding:
                current, path = binding
                pinned = state / "thread"
                if not owns_rollout(job["cli_pid"], path):
                    raise ValueError
                if not pinned.exists():
                    with pinned.open("x") as dst:
                        dst.write(current)
                if pinned.read_text() != current:
                    raise ValueError
            return binding

        if verb == "gate":
            (state / ("attempt-" + nonce)).touch(exist_ok=False)
            proof.unlink(missing_ok=True)
            result = gate.check(job, nonce, lookup=lookup)
            if not result.endswith(" " + nonce):
                print(f"{receipt} held={result}")
                return
            thread = result.split()[0]
            proof.write_text(f"{thread} {nonce} {time.monotonic()}")
            print(f"{receipt} briefing={directory}/b/{sid}.md thread={thread}")
            return

        bound, challenge, passed = proof.read_text().split()
        proof.unlink()
        try:
            if (bound, challenge) != (thread, nonce):
                raise ValueError
            seed, content = read_delivery(f"{binding} thread={thread}")
        except ValueError:
            print(receipt + " held=binding")
            return
        briefing = root / "b" / (sid + ".md")
        with gate.ready_queue(job, thread) as ready, (root / "lock").open() as lock:
            # Serialize only the final handoff with close. Never wait for a turn under this lock.
            try:
                gate.lock_delivery(lock, fcntl.LOCK_SH)
                gate.recheck(job, thread, nonce, lookup)
                if not 0 <= time.monotonic() - float(passed) < 60:
                    raise ValueError
            except (ValueError, BlockingIOError):
                print(receipt + " held=binding")
                return
            with briefing.open("xb") as dst:
                dst.write(content)
            try:
                sending = gate.enqueue_once(ready, seed, pending)
            except gate.QueueRefused:
                briefing.unlink()
                raise
            os.unlink(sending)
            subprocess.run([mux, "set-option", "-pu", "-t", pane, "@formation_gate"],
                           stdout=subprocess.DEVNULL, timeout=2)
            print(receipt)


if __name__ == "__main__":
    os.umask(0o077)
    action = sys.argv[1]
    try:
        if action == "launch":
            launch(*sys.argv[2:])
        else:
            remote(*sys.argv[1:])
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError,
            StopIteration, sqlite3.Error, subprocess.SubprocessError):
        # A queue exit after exec is ambiguous. Never describe it as a refusal.
        sys.exit(1)
