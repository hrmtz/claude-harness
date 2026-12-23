#!/usr/bin/env python3
"""Offline Stage 7b. Execute from a clean, committed checkout with python3 -IB."""
import argparse
import collections
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evidence import CLIS, ID, Invalid, count, counters, encode, parse, require, sha
from replay_worker import PROBES, check_run, expectation, request, validate
from sandbox import PROTO, REPO, Sandbox, git
from session_logs import SOURCES, extract


def exchange(proc, value):
    proc.stdin.write(encode(value) + b"\n")
    proc.stdin.flush()
    if value is None:
        proc.stdin.close()
    result = proc.stdout.readline(65537)
    if not result:
        error = proc.stderr.read(512).strip()
        if re.fullmatch(rb"worker-errno-[0-9]{1,3}", error) or error in (
                     b"worker-failed", b"bad-exit", b"missing-request", b"source-drift",
                     b"invalid-verdict", b"wrong-protocol", b"missing-reason", b"bad-call",
                     b"explain", b"explain-answer", b"explain-kind", b"file-checks",
                     b"cleanup", b"control-baseline", b"unknown-rule", b"isolation",
                     b"worker-timeout", b"worker-os-error", b"worker-value-error"):
            raise Invalid(error.decode())
    require(result.endswith(b"\n") and len(result) <= 65536, "worker-stream")
    return parse(result)


def replay(box, calls, stats):
    expected, records = [], []
    fs = {cli: dict.fromkeys(("fs-dependent", *PROBES), 0) for cli in CLIS}
    per_cli = {cli: counters() for cli in CLIS}
    old_per_cli = {cli: counters() for cli in CLIS}
    matches = {cli: collections.Counter() for cli in CLIS}
    chain = hashlib.sha256()
    with box.worker() as proc:
        start = exchange(proc, calls[0])
        rules = start["rules"]
        require(rules and all(ID.fullmatch(k) for k in rules) and len(rules) == len(set(rules)), "rules")
        hits = collections.Counter(dict.fromkeys(rules, 0))
        first = expectation(0, calls[0], *request(calls[0]))[0]
        require(start["controls"] == {"planted": list(first), "dropped": "rejected",
                                     "duplicated": "rejected"}, "controls")
        print("controls OK", flush=True)
        for n, call in enumerate(calls):
            spec = expectation(n, call, *request(call))
            expected.append(spec[0])
            try:
                proof = exchange(proc, call)
                row, flags = validate(spec, proof, rules)
            except Exception:
                print("invalid comparison", *spec[0], file=sys.stderr)
                raise
            records.append(row)
            chain.update(bytes.fromhex(proof[2]))
            cli, match = row["cli"], row["match"]
            matches[cli][match] += 1
            count(per_cli, hits, cli, row["new"]["decision"], row["rule_ids"], match)
            count(old_per_cli, collections.Counter(), cli, row["old"]["decision"], (), match)
            fs[cli]["fs-dependent"] += any(flags.values())
            for k in flags:
                fs[cli][k] += flags[k]
            if (n + 1) % 500 == 0:
                print("replayed", n + 1, "/", len(calls), flush=True)
        done = exchange(proc, None)
        require(done == {"completed": len(calls), "tmp_deleted": True} and
                not proc.stdout.read(1) and proc.wait() == 0, "worker-exit")
    failures = check_run(stats, expected, records)
    return records, {"per_cli": per_cli, "old_per_cli": old_per_cli, "classes": matches,
                     "rules": hits, "denominators": stats, "files": fs,
                     "unexplained": failures, "controls": start["controls"],
                     "tmp_deleted": True, "bindings_sha256": chain.hexdigest()}


def check_tree(tree, dev):
    require(git("-C", tree, "rev-parse", "HEAD") == dev and
            not git("-C", tree, "status", "--porcelain", "--untracked-files=all"), "frozen-tree")


@contextmanager
def frozen_tree(scratch, dev):
    require(re.fullmatch("[a-f0-9]{40}", dev) and git("rev-parse", dev + "^{commit}") == dev,
            "dev-commit")
    tree = scratch / "frozen"
    git("worktree", "add", "--detach", tree, dev)
    try:
        check_tree(tree, dev)
        yield tree
        check_tree(tree, dev)
    finally:
        git("worktree", "remove", tree)


def report(real, gate):
    lines = ["# Offline Bash replay", "", "Frozen dev commit " + gate["baseline"]["dev"], "",
             "## Calls in local session logs", "",
             "| CLI | files | found | replayed | no-command | no-cwd | unparseable | duplicate | fs-dependent | command matches / paired calls |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for cli, st in real["denominators"].items():
        ex = st["excluded"]
        equal, pairs = st["hook_command_equal"], st["hook_pairs"]
        sample = f"{equal} / {pairs} ({equal / pairs:.1%})" if pairs else "n/a"
        lines.append(f"| {cli} | {st['files']} | {st['found']} | {st['replayed']} | {ex['no-command']} | "
                     f"{ex['no-cwd']} | {ex['unparseable']} | {ex['duplicate']} | "
                     f"{real['files'][cli]['fs-dependent']} | {sample} |")
    lines += ["", "The one-byte mismatch, lost record and duplicate record controls all failed as required.",
              "", "## Coverage", "", "Decisions are from harness-check. Timeouts and killed processes are separate. "
              "Differences include the exact pins. Unlogged calls, including ephemeral rollouts, are outside these counts.",
              "", "| CLI | source | calls | allow | deny | refuse | timeout | killed | differences | unexplained |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for cli in (*CLIS, "raw"):
        for label, source in (("7b", real), ("7a", gate)):
            row = source["per_cli"].get(cli, counters())
            lines.append(f"| {cli} | {label} | {row['calls']} | {row['allow']} | {row['deny']} | "
                         f"{row['refuse']} | {row['timeout']} | {row['killed']} | {row['mismatches']} | "
                         f"{row['unexplained']} |")
    lines += ["", f"7a compared {gate['totals']['comparisons']} cases, with "
              f"{gate['totals']['byte_equal']} byte matches and {sum(gate['pins'].values())} pinned differences. "
              f"Comparison exclusions were {gate['comparison_excluded']}.",
              "", f"The auxiliary regex corpus used {gate['ere_included']} of {gate['ere_candidates']} "
              f"inputs and excluded {gate['ere_excluded']}. The shell and regex generator used "
              f"{gate['parsers']['shell']}. The Go guard parses JSON independently.",
              "", "| ERE-only reason | count |", "|---|---:|"]
    for reason, group in sorted(gate["ere_by_reason"].items()):
        lines.append(f"| {reason} | {group['count']} |")
    lines += ["", "## Calls per rule", "", "| rule | 7b | 7a |", "|---|---:|---:|"]
    require(set(real["rules"]) == set(gate["rules"]), "rule-drift")
    for rule, n in real["rules"].items():
        lines.append(f"| {rule} | {n} | {gate['rules'][rule]} |")
    return "\n".join(lines) + "\n"


def save(out, records, real, gate, started):
    raw = b"".join(encode(r) + b"\n" for r in records)
    manifest = {"replay": real, "corpus": gate, "started_utc": started,
                "records_sha256": sha(raw), "paths": SOURCES,
                "pass": not real["unexplained"], "fixture_volume_deleted": True,
                "frozen_worktree_removed": True}
    files = {"records.jsonl": raw, "coverage.md": report(real, gate).encode(),
             "summary.json": encode(manifest) + b"\n"}
    for name, value in files.items():
        path = out / name
        with path.open("xb") as stream:
            stream.write(value)
        require(path.read_bytes() == value, "output-write")
    require(set(files) == {p.name for p in out.iterdir()}, "unexpected-file")
    return manifest["pass"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", required=True, help="frozen dev commit, 40 hex digits")
    parser.add_argument("--build", type=Path, required=True, help="build.sh output")
    parser.add_argument("--fixture", type=Path, required=True, help="pinned synthetic #297 fixture")
    parser.add_argument("--out", type=Path, required=True, help="new directory outside the repository")
    args = parser.parse_args()
    os.umask(0o077)
    home = Path.home()
    output = args.out.resolve()
    require(not output.is_relative_to(REPO) and not any(output.is_relative_to(home / p)
            for p in (".claude", ".codex", ".kimi-code", ".grok", ".gemini", ".local")), "unsafe-output")
    require(not git("status", "--porcelain", "--", PROTO), "uncommitted-runner")
    output.mkdir(mode=0o700)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with tempfile.TemporaryDirectory(prefix=".stage7-", dir=REPO) as tmp:
        scratch = Path(tmp)
        with frozen_tree(scratch, args.dev) as tree:
            box = Sandbox(tree, args.build.resolve(), args.dev, scratch)
            calls, stats = extract(home)
            print("selected", len(calls), flush=True)
            records, real = replay(box, calls, stats)
            del calls
            print("worker tmp deleted, replay complete", flush=True)
            gate = box.corpus(args.fixture)
            require(box.baseline["head"] == git("rev-parse", "HEAD") and
                    not git("status", "--porcelain", "--", PROTO), "runner-changed")
    require(not scratch.exists(), "scratch-retained")
    passed = save(output, records, real, gate, started)
    print("7a", gate["totals"]["comparisons"], "byte-equal", gate["totals"]["byte_equal"],
          "7b", len(records), "unexplained", len(real["unexplained"]), "scratch deleted")
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        # Paths, transcript parse errors and process arguments stay private.
        print("replay failed", str(error) if isinstance(error, Invalid) else type(error).__name__,
              file=sys.stderr)
        sys.exit(2)
