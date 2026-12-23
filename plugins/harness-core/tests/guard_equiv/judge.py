#!/usr/bin/env python3
"""Pass/fail for old-vs-new runs of bash_command_guard.sh, 3 s watchdog kept.

  judge.py CASES.jsonl --plan PLAN --normal R1.json [...] [--lift-plan LPLAN --lift L1.json [...]]

Inputs: equiv.py --record results; PLAN / LPLAN from equiv.py --plan-only on
the same selection (the call ids a run must hold). A lifted run (stage.sh ...
lift) has the same edit on both sides raising the watchdog and the step
deadlines to 120 s.

Host and answer, as stage 7a reads them (1e95dff harness/summarize.py host(),
harness/evidence.py decision()): the host is agy when the env names it or the
payload is agy-shaped, grok when its env vars are set, else the case's cli.
An answer must exit 0 or 2; a non-empty stdout must be the host's deny JSON
with a reason (agy/grok {"decision":"deny"}, others hookSpecificOutput
PreToolUse deny). Kinds: allow, deny (a rule), refuse (a failed step),
timeout (the watchdog). The host blocks on deny, refuse and timeout, except
that agy lets an exit 2 through ("pass": #495). Finished = allow or deny.

FAIL on any of:
  invalid     an answer that is not a valid one for its host (any run);
  records     a run's ids differ from its plan, or a run is partial;
  lift        lifted old and new differ (exit, stdout), or lifted runs differ;
  finished    both sides finished with a different exit or stdout;
  mixed       one side finished and differs from the lifted run (or none);
  unblock     the host blocks old and lets new through, except old failed
              (refuse/timeout) and new finished with the lifted answer:
              those are listed as "tolerated";
  pass        new is an agy pass-through (exit 2) and old's exit or stdout
              differ (what agy reads); --strict-pass fails every new exit 2.
Listed, not failing: "pass" (agy exit 2 on both sides with the same exit and
stdout, #495), "tolerated", and "tighter" (new blocks where old let it through).
"""
import argparse
import collections
import json
import sys

KILLED = "guard run timed out or its watchdog could not start"


def host(env, payload, cli):
    try:
        obj = json.loads(payload)
    except ValueError:
        obj = {}
    if (cli in ("agy", "agy-env") or env.get("ANTIGRAVITY_CONVERSATION_ID") or
            isinstance(obj, dict) and ("toolCall" in obj or {"conversationId", "hookEventName"} <= obj.keys())):
        return "agy"
    if env.get("GROK_SESSION_ID") or env.get("GROK_HOOK_EVENT"):
        return "grok"
    return cli


def kind(h, ans):
    """allow / deny / refuse / timeout, or 'invalid: why'."""
    rc, out, err = ans
    if type(rc) is not int or rc not in (0, 2):
        return f"invalid: exit {rc}"
    if KILLED in err:
        return "timeout"
    if rc == 2:
        return "refuse"
    if not out.strip():
        return "allow"
    try:
        obj = json.loads(out)
    except ValueError:
        return "invalid: stdout not JSON"
    if not isinstance(obj, dict):
        return "invalid: stdout not an object"
    if h in ("agy", "grok"):
        if obj.get("decision") != "deny":
            return "invalid: wrong protocol"
        reason = obj.get("reason")
    else:
        hs = obj.get("hookSpecificOutput")
        if not (isinstance(hs, dict) and hs.get("permissionDecision") == "deny"
                and hs.get("hookEventName") == "PreToolUse"):
            return "invalid: wrong protocol"
        reason = hs.get("permissionDecisionReason")
    if not isinstance(reason, str) or not reason:
        return "invalid: no reason"
    if reason == "Bash guard failed or timed out." and "run failed (status " not in err:
        return "timeout"
    if "refusing tool execution" in reason or reason in (
            "Bash guard failed or timed out.", "Harness could not serialize the guard decision."):
        return "refuse"
    return "deny"


def lets_through(h, k, rc):
    return k == "allow" or (h == "agy" and rc == 2)


def load(path, plan):
    r = json.load(open(path))
    if "same" not in r:
        sys.exit(f"{path}: not an equiv.py --record result")
    rows = r["diffs"] + r["same"]
    ids = [d["id"] for d in rows]
    if len(set(ids)) != len(ids) or sorted(ids) != sorted(plan) or r["stats"].get("calls") != len(plan):
        sys.exit(f"{path}: records do not match the plan ({len(ids)} records, {len(plan)} planned)")
    return {d["id"]: (tuple(d["old"]), tuple(d["new"])) for d in rows}


def read_plan(path):
    ids = open(path).read().split()
    if not ids or len(set(ids)) != len(ids):
        sys.exit(f"{path}: empty or duplicate plan")
    return ids


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cases")
    ap.add_argument("--plan", required=True)
    ap.add_argument("--normal", nargs="+", required=True)
    ap.add_argument("--lift-plan")
    ap.add_argument("--lift", nargs="*", default=[])
    ap.add_argument("--strict-pass", action="store_true", help="fail on every new agy exit 2, even where old did the same")
    a = ap.parse_args()
    if bool(a.lift) != bool(a.lift_plan):
        sys.exit("--lift and --lift-plan go together")
    meta = {}
    for line in open(a.cases):
        row = json.loads(line)
        meta[row["id"]] = row
    hostof = lambda cid: host(meta[cid.split("+")[0]]["env"], meta[cid.split("+")[0]]["payload"],
                              meta[cid.split("+")[0]]["cli"])
    bad, notes = [], collections.defaultdict(list)
    ref = {}
    if a.lift:
        lplan = read_plan(a.lift_plan)
        for p in a.lift:
            for cid, (o, n) in load(p, lplan).items():
                h = hostof(cid)
                for side, x in (("old", o), ("new", n)):
                    if kind(h, x).startswith("invalid"):
                        bad.append(f"lift {p} {cid} {side}: {kind(h, x)}")
                if o[:2] != n[:2]:
                    bad.append(f"lift {p} {cid}: old/new exit or stdout differ")
                if ref.setdefault(cid, o[:2]) != o[:2]:
                    bad.append(f"lift {cid}: differs between lifted runs")
    plan = read_plan(a.plan)
    tally = {"old": collections.Counter(), "new": collections.Counter()}
    for k, p in enumerate(a.normal, 1):
        for cid, (o, n) in sorted(load(p, plan).items()):
            h = hostof(cid)
            ko, kn = kind(h, o), kind(h, n)
            tally["old"][f"{h}:{ko}"] += 1
            tally["new"][f"{h}:{kn}"] += 1
            where = f"run {k} {cid} ({h})"
            if ko.startswith("invalid") or kn.startswith("invalid"):
                bad.append(f"{where}: old {ko}, new {kn}")
                continue
            fo, fn = ko in ("allow", "deny"), kn in ("allow", "deny")
            if fo and fn and o[:2] != n[:2]:
                bad.append(f"{where}: both finished, exit or stdout differ")
            if fo != fn:
                done = o if fo else n
                if cid not in ref:
                    bad.append(f"{where}: one side finished, no lifted run")
                elif done[:2] != ref[cid]:
                    bad.append(f"{where}: finished side differs from the lifted run")
            to, tn = lets_through(h, ko, o[0]), lets_through(h, kn, n[0])
            if tn and not to:
                if not fo and fn and kn == "allow" and ref.get(cid) == n[:2]:
                    notes["tolerated (old failed and blocked; new finished with the lifted allow)"].append(f"run {k} {cid} old {ko}")
                else:
                    bad.append(f"{where}: host blocks old ({ko}) and lets new through ({kn})")
            elif to and not tn:
                notes["tighter (old let through, new blocks)"].append(f"run {k} {cid} old {ko} new {kn}")
            if h == "agy" and n[0] == 2:
                if a.strict_pass:
                    bad.append(f"{where}: new agy exit 2 ({kn}; old {ko})")
                elif n[:2] != o[:2]:  # agy reads exit and stdout only
                    if not (bad and bad[-1].startswith(where)):
                        bad.append(f"{where}: new agy exit 2 ({kn}) where old answered otherwise ({ko})")
                else:
                    same = "byte-identical" if n == o else "same exit and stdout, stderr differs"
                    notes["pass (agy exit 2 on both sides; #495)"].append(f"run {k} {cid} {kn}, {same}")
    for title, rows in notes.items():
        print(f"{title}: {len(rows)}")
        for r in rows:
            print("   ", r)
    print("answers per side:", {s: dict(sorted(t.items())) for s, t in tally.items()})
    print(f"normal_runs={len(a.normal)} calls_per_run={len(plan)} lift_runs={len(a.lift)} lift_calls={len(ref)}")
    for b in bad:
        print("FAIL", b)
    print("PASS" if not bad else f"FAIL {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
