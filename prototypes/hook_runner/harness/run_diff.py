#!/usr/bin/env python3
"""Run today's guard and harness-check on the same inputs, alternately, and
keep every answer as raw files. Runs inside the disposable container; it
compares nothing (summarize.py does, from these files only).

For every case, in CALLS/<id>/: old.{out,err,rc} and new.{out,err,rc} (same
stdin, environment and working directory; order swapped every other case),
new.explain (the binary's explain line with its ids) and old.ids (attribution from today's
hooks.log and texts, independent of the binary). Each .rc is written last.
Stand-ins get a second, fault-injected run. All files stay in private tmpfs.

usage: run_diff.py --cases cases.jsonl --repo /repo --bin /work/bin/harness-check --catalog catalog.json --calls DIR
"""
import argparse
import collections
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bindings import dump, fault_env, prepare
from evidence import at, hook_path, parse, require

HOME = at("/work/home")
LOG = f"{HOME}/.claude/state/hook_logs/hooks.log"
BASE_ENV = {"PATH": hook_path("/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"),
            "HOME": HOME, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}

# Scanner and final-path reasons of today's guard (stdout JSON or stderr line).
REASON_IDS = [
    ("Codex does not run PreToolUse on write_stdin", "exec.stdin_shell"),
    ("The shell guards do not check manage_task input", "exec.stdin_shell"),
    ("$TMUX overrides TMUX_TMPDIR", "exec.tmux"),
    ("稼働確認は systemctl is-active", "exec.systemctl"),
    ("pkill/pgrep -f の literal pattern", "exec.pkill"),
    ("heredoc could not be parsed", "exec.fail"),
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
    d = at(f"/work/stubs/{case['id']}")
    os.makedirs(d, exist_ok=True)
    for name, body in case["stubs"].items():
        with open(os.path.join(d, name), "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(os.path.join(d, name), 0o755)
    return d


def refusal_line(stderr):
    """The last refusal line of a stderr stream (bytes), or None."""
    lines = [l for l in stderr.splitlines()
             if b"refusing tool execution" in l or b"heredoc could not be parsed" in l]
    return lines[-1] if lines else None


def text(b):
    return b.decode("utf-8", "surrogateescape")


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
    rc = subprocess.run(["grep", "-qE", "--", pattern], input=text.encode(), env=BASE_ENV).returncode
    require(rc in (0, 1), "grep")
    return rc == 0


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
    cases = [parse(line) for line in open(args.cases)]
    require(len(cases) == len({c["id"] for c in cases}) == 2451, "case-plan")
    for n, case in enumerate(cases):
        d = Path(args.calls) / case["id"]
        d.mkdir(parents=True)
        one_case(n, case, d, guard, args.bin, prefixes)
        if n % 200 == 0:
            print(f"{n}/{len(cases)}", flush=True)


def case_context(case, stubs):
    env = dict(BASE_ENV, **case["env"])
    if stubs:
        env["PATH"] = stubs + ":" + BASE_ENV["PATH"]
    cwd = case["cwd"] if os.path.isdir(case["cwd"]) else at("/work")
    return env, cwd


def one_case(n, case, d, guard, binary, prefixes):
    data = payload_bytes(case)
    stubs = stub_dir(case)
    env, cwd = case_context(case, stubs)
    prepare(d, data, env, cwd, case["id"], stubs)

    def run(argv, environ):
        return subprocess.run(argv, input=data, capture_output=True, env=environ, cwd=cwd, timeout=30)

    def new(side, environ):
        dump(d, side, run([binary, "bash-guard"], environ), run([binary, "explain"], environ))

    for side in (["old", "new"] if n % 2 == 0 else ["new", "old"]):
        if side == "old":
            before = os.path.getsize(LOG)
            r = run(["bash", guard], env)
            with open(LOG, "rb") as f:
                f.seek(before)
                ids = old_ids(f.read().decode("utf-8", "replace"), vars(r), prefixes,
                              command_of(data.decode("utf-8", "replace")))
            (d / "old.ids").write_text(json.dumps(ids))
            dump(d, "old", r)
        else:
            new(side, env)
    if stubs:
        new("new_fault", fault_env(d, env))


if __name__ == "__main__":
    main()
