#!/usr/bin/env python3
"""Run today's guard and harness-check on the same inputs, alternately, and
keep every answer as raw files. Runs inside the disposable container; it
compares nothing (summarize.py does, from these files only).

For every case, in CALLS/<id>/: old.{out,err,rc} and new.{out,err,rc} (same
stdin, environment and working directory; order swapped every other case),
new.explain (the binary's explain line with its ids) and old.ids (attribution from today's
hooks.log and texts, independent of the binary). Each .rc is written last.
A case with stand-in tools (field "stubs") runs both sides with them first on
PATH (the same-environment comparison), then harness-check once more with the
fault faults.py derives from the same files: fault, fault.rc, new_fault.{out,err,rc,explain}.
A harness error leaves an "error" file and missing artifacts, which fail the
gate.

usage: run_diff.py --cases cases.jsonl --repo /repo --bin /work/bin/harness-check --catalog catalog.json --calls DIR
"""
import argparse
import collections
import json
import os
import subprocess
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import faults  # noqa: E402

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
    ("symlink target classification failed", "refuse.symlink.classify"),
    ("message scrub failed", "refuse.scrub"),
    ("de-obfuscation pass failed", "refuse.deobf"),
    ("pattern match failed", "refuse.match"),
    ("credential value scan failed", "refuse.valuescan"),
    ("run timed out", "refuse.timeout"),
    ("Bash guard failed or timed out.", "refuse.timeout"),
    ("run failed", "refuse.internal"),
    ("internal step failed", "refuse.internal"),
    ("could not serialize the guard decision", "refuse.serialize"),
]


def payload_bytes(case):
    raw = case["payload"]
    if "pad_to" in case:
        pad = case["pad_to"] - len(raw.encode())
        raw = raw.replace('"pad": ""', '"pad": "' + "x" * max(pad, 0) + '"')
    return raw.encode()


def stub_dir(case):
    """Write the case's stand-in tools; returns the directory or None."""
    if not case.get("stubs"):
        return None
    d = f"/work/stubs/{case['id']}"
    os.makedirs(d, exist_ok=True)
    for name, body in case["stubs"].items():
        with open(os.path.join(d, name), "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(os.path.join(d, name), 0o755)
    return d


def run(argv, case, data, extra=None):
    env = dict(BASE_ENV, **case["env"], **(extra or {}))
    cwd = case["cwd"] if os.path.isdir(case["cwd"]) else "/work"
    start = time.perf_counter()
    proc = subprocess.run(argv, input=data, capture_output=True, env=env, cwd=cwd, timeout=30)
    wall = time.perf_counter() - start
    return {"exit": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr, "wall_ms": round(wall * 1000, 2)}


def refusal_line(stderr):
    """The last refusal line of a stderr stream (bytes), or None."""
    lines = [l for l in stderr.splitlines() if b"refusing tool execution" in l]
    return lines[-1] if lines else None


def kind(r):
    if r["exit"] == 2:
        return "refuse"
    if r["exit"] != 0:
        return f"error{r['exit']}"
    if not r["stdout"].strip():
        return "allow"
    try:
        obj = json.loads(r["stdout"])
    except ValueError:
        return "other"
    if not isinstance(obj, dict):
        return "other"
    hso = obj.get("hookSpecificOutput")
    if obj.get("decision") == "deny" or (isinstance(hso, dict) and hso.get("permissionDecision") == "deny"):
        return "deny"
    return "other"


def same(a, b):
    """Byte-exact: exit, stdout and, for exit 2, a present and equal refusal line."""
    if a["exit"] != b["exit"] or a["stdout"] != b["stdout"]:
        return False
    if a["exit"] != 2:
        return True
    la, lb = refusal_line(a["stderr"]), refusal_line(b["stderr"])
    return la is not None and la == lb


def text(b):
    return b.decode("utf-8", "surrogateescape")


def show(r):
    """A result for the JSON report; invalid bytes stay visible as \\udcXX."""
    if r is None:
        return None
    return {"exit": r["exit"], "stdout": text(r["stdout"]), "stderr": text(r["stderr"])}


def answer_ids_old(result):
    """Ids from the deny/refusal text alone (for calls without hooks.log)."""
    line = refusal_line(result["stderr"])
    if line:  # agy's JSON beside it is the generic "Bash guard failed or timed out."
        ids = [rid for needle, rid in REASON_IDS if needle in text(line)]
        if ids:
            return ids
    t = text(result["stdout"]) + "\n" + (text(line) if line else "")
    return [rid for needle, rid in REASON_IDS if needle in t]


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
    stdout = text(result["stdout"])
    for prefix, n in hits.items():
        found = prefixes.get(prefix, [(f"unknown:{prefix}", "", "")])
        if len(found) > n:  # 40-byte prefix shared (P02/P30, P14/P26/P28): the reason text decides
            found = [f for f in found if f[1] in stdout] or found
        if len(found) > n:  # same reason too (P14/P26): ask grep, independent of the binary
            found = [f for f in found if grep_e(f[2], command)] or found
        ids.extend(rid for rid, _, _ in found[:n])
    return ids + answer_ids_old(result)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--bin", required=True)
    ap.add_argument("--catalog", required=True)
    ap.add_argument("--calls", required=True)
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
    for n, case in enumerate(cases):
        d = os.path.join(args.calls, case["id"])
        os.makedirs(d, exist_ok=True)
        try:
            one_case(n, case, d, guard, args.bin, prefixes)
        except Exception:  # the missing artifacts fail the gate
            with open(os.path.join(d, "error"), "w") as f:
                f.write(traceback.format_exc())
        if n % 200 == 0:
            print(f"{n}/{len(cases)}", flush=True)


def dump(d, side, r):
    for ext, key in (("out", "stdout"), ("err", "stderr")):
        with open(os.path.join(d, f"{side}.{ext}"), "wb") as f:
            f.write(r[key])
    with open(os.path.join(d, f"{side}.rc"), "w") as f:
        f.write(str(r["exit"]))


def explain(d, side, binary, case, data, env):
    with open(os.path.join(d, f"{side}.explain"), "wb") as f:
        f.write(run([binary, "explain"], case, data, env)["stdout"])


def one_case(n, case, d, guard, binary, prefixes):
    data = payload_bytes(case)
    with open(os.path.join(d, "stdin"), "wb") as f:  # what both sides read
        f.write(data)
    stubs = stub_dir(case)
    env = {"PATH": stubs + ":" + BASE_ENV["PATH"]} if stubs else {}
    order = ["old", "new"] if n % 2 == 0 else ["new", "old"]
    for side in order:
        if side == "old":
            before = os.path.getsize(LOG)
            r = run(["bash", guard], case, data, env)
            with open(LOG, "rb") as f:
                f.seek(before)
                ids = old_ids(f.read().decode("utf-8", "replace"), r, prefixes,
                              command_of(data.decode("utf-8", "replace")))
            json.dump(ids, open(os.path.join(d, "old.ids"), "w"))
            dump(d, "old", r)
        else:
            explain(d, "new", binary, case, data, env)
            dump(d, "new", run([binary, "bash-guard"], case, data, env))
    if not stubs:
        return
    fault, unknown = faults.classify(stubs)
    open(os.path.join(d, "fault"), "w").write(fault)
    open(os.path.join(d, "fault.rc"), "w").write("3" if unknown else "0")
    if unknown:
        return
    fenv = dict(env, HARNESS_CHECK_FAULT=fault)
    explain(d, "new_fault", binary, case, data, fenv)
    dump(d, "new_fault", run([binary, "bash-guard"], case, data, fenv))


if __name__ == "__main__":
    main()
