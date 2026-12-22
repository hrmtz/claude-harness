#!/usr/bin/env python3
"""Run today's guard and harness-check on the same inputs, alternately, and
compare what each would answer the CLI. Runs inside the disposable container.

For every case: old then new (order swapped every other case), same stdin,
environment and working directory. A case matches when exit status and stdout
are byte-identical and, for a refusal (exit 2), the refusal line on stderr is
identical. Today's guard writes hooks.log in the container's own HOME; the
lines it appends name the matched catalog pattern, which gives a per-rule
attribution independent of the binary under test.

usage: run_diff.py --cases cases.jsonl --repo /repo --bin /work/bin/harness-check --out results.jsonl
"""
import argparse
import collections
import json
import os
import subprocess
import time

HOME = "/work/home"
LOG = f"{HOME}/.claude/state/hook_logs/hooks.log"
BASE_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "HOME": HOME, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}

# Scanner and final-path reasons of today's guard (stdout JSON or stderr line).
REASON_IDS = [
    ("$TMUX overrides TMUX_TMPDIR", "exec.tmux"),
    ("稼働確認は systemctl is-active", "exec.systemctl"),
    ("pkill/pgrep -f の literal pattern", "exec.pkill"),
    ("execution-output classification failed", "exec.fail"),
    ("nested/complex value を含む SOPS file", "sops.nested"),
    ("sops exec-env の対象 file を安全に検査できない", "sops.uninspectable"),
    ("input exceeds size limit", "refuse.input.size"),
    ("input validation failed", "refuse.input.invalid"),
    ("command parsing failed", "refuse.command.parse"),
    ("body-file read failed", "refuse.bodyfile.read"),
    ("body-file path scan failed", "refuse.bodyfile.scan"),
    ("sops exec-env target classification failed", "refuse.sops.scan"),
    ("symlink target scan failed", "refuse.symlink.scan"),
    ("working directory failed", "refuse.cwd"),
]


def payload_bytes(case):
    raw = case["payload"]
    if "pad_to" in case:
        pad = case["pad_to"] - len(raw.encode())
        raw = raw.replace('"pad": ""', '"pad": "' + "x" * max(pad, 0) + '"')
    return raw.encode()


def run(argv, case, data):
    env = dict(BASE_ENV, **case["env"])
    cwd = case["cwd"] if os.path.isdir(case["cwd"]) else "/work"
    start = time.perf_counter()
    proc = subprocess.run(argv, input=data, capture_output=True, env=env, cwd=cwd, timeout=30)
    wall = time.perf_counter() - start
    return {"exit": proc.returncode, "stdout": proc.stdout.decode("utf-8", "replace"),
            "stderr": proc.stderr.decode("utf-8", "replace"), "wall_ms": round(wall * 1000, 2)}


def refusal_line(stderr):
    lines = [l for l in stderr.splitlines() if "refusing tool execution" in l]
    return lines[-1] if lines else ""


def kind(r):
    if r["exit"] == 2:
        return "refuse"
    if r["exit"] != 0:
        return f"error{r['exit']}"
    if not r["stdout"].strip():
        return "allow"
    return "deny" if '"deny"' in r["stdout"] else "other"


def same(a, b):
    if a["exit"] != b["exit"] or a["stdout"] != b["stdout"]:
        return False
    return a["exit"] != 2 or refusal_line(a["stderr"]) == refusal_line(b["stderr"])


def command_of(raw):
    try:
        obj = json.loads(raw)
        for get in (lambda o: o["tool_input"]["command"], lambda o: o["toolInput"]["command"],
                    lambda o: o["toolCall"]["args"]["CommandLine"]):
            try:
                if isinstance(get(obj), str):
                    return get(obj)
            except (KeyError, TypeError):
                pass
    except ValueError:
        pass
    return ""


def grep_e(pattern, text):
    """The container's GNU grep, as the old guard's guard_match uses it."""
    return subprocess.run(["grep", "-qE", "--", pattern], input=text.encode(), env=BASE_ENV).returncode == 0


def old_ids(log_text, result, prefixes, command):
    ids = []
    hits = collections.Counter()
    for line in log_text.splitlines():
        if "matched pattern: " in line:
            hits[line.split("matched pattern: ", 1)[1].removesuffix("...")] += 1
        elif "pure-metadata verb" in line:
            ids.append("allow.meta")
        elif "credential-template file" in line:
            ids.append("allow.template")
        elif "#361" in line:
            ids.append("value.leak")
        elif "#363" in line:
            ids.append("symlink.credential")
    for prefix, n in hits.items():
        found = prefixes.get(prefix, [(f"unknown:{prefix}", "", "")])
        if len(found) > n:  # 40-byte prefix shared (P02/P30, P14/P26/P28): the reason text decides
            found = [f for f in found if f[1] in result["stdout"]] or found
        if len(found) > n:  # same reason too (P14/P26): ask grep, independent of the binary
            found = [f for f in found if grep_e(f[2], command)] or found
        ids.extend(rid for rid, _, _ in found[:n])
    text = result["stdout"] + "\n" + refusal_line(result["stderr"])
    for needle, rid in REASON_IDS:
        if needle in text:
            ids.append(rid)
    return ids


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--bin", required=True)
    ap.add_argument("--catalog", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    guard = os.path.join(args.repo, "plugins/harness-core/hooks/bash_command_guard.sh")
    catalog = json.load(open(args.catalog))
    prefixes = {}
    for i, g in enumerate(catalog["guard_patterns"]):
        # hook_log keeps `echo "$pattern" | head -c 40`: 40 bytes.
        prefixes.setdefault(g["pattern"].encode()[:40].decode("utf-8", "ignore"), []).append(
            (f"P{i + 1:02d}", json.dumps(g["reason"], ensure_ascii=False)[1:-1], g["pattern"]))
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    open(LOG, "a").close()
    cases = [json.loads(l) for l in open(args.cases)]
    with open(args.out, "w") as out:
        for n, case in enumerate(cases):
            data = payload_bytes(case)
            order = ["old", "new"] if n % 2 == 0 else ["new", "old"]
            res = {}
            for side in order:
                if side == "old":
                    before = os.path.getsize(LOG) if os.path.exists(LOG) else 0
                    res["old"] = run(["bash", guard], case, data)
                    with open(LOG, "rb") as f:
                        f.seek(before)
                        res["old"]["ids"] = old_ids(f.read().decode("utf-8", "replace"), res["old"], prefixes,
                                                   command_of(data.decode("utf-8", "replace")))
                else:
                    res["new"] = run([args.bin, "bash-guard"], case, data)
            explain = json.loads(run([args.bin, "explain"], case, data)["stdout"])
            row = {"id": case["id"], "source": case["source"], "intent": case["intent"], "cli": case["cli"],
                   "old_kind": kind(res["old"]), "new_kind": kind(res["new"]),
                   "match": same(res["old"], res["new"]), "old_ids": res["old"]["ids"],
                   "new_ids": explain["ids"] or [], "old_ms": res["old"]["wall_ms"], "new_ms": res["new"]["wall_ms"]}
            if not row["match"]:
                row["old"] = {k: res["old"][k] for k in ("exit", "stdout", "stderr")}
                row["new"] = {k: res["new"][k] for k in ("exit", "stdout", "stderr")}
                row["payload"] = case["payload"][:2000]
                row["env"] = case["env"]
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            if n % 200 == 0:
                print(f"{n}/{len(cases)}", flush=True)


if __name__ == "__main__":
    main()
