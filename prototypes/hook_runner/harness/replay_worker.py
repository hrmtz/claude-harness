"""One call, two guards. Only hashes and enumerated decisions cross back."""
import errno
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evidence import (CLIS, DECISIONS, HEX, Invalid, at, check_explain, check_ids, decision,
                      encode, hook_path, parse, read_rules, require, sha)
from gen_inputs import payload
from session_logs import EXCLUSIONS, IDENT, absolute, denominator, valid_tool_id

MATCHES = ("equal", "cd-error-text", "bash-nul-warning", "unexplained")
EMPTY = sha(b"")
PROBES = ("Body", "Symlink", "Sops", "AgyCwd")


# Read at call time: the native lane sets STAGE7_ROOT and STAGE7_PATH after import.
def root():
    return Path(at("/work/replay"))


def plugin():
    return at("/repo/plugins/harness-core")


def binary():
    return at("/build/harness-check")


def base():
    return {"HOME": str(root() / "home"), "TMPDIR": str(root() / "tmp"),
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PATH": hook_path("/usr/bin:/bin")}


def shell():
    """The live hook runs `exec bash`. The native lane resolves it on the hook PATH."""
    path = hook_path(None)
    if path is None:
        return "/bin/bash"
    # The runner recorded this bash. Refuse a PATH that resolves another one.
    found = shutil.which("bash", path=path)
    require(found is not None and found == os.environ.get("STAGE7_BASH"), "shell")
    return found


def request(call):
    cli, uid, sid, folder, cmd, turn = call
    require(cli in CLIS and valid_tool_id(cli, uid) and IDENT.fullmatch(sid) and
            folder and folder == absolute(folder) and isinstance(cmd, str) and cmd, "bad-call")
    cwd = str(root() / "cwd") + folder
    data, extra = payload(cli, cmd, cwd)
    env = {**base(), **extra}
    if cli == "agy":
        data["conversationId"] = sid
        data["toolCall"]["id"] = uid
        env.update(ANTIGRAVITY_CONVERSATION_ID=sid, PLUGIN_ROOT=plugin())
    elif cli == "grok":
        data.update(sessionId=sid, toolCallId=uid)
        env.update(GROK_SESSION_ID=sid, GROK_WORKSPACE_ROOT=cwd, HARNESS_CHASSIS=cli)
    else:
        data["session_id"] = sid
        if cli == "kimi":
            data["tool_call_id"] = uid
            env["HARNESS_CHASSIS"] = cli
        else:
            data["tool_use_id"] = uid
            if cli == "codex":
                env["PLUGIN_ROOT"] = plugin()
                if turn:
                    data["turn_id"] = turn
            else:
                data["transcript_path"] = env["HOME"] + "/.claude/projects/replay/" + sid + ".jsonl"
                env["CLAUDE_PLUGIN_ROOT"] = plugin()
    return json.dumps(data, ensure_ascii=False).encode(), env, cwd


def expectation(seq, call, data, env, cwd):
    identity = call[0], call[1], sha(data)
    return identity, sha(encode([seq, identity, env, cwd, "no-fault"]))


def execute(argv, data, env, cwd):
    # Reuse the same absolute paths, with a fresh empty filesystem for each side.
    top = root()
    top.mkdir(mode=0o700)
    try:
        for path in (env["HOME"], env["TMPDIR"], cwd):
            os.makedirs(path, mode=0o700)
        proc = subprocess.run(argv, env=env, cwd=cwd, input=data, capture_output=True,
                              timeout=10, start_new_session=True)
        return proc.returncode, proc.stdout, proc.stderr
    finally:
        shutil.rmtree(top)
        require(not os.path.lexists(top), "cleanup")


def run_pair(seq, call, rules, pins, control=None):
    data, env, cwd = request(call)
    identity, binding = expectation(seq, call, data, env, cwd)
    modes = {"old": [shell(), plugin() + "/hooks/bash_command_guard.sh"], "new": [binary(), "bash-guard"]}
    results = {side: execute(modes[side], data, env, cwd)
               for side in (("old", "new") if seq % 2 == 0 else ("new", "old"))}
    old, new = results["old"], results["new"]
    rc, explanation, err = execute([binary(), "explain"], data, env, cwd)
    require(rc == 0 and explanation and not err, "explain")
    ids, files = check_explain(explanation, new, decision(call[0], new), rules)
    if control:
        require(old == new, "control-baseline")
        # Validate the actual answers. The planted byte can intentionally make
        # an allow's stdout nonempty, which is not a valid evidence record.
        validate((identity, binding), compare(identity, binding, old, new, ids, files, pins,
                                              "\0" in call[4]), rules)
        if control == "stdout":
            new = new[0], new[1] + b" ", new[2]
        elif control == "stderr":
            new = new[0], new[1], new[2] + b" "
        else:
            require(control == "exit", "unknown-control")
            new = 2 - new[0], new[1], new[2]
    return compare(identity, binding, old, new, ids, files, pins, "\0" in call[4])


def summary(cli, answer):
    return {"exit": answer[0], "stdout_sha256": sha(answer[1]), "stderr_sha256": sha(answer[2]),
            "decision": decision(cli, answer)}


def nul_refusal(old, new, before, after, pins):
    """bash-nul-warning on a refusal: both sides exit 2 with the same stdout and decision, and the
    old stderr is exactly one pinned line, bash's NUL warning (the allow pin's whole old stderr),
    followed byte for byte by the new stderr. Anything else stays unexplained."""
    line, sep, rest = old[2].partition(b"\n")
    return (old[0] == new[0] == 2 and old[1] == new[1] and bool(new[2]) and
            before["decision"] == after["decision"] in ("refuse", "deny") and
            bool(sep) and rest == new[2] and pins.get((sha(line + sep), EMPTY)) == "bash-nul-warning")


def compare(identity, binding, old, new, ids, files, pins, nul):
    cli, uid, digest = identity
    before, after = summary(cli, old), summary(cli, new)
    match = "equal" if old == new else "unexplained"
    if "timeout" in (before["decision"], after["decision"]):
        match = "unexplained"
    elif old[:2] == new[:2] and old[2] and not new[2]:
        reason = pins.get((before["stderr_sha256"], after["stderr_sha256"]))
        if (reason == "bash-nul-warning" and nul) or (
                reason == "cd-error-text" and cli == "agy" and "refuse.cwd" in ids):
            match = reason
    elif nul_refusal(old, new, before, after, pins) and nul:
        match = "bash-nul-warning"
    record = {"cli": cli, "tool_use_id": uid, "input_sha256": digest,
              "old": before, "new": after, "rule_ids": ids, "match": match}
    reason = None
    if cli == "codex" and before["decision"] in ("deny", "refuse"):
        # lib.sh prints exit-2 refusals to stderr with one terminating LF.
        reason = sha(old[2].removesuffix(b"\n") if old[0] == 2 else
                     parse(old[1])["hookSpecificOutput"]["permissionDecisionReason"].encode())
    return record, files, sha(encode([binding, record, files, reason])), reason


def validate_record(row, rules):
    require(set(row) == {"cli", "tool_use_id", "input_sha256", "old", "new", "rule_ids", "match"} and
            row["cli"] in CLIS and valid_tool_id(row["cli"], row["tool_use_id"]) and
            HEX.fullmatch(row["input_sha256"]) and row["match"] in MATCHES, "unmatched-record")
    for side in ("old", "new"):
        a = row[side]
        require(set(a) == {"exit", "stdout_sha256", "stderr_sha256", "decision"} and
                type(a["exit"]) is int and a["exit"] in (0, 2) and
                HEX.fullmatch(a["stdout_sha256"]) and HEX.fullmatch(a["stderr_sha256"]) and
                a["decision"] in DECISIONS and a["decision"] != "killed", "bad-answer")
        verdict, empty = a["decision"], a["stdout_sha256"] == EMPTY
        if a["exit"] == 2:
            require(verdict == "allow" if row["cli"] == "agy" else verdict in ("refuse", "timeout"),
                    "exit-decision")
        elif verdict == "timeout":
            require(not empty or a["stderr_sha256"] != EMPTY, "empty-timeout")
        else:
            require((verdict == "allow") == empty, "stdout-decision")
    check_ids(row["rule_ids"], rules)
    timeout = any(row[s]["decision"] == "timeout" for s in ("old", "new"))
    require((row["match"] == "equal") == (row["old"] == row["new"] and not timeout), "match")


def validate(expected, response, rules):
    identity, binding = expected
    row, files, seal, reason = response
    validate_record(row, rules)
    require((row["cli"], row["tool_use_id"], row["input_sha256"]) == identity, "unmatched-record")
    require(set(files) == set(PROBES) and all(type(x) is bool for x in files.values()), "file-checks")
    blocking = row["cli"] == "codex" and row["old"]["decision"] in ("deny", "refuse")
    require((isinstance(reason, str) and HEX.fullmatch(reason)) if blocking else reason is None, "reason-hash")
    require(seal == sha(encode([binding, row, files, reason])), "unbound-answer")
    return row, files


def check_run(stats, expected, rows):
    # The plan comes from discovery, never from the returned rows.
    actual = [(r["cli"], r["tool_use_id"], r["input_sha256"]) for r in rows]
    denominator(stats, (key[:2] for key in actual))
    require(expected == actual, "unmatched-record")
    return [key for key, row in zip(actual, rows) if row["match"] == "unexplained"]


def controls(call, rules, pins):
    st = {k: {"found": int(k == call[0]), "replayed": int(k == call[0]),
              "excluded": dict.fromkeys(EXCLUSIONS, 0)} for k in CLIS}
    expected = expectation(0, call, *request(call))
    plan = [expected[0]]
    detected = {}
    for field in ("stdout", "stderr", "exit"):
        row = run_pair(0, call, rules, pins, control=field)[0]
        diff = {key for key in ("exit", "stdout_sha256", "stderr_sha256")
                if row["old"][key] != row["new"][key]}
        require(diff == {field if field == "exit" else field + "_sha256"} and
                check_run(st, plan, [row]) == plan, "missed-mismatch")
        detected[field] = list(expected[0])
    for bad, code in (([], "denominator"), ([row, row], "duplicate-record")):
        try:
            check_run(st, plan, bad)
        except Invalid as exc:
            require(str(exc) == code, "wrong-failure")
        else:
            raise Invalid("missed-control")
    return {"planted": detected, "dropped": "rejected", "duplicated": "rejected"}


def receive():
    line = sys.stdin.buffer.readline()
    require(line.endswith(b"\n"), "missing-request")
    return parse(line)


def send(value):
    sys.stdout.buffer.write(encode(value) + b"\n")
    sys.stdout.buffer.flush()


def denied(attempt):
    """The sandbox answers EPERM. A refused port or a read-only mode answer otherwise."""
    try:
        attempt()
    except OSError as error:
        return error.errno == errno.EPERM
    return False


NATIVE_ENV = {"PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "STAGE7_ROOT", "STAGE7_PATH", "STAGE7_PYTHON",
              "STAGE7_BASH", "STAGE7_PROBE", "STAGE7_LIVE_HOME", "STAGE7_PART"}


def read(path):
    with open(path, "rb") as stream:
        return stream.read()


def no_tty():
    try:
        os.close(os.open("/dev/tty", os.O_RDWR))
    except OSError:
        return True
    return False


def native_isolated():
    """sandbox-exec answers EPERM for the network, the read-only tree, a sibling of the
    root and the live HOME. Run inside the worker and at the start of the 7a script."""
    env = os.environ
    if not (NATIVE_ENV <= set(env) <= NATIVE_ENV | {"__CF_USER_TEXT_ENCODING"}):
        return False
    root, probe, home = env["STAGE7_ROOT"], env["STAGE7_PROBE"], env["STAGE7_LIVE_HOME"]
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        offline = denied(lambda: sock.connect(("127.0.0.1", 9)))
    return (offline and os.path.dirname(probe) == os.path.dirname(root) and probe != root and
            os.path.dirname(root) != home and
            denied(lambda: read(probe)) and denied(lambda: os.listdir(home)) and
            denied(lambda: open(at("/repo/.isolation-probe"), "xb").close()) and no_tty() and
            os.path.samefile(".", at("/work")))


def serve():
    os.umask(0o077)
    if sys.platform == "darwin":
        require(os.environ.get("STAGE7_ROOT") and native_isolated(), "isolation")
    else:
        require(Path("/.dockerenv").exists() and os.getcwd() == "/work" and
                os.statvfs("/repo").f_flag & os.ST_RDONLY and
                os.statvfs("/").f_flag & os.ST_RDONLY and
                set(os.listdir("/sys/class/net")) == {"lo"}, "isolation")
    rules = read_rules(subprocess.check_output([binary(), "rules"]))
    sources = subprocess.check_output([binary(), "sources"]).decode().splitlines()
    require(len(sources) == 5 and len(set(sources)) == 5, "source-list")
    for line in sources:
        digest, name = line.split("  ")
        require(digest == sha((Path(plugin()) / "hooks" / name).read_bytes()), "source-drift")
    pins = parse(Path(__file__).with_name("allowed_differences.json").read_bytes())
    allowed = {(v["old"][2], v["new"][2]): v["reason"] for v in pins.values()
               if v["reason"] in MATCHES[1:3]}
    count, previous, tested = 0, -1, False
    while True:
        packet = receive()
        if packet is None:
            break
        if isinstance(packet, dict):
            require(set(packet) == {"controls", "cached"} and type(packet["cached"]) is bool, "control-input")
            first = packet["controls"]
            send({"controls": controls(first, rules, allowed), "rules": rules})
            tested = True
            if packet["cached"]:
                continue
            seq, call = receive()
            require(call == first, "control-input")
        else:
            seq, call = packet
        require(tested and type(seq) is int and seq > previous, "control-input")
        send(run_pair(seq, call, rules, allowed))
        previous = seq
        count += 1
    require(tested and not root().exists() and not sys.stdin.buffer.read(1), "incomplete")
    send({"completed": count, "tmp_deleted": True})


if __name__ == "__main__":
    try:
        serve()
    except BaseException as error:
        # Errors, exception messages and tracebacks can contain input bytes.
        if isinstance(error, Invalid):
            print(str(error), file=sys.stderr)
        elif isinstance(error, subprocess.TimeoutExpired):
            print("worker-timeout", file=sys.stderr)
        elif isinstance(error, OSError):
            print("worker-errno-" + str(error.errno), file=sys.stderr)
        elif isinstance(error, ValueError):
            print("worker-value-error", file=sys.stderr)
        else:
            print("worker-failed", file=sys.stderr)
        sys.exit(1)
