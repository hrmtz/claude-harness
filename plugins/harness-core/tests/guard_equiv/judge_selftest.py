#!/usr/bin/env python3
"""Known answers for judge.py: passing records pass; each broken rule fails.
Run: python3 judge_selftest.py (exit 0 when every expectation holds)."""
import copy
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE_DENY = [0, json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": "- rule"}}) + "\n", ""]
AGY_DENY = [0, '{"decision":"deny","reason":"- rule"}\n', ""]
AGY_SCANFAIL = [0, '{"decision":"deny","reason":"bash command guard symlink target scan failed; refusing tool execution"}\n', ""]
ALLOW = [0, "", ""]
TIMEOUT = [2, "", "bash command guard run timed out or its watchdog could not start; refusing tool execution\n"]
KILLED137 = [2, "", "bash command guard run failed (status 137); refusing tool execution\n"]
AGY_PAYLOAD = json.dumps({"conversationId": "x", "hookEventName": "PreToolUse", "toolCall": {"args": {"CommandLine": "ls"}}})
CLAUDE_PAYLOAD = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})
CASES = [  # id, cli, payload, env
    ("c", "claude", CLAUDE_PAYLOAD, {}),
    ("g", "agy", AGY_PAYLOAD, {}),
    ("e", "agy-env", AGY_PAYLOAD, {"ANTIGRAVITY_CONVERSATION_ID": "x"}),
    ("r", "raw", AGY_PAYLOAD, {}),            # agy-shaped payload, cli says raw
]
LIFT = {"c": ALLOW, "g": AGY_DENY, "e": AGY_DENY, "r": ALLOW}
BASE = {"c": (ALLOW, ALLOW), "g": (AGY_DENY, AGY_DENY), "e": (AGY_DENY, AGY_DENY), "r": (ALLOW, ALLOW)}


def rec(pairs, record=True, calls=None):
    rows = [{"id": i, "old": o, "new": n} for i, (o, n) in pairs.items()]
    r = {"stats": {"calls": len(rows) if calls is None else calls},
         "diffs": [x for x in rows if x["old"] != x["new"]]}
    if record:
        r["same"] = [x for x in rows if x["old"] == x["new"]]
    return r


def with_(**changes):
    p = copy.deepcopy(BASE)
    p.update(changes)
    return p


def judge(d, normal, plan=None, strict=False):
    files = {}

    def put(name, text):
        path = os.path.join(d, name)
        with open(path, "w") as f:
            f.write(text)
        return path
    files["cases"] = put("cases.jsonl", "".join(json.dumps({"id": i, "cli": c, "payload": p, "env": e}) + "\n"
                                               for i, c, p, e in CASES))
    files["plan"] = put("plan", "\n".join(plan or [c[0] for c in CASES]) + "\n")
    files["lplan"] = put("lplan", "\n".join(LIFT) + "\n")
    files["lift"] = put("lift.json", json.dumps(rec({k: (v, v) for k, v in LIFT.items()})))
    normals = [put(f"n{i}.json", json.dumps(x)) for i, x in enumerate(normal)]
    args = [sys.executable, os.path.join(HERE, "judge.py"), files["cases"], "--plan", files["plan"],
            "--normal", *normals, "--lift-plan", files["lplan"], "--lift", files["lift"]] + (["--strict-pass"] if strict else [])
    return subprocess.run(args, capture_output=True, text=True).returncode


def main():
    expect = [  # name, normal runs, expected (0 pass, 1 fail), kwargs
        ("identical", [rec(BASE)], 0, {}),
        ("old timed out, new finished as lifted (tolerated)", [rec(with_(c=(TIMEOUT, ALLOW)))], 0, {}),
        ("agy exit 2 on both sides, diagnostics differ (#495 listed)", [rec(with_(g=(TIMEOUT, KILLED137)))], 0, {}),
        ("same, with --strict-pass", [rec(with_(g=(TIMEOUT, KILLED137)))], 1, {"strict": True}),
        ("both failed, both block", [rec(with_(c=(TIMEOUT, KILLED137)))], 0, {}),
        ("old scan-failure deny JSON, new agy exit 2", [rec(with_(g=(AGY_SCANFAIL, TIMEOUT)))], 1, {}),
        ("agy-env: deny JSON lost to exit 2", [rec(with_(e=(AGY_DENY, TIMEOUT)))], 1, {}),
        ("raw cli with agy payload: deny lost to exit 2", [rec(with_(r=(AGY_DENY, TIMEOUT)))], 1, {}),
        ("both finished, differ", [rec(with_(c=(ALLOW, CLAUDE_DENY)))], 1, {}),
        ("finished side differs from lifted", [rec(with_(c=(TIMEOUT, CLAUDE_DENY)))], 1, {}),
        ("agy deny JSON in claude protocol (wrong protocol)", [rec(with_(g=([0, CLAUDE_DENY[1], ""], [0, CLAUDE_DENY[1], ""])))], 1, {}),
        ("stdout holds \"deny\" but no decision field", [rec(with_(g=([0, '{"x":"deny"}\n', ""],) * 2))], 1, {}),
        ("same odd exit 127 on both sides", [rec(with_(c=([127, "", ""], [127, "", ""])))], 1, {}),
        ("agy killed by a signal (-9)", [rec(with_(g=([-9, "", ""], [-9, "", ""])))], 1, {}),
        ("record missing (--record not used)", [rec(BASE, record=False)], 1, {}),
        ("one record dropped, counts made to agree", [rec({k: v for k, v in BASE.items() if k != "r"})], 1, {}),
        ("runs with different id sets", [rec(BASE), rec({k: v for k, v in BASE.items() if k != "c"})], 1, {}),
    ]
    bad = 0
    with tempfile.TemporaryDirectory() as d:
        for name, normal, want, kw in expect:
            got = 0 if judge(d, normal, **kw) == 0 else 1
            print(("ok  " if got == want else "BAD ") + name)
            bad += got != want
        got = judge(d, [rec(BASE)], plan=["c", "g", "e", "r", "z"])
        print(("ok  " if got else "BAD ") + "planned call missing from the records")
        bad += not got
        got = judge(d, [rec(BASE, calls=99)])
        print(("ok  " if got else "BAD ") + "stats.calls disagrees")
        bad += not got
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
