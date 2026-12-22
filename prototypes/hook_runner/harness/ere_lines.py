#!/usr/bin/env python3
"""Command lines for TestEREMatchesGrep, taken the way today's guard takes
them: jq 1.7 on each payload (gate inputs and every captured test call).

A payload contributes nothing only when today's guard never reaches a pattern
with it; each such payload is listed with its reason in EXCLUDED_TSV:
  over-size-limit read_guard_input refuses it before parsing
  jq-rejects      read_guard_input refuses the payload (not one JSON object)
  no-command      no string command: refused, or allowed as empty, before matching
NUL bytes are dropped as bash drops them.

usage: ere_lines.py CASES_JSONL CAPTURE_DIR OUT_LINES EXCLUDED_TSV
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_diff import payload_bytes  # noqa: E402

VALID = "length == 1 and (.[0] | type == \"object\")"
COMMAND = ".tool_input.command // .toolInput.command // .toolCall.args.CommandLine // empty | strings"


def command(data):
    data = data.replace(b"\0", b"")  # HOOK_INPUT=$(head -c ...) drops NULs
    if len(data.replace(b"\0", b"").rstrip(b"\n")) > 4194304:
        return None, "over-size-limit"
    ok = subprocess.run(["jq", "-e", "-s", VALID], input=data, capture_output=True).returncode == 0
    if not ok:
        return None, "jq-rejects"
    out = subprocess.run(["jq", "-j", COMMAND], input=data, capture_output=True)
    if out.returncode != 0 or not out.stdout.replace(b"\0", b"").strip(b"\n"):
        return None, "no-command"
    return out.stdout.replace(b"\0", b"").rstrip(b"\n"), None


def main():
    cases_path, cap, out_path, excluded_path = sys.argv[1:5]
    payloads = [(c["id"], payload_bytes(c)) for c in map(json.loads, open(cases_path))]
    if os.path.isdir(cap):
        for name in sorted(os.listdir(cap)):
            p = os.path.join(cap, name, "stdin")
            if os.path.isfile(p):
                payloads.append(("capture-" + name, open(p, "rb").read()))
    n = 0
    with open(out_path, "wb") as out, open(excluded_path, "w") as ex:
        for pid, data in payloads:
            cmd, why = command(data)
            if why:
                ex.write(f"{pid}\t{why}\n")
                continue
            out.write(cmd + b"\n")
            n += 1
    print(f"payloads={len(payloads)} with_command={n}")


if __name__ == "__main__":
    main()
