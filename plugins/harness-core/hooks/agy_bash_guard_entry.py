"""agy-only Bash guard check, run by agy_bash_guard_entry.sh (#495).

agy reads any nonzero exit, a timeout or invalid JSON from a PreToolUse hook as
allow. This runs the shared guard and prints exactly one line for the wrapper:
"allow" or "deny <JSON>", the JSON built here with json.dumps. Anything that is
not a clean guard verdict becomes a deny:

- An allow is the guard's exit 0 with empty stdout, which an empty or broken
  file can also produce. So the guard also gets a known-bad input at the same
  time, one it denies only at its last step, and the allow stands only if the
  guard turned that down with that last step's deny.
- A deny is forwarded only when the guard's stdout decodes as exactly one
  {"decision": "deny", "reason": <non-empty string>} object.
"""
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time

START = time.monotonic()
GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bash_command_guard.sh")
# Counted from START: the wrapper kills this check at 3.6 s, and the guard, in
# its own session, must be gone before that. The guard refuses by itself at 3 s.
GUARD_LIMIT = 3.3
# A credential-file read: the guard denies it only at its last step (after the
# credential catalog, the value scan and the symlink scan), and that deny's
# reason ends with this phrase, which no crash or refusal message has.
CANARY = json.dumps({"conversationId": "canary", "hookEventName": "PreToolUse", "stepIdx": 0,
                     "toolCall": {"name": "run_command", "args": {"CommandLine": "cat ." + "env"}}}).encode()
CANARY_CLOSE = "次これで行こう。"


def start(stdin, home=None):
    env = cwd = None
    if home:  # the canary's hook log lands in a scratch HOME
        env, cwd = dict(os.environ, HOME=home), home
    return subprocess.Popen(["bash", GUARD], stdin=stdin, stdout=subprocess.PIPE, cwd=cwd, env=env,
                            start_new_session=True)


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
    scratch = tempfile.mkdtemp(prefix="agy-guard-canary-")
    procs = []
    try:
        procs = [start(None), start(subprocess.PIPE, scratch)]  # the hook's input, the canary
        real = finish(procs[0])
        canary = finish(procs[1], CANARY)
    finally:
        for proc in procs:
            try:
                os.killpg(proc.pid, signal.SIGKILL)  # no guard process outlives the hook
            except OSError:
                pass
            proc.wait()
        shutil.rmtree(scratch, ignore_errors=True)
    if real is None:
        return "deny", "Bash guard timed out."
    status, out = real
    if status != 0:
        return "deny", f"Bash guard failed (status {status})."
    if out:
        return "deny", deny_reason(out) or "Bash guard gave no agy decision."
    if canary is None or canary[0] != 0 or not (deny_reason(canary[1]) or "").endswith(CANARY_CLOSE):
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
