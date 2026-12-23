#!/usr/bin/env python3
"""Per-call outcome distribution for timing-bound cases (equiv.py --record runs).

  timing_report.py CASES.jsonl --normal R1.json R2.json ... --lift L1.json L2.json ...

A host blocks on exit 2 or a deny JSON on stdout; agy (payload without the env
var, or with it) blocks only on exit 0 with a deny JSON (stage 7a's reading).
Checks, per call id:
  lift  every lifted run: old and new give the same exit and stdout (no
        deadline in play); stderr-only differences are listed;
  safe  every normal-run "allow" of the new guard (exit 0, no deny) has the
        lifted verdict "allow": it allows only what a run to completion allows.
"allow-hookfail" (agy reading a non-zero exit as allow) is counted per side.
Prints one row per call whose outcome is not one fixed value across all runs,
then the check results; exits 1 if a check fails.
"""
import argparse
import collections
import json
import sys


def verdict(cli, rc, out):
    deny_json = rc == 0 and '"deny"' in out
    if cli.startswith("agy"):
        if rc != 0:  # agy lets a failed hook through: allowed, but not by a finished guard
            return "allow-hookfail"
        return "block" if deny_json else "allow"
    return "block" if rc == 2 or deny_json else ("allow" if rc == 0 and not out.strip() else f"other{rc}")


def why(rc, out, err):
    text = out if '"deny"' in out else err
    for key in ("run timed out", "run failed", "symlink target scan", "body-file path scan",
                "execution-output classification", "sops exec-env target", "pattern match", "setpgid"):
        if key in text:
            return key
    if '"deny"' in out:
        return "catalog/rule deny"
    return "-" if rc == 0 else f"rc{rc}"


def calls(path):
    r = json.load(open(path))
    for d in r["diffs"] + r.get("same", []):
        yield d["id"], d["old"], d["new"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cases")
    ap.add_argument("--normal", nargs="+", required=True)
    ap.add_argument("--lift", nargs="+", required=True)
    a = ap.parse_args()
    cli = {json.loads(l)["id"]: json.loads(l)["cli"] for l in open(a.cases)}
    dist = collections.defaultdict(lambda: {"old": collections.Counter(), "new": collections.Counter()})
    lift_verdict = {}
    bad = []
    lift_stderr = []
    for p in a.lift:
        for cid, o, n in calls(p):
            if o[:2] != n[:2]:
                bad.append(f"lift: {cid} old/new exit or stdout differ in {p}")
            elif o != n:
                lift_stderr.append(f"{cid}: {why(*o)} / {why(*n)}")
            v = verdict(cli[cid.split("+")[0]], o[0], o[1])
            if lift_verdict.setdefault(cid, v) != v:
                bad.append(f"lift: {cid} verdict varies across lifted runs")
    for p in a.normal:
        for cid, o, n in calls(p):
            c = cli[cid.split("+")[0]]
            for side, x in (("old", o), ("new", n)):
                dist[cid][side][(verdict(c, x[0], x[1]), why(*x))] += 1
            if verdict(c, n[0], n[1]) == "allow" and lift_verdict.get(cid) != "allow":
                bad.append(f"safe: {cid} new allows, lifted verdict {lift_verdict.get(cid)}")
    rows = 0
    for cid in sorted(dist):
        d = dist[cid]
        if len(d["old"]) == 1 and d["old"] == d["new"]:
            continue
        rows += 1
        fmt = lambda c: "; ".join(f"{v}/{w} x{k}" for (v, w), k in sorted(c.items()))
        print(f"{cid}\t{cli[cid.split('+')[0]]}\tlift={lift_verdict.get(cid)}\told: {fmt(d['old'])}\tnew: {fmt(d['new'])}")
    tally = {s: collections.Counter(v for d in dist.values() for (v, _), k in d[s].items() for _ in range(k))
             for s in ("old", "new")}
    print("outcomes over all normal runs:", {s: dict(t) for s, t in tally.items()})
    print(f"calls={len(dist)} varying={rows} normal_runs={len(a.normal)} lift_runs={len(a.lift)} "
          f"lift_calls={len(lift_verdict)} lift_verdicts={dict(collections.Counter(lift_verdict.values()))}")
    for x in lift_stderr:
        print("lift stderr-only difference (same exit and stdout):", x)
    for b in bad:
        print("FAIL", b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
