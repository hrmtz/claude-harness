"""Resolve one live tmux server. A pane number alone never selects a server."""
import json
import os
import subprocess
import sys


def live_pid(socket):
    """Probe only an explicit socket. A former server can leave its path behind."""
    if not isinstance(socket, str) or not socket.startswith("/") or any(c in socket for c in "\r\n\0"):
        return None
    try:
        actual = subprocess.check_output(["tmux", "-S", socket, "display-message", "-p", "#{pid}"],
                                         text=True, timeout=5, stderr=subprocess.DEVNULL).strip()
        if actual.isdecimal() and int(actual) > 1:
            return actual
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    return None


def try_bind(rows, *, same_server=False):
    """Prefer the registered server. Legacy rows need an explicit caller socket."""
    try:
        servers = {(r["tmux_socket"], str(r["tmux_server_pid"])) for r in rows
                   if "tmux_socket" in r or "tmux_server_pid" in r}
        if not servers or same_server:
            socket, pid, session = os.environ.get("TMUX", "").rsplit(",", 2)
            if not session.isdecimal():
                raise ValueError
            servers.add((socket, pid))
        (socket, pid), = servers
        if not pid.isdecimal() or int(pid) <= 1 or live_pid(socket) != pid:
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError, OSError):
        return None
    os.environ["TMUX"] = f"{socket},{pid},0"
    return int(pid)


def bind(rows, *, same_server=False):
    pid = try_bind(rows, same_server=same_server)
    if pid is None:
        print("formation: REFUSED (exit 8): missing, ambiguous or stale tmux server binding", file=sys.stderr)
        raise SystemExit(8) from None
    return pid


def command(*args):
    return ["tmux", "-S", os.environ["TMUX"].rsplit(",", 2)[0], *args]


if __name__ == "__main__":
    bind(json.loads(line) for line in sys.stdin if line.strip())
    print(os.environ["TMUX"])
