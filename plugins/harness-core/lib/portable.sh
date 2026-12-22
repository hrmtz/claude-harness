#!/bin/bash
# Canonical copy. Keep the formation and rails lib/portable.sh copies identical.
# Use -c for commands that must inherit the caller's stdin.

h_sha256() {
    python3 -I -c '
import hashlib, sys
digest = hashlib.sha256()
with (sys.stdin.buffer if sys.argv[1] == "-" else open(sys.argv[1], "rb")) as src:
    for block in iter(lambda: src.read(1024 * 1024), b""):
        digest.update(block)
print(digest.hexdigest())
' "$1"
}

h_realpath() {
    python3 -I -c '
import pathlib, sys
path = pathlib.Path(sys.argv[1]).resolve()
if not sys.argv[1] or not path.parent.is_dir():
    sys.exit(1)
print(path)
' "$1"
}

h_mtime() {
    python3 -I -c 'import os, sys; print(os.stat(sys.argv[1]).st_mtime_ns // 10**9)' "$1"
}

h_timeout() {
    local saved_traps supervisor status=0 _h_timeout_signal=
    saved_traps=$(trap -p INT TERM)
    python3 -I -c '
import math, os, signal, subprocess, sys
duration = sys.argv[1]
try:
    seconds = float(duration[:-1] if duration.endswith("s") else duration)
except ValueError:
    sys.exit(125)
if not math.isfinite(seconds) or seconds < 0:
    sys.exit(125)

child = None
interrupted = 0

def kill_group():
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass

def interrupt(signum, frame):
    global interrupted
    interrupted = signum
    if child is not None and child.returncode is None:
        kill_group()

signal.signal(signal.SIGTERM, interrupt)
signal.signal(signal.SIGINT, interrupt)
# Shell process substitutions pass their input as inherited /dev/fd paths.
try:
    child = subprocess.Popen(sys.argv[2:], start_new_session=True, close_fds=False)
except FileNotFoundError:
    sys.exit(127)
except PermissionError:
    sys.exit(126)
if interrupted:  # Signal arrived during Popen.
    kill_group()
try:
    status = child.wait(timeout=seconds or None)
except subprocess.TimeoutExpired:
    kill_group()
    child.wait()
    status = 124
if interrupted:
    sys.exit(128 + interrupted)
sys.exit(status if status >= 0 else 128 - status)
' "$@" <&0 &
    supervisor=$!
    # In `h_timeout ... &`, $! names Bash. Forward signals and wait for cleanup.
    trap '_h_timeout_signal=TERM; kill -TERM "$supervisor" 2>/dev/null || :; wait "$supervisor" || :' TERM
    trap '_h_timeout_signal=INT; kill -INT "$supervisor" 2>/dev/null || :; wait "$supervisor" || :' INT
    wait "$supervisor" || status=$?
    trap - INT TERM
    eval "$saved_traps"
    if [[ -n $_h_timeout_signal ]]; then
        # $$ still names the parent in a subshell. Bash 3.2 lacks BASHPID.
        kill -s "$_h_timeout_signal" "$(exec /bin/sh -c 'echo "$PPID"')"
    fi
    return "$status"
}

h_lock() {
    python3 -I -c '
import fcntl, subprocess, sys
with open(sys.argv[1], "a") as lock:
    fcntl.lockf(lock, fcntl.LOCK_EX)
    status = subprocess.call(sys.argv[2:], close_fds=False)
sys.exit(status if status >= 0 else 128 - status)
' "$@"
}

# Lock an inherited descriptor (-s/-x/-u, fd, optional wait in seconds).
# The shell keeps the open file description and its flock after Perl exits.
h_flock() {
    if [[ "$OSTYPE" != darwin* ]]; then
        if [[ $# == 3 ]]; then flock "$1" -w "$3" "$2"; else flock "$1" "$2"; fi
        return
    fi
    /usr/bin/perl -MFcntl=:flock -MTime::HiRes=time,sleep -e '
        my ($mode, $fd, $wait) = @ARGV;
        my $op = {"-s" => LOCK_SH, "-x" => LOCK_EX, "-u" => LOCK_UN}->{$mode} // exit 1;
        open my $fh, "<&=", $fd or die "lock fd $fd: $!";
        if (!defined $wait) { flock($fh, $op) or die "flock: $!"; exit }
        my $end = time + $wait;
        until (flock($fh, $op | LOCK_NB)) {
            exit 1 if !$!{EWOULDBLOCK} || time >= $end;
            sleep 0.05;
        }
    ' -- "$@"
}

h_detach() {
    python3 -I -c '
import subprocess, sys
subprocess.Popen(sys.argv[1:], start_new_session=True,
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
' "$@"
}

h_sed_inplace() {
    python3 -I -c '
import os, shutil, subprocess, sys, tempfile
path, expr = sys.argv[1:]
# Keep the original intact on failure and rename on the same filesystem.
with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(path))) as work:
    result = os.path.join(work, "result")
    with open(path, "rb") as src, open(result, "wb") as dst:
        status = subprocess.call(["sed", "-e", expr], stdin=src, stdout=dst)
    if status:
        sys.exit(status)
    shutil.copymode(path, result)
    os.replace(result, path)
' "$@"
}

# Epoch, local commit date, Formation ISO timestamp, or relative minutes.
h_date_parse() {
    python3 -I -c '
import datetime, re, sys, time
value = sys.argv[1].strip()
minutes = re.fullmatch(r"([+-]?\d+)\s+minutes?", value)
if re.fullmatch(r"@?[+-]?\d+", value):
    print(int(value.lstrip("@")))
elif minutes:
    print(int(time.time()) + 60 * int(minutes[1]))
else:
    try:
        stamp = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        sys.exit("h_date_parse: invalid date")
    print(int(stamp.timestamp()))
' "$1"
}
