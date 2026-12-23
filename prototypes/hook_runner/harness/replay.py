#!/usr/bin/env python3
"""Offline Stage 7b. Execute from a clean, committed checkout with python3 -IB."""
import argparse
import collections
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import signal
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evidence import CLIS, ID, Invalid, count, counters, encode, parse, require, sha
from replay_worker import PROBES, check_run, expectation, request, validate
from replay_report import report
from verify_outputs import checksums, verify
from sandbox import PROTO, REPO, Sandbox, git
from session_logs import (ALL_CUT, CUT_EDGE, DEFINITION, OTHER, SOURCES, SYMLINK_SKIPPED,
                          UNMATCHED, UNOBSERVED, extract)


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


def confirm_block(st, row, candidate, old_reason):
    """Only the old side decides eligibility. A new-side difference must remain visible."""
    reason, paired = candidate
    if row["old"]["decision"] not in ("deny", "refuse") or (reason is not None and reason != old_reason):
        st["replayed"] -= 1
        st["excluded"]["blocked-unresolved"] += 1
        return False
    st["blocked_recovered"] += 1
    st["blocked_replay_ids"].append(row["tool_use_id"])
    if paired is not None:
        st["hook_pairs"] += 1
        st["hook_command_equal"] += paired
    return True


def replay(box, calls, stats):
    expected, records = [], []
    fs = {cli: dict.fromkeys(("fs-dependent", *PROBES), 0) for cli in CLIS}
    per_cli = {cli: counters() for cli in CLIS}
    old_per_cli = {cli: counters() for cli in CLIS}
    pending = stats["codex"].pop("blocked_pending", {})
    blocked = {"codex": counters()}
    matches = {cli: collections.Counter() for cli in CLIS}
    chain = hashlib.sha256()
    with box.worker() as proc:
        for n, call in enumerate(calls):
            spec = expectation(n, call, *request(call))
            if not records:
                # If a provisional first call is excluded, bind controls to the next one.
                start = exchange(proc, {"controls": call})
                rules = start["rules"]
                require(rules and all(ID.fullmatch(k) for k in rules) and len(rules) == len(set(rules)), "rules")
                hits = collections.Counter(dict.fromkeys(rules, 0))
                planted = dict.fromkeys(("stdout", "stderr", "exit"), list(spec[0]))
                require(start["controls"] == {"planted": planted, "dropped": "rejected",
                                              "duplicated": "rejected"}, "controls")
                print("controls OK", flush=True)
            try:
                proof = exchange(proc, call)
                row, flags = validate(spec, proof, rules)
            except Exception:
                print("invalid comparison", *spec[0], file=sys.stderr)
                raise
            cli, match = row["cli"], row["match"]
            if cli == "codex" and row["tool_use_id"] in pending:
                candidate = pending.pop(row["tool_use_id"])
                if not confirm_block(stats[cli], row, candidate, proof[3]):
                    require(row["match"] == "equal", "dropped-candidate-difference")
                    continue
                count(blocked, collections.Counter(), cli, row["new"]["decision"], (), match)
            expected.append(spec[0])
            records.append(row)
            chain.update(bytes.fromhex(proof[2]))
            matches[cli][match] += 1
            count(per_cli, hits, cli, row["new"]["decision"], row["rule_ids"], match)
            count(old_per_cli, collections.Counter(), cli, row["old"]["decision"], (), match)
            fs[cli]["fs-dependent"] += any(flags.values())
            for k in flags:
                fs[cli][k] += flags[k]
            if len(records) == 1 or (n + 1) % 500 == 0:
                print("replayed", len(records), "/", len(calls), flush=True)
        done = exchange(proc, None)
        require(done == {"completed": len(calls), "tmp_deleted": True} and
                not proc.stdout.read(1) and proc.wait() == 0, "worker-exit")
    require(not pending, "missing-block-candidate")
    failures = check_run(stats, expected, records)
    return records, {"per_cli": per_cli, "old_per_cli": old_per_cli, "classes": matches,
                     "rules": hits, "denominators": stats, "files": fs, "codex_blocked": blocked["codex"],
                     "unexplained": failures, "controls": start["controls"],
                     "tmp_deleted": True, "bindings_sha256": chain.hexdigest()}


def check_tree(tree, dev):
    require(git("frozen-head", "-C", tree, "rev-parse", "HEAD") == dev and
            not git("frozen-status", "-C", tree, "status", "--porcelain", "--untracked-files=all"), "frozen-tree")


@contextmanager
def frozen_tree(scratch, dev):
    require(re.fullmatch("[a-f0-9]{40}", dev) and git("resolve-dev", "rev-parse", dev + "^{commit}") == dev,
            "dev-commit")
    # A linked PR checkout still shares its git-common-dir with the live repo.
    # Register the frozen worktree only in a disposable local object borrower.
    private, tree = scratch / "git", scratch / "frozen"
    git("frozen-clone", "clone", "--bare", "--local", "--shared", "--no-tags", REPO, private)
    git("frozen-add", "-C", private, "worktree", "add", "--detach", tree, dev)
    try:
        check_tree(tree, dev)
        yield tree
        check_tree(tree, dev)
    finally:
        git("frozen-remove", "-C", private, "worktree", "remove", tree)


def check_checkout():
    if sys.platform != "linux":
        return
    require((REPO / ".git").is_file() and git("checkout", "rev-parse", "--abbrev-ref", "HEAD") == "HEAD",
            "detached-worktree-required")
    for dispatcher in (shutil.which("harness-hook"), Path.home() / ".local/bin/harness-hook"):
        if dispatcher:
            require(not Path(dispatcher).resolve().is_relative_to(REPO), "live-checkout")


@contextmanager
def replay_scratch():
    # Colima shares the checkout but not Darwin's private system temp directory.
    linux = sys.platform == "linux"
    with tempfile.TemporaryDirectory(prefix=".stage7-", dir="/tmp" if linux else REPO) as tmp:
        scratch = Path(tmp).resolve()
        require((scratch.stat().st_mode & 0o777) == 0o700 and
                (not linux or not scratch.is_relative_to(REPO)), "unsafe-scratch")
        yield scratch
    require(not scratch.exists(), "scratch-retained")


def save(out, records, real, gate, started):
    raw = b"".join(encode(r) + b"\n" for r in records)
    manifest = {"replay": real, "corpus": gate, "started_utc": started,
                "records_sha256": sha(raw), "paths": SOURCES,
                "pass": not real["unexplained"] and not any(
                    st[UNMATCHED] for st in real["denominators"].values()),
                "fixture_volume_deleted": True,
                "frozen_worktree_removed": True}
    files = {"records.jsonl": raw, "coverage.md": report(real, gate).encode(),
             "summary.json": encode(manifest) + b"\n"}
    files["SHA256SUMS"] = checksums(files)
    for name, value in files.items():
        path = out / name
        with path.open("xb") as stream:
            stream.write(value)
        require(path.read_bytes() == value, "output-write")
    digest = verify(out, sha(files["SHA256SUMS"]))
    print("verified SHA256SUMS", digest, flush=True)
    return manifest["pass"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", required=True, help="frozen dev commit, 40 hex digits")
    parser.add_argument("--build", type=Path, required=True, help="build.sh output")
    parser.add_argument("--fixture", type=Path, required=True, help="pinned synthetic #297 fixture")
    parser.add_argument("--log-root", type=Path, default=Path.home(), help="local home layout holding session logs")
    parser.add_argument("--out", type=Path, required=True, help="new directory outside the repository")
    args = parser.parse_args()
    os.umask(0o077)
    check_checkout()
    home = Path.home()
    output = args.out.resolve()
    require(args.log_root.is_absolute() and args.log_root.is_dir() and not args.log_root.is_symlink(), "log-root")
    require(not output.is_relative_to(REPO) and not any(output.is_relative_to(root / p)
            for root in (home.resolve(), args.log_root.resolve())
            for p in (".claude", ".codex", ".kimi-code", ".kimi", ".grok", ".gemini", ".agy", ".local")),
            "unsafe-output")
    require(not git("runner-status", "status", "--porcelain", "--", PROTO), "uncommitted-runner")
    output.mkdir(mode=0o700)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with replay_scratch() as scratch:
        with frozen_tree(scratch, args.dev) as tree:
            box = Sandbox(tree, args.build.resolve(), args.dev, scratch)
            print("snapshotting logs", flush=True)
            calls, stats = extract(args.log_root, box.static_commands, progress=True)
            fields = (CUT_EDGE, ALL_CUT, UNMATCHED, UNOBSERVED, DEFINITION, OTHER, SYMLINK_SKIPPED)
            print(*(f"{k} {sum(s[k] for s in stats.values())}" for k in fields), flush=True)
            print("selected", len(calls), flush=True)
            records, real = replay(box, calls, stats)
            del calls
            print("worker tmp deleted, replay complete", flush=True)
            gate = box.corpus(args.fixture)
            require(box.baseline["head"] == git("runner-head", "rev-parse", "HEAD") and
                    not git("runner-status", "status", "--porcelain", "--", PROTO), "runner-changed")
    passed = save(output, records, real, gate, started)
    print("7a", gate["totals"]["comparisons"], "byte-equal", gate["totals"]["byte_equal"],
          "7b", len(records), "unexplained", len(real["unexplained"]), "scratch deleted")
    return 0 if passed else 1


if __name__ == "__main__":
    def stop(signum, frame):
        raise InterruptedError
    signal.signal(signal.SIGTERM, stop)
    try:
        sys.exit(main())
    except Exception as error:
        # Paths, transcript parse errors and process arguments stay private.
        print("replay failed", str(error) if isinstance(error, Invalid) else type(error).__name__,
              file=sys.stderr)
        sys.exit(2)
