#!/usr/bin/env python3
"""Command lines for TestEREMatchesGrep, taken the way today's guard takes
them: jq 1.7 on each payload (gate inputs and every captured test call).

A payload contributes nothing only when today's guard never reaches a pattern
with it; each such payload is listed with its reason in EXCLUDED_TSV:
  over-size-limit read_guard_input refuses it before parsing
  jq-parse-error-N / jq-not-one-object-N   invalid JSON or object count
  jq-command-type-5    command lookup encountered an incompatible type
  no-command      no string command: refused, or allowed as empty, before matching
NUL bytes are dropped as bash drops them.

usage: ere_lines.py CASES_JSONL CAPTURE_DIR OUT_LINES EXCLUDED_TSV STATS_JSON
(STATS_JSON: payload and line counts summarize.py checks against the started
lists and the go test log; a missing CAPTURE_DIR is an error.)
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_diff import payload_bytes  # noqa: E402
from evidence import parse, require, sha

VALID = "length == 1 and (.[0] | type == \"object\")"
COMMAND = ".tool_input.command // .toolInput.command // .toolCall.args.CommandLine // empty | strings"


def command(data):
    data = data.replace(b"\0", b"")  # HOOK_INPUT=$(head -c ...) drops NULs
    if len(data.replace(b"\0", b"").rstrip(b"\n")) > 4194304:
        return None, "over-size-limit"
    valid = subprocess.run(["jq", "-e", "-s", VALID], input=data, capture_output=True)
    if valid.returncode:
        # jq 1.7 -s returns 5 on a malformed fixture. A tool failure must stop the gate.
        require((valid.returncode == 1 and valid.stdout == b"false\n" and not valid.stderr) or
                (valid.returncode in (4, 5) and valid.stderr.startswith((b"jq: parse error:", b"parse error:"))),
                "jq-validation")
        return None, ("jq-not-one-object-1" if valid.returncode == 1 else f"jq-parse-error-{valid.returncode}")
    require(valid.stdout == b"true\n" and not valid.stderr, "jq-verdict")
    out = subprocess.run(["jq", "-j", COMMAND], input=data, capture_output=True)
    require((out.returncode == 0 and not out.stderr) or
            (out.returncode == 5 and out.stderr.startswith(b"jq: error") and b"Cannot index" in out.stderr),
            "jq-command")
    if out.returncode:
        return None, "jq-command-type-5"
    if not out.stdout.replace(b"\0", b"").strip(b"\n"):
        return None, "no-command"
    return out.stdout.replace(b"\0", b"").rstrip(b"\n"), None


def main():
    cases_path, cap, out_path, excluded_path, stats_path = sys.argv[1:6]
    payloads = [(c["id"], payload_bytes(c)) for c in map(parse, open(cases_path))]
    n_cases = len(payloads)
    if not os.path.isdir(cap):
        sys.exit(f"ere_lines.py: {cap} missing")
    for name in sorted(os.listdir(cap)):
        p = os.path.join(cap, name, "stdin")
        if os.path.isdir(os.path.join(cap, name)):
            payloads.append(("capture-" + name, open(p, "rb").read()))  # missing stdin: error
    n = lines = 0
    with open(out_path, "wb") as out, open(excluded_path, "w") as ex:
        for pid, data in payloads:
            cmd, why = command(data)
            if why:
                ex.write(f"{pid}\t{why}\n")
                continue
            out.write(cmd + b"\n")
            n += 1
            lines += cmd.count(b"\n") + 1
    with open(stats_path, "w") as f:
        json.dump({"cases": n_cases, "captures": len(payloads) - n_cases, "with_command": n, "lines": lines,
                   "excluded_sha256": sha(open(excluded_path, "rb").read()),
                   "lines_sha256": sha(open(out_path, "rb").read())}, f)
    print(f"payloads={len(payloads)} with_command={n} lines={lines}")


if __name__ == "__main__":
    main()
