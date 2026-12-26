"""Formation typing facts (#891). Only the owner invokes install or remove."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import stat
import subprocess
import sys
import time

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
import tmux_server

HOOKS = {"send-keys": "FHKlMRXcNt", "paste-buffer": "dprSbst"}
ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
PANE = re.compile(r"%[0-9]+")
SERVER = re.compile(r"[0-9]+:[0-9]+")


def record_path():
    home = Path(os.environ.get("FORMATION_HOME") or Path.home() / ".formation")
    return home.absolute() / "typing.jsonl"


def digest(prompt):
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def open_record(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o077):
        os.close(fd)
        raise ValueError("expected a private regular typing record")
    return os.fdopen(fd, "ab", buffering=0) if flags & os.O_WRONLY else os.fdopen(fd, "rb")


def append(path, server, pane, **facts):
    if not (SERVER.fullmatch(server) and PANE.fullmatch(pane)):
        return
    with open_record(path, os.O_WRONLY | os.O_APPEND) as stream:
        # One ordered stream. Byte positions expose a trimmed prefix or a missing line.
        fcntl.flock(stream, fcntl.LOCK_EX)
        row = dict(offset=os.fstat(stream.fileno()).st_size, time=time.time_ns(),
                   server=server, pane=pane, **facts)
        data = (json.dumps(row, separators=(",", ":")) + "\n").encode()
        if stream.write(data) != len(data):
            raise OSError("incomplete typing record")


def hook_command(kind):
    # Only tmux's numeric IDs and literal flag letters reach the shell, never arguments.
    paths = [str(Path(sys.executable).resolve()), str(HERE), str(record_path())]
    if any(re.search(r"""['"#$\\\r\n]""", path) for path in paths):
        raise ValueError("unsupported character in tmux hook path")
    cmd = shlex.join([paths[0], "-IB", paths[1], "program", paths[2], kind])
    flags = "".join(f"#{{?hook_flag_{flag},{flag},}}" for flag in HOOKS[kind])
    return (f'run-shell -b "{cmd} #{{pid}}:#{{start_time}} #{{pane_id}} '
            f"'{flags}' >/dev/null 2>&1 || :\"")


def tmux(*args):
    return subprocess.check_output(tmux_server.command(*args), timeout=1, text=True,
                                   stderr=subprocess.DEVNULL).removesuffix("\n")


def configure(action):
    tmux_server.bind(())
    pending = []
    for kind in HOOKS:
        key = f"after-{kind}[891]"
        existing = tmux("show-options", "-gqHv", key)
        command = hook_command(kind)
        if existing and existing != command:
            sys.exit(f"refusing to replace another hook at {key}")
        if action == "install" and not existing:
            pending.append(("set-hook", "-g", key, command))
        if action == "remove" and existing:
            pending.append(("set-hook", "-gu", key))
    if action == "install":
        path = record_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        open_record(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY).close()
    for args in pending:
        tmux(*args)


def launch_argument(root, server, prompt):
    """Only inspect Claude on the caller's own path to this pane (#335)."""
    processes = {}
    for line in subprocess.check_output(["ps", "-axo", "pid=,ppid=,comm="], timeout=1).splitlines():
        fields = line.split(None, 2)
        if len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit():
            processes[int(fields[0])] = int(fields[1]), os.path.basename(fields[2].strip())
    pid, claude = os.getppid(), None
    for _ in range(64):
        parent, name = processes[pid]
        if name == b"claude" and claude is None:
            claude = pid
        if pid == root and parent == server and claude:
            if sys.platform == "darwin":
                from darwin_process import process_args
                argc, data = process_args(claude)
                args = data.split(b"\0", argc)
                if argc < 1 or len(args) != argc + 1:
                    raise ValueError("missing CLI arguments")
                args.pop()  # discard everything past argv
            else:
                args = Path(f"/proc/{claude}/cmdline").read_bytes().split(b"\0")
                if not args[0] or args[-1]:
                    raise ValueError("missing CLI arguments")
            return prompt.encode("utf-8") in args[1:]
        if pid <= 1 or pid == root:
            break
        pid = parent
    raise ValueError("unproven Claude pane")


def witness(payload):
    if (payload.get("hook_event_name") != "UserPromptSubmit" or payload.get("agent_id")
            or "turn_id" in payload or os.environ.get("PLUGIN_ROOT")
            or os.environ.get("HARNESS_CHASSIS", "claude") != "claude"):
        return
    session, prompt_id, prompt = payload["session_id"], payload["prompt_id"], payload["prompt"]
    if not (ID.fullmatch(session) and ID.fullmatch(prompt_id) and isinstance(prompt, str) and prompt):
        return
    socket, claimed, _ = os.environ["TMUX"].rsplit(",", 2)
    pane = os.environ["TMUX_PANE"]
    if not (socket.startswith("/") and claimed.isdecimal() and PANE.fullmatch(pane)):
        return
    # A session hook can shadow the global array. Read the effective entries on this pane.
    state, *hooks = tmux("display-message", "-p", "-t", pane,
                         "#{pid} #{start_time} #{pane_id} #{pane_pid} #{pane_pipe} #{synchronize-panes}\n"
                         "#{after-send-keys[891]}\n#{after-paste-buffer[891]}").split("\n")
    pid, start, target, root, pipe, sync = state.split()
    expected = [hook_command(kind) for kind in HOOKS]
    if (pid != claimed or pane != target or pipe not in ("0", "1") or sync not in ("0", "1")
            or not any(cmd == want for cmd, want in zip(hooks, expected))):
        return
    append(record_path(), f"{pid}:{start}", pane, kind="witness", session=session,
           prompt_id=prompt_id, digest=digest(prompt), hooks=hooks == expected,
           pipe=pipe == "1", sync=sync == "1", argv=launch_argument(int(root), int(pid), prompt))


if __name__ == "__main__":
    if sys.argv[1:] in (["install"], ["remove"]):
        configure(sys.argv[1])
        sys.exit(0)
    # A signal exit itself prints a diagnostic from the calling shell.
    signal.signal(signal.SIGALRM, lambda *_: sys.exit(0))
    signal.alarm(1)
    if sys.argv[1:] == ["witness"]:
        witness(json.load(sys.stdin))
    elif sys.argv[1:2] == ["program"]:
        path, kind, server, pane, flags = sys.argv[2:]
        if kind in HOOKS and all(flag in HOOKS[kind] for flag in flags):
            append(path, server, pane, kind=kind, flags=flags)
    else:
        sys.exit("usage: python3 -IB typing_record.py install|remove")
