#!/usr/bin/env python3
"""Pass/fail for old-vs-new runs of bash_command_guard.sh with the 3 s watchdog kept.

  judge.py CASES.jsonl --normal R1.json [R2.json ...] --lift L1.json [L2.json ...]

Inputs are equiv.py --record results. A normal run uses the real deadlines;
a lifted run (stage.sh ... lift) has the same edit on both sides raising the
watchdog and step deadlines to 120 s, so each call there is a run to completion.

Each side of each call is either
  finished  the guard ran to its answer: exit 0 (allow, or a deny JSON from a
            rule), or exit 2 with a rule message; or
  failed    a refusal from a failed or timed-out step or the watchdog
            ("... failed; refusing tool execution", "run timed out",
            "run failed (status N)", agy's "Bash guard failed or timed out").
Rules (any break fails the run):
  lift      in every lifted run old and new give the same exit and stdout,
            and every lifted run gives the same for a call (that answer may
            itself be a refusal from a step that fails without any deadline,
            e.g. a command too long for a scanner's argv);
  finished  both sides finished -> same exit and stdout;
  mixed     one side finished -> its exit and stdout equal the lifted run's for
            that call (a lifted run must exist for it);
  failed    a failed side is a block as its host reads it. agy without the
            env var lets exit 2 through: counted per side as "agy-hookfail"
            (issue #526, outside this change), not a failure here.
Records: every run must hold a non-empty, duplicate-free id set; all normal
runs the same set; all lifted runs the same set.
"""
import argparse
import collections
import json
import sys

FAILED = ("failed; refusing tool execution", "run timed out", "run failed (status", "Bash guard failed or timed out")


def load(path):
    r = json.load(open(path))
    rows = r["diffs"] + r.get("same", [])
    if "same" not in r:
        sys.exit(f"{path}: not an equiv.py --record result")
    ids = [d["id"] for d in rows]
    if not ids or len(set(ids)) != len(ids):
        sys.exit(f"{path}: empty or duplicate ids")
    if r["stats"].get("calls") != len(ids):
        sys.exit(f"{path}: {len(ids)} records for {r['stats'].get('calls')} calls")
    return {d["id"]: (tuple(d["old"]), tuple(d["new"])) for d in rows}


def state(x):
    rc, out, err = x
    return "failed" if any(m in out or m in err for m in FAILED) else "finished"


def blocks(cli, x):
    rc, out, _ = x
    deny = rc == 0 and '"deny"' in out
    if cli.startswith("agy"):
        return "block" if deny else ("agy-hookfail" if rc != 0 else "allow")
    return "block" if rc == 2 or deny else "allow"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cases")
    ap.add_argument("--normal", nargs="+", required=True)
    ap.add_argument("--lift", nargs="+", required=True)
    a = ap.parse_args()
    cli = {}
    for line in open(a.cases):
        row = json.loads(line)
        cli[row["id"]] = row["cli"]
    bad = []
    lifts = [load(p) for p in a.lift]
    if any(set(l) != set(lifts[0]) for l in lifts):
        sys.exit("lifted runs hold different id sets")
    ref = {}
    for p, l in zip(a.lift, lifts):
        for cid, (o, n) in l.items():
            if o[:2] != n[:2]:
                bad.append(f"lift {p}: {cid} old/new exit or stdout differ")
            if ref.setdefault(cid, o[:2]) != o[:2]:
                bad.append(f"lift: {cid} differs between lifted runs")
    normals = [load(p) for p in a.normal]
    if any(set(r) != set(normals[0]) for r in normals):
        sys.exit("normal runs hold different id sets")
    tally = {"old": collections.Counter(), "new": collections.Counter()}
    pairs = collections.Counter()
    rows = []
    for k, (p, run) in enumerate(zip(a.normal, normals), 1):
        for cid, (o, n) in sorted(run.items()):
            c = cli[cid.split("+")[0]]
            so, sn = state(o), state(n)
            for side, x, s in (("old", o, so), ("new", n, sn)):
                tally[side][f"{s}/{blocks(c, x)}"] += 1
                if s == "failed" and blocks(c, x) == "allow":
                    bad.append(f"run {k} {cid}: {side} failed but host allows")
            if so == sn == "finished":
                pairs["finished/finished"] += 1
                if o[:2] != n[:2]:
                    bad.append(f"run {k} {cid}: both finished, exit or stdout differ")
                continue
            if so == sn == "failed":
                pairs["failed/failed"] += 1
                if o[:2] != n[:2]:
                    rows.append(f"run {k}\t{cid}\t{c}\told {blocks(c, o)}: {o[2].strip()[-60:]!r}\tnew {blocks(c, n)}: {n[2].strip()[-60:]!r}")
                continue
            pairs["mixed"] += 1
            done = o if so == "finished" else n
            if cid not in ref:
                bad.append(f"run {k} {cid}: one side finished, no lifted run for it")
            elif done[:2] != ref[cid]:
                bad.append(f"run {k} {cid}: finished side differs from the lifted run")
            rows.append(f"run {k}\t{cid}\t{c}\told {so}/{blocks(c, o)}\tnew {sn}/{blocks(c, n)}\tlifted {blocks(c, ref[cid] + ('',)) if cid in ref else '?'}")
    for r in rows:
        print(r)
    print("pairs:", dict(pairs))
    print("outcomes per side:", {s: dict(t) for s, t in tally.items()})
    print(f"normal_runs={len(normals)} calls_per_run={len(normals[0])} lift_runs={len(lifts)} lift_calls={len(ref)}")
    for b in bad:
        print("FAIL", b)
    print("PASS" if not bad else f"FAIL {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
