#!/usr/bin/env python3
"""Write harness/allowed_differences.json from a finished run: every
comparison that is not byte-equal gets a pin of its exact old and new
(exit, sha256 stdout, sha256 stderr) and one of the reasons below. A
difference no rule explains is not pinned: pin.py lists it and exits 1.
Each pin also records its change class (old kind -> new kind, by the
host's protocol) and, for no-dependency, the twin it relies on. The texts
(first bytes of each side) are for review only; summarize.py reads reason,
change, twin, old and new.

usage: pin.py OUT_DIR [ALLOWED_JSON]
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import summarize  # noqa: E402

REASONS = {
    "no-dependency": "Difference only because the Go binary has no such external dependency. Today's guard runs "
                     "python3, bash, jq, grep, perl, sed, head, dirname, wc and date; a broken stand-in of one first "
                     "on PATH makes it refuse. harness-check runs none of them, so in the same environment it answers "
                     "the command. The protection is 'a failing step blocks', not 'a broken tool on PATH blocks': "
                     "the call's @fault twin fails the matching step inside the binary and must block where today's "
                     "guard blocks (summarize.py fails otherwise).",
    "killed-body": "A stand-in kills the guard body (dirname: kill -KILL $PPID). Today's watchdog reports the killed "
                   "child's status ('run failed (status 137)'); the binary has no child, so the replayed fault is a "
                   "crash in the decision ('internal step failed'). Both block. On agy payloads without "
                   "ANTIGRAVITY_CONVERSATION_ID today's guard exits 2, which agy reads as allow; the binary answers "
                   "agy's JSON deny.",
    "killed-by-test": "test_killed_hook_leaves_no_body kills today's guard's process group on purpose, so it never "
                      "answers (no old.rc). harness-check, in its own session with the same stand-in, refuses at "
                      "its deadline.",
    "bash-nul-warning": "The payload's command holds a NUL byte. bash prints 'warning: command substitution: "
                        "ignored null byte in input' (with the script path and line) to stderr; the decision is "
                        "the same and the binary prints no shell warning.",
    "cd-error-text": "agy Cwd cannot be entered. Both refuse with the same refusal line; today's guard also "
                     "prints bash's own 'cd: ...' error line (with the script path and line) before it.",
    "agy-timeout-stderr": "agy with ANTIGRAVITY_CONVERSATION_ID set, run past the deadline: both answer the same "
                          "JSON deny; today's guard also prints the refusal line to stderr (agy reads only stdout).",
}


# bash's own diagnostics from today's guard script (path and line vary with the script).
NUL_WARNING = re.compile(rb"^[^\n]*/bash_command_guard\.sh: line [0-9]+: warning: command substitution: "
                         rb"ignored null byte in input\n", re.M)
CD_ERROR = re.compile(rb"^[^\n]*/bash_command_guard\.sh: line [0-9]+: cd: [^\n]*\n", re.M)


def reason(c):
    old, new = c["old"], c["new"]
    oerr, nerr = old[2] or b"", new[2] or b""
    if c["standin"] and not c["id"].endswith("@fault"):
        return "no-dependency"
    if old[0] is None and c["id"].startswith("capture/test_guard_scanner_failclosed.py"):
        return "killed-by-test"
    if b"run failed (status 137)" in oerr and (b"internal step failed" in nerr or
                                               b"internal step failed" in (new[1] or b"")):
        return "killed-body"
    if old[:2] == new[:2] and old[2] is not None:
        for r, diag in (("bash-nul-warning", NUL_WARNING), ("cd-error-text", CD_ERROR)):
            if diag.search(oerr) and diag.sub(b"", oerr) == nerr:
                return r
    if old[:2] == new[:2] and old[0] == 0 and b"Bash guard failed or timed out" in (old[1] or b"") and not nerr:
        return "agy-timeout-stderr"
    return None


def head(b):
    return None if b is None else b[:160].decode("utf-8", "backslashreplace")


def main():
    out = sys.argv[1]
    path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "allowed_differences.json")
    fails = []
    pins, unexplained = {}, []
    for c in summarize.comparisons(out, fails):
        old, new = c["old"], c["new"]
        if None not in old and None not in new and old == new:
            continue
        r = reason(c)
        if r is None:
            unexplained.append(c)
            continue
        pin = {"reason": r, "change": f"{summarize.kind(old, c['agy'])}->{summarize.kind(new, c['agy'])}",
               "old": summarize.pinform(old), "new": summarize.pinform(new)}
        if r == "no-dependency":
            pin["twin"] = c["id"] + "@fault"  # summarize.py requires it, and it must block where old blocks
        pin.update(old_text=[head(old[1]), head(old[2])], new_text=[head(new[1]), head(new[2])])
        pins[c["id"]] = pin
    for c in unexplained:
        print("unexplained", c["id"], summarize.pinform(c["old"]), summarize.pinform(c["new"]),
              head(c["old"][1]), head(c["old"][2]), "|", head(c["new"][1]), head(c["new"][2]))
    if fails or unexplained:
        print("\n".join(fails[:40]))
        sys.exit(1)
    used = {p["reason"] for p in pins.values()}
    with open(path, "w") as f:
        json.dump({"reasons": {k: v for k, v in REASONS.items() if k in used}, "pins": pins}, f, indent=1,
                  ensure_ascii=False)
        f.write("\n")
    print(f"pins={len(pins)} " + " ".join(f"{k}={sum(p['reason'] == k for p in pins.values())}" for k in used))
    changes = {}
    for p in pins.values():
        changes[p["change"]] = changes.get(p["change"], 0) + 1
    print("changes " + " ".join(f"{k}={v}" for k, v in sorted(changes.items())))


if __name__ == "__main__":
    main()
