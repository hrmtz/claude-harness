"""agy-only Bash guard check, run by agy_bash_guard_entry.sh (#495).

agy reads any nonzero exit, a timeout or invalid JSON from a PreToolUse hook as
allow. This runs the shared guard and prints exactly one line for the wrapper:
"allow" or "deny <JSON>", the JSON built here with json.dumps. Anything that is
not a clean guard verdict becomes a deny:

- An allow is the guard's exit 0 with empty stdout, which an empty or broken
  file can also produce. So the guard also gets a known-bad input (an empty
  agy command) at the same time, and the allow stands only if the guard turned
  that down with its own agy deny.
- A deny is forwarded only when the guard's stdout decodes as exactly one
  {"decision": "deny", "reason": <non-empty string>} object.
"""
import json
import os
import signal
import subprocess
import time

START = time.monotonic()
GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bash_command_guard.sh")
# Counted from START: the wrapper kills this check at 3.6 s, and the guard, in
# its own session, must be gone before that. The guard refuses by itself at 3 s.
GUARD_LIMIT = 3.3
# The guard refuses an empty agy command with its agy deny, and logs nothing.
CANARY = json.dumps({"conversationId": "canary", "hookEventName": "PreToolUse", "stepIdx": 0,
                     "toolCall": {"name": "run_command", "args": {"CommandLine": ""}}}).encode()


def start(stdin):
    return subprocess.Popen(["bash", GUARD], stdin=stdin, stdout=subprocess.PIPE, start_new_session=True)


def finish(proc, data=None):
    """(status, stdout), or None when the guard ran out of time."""
    try:
        out, _ = proc.communicate(data, timeout=max(0, START + GUARD_LIMIT - time.monotonic()))
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        return None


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
    procs = [start(None), start(subprocess.PIPE)]  # the hook's input, the canary
    try:
        real = finish(procs[0])
        canary = finish(procs[1], CANARY)
    finally:
        for proc in procs:
            try:
                os.killpg(proc.pid, signal.SIGKILL)  # no guard process outlives the hook
            except OSError:
                pass
            proc.wait()
    if real is None:
        return "deny", "Bash guard timed out."
    status, out = real
    if status != 0:
        return "deny", f"Bash guard failed (status {status})."
    if out:
        return "deny", deny_reason(out) or "Bash guard gave no agy decision."
    if canary is None or canary[0] != 0 or deny_reason(canary[1]) is None:
        return "deny", "Bash guard failed its self-check, so its allow is not trusted."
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
