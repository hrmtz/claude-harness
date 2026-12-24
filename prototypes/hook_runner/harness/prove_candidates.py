#!/usr/bin/env python3
"""Check record IDs against a previous snapshot without running either guard."""
import argparse
import hashlib
import os
from pathlib import Path
import signal
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evidence import CLIS, Invalid, require, sha
from replay_report import candidate_table
from session_logs import (CandidateProof, REJECTED_TOOL_NAME, SOURCES, SYMLINK, SYMLINK_SKIPPED, UNMATCHED,
                          UNRECOGNIZED, candidates_pass, copy_log, decode_row, logs)
from verify_outputs import read_verified

# --rerun takes exactly this many tool_use_ids (#753: run 7's two NUL refusals).
RERUN_COUNT = 2


def observe_file(proof, cli, path, file, target, size):
    # An append-only log can still contain the exact original snapshot as a prefix.
    digest = hashlib.sha256()
    failure = None
    with file.open("rb") as stream:
        while digest.hexdigest() != target:
            start = stream.tell()
            # Legacy snapshots only have a digest. New ones can end mid-line.
            line = stream.readline(-1 if size is None else size - start)
            if not line:
                return False
            digest.update(line)
            if failure is None and line.strip():
                try:
                    proof.observe(cli, decode_row(line, cli, path, not start, digest.hexdigest() == target))
                except Invalid as error:
                    # Only diagnose the original bytes. A replaced file is incomplete.
                    failure = str(error)
        if size is not None and stream.tell() != size:
            return False
    if failure is not None:
        raise Invalid(failure)
    proof.finish_file()
    return True


def prove(home, stats):
    results = {}
    with tempfile.TemporaryDirectory(prefix=".stage7-logs-", dir="/tmp") as tmp:
        for cli in CLIS:
            expected = stats[cli].get("snapshot")
            sizes = stats[cli].get("snapshot_bytes", {})
            require(isinstance(expected, dict), "no-snapshot")
            proof = CandidateProof()
            pending = set(expected)
            links = 0
            for root, pattern in SOURCES[cli]:
                for entry in logs(home, root, pattern):
                    if entry is SYMLINK:
                        links += 1
                        continue
                    if entry is None:
                        continue
                    path, parent, before = entry
                    key = sha(os.fsencode(path))
                    if key not in pending:
                        continue
                    copy = Path(tmp) / key
                    try:
                        if copy_log(parent, path.name, before, copy) is not None and observe_file(
                                proof, cli, path, copy, expected[key], sizes.get(key)):
                            pending.remove(key)
                    finally:
                        copy.unlink(missing_ok=True)
            print(cli, "verified files", len(expected) - len(pending), "/", len(expected),
                  SYMLINK_SKIPPED, links, flush=True)
            # One missing file could supply the ID for any other record in this CLI.
            if pending:
                continue
            if cli == "claude" and REJECTED_TOOL_NAME in stats[cli]:
                require(proof.claude_found == stats[cli]["found"], "proof-drift")
            counts = proof.counts(stats[cli]["found"])
            require(counts[UNRECOGNIZED] == stats[cli][UNRECOGNIZED], "candidate-count")
            if UNMATCHED in stats[cli]:
                require(all(stats[cli][k] == v for k, v in counts.items() if k in stats[cli]), "proof-drift")
            results[cli] = counts
    return results


def rerun_plan(rows, ids):
    """The saved records of the calls to rerun: exactly RERUN_COUNT distinct ids, each once in the
    record and unexplained there. Anything else is refused before a guard runs."""
    require(len(ids) == len(set(ids)) == RERUN_COUNT, "rerun-count")
    found = {}
    for row in rows:
        if row["tool_use_id"] in ids:
            require(row["tool_use_id"] not in found, "rerun-id")
            found[row["tool_use_id"]] = row
    require(set(found) == set(ids) and all(r["match"] == "unexplained" for r in found.values()), "rerun-id")
    return found


def check_rerun(row, saved):
    """A rerun call must give both saved answers again (exit, stdout, stderr and decision hashes)
    and the same rule ids; only its match can change."""
    require(all(row[k] == saved[k] for k in ("cli", "tool_use_id", "input_sha256", "old", "new", "rule_ids")),
            "rerun-drift")
    return row["match"]


def rerun(out, summary, ids, log_root, build):
    """Rebuild only the named calls from the snapshot logs and run each once through the replay
    worker (old shell and Go), under the new comparison. Controls run first, as in every worker,
    on the first call the record holds as equal; that call is not rerun as a pair."""
    import replay
    from replay_worker import expectation, request, validate
    raw = (out / "records.jsonl").read_bytes()
    require(sha(raw) == summary["records_sha256"], "records")
    rows = [replay.parse(line) for line in raw.splitlines()]
    saved = rerun_plan(rows, ids)
    by_id = {(r["cli"], r["tool_use_id"]): r for r in rows}
    base = summary["corpus"]["baseline"]
    require(base.get("lane", "CH") == "CH", "rerun-lane")  # the chichibu runbook lane; run 7 predates the key
    replay.check_checkout()
    replay.check_lane("CH")
    matches = []
    with replay.replay_scratch() as scratch, replay.frozen_tree(scratch, base["dev"]) as tree:
        box = replay.Sandbox(tree, build.resolve(), base["dev"], scratch)
        calls, _ = replay.extract(log_root, box.static_commands)
        chosen = [(seq, call) for seq, call in enumerate(calls) if call[1] in saved]
        require(sorted(call[1] for _, call in chosen) == sorted(saved), "rerun-id")
        control = next(call for call in calls if call[1] not in saved and
                       by_id.get((call[0], call[1]), {}).get("match") == "equal")
        with box.worker() as proc:
            reply = replay.exchange(proc, {"controls": control, "cached": True})
            rules = reply["rules"]
            planted = dict.fromkeys(("stdout", "stderr", "exit"), list(expectation(0, control, *request(control))[0]))
            require(reply["controls"] == {"planted": planted, "dropped": "rejected", "duplicated": "rejected"},
                    "controls")
            for seq, call in chosen:
                spec = expectation(seq, call, *request(call))
                require(spec[0] == (saved[call[1]]["cli"], call[1], saved[call[1]]["input_sha256"]), "rerun-drift")
                row, _ = validate(spec, replay.exchange(proc, [seq, call]), rules)
                matches.append(check_rerun(row, saved[call[1]]))
            done = replay.exchange(proc, None)
            require(done == {"completed": len(chosen), "tmp_deleted": True} and
                    not proc.stdout.read(1) and proc.wait() == 0, "worker-exit")
    left = sum(r["match"] == "unexplained" for r in rows) - sum(m != "unexplained" for m in matches)
    print(f"{len(matches)} calls rerun, {len(rows) - len(matches):,} from the record "
          f"(records sha256 {summary['records_sha256']})")
    for name in sorted(set(matches)):
        print("rerun match", name, matches.count(name))
    print("unexplained after rerun", left)
    return int(left != 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--log-root", type=Path, default=Path.home(), help="local home layout holding session logs")
    parser.add_argument("--sha256", required=True, help="trusted SHA-256 of the original SHA256SUMS")
    parser.add_argument("--rerun", action="append", default=[], metavar="TOOL_USE_ID",
                        help=f"rerun exactly {RERUN_COUNT} recorded unexplained calls (needs --build)")
    parser.add_argument("--build", type=Path, help="build.sh output, for --rerun")
    args = parser.parse_args()
    _, summary = read_verified(args.out, args.sha256)
    require(args.log_root.is_absolute() and args.log_root.is_dir() and not args.log_root.is_symlink(), "log-root")
    if args.rerun or args.build:
        require(args.build is not None, "rerun-build")
        return rerun(args.out, summary, args.rerun, args.log_root, args.build)
    results = prove(args.log_root, summary["replay"]["denominators"])
    print(*candidate_table(results), sep="\n")
    require(set(results) == set(CLIS), "incomplete-snapshot")
    return int(not all(candidates_pass(s) for s in results.values()))


if __name__ == "__main__":
    def stop(signum, frame):
        raise InterruptedError
    signal.signal(signal.SIGTERM, stop)
    try:
        sys.exit(main())
    except Exception as error:
        print("proof failed", str(error) if isinstance(error, Invalid) else type(error).__name__, file=sys.stderr)
        sys.exit(2)
