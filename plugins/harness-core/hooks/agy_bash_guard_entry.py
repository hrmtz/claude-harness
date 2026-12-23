"""agy-only Bash guard check, run by agy_bash_guard_entry.sh (#495).

agy reads any nonzero exit, a timeout or invalid JSON from a PreToolUse hook as
allow. This runs the shared guard and prints exactly one line for the wrapper:
"allow" or "deny <JSON>", the JSON built here with json.dumps. Anything that is
not a clean guard verdict becomes a deny:

- An allow is the guard's exit 0 with empty stdout, which an empty or broken
  file can also produce. So the guard and the files it loads must first match
  agy_bash_guard.sha256 (the copy agy installed is the checkout that was tested).
- A deny is forwarded only when the guard's stdout decodes as exactly one
  {"decision": "deny", "reason": <non-empty string>} object.

    python3 agy_bash_guard_entry.py --write-pins   # after changing a pinned file
"""
import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
import time

START = time.monotonic()
HOOKS = os.path.dirname(os.path.abspath(__file__))
PINS = os.path.join(HOOKS, "agy_bash_guard.sha256")
GUARD = "bash_command_guard.sh"
# What the guard loads at run time, relative to hooks/. test_agy_guard_entry.py
# checks that every file these load by name is listed.
FILES = (GUARD, "lib.sh", "../lib/portable.sh", "guard_heredocs.py", "credential_patterns.sh",
         "credential_file_read_guard.sh", "grep_files.py")
# Counted from START: the wrapper kills this check at 3.6 s, and the guard, in
# its own session, must be gone before that. The guard refuses by itself at 3 s.
GUARD_LIMIT = 3.3


def read(path):
    """A regular file's bytes. O_NONBLOCK: a FIFO in place of a pinned file
    fails at once instead of waiting for a writer."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with open(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is not a regular file")
        return f.read()


def digest(name):
    return hashlib.sha256(read(os.path.join(HOOKS, name))).hexdigest()


def pinned():
    try:
        pins = dict(line.split("  ", 1)[::-1] for line in read(PINS).decode().splitlines())
        return {name.strip(): value for name, value in pins.items()} == {n: digest(n) for n in FILES}
    except (OSError, ValueError):
        return False


def verdict():
    if not pinned():
        return "deny", "The Bash guard files differ from their pins. Reinstall harness-core: agy plugin install."
    proc = subprocess.Popen(["bash", os.path.join(HOOKS, GUARD)], stdout=subprocess.PIPE,
                            start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=max(0, START + GUARD_LIMIT - time.monotonic()))
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        return "deny", "Bash guard timed out."
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # no guard process outlives the hook
        except OSError:
            pass
    if proc.returncode != 0:
        return "deny", f"Bash guard failed (status {proc.returncode})."
    if not out:
        return "allow", None
    try:
        answer = json.loads(out.decode("utf-8"))
    except ValueError:
        answer = None
    if (isinstance(answer, dict) and set(answer) == {"decision", "reason"} and answer["decision"] == "deny"
            and isinstance(answer["reason"], str) and answer["reason"]):
        return "deny", answer["reason"]
    return "deny", "Bash guard gave no agy decision."


def main():
    if sys.argv[1:] == ["--write-pins"]:
        with open(PINS, "w") as f:
            f.writelines(f"{digest(n)}  {n}\n" for n in FILES)
        return
    try:
        kind, reason = verdict()
    except Exception:  # any failure here must still deny
        kind, reason = "deny", "Bash guard check failed."
    if kind == "allow":
        print("allow")
    else:
        print("deny " + json.dumps({"decision": "deny", "reason": reason}))


if __name__ == "__main__":
    main()
