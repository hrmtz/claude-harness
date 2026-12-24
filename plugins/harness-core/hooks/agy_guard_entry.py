"""agy-only PreToolUse check, run by agy_guard_entry.sh (#495, #691).

agy reads any nonzero exit, a timeout or invalid JSON from a PreToolUse hook as
allow. This runs the shared guard and prints exactly one line for the wrapper:
"allow" or "deny <JSON>", the JSON built here with json.dumps. Anything that is
not a clean guard verdict becomes a deny:

- An allow is the guard's exit 0 with empty stdout, which an empty or cut-off
  file can also produce. So the guard and its helpers must first be regular files
  that end with their known last lines (ENDINGS), which occur nowhere else in
  them: a file cut short ends otherwise.
- A deny is forwarded only when the guard's stdout decodes as exactly one
  {"decision": "deny", "reason": <non-empty string>} object.
"""
import json
import os
import stat
import subprocess
import sys
import time

START = time.monotonic()
HOOKS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HOOKS, "../bin"))
try:
    from harness_hook_size_gate import COMMAND_LIMIT, FILE_LIMIT
finally:
    sys.path.pop(0)

RAILS = os.path.normpath(os.path.join(HOOKS, "../../harness-rails/hooks"))
GUARD = "bash_command_guard.sh"
RAILS_GUARDS = {"pipeline_preflight_gate.sh", "phase_review_gate.sh"}
HELPERS = {"lib.sh", "hook_compat.py", "preflight_input.sh"}
FILE_TOOLS = {"write_to_file", "write_file", "replace_file_content", "edit_file"}
# The current last lines of each file. test_agy_hooks.py checks that they still
# are and occur once. Only these guards may be selected by a native manifest.
ENDINGS = {
    GUARD: b'    emit_deny "$MSG"\nfi\n\nexit 0\n',
    "lib.sh": b"                  | .event.part.text)' 2>/dev/null \\\n        | head -n \"$n\"\n}\n",
    "fabricated_user_turn_guard.py": b'\nif __name__ == "__main__":\n    raise SystemExit(_hook())\n',
    "subaruedit_hex_codec_guard.py": b'\nif __name__ == "__main__":\n    raise SystemExit(main())\n',
    "hook_compat.py": (b'== "MODEL":\n                text = row.get("content") if row.get("status") == "DONE" else None\n'
                       b'    return text if isinstance(text, str) else None\n'),
    "branch_policy_guard.sh": b"fi\n\nexit 0\n",
    "pg_rotation_propagation_guard.sh": b'    emit_deny "$MSG"\nfi\nexit 0\n',
    "credential_file_read_guard.sh": (b'context.\nDestination-bound delivery is not part of this slice; '
                                      b'handle emergency access outside agent tool output."\nemit_deny "$MSG"\n'),
    "check_zsh_reserved_vars.sh": b"fi\n\nexit 0\n",
    "check_psycopg_placeholders.sh": b"fi\n\nexit 0\n",
    "preflight_input.sh": b'    refuse_preflight() { cat >&2; exit 2; }\nfi\n[ -n "$CMD" ] || exit 0\n',
    "pipeline_preflight_gate.sh": "\n🔥 修造: $shuzo\nEOF\n".encode(),
    "phase_review_gate.sh": "\n# All 4 layers OK + within TODO threshold → allow\nexit 0\n".encode(),
}
# Counted from START, so this check answers just before the wrapper's 3.6 s
# group kill when start-up was quick. The inner body has no watchdog of its own.
GUARD_LIMIT = 3.3


def script(name):
    rails = name in RAILS_GUARDS or name == "preflight_input.sh"
    return os.path.join(RAILS if rails else HOOKS, name)


def whole(name):
    """Whether hooks/<name> is a regular file with its known ending.
    O_NONBLOCK: a FIFO in its place fails at once instead of waiting.
    A symlink to a regular file is followed on purpose: installs may link."""
    try:
        fd = os.open(script(name), os.O_RDONLY | os.O_NONBLOCK)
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


def size_refusal(raw):
    # The normalized shell command omits other arguments. Count the entire native object.
    call = json.loads(raw)["toolCall"]
    name, args = call["name"], call["args"]
    if not isinstance(name, str) or not name or not isinstance(args, dict):
        raise ValueError("invalid toolCall")
    limit = FILE_LIMIT if name in FILE_TOOLS else COMMAND_LIMIT
    size = len(json.dumps(args, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass"))
    if size > limit:
        return (f"The tool input is {size} bytes, over the {limit // 1024} KiB limit (#651). "
                "Split the command or write the content in smaller parts.")
    return None


def verdict(name):
    if name not in ENDINGS or name in HELPERS:
        return "deny", "Unknown agy guard."
    raw = sys.stdin.buffer.read()
    reason = size_refusal(raw)
    if reason:
        return "deny", reason
    python = name.endswith(".py")
    files = [name, "hook_compat.py" if python else "lib.sh"]
    if name in RAILS_GUARDS:
        files.append("preflight_input.sh")
    if not all(whole(f) for f in files):
        return "deny", "Guard files are missing or cut short. Reinstall the agy plugins."
    # The guard runs as its own inner body: its outer part would move the body
    # and its watchdog into process groups of their own (set -m), out of reach
    # of the wrapper's group kill. Here the guard and everything it starts stay
    # in this check's group, and the wrapper kills that group when it is done.
    env = dict(os.environ, BASH_COMMAND_GUARD_INNER=str(os.getpid())) if name == GUARD else None
    interpreter = [sys.executable, "-EsSB"] if python else ["bash"]
    proc = subprocess.Popen([*interpreter, script(name)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    try:
        out, _ = proc.communicate(raw, timeout=max(0, START + GUARD_LIMIT - time.monotonic()))
    except subprocess.TimeoutExpired:
        proc.kill()
        return "deny", "Guard timed out."
    if proc.returncode != 0:
        return "deny", f"Guard failed (status {proc.returncode})."
    if out:
        return "deny", deny_reason(out) or "Guard gave no agy decision."
    return "allow", None


def main():
    name = sys.argv[1] if len(sys.argv) == 2 else None
    try:
        kind, reason = verdict(name)
    except Exception:  # any failure here must still deny
        kind, reason = "deny", "Guard check failed."
    if kind == "allow":
        print("allow")
    else:
        # #495 used Python's default JSON. The direct guards used compact UTF-8.
        reply = {"decision": "deny", "reason": reason}
        encoded = json.dumps(reply) if name == GUARD else json.dumps(reply, ensure_ascii=False, separators=(",", ":"))
        print("deny " + encoded)


if __name__ == "__main__":
    main()
