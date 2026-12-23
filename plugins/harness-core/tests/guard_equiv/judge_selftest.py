#!/usr/bin/env python3
"""Known answers for judge.py: passing records pass; each broken rule fails.
Run: python3 judge_selftest.py (exit 0 when every expectation holds)."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ALLOW = [0, "", ""]
DENY = [0, '{"decision":"deny","reason":"- rule"}\n', ""]
TIMEOUT = [2, "", "bash command guard run timed out or its watchdog could not start; refusing tool execution\n"]
SCANFAIL_AGY = [0, '{"decision":"deny","reason":"bash command guard symlink target scan failed; refusing tool execution"}\n', ""]


def rec(pairs, record=True):
    rows = [{"id": i, "old": o, "new": n} for i, o, n in pairs]
    r = {"stats": {"calls": len(rows)}, "diffs": [x for x in rows if x["old"] != x["new"]]}
    if record:
        r["same"] = [x for x in rows if x["old"] == x["new"]]
    return r


def judge(d, normal, lift, cases):
    paths = []
    for name, obj in [("cases", None)] + [(f"n{i}", x) for i, x in enumerate(normal)] + [(f"l{i}", x) for i, x in enumerate(lift)]:
        p = os.path.join(d, name + ".json")
        with open(p, "w") as f:
            if obj is None:
                f.write("".join(json.dumps({"id": i, "cli": c}) + "\n" for i, c in cases))
            else:
                json.dump(obj, f)
        paths.append(p)
    n = len(normal)
    args = [sys.executable, os.path.join(HERE, "judge.py"), paths[0], "--normal", *paths[1:1 + n], "--lift", *paths[1 + n:]]
    return subprocess.run(args, capture_output=True, text=True).returncode


def main():
    cases = [("a", "claude"), ("b", "claude"), ("g", "agy")]
    lift = rec([("a", ALLOW, ALLOW), ("b", ALLOW, ALLOW), ("g", DENY, DENY)])
    expect = [
        ("all identical", [rec([("a", ALLOW, ALLOW), ("b", DENY, DENY), ("g", DENY, DENY)])], 0),
        ("old timed out, new finished as lifted", [rec([("a", TIMEOUT, ALLOW), ("b", ALLOW, ALLOW), ("g", DENY, DENY)])], 0),
        ("both failed, both block", [rec([("a", TIMEOUT, TIMEOUT), ("b", ALLOW, ALLOW), ("g", SCANFAIL_AGY, [2, "", TIMEOUT[2]])])], 0),
        ("both finished, differ", [rec([("a", ALLOW, DENY), ("b", ALLOW, ALLOW), ("g", DENY, DENY)])], 1),
        ("finished side differs from lifted", [rec([("a", ALLOW, ALLOW), ("b", TIMEOUT, DENY), ("g", DENY, DENY)])], 1),
        ("mixed without lifted run", [rec([("a", ALLOW, ALLOW), ("b", ALLOW, ALLOW), ("g", DENY, DENY), ("z", TIMEOUT, ALLOW)])], 1),
        ("record missing (--record not used)", [rec([("a", ALLOW, ALLOW)], record=False)], 1),
        ("runs with different id sets", [rec([("a", ALLOW, ALLOW)]), rec([("b", ALLOW, ALLOW)])], 1),
    ]
    cases.append(("z", "claude"))
    bad = 0
    with tempfile.TemporaryDirectory() as d:
        for name, normal, want in expect:
            got = judge(d, normal, [lift], cases)
            got = 0 if got == 0 else 1
            print(("ok  " if got == want else "BAD ") + name)
            bad += got != want
        # an empty record set and a duplicate id stop judge.py too
        empty = {"stats": {"calls": 0}, "diffs": [], "same": []}
        got = judge(d, [empty], [lift], cases)
        print(("ok  " if got != 0 else "BAD ") + "empty records")
        bad += got == 0
        dup = {"stats": {"calls": 2}, "diffs": [], "same": [{"id": "a", "old": ALLOW, "new": ALLOW}] * 2}
        got = judge(d, [dup], [lift], cases)
        print(("ok  " if got != 0 else "BAD ") + "duplicate id")
        bad += got == 0
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
