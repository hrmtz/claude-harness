#!/usr/bin/env python3
"""The gate must be able to fail: take a finished run's OUT_DIR (which must
pass), break it one way at a time, and require summarize.py to fail on each.
Also checks the byte comparison and the ERE line extraction directly.

usage: selftest.py OUT_DIR     (exit 0 = every bad case fails the gate)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_diff import same  # noqa: E402

results = []


def check(name, ok):
    results.append((name, ok))
    print(("ok   " if ok else "FAIL ") + name)


def gate(out):
    return subprocess.run([sys.executable, os.path.join(HERE, "summarize.py"), "--out", out],
                          capture_output=True).returncode


def rows(path):
    return [json.loads(l) for l in open(path)]


def write_rows(path, rs):
    with open(path, "w") as f:
        for r in rs:
            f.write(json.dumps(r) + "\n")


def mutated(src, name, fn):
    """Copy the run, let fn break it, and require the gate to fail."""
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out")
        os.mkdir(out)
        for f in ("cases.jsonl", "diff.jsonl", "capture.jsonl", "capture_tests.json", "go_test.txt",
                  "ere_excluded.tsv"):
            if os.path.exists(os.path.join(src, f)):
                shutil.copy(os.path.join(src, f), out)
        fn(out)
        check(name, gate(out) != 0)


def first(rs, pred):
    for i, r in enumerate(rs):
        if pred(r):
            return i
    raise SystemExit("selftest: no row to mutate")


def h1(out):  # a replayed stand-in where the binary allows what today's guard refused
    p = os.path.join(out, "capture.jsonl")
    rs = rows(p)
    i = first(rs, lambda r: r["env_fault"] and r["match"] and r["old_kind"] == "refuse")
    rs[i].update(match=False, new_kind="allow", old={"exit": 2, "stdout": "", "stderr": "x failed; refusing tool execution\n"},
                 new={"exit": 0, "stdout": "", "stderr": ""})
    write_rows(p, rs)


def h2_ids(out):  # one case's ids changed
    p = os.path.join(out, "diff.jsonl")
    rs = rows(p)
    i = first(rs, lambda r: "refuse.cwd" in r["new_ids"])
    rs[i]["new_ids"] = [x for x in rs[i]["new_ids"] if x != "refuse.cwd"]
    write_rows(p, rs)


def h2_count(out):  # a refusal path drops under 20
    p = os.path.join(out, "diff.jsonl")
    rs = rows(p)
    for r in rs:
        if "refuse.timeout" in r["old_ids"]:
            r["old_ids"].remove("refuse.timeout")
            r["new_ids"] = [x for x in r["new_ids"] if x != "refuse.timeout"]
    write_rows(p, rs)


def m4_row(out):  # a case without a result
    p = os.path.join(out, "diff.jsonl")
    write_rows(p, rows(p)[:-1])


def m4_incomplete(out):  # a captured call with no new answer
    p = os.path.join(out, "capture.jsonl")
    rs = rows(p)
    i = first(rs, lambda r: r["match"] and not r["env_fault"])
    rs[i].update(match=False, incomplete=["new"], new_kind="missing")
    write_rows(p, rs)


def m4_test(out):  # a test that fails only under the shim
    p = os.path.join(out, "capture_tests.json")
    t = json.load(open(p))
    name = next(iter(t))
    t[name]["shim"]["failures"] = t[name]["shim"]["failures"] + ["FAIL: injected"]
    json.dump(t, open(p, "w"))


def m5_other(out):  # an answer that is neither allow, deny nor refuse
    p = os.path.join(out, "diff.jsonl")
    rs = rows(p)
    i = first(rs, lambda r: r["match"])
    rs[i]["old_kind"] = rs[i]["new_kind"] = "other"
    write_rows(p, rs)


def go_fail(out):
    with open(os.path.join(out, "go_test.txt"), "a") as f:
        f.write("--- FAIL: TestInjected (0.00s)\n")


def main():
    src = sys.argv[1]
    check("unchanged run passes", gate(src) == 0)
    mutated(src, "H1 replayed stand-in, old refuse -> new allow", h1)
    mutated(src, "H2 one case's ids mutated", h2_ids)
    mutated(src, "H2 refusal path under 20", h2_count)
    mutated(src, "M4 a case without a row", m4_row)
    mutated(src, "M4 a captured call without a new answer", m4_incomplete)
    mutated(src, "M4 a test failing only under the shim", m4_test)
    mutated(src, "M5 an 'other' answer", m5_other)
    mutated(src, "go test failure", go_fail)

    r = lambda e, o, err=b"": {"exit": e, "stdout": o, "stderr": err}
    check("H3 U+FFFD and a raw 0xff differ", not same(r(0, b'{"reason":"\xef\xbf\xbd"}'), r(0, b'{"reason":"\xff"}')))
    check("H3 exit 2 without a refusal line on either side differs",
          not same(r(2, b"", b"oops\n"), r(2, b"", b"other\n")))
    check("H3 exit 2 with different refusal lines differs",
          not same(r(2, b"", b"a; refusing tool execution\n"), r(2, b"", b"b; refusing tool execution\n")))
    check("H3 identical refusal matches",
          same(r(2, b"", b"a; refusing tool execution\n"), r(2, b"", b"a; refusing tool execution\n")))

    if shutil.which("jq"):
        from ere_lines import command
        cmd, why = command(b'{"tool_input":{"command":"\\udc00 printenv"}}')
        check("M6 lone low surrogate command is kept (U+FFFD)", why is None and cmd == "\ufffd printenv".encode())
        check("M6 jq-rejected payload is listed", command(b'{"tool_input":{"command":"\\ud800"}}')[1] == "jq-rejects")
        check("M6 payload without a command is listed", command(b'{"x":1}')[1] == "no-command")
    if not all(ok for _, ok in results):
        sys.exit(1)


if __name__ == "__main__":
    main()
