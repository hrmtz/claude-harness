"""agy-only Bash guard check, run by agy_bash_guard_entry.sh (#495).

agy reads any nonzero exit, a timeout or invalid JSON from a PreToolUse hook as
allow. This runs the shared guard and prints exactly one line for the wrapper:
"allow" or "deny <JSON>", the JSON built here with json.dumps. Anything that is
not a clean guard verdict becomes a deny:

- An allow is the guard's exit 0 with empty stdout, which an empty or cut-off
  file can also produce. So the guard and lib.sh must first be regular files
  that end with their known last lines (ENDINGS), which occur nowhere else in
  them: a file cut short ends otherwise.
- A deny is forwarded only when the guard's stdout decodes as exactly one
  {"decision": "deny", "reason": <non-empty string>} object.
"""
import json
import os
import stat
import subprocess
import time

START = time.monotonic()
HOOKS = os.path.dirname(os.path.abspath(__file__))
GUARD = "bash_command_guard.sh"
# The current last lines of each file. test_agy_hooks.py checks that they still
# are and occur once, so a change to either file's end fails CI rather than
# shipping an agy that denies every shell command.
ENDINGS = {
    GUARD: b'    emit_deny "$MSG"\nfi\n\nexit 0\n',
    "lib.sh": b"                  | .event.part.text)' 2>/dev/null \\\n        | head -n \"$n\"\n}\n",
}
# Counted from START, so this check answers just before the wrapper's 3.6 s
# group kill when start-up was quick. The inner body has no watchdog of its own.
GUARD_LIMIT = 3.3


def whole(name):
    """Whether hooks/<name> is a regular file with its known ending.
    O_NONBLOCK: a FIFO in its place fails at once instead of waiting.
    A symlink to a regular file is followed on purpose: installs may link."""
    try:
        fd = os.open(os.path.join(HOOKS, name), os.O_RDONLY | os.O_NONBLOCK)
        with open(fd, "rb") as f:
            return stat.S_ISREG(os.fstat(fd).st_mode) and f.read().endswith(ENDINGS[name])
    except OSError:
        return False


def deny_reason(out):
    try:
        answer = json.loads(out.decode("utf-8"))
    except ValueError:
        return None
    if (isinstance(answer, dict) and set(answer) == {"decision", "reason"} and answer["decision"] == "deny"
            and isinstance(answer["reason"], str) and answer["reason"]):
        return answer["reason"]
    return None


def verdict():
    if not all(whole(name) for name in ENDINGS):
        return "deny", "The Bash guard files are missing or cut short. Reinstall harness-core: agy plugin install."
    # The guard runs as its own inner body: its outer part would move the body
    # and its watchdog into process groups of their own (set -m), out of reach
    # of the wrapper's group kill. Here the guard and everything it starts stay
    # in this check's group, and the wrapper kills that group when it is done.
    proc = subprocess.Popen(["bash", os.path.join(HOOKS, GUARD)], stdout=subprocess.PIPE,
                            env=dict(os.environ, BASH_COMMAND_GUARD_INNER=str(os.getpid())))
    try:
        out, _ = proc.communicate(timeout=max(0, START + GUARD_LIMIT - time.monotonic()))
    except subprocess.TimeoutExpired:
        proc.kill()
        return "deny", "Bash guard timed out."
    if proc.returncode != 0:
        return "deny", f"Bash guard failed (status {proc.returncode})."
    if out:
        return "deny", deny_reason(out) or "Bash guard gave no agy decision."
    return "allow", None


def main():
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
