#!/usr/bin/env python3
"""Run two plugin trees' bash_command_guard.sh on every stage 7a gate case and
compare exit code, stdout and stderr byte for byte (raw; nothing normalised).

Both sides run from the same path: a symlink, switched to the old or new tree
before each call, inside a new directory this run makes under --work (nothing
outside it is written except --out, which must not exist yet), so bash's own
diagnostics (script path, line) are comparable. Each case with a command and
no stand-in tools runs once more as a "DEOBF twin": the command replaced by the
guard's own de-obfuscated form, so catalog hits that only DEOBF had now sit in
SCRUBBED as well.

Fails (exit 1) on any difference, a case count other than --expect-cases, a
duplicate id, an empty selection, or a failing forms.sh step. Every differing
call is written to --out with both sides' full outputs (every call with
--record). Whether a difference is timing-bound is judged by judge.py.

usage: equiv.py --cases cases.jsonl --old OLD_TREE --new NEW_TREE --work W --forms forms.sh
                --out result.json [--expect-cases 2367] [--ids FILE]
"""
import argparse
import collections
import json
import os
import subprocess
import sys
import tempfile

GUARD = "plugins/harness-core/hooks/bash_command_guard.sh"


def command_get_set(obj):
    for path in (("tool_input", "command"), ("toolInput", "command"), ("toolCall", "args", "CommandLine")):
        o = obj
        try:
            for k in path[:-1]:
                o = o[k]
            if isinstance(o.get(path[-1]), str):
                return o, path[-1]
        except (KeyError, TypeError, AttributeError):
            continue
    return None, None


def main():
    ap = argparse.ArgumentParser()
    for a in ("--cases", "--old", "--new", "--work", "--forms", "--out"):
        ap.add_argument(a, required=True)
    ap.add_argument("--expect-cases", type=int, default=0)
    ap.add_argument("--ids", help="file of case ids to run (others skipped)")
    ap.add_argument("--record", action="store_true", help="keep both sides' outputs of every call, not only differences")
    ap.add_argument("--plan-only", action="store_true",
                    help="run no guard; write the call ids (cases and DEOBF twins) a run would make to --out")
    args = ap.parse_args()
    # Everything this run writes goes into a new directory of its own under --work.
    own = tempfile.mkdtemp(prefix="equiv.", dir=args.work)
    print(own, flush=True)
    home = f"{own}/home"
    os.mkdir(home)
    os.mkdir(f"{own}/tmp")
    os.mkdir(f"{own}/stubs")
    base_env = {"PATH": os.environ.get("EQ_PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"),
                "HOME": home, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
    trees = {"old": os.path.abspath(args.old), "new": os.path.abspath(args.new)}
    link = f"{own}/guard"
    guard = f"{link}/{GUARD}"
    cases = [json.loads(l) for l in open(args.cases)]
    ids = [c["id"] for c in cases]
    if len(set(ids)) != len(ids):
        sys.exit("duplicate case ids")
    if args.expect_cases and len(cases) != args.expect_cases:
        sys.exit(f"cases={len(cases)}, expected {args.expect_cases}")
    if args.ids:
        want = set(open(args.ids).read().split())
        cases = [c for c in cases if c["id"] in want]
        if not want:
            sys.exit("empty --ids selection")
        if {c["id"] for c in cases} != want:
            sys.exit("ids not in cases: " + " ".join(sorted(want - {c["id"] for c in cases})))
    stats = collections.Counter()
    diffs = []
    same = []  # --record: identical calls, with their outputs
    compared = []
    planned = []
    forms = collections.Counter()

    def point(side):
        tmp = f"{link}.tmp"  # only ever made here, inside our own directory
        os.symlink(trees[side], tmp)
        os.replace(tmp, link)

    def run(side, case, data, env):
        point(side)
        cwd = case["cwd"] if os.path.isdir(case["cwd"]) else own
        p = subprocess.run(["bash", guard], input=data, capture_output=True,
                           env=dict(base_env, **case["env"], **env), cwd=cwd, timeout=300)
        return p.returncode, p.stdout, p.stderr

    def compare(cid, case, data, env, n):
        planned.append(cid)
        if args.plan_only:
            return
        order = ["old", "new"] if n % 2 == 0 else ["new", "old"]
        res = {s: run(s, case, data, env) for s in order}
        o, w = res["old"], res["new"]
        compared.append(cid)
        stats[f"exit{o[0]}"] += 1
        if o != w or args.record:
            (diffs if o != w else same).append({"id": cid, "old": [o[0], o[1].decode("utf-8", "replace"), o[2].decode("utf-8", "replace")],
                          "new": [w[0], w[1].decode("utf-8", "replace"), w[2].decode("utf-8", "replace")]})

    for n, case in enumerate(cases):
        data = case["payload"].encode()
        if "pad_to" in case:
            pad = case["pad_to"] - len(data)
            data = case["payload"].replace('"pad": ""', '"pad": "' + "x" * max(pad, 0) + '"').encode()
        env = {}
        if case.get("stubs"):
            d = f"{own}/stubs/{case['id']}"
            os.mkdir(d)
            for name, body in case["stubs"].items():
                with open(os.path.join(d, name), "w") as f:
                    f.write("#!/bin/sh\n" + body + "\n")
                os.chmod(os.path.join(d, name), 0o755)
            env = {"PATH": d + ":" + base_env["PATH"]}
        compare(case["id"], case, data, env, n)
        if n % 500 == 0:
            print(f"{n}/{len(cases)}", flush=True)
        try:
            obj = json.loads(case["payload"])
        except ValueError:
            stats["twin_skip_not_json"] += 1
            continue
        holder, key = command_get_set(obj) if isinstance(obj, dict) else (None, None)
        if holder is None or not holder[key]:
            stats["twin_skip_no_command"] += 1
            continue
        if case.get("stubs"):
            stats["twin_skip_stubs"] += 1
            continue
        try:
            raw = holder[key].encode("utf-8")
        except UnicodeEncodeError:  # lone surrogate: no byte form to hand to forms.sh
            stats["twin_skip_unencodable"] += 1
            continue
        cf, of = f"{own}/tmp/cmd.{n}", f"{own}/tmp/deobf.{n}"
        with open(cf, "xb") as f:
            f.write(raw)
        r = subprocess.run(["bash", args.forms, f"{trees['new']}/{GUARD}", cf, of],
                           capture_output=True, env=dict(base_env), timeout=120)
        out = r.stdout.decode()
        if r.returncode != 0 or out not in ("FORMS_OK S\n", "FORMS_OK D\n", "FORMS_OK SD\n", "FORMS_OK -\n") \
                or not os.path.exists(of):
            sys.exit(f"forms.sh failed on {case['id']}: rc={r.returncode} {r.stderr[-300:]!r}")
        forms[out.split()[1]] += 1
        with open(of, "rb") as f:
            deobf = f.read().decode("utf-8", "surrogateescape")
        if deobf.encode("utf-8", "surrogateescape") == raw:
            stats["twin_skip_unchanged"] += 1
            continue
        holder[key] = deobf
        stats["twins"] += 1
        compare(case["id"] + "+deobf", case, json.dumps(obj).encode(), env, n + 1)

    if not cases:
        sys.exit("no cases selected")
    stats["cases"] = len(cases)
    stats["calls"] = len(compared)
    stats["differ"] = len(diffs)
    if len(planned) != len(cases) + stats["twins"] or len(set(planned)) != len(planned):
        sys.exit("call count does not add up")
    if args.plan_only:
        with open(args.out, "x") as f:
            f.write("".join(i + "\n" for i in planned))
        print(json.dumps({"stats": dict(stats), "planned": len(planned)}))
        return 0
    if compared != planned:
        sys.exit("compared calls differ from the plan")
    result = {"stats": dict(stats), "catalog_forms": dict(forms), "diffs": diffs}
    if args.record:
        result["same"] = same
    with open(args.out, "x") as f:  # never replaces an existing file
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps({"stats": dict(stats), "catalog_forms": dict(forms),
                      "differ_ids": [d["id"] for d in diffs]}))
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
