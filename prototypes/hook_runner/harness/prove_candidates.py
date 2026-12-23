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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--log-root", type=Path, default=Path.home(), help="local home layout holding session logs")
    parser.add_argument("--sha256", required=True, help="trusted SHA-256 of the original SHA256SUMS")
    args = parser.parse_args()
    _, summary = read_verified(args.out, args.sha256)
    require(args.log_root.is_absolute() and args.log_root.is_dir() and not args.log_root.is_symlink(), "log-root")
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
