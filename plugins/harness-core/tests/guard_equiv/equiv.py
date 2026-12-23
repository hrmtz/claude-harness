#!/usr/bin/env python3
"""Run two copies of bash_command_guard.sh on every stage 7a gate case and
compare exit code, stdout and stderr byte for byte. Differences only in bash's own
diagnostic prefix (script path and line number) are counted apart.

Each case with a command runs once more as a "DEOBF twin": the command replaced by the
guard's own de-obfuscated form of it, so catalog hits that only DEOBF had in
the original now sit in SCRUBBED as well.

usage: equiv.py --cases cases.jsonl --old OLD_GUARD --new NEW_GUARD --work W --forms forms.sh --out result.json
"""
import argparse
import collections
import json
import os
import re
import subprocess
import sys


def loc(stderr):
    return re.sub(rb"^.*?/bash_command_guard\.sh: line [0-9]+: ", b"GUARD: ", stderr, flags=re.M)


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
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    work = args.work
    home = f"{work}/home"
    os.makedirs(home, exist_ok=True)
    base_env = {"PATH": os.environ.get("EQ_PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"),
                "HOME": home, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TMPDIR": f"{work}/tmp"}
    os.makedirs(f"{work}/tmp", exist_ok=True)
    cases = [json.loads(l) for l in open(args.cases)]
    if args.limit:
        cases = cases[::max(1, len(cases) // args.limit)]
    stats = collections.Counter()
    diffs = []
    forms = collections.Counter()

    def run(guard, case, data, env):
        cwd = case["cwd"] if os.path.isdir(case["cwd"]) else work
        p = subprocess.run(["bash", guard], input=data, capture_output=True,
                           env=dict(base_env, **case["env"], **env), cwd=cwd, timeout=60)
        return p.returncode, p.stdout, p.stderr

    def compare(cid, case, data, env, n):
        order = [args.old, args.new] if n % 2 == 0 else [args.new, args.old]
        res = {g: run(g, case, data, env) for g in order}
        o, w = res[args.old], res[args.new]
        stats["calls"] += 1
        stats[f"exit{o[0]}"] += 1
        if o != w:
            stats["differ"] += 1
            # bash's own diagnostics name the script path and line; those move with any edit
            if o[:2] == w[:2] and loc(o[2]) == loc(w[2]):
                stats["differ_only_bash_location"] += 1
            diffs.append({"id": cid, "old": [o[0], o[1].decode("utf-8", "replace"), o[2].decode("utf-8", "replace")],
                          "new": [w[0], w[1].decode("utf-8", "replace"), w[2].decode("utf-8", "replace")]})

    for n, case in enumerate(cases):
        data = case["payload"].encode()
        if "pad_to" in case:
            pad = case["pad_to"] - len(data)
            data = case["payload"].replace('"pad": ""', '"pad": "' + "x" * max(pad, 0) + '"').encode()
        env = {}
        if case.get("stubs"):
            d = f"{work}/stubs/{case['id']}"
            os.makedirs(d, exist_ok=True)
            for name, body in case["stubs"].items():
                with open(os.path.join(d, name), "w") as f:
                    f.write("#!/bin/sh\n" + body + "\n")
                os.chmod(os.path.join(d, name), 0o755)
            env = {"PATH": d + ":" + base_env["PATH"]}
        compare(case["id"], case, data, env, n)
        try:
            obj = json.loads(case["payload"])
        except ValueError:
            continue
        holder, key = command_get_set(obj) if isinstance(obj, dict) else (None, None)
        if holder is None or not holder[key]:
            continue
        cf = f"{work}/tmp/cmd"
        with open(cf, "w", encoding="utf-8", errors="replace") as f:
            f.write(holder[key])
        hit = subprocess.run(["bash", args.forms, args.new, cf], capture_output=True,
                             env=dict(base_env), timeout=60).stdout.decode().strip()
        forms[hit] += 1
        with open(cf + ".deobf", encoding="utf-8", errors="replace") as f:
            deobf = f.read()
        if deobf == holder[key] or case.get("stubs"):
            continue
        holder[key] = deobf
        stats["twins"] += 1
        compare(case["id"] + "+deobf", case, json.dumps(obj).encode(), env, n + 1)
        if n % 500 == 0:
            print(f"{n}/{len(cases)}", flush=True)

    result = {"cases": len(cases), "stats": dict(stats), "catalog_forms": dict(forms), "diffs": diffs}
    json.dump(result, open(args.out, "w"), ensure_ascii=False, indent=1)
    print(json.dumps({"cases": len(cases), "stats": dict(stats), "catalog_forms": dict(forms)}))
    return 1 if stats["differ"] > stats["differ_only_bash_location"] else 0


if __name__ == "__main__":
    sys.exit(main())
