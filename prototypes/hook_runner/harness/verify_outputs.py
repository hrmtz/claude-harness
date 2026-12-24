#!/usr/bin/env python3
"""Verify a Stage 7b report without opening any transcripts or running a guard."""
from collections import Counter
import argparse
import os
from pathlib import Path
import re
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evidence import CLIS, DECISIONS, HEX, ID, Invalid, counters, encode, parse, require, sha
from gen_inputs import FIXTURE_BLOB, FIXTURE_SHA256
from replay_report import report
from replay_worker import EMPTY, PROBES, validate_record
from sandbox import SOURCE_FILES, image_tag
from session_logs import (ALL_CUT, CLASS_FIELDS, CLAUDE_CLASSES, CUT_EDGE, DEFINITION, NO_ID, OTHER, OVERSIZE,
                          SOURCES, SYMLINK_SKIPPED, UNMATCHED, UNOBSERVED, UNOBSERVED_CANDIDATE, UNRECOGNIZED,
                          VANISHED, candidate_ceiling, denominator)

NAMES = ("coverage.md", "records.jsonl", "summary.json")


def checksums(files):
    return "".join(f"{sha(files[name])}  {name}\n" for name in NAMES).encode()


def read_file(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        st = os.fstat(f.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "unsafe-artifact")
        return f.read()


def check_corpus(g, pins):
    base = g["baseline"]
    require(base["fixture_blob"] == FIXTURE_BLOB and base["fixture_sha256"] == FIXTURE_SHA256
            and base["dockerfile_sha256"] == image_tag()[1] and base["arch"] in ("amd64", "arm64")
            and all(re.fullmatch("[a-f0-9]{40}", base[k]) for k in ("head", "dev"))
            and HEX.fullmatch(base["binary_sha256"]) and re.fullmatch("sha256:[a-f0-9]{64}", base["image"]),
            "baseline")
    if "source_comparison" in base:
        sources = base["source_comparison"]
        require(set(sources) == set(SOURCE_FILES), "source-list")
        for item in sources.values():
            require(set(item) == {"frozen_sha256", "head_sha256", "equal"} and
                    HEX.fullmatch(item["frozen_sha256"]) and HEX.fullmatch(item["head_sha256"]) and
                    item["equal"] is (item["frozen_sha256"] == item["head_sha256"]), "source-comparison")
    require(g["pins"] == Counter(p["reason"] for p in pins) and len(pins) == 335 and
            g["totals"] == {"standins": 303, "comparisons": 3705, "byte_equal": 3370,
                            "block_to_allow": 240} and g["comparison_excluded"] == 0, "corpus-counts")
    for side in ("per_cli", "old_per_cli"):
        table = g[side]
        require(set(table) == {*CLIS, "raw"} and
                sum(c["calls"] for c in table.values()) == 3705 and
                sum(c["mismatches"] for c in table.values()) == len(pins), "corpus-table")
        for c in table.values():
            require(set(c) == set(counters()) and all(type(n) is int and n >= 0 for n in c.values()) and
                    c["calls"] == sum(c[d] for d in DECISIONS) and
                    c["unexplained"] == 0 and c["calls"] >= c["mismatches"], "corpus-row")
    ids = set()
    for reason, group in g["ere_by_reason"].items():
        require(reason in ("over-size-limit", "no-command", "jq-not-one-object-1", "jq-parse-error-4",
                           "jq-parse-error-5", "jq-command-type-5") and
                len(group["ids"]) == len(set(group["ids"])) == group["count"] > 0 and
                ids.isdisjoint(group["ids"]), "ere-reasons")
        ids.update(group["ids"])
    require(g["ere_candidates"] == 3402 == g["ere_included"] + len(ids) and
            len(ids) == g["ere_excluded"] and g["ere_lines"] > 0 and
            g["parsers"]["shell"] == g["parsers"]["ere"] and g["parsers"]["harness-check"] == "Go",
            "ere-totals")


def reconcile(m, raw):
    require(set(m) == {"replay", "corpus", "started_utc", "records_sha256", "paths", "pass",
                       "fixture_volume_deleted", "frozen_worktree_removed"} and
            m["records_sha256"] == sha(raw) and encode(m["paths"]) == encode(SOURCES) and
            m["fixture_volume_deleted"] is True and m["frozen_worktree_removed"] is True, "manifest")
    r, g = m["replay"], m["corpus"]
    pins = list(parse(Path(__file__).with_name("allowed_differences.json").read_bytes()).values())
    check_corpus(g, pins)
    allowed = {(p["old"][2], p["new"][2], p["reason"]) for p in pins
               if p["reason"] in ("cd-error-text", "bash-nul-warning")}
    require(r["tmp_deleted"] is True and HEX.fullmatch(r["bindings_sha256"]) and
            set(r["files"]) == set(CLIS), "replay-state")
    st = r["denominators"]
    codex, claude = st["codex"], st["claude"]
    proof = "source_comparison" in g["baseline"]
    fields = ("shell_records", "shell_yielded", UNMATCHED, "tool_hooks", "hook_yielded",
              "hook_non_shell", UNOBSERVED, CUT_EDGE, UNOBSERVED_CANDIDATE)
    details = (ALL_CUT, NO_ID, SYMLINK_SKIPPED)
    if any(k in info for info in st.values() for k in details):
        fields += details
    sized = any(k in info for info in st.values() for k in (DEFINITION, OTHER, "snapshot_bytes"))
    if sized:
        require(proof and NO_ID in fields, "partial-proof")
        fields += (DEFINITION, OTHER)
    counted = any(k in info for info in st.values() for k in CLASS_FIELDS)
    if counted:
        require(sized, "partial-proof")
        fields += CLASS_FIELDS
    over_ceiling = False
    for cli, info in st.items():
        if "allow_single_edge" in info:
            require(cli == "agy" and info["allow_single_edge"] is True and ALL_CUT in info, "brain-window")
        if "bom_marks_start" in info:
            require(info["bom_marks_start"] is True and info.get("allow_single_edge") is True, "brain-bom")
        if proof:
            single = info.get(ALL_CUT, 0)
            require(all(type(info.get(k)) is int and info[k] >= 0 for k in fields) and
                    info[UNOBSERVED_CANDIDATE] == info[CUT_EDGE] + single and
                    info[CUT_EDGE] + 2 * single <= (2 * info["files"] if cli == "agy" else 0) and
                    info["tool_hooks"] == info["hook_yielded"] + info["hook_non_shell"] + info[UNOBSERVED],
                    "candidate-proof")
            # Only rejected-tool-name and dataflow-only are allowed, counted Claude
            # classes. Bound each by distinct IDs, but reconcile every named record.
            accounted = info["shell_yielded"] + info[UNMATCHED]
            if counted:
                require(type(info["found"]) is int and info["found"] >= 0, "candidate-found")
                limit = candidate_ceiling(info["found"])
                for name in CLAUDE_CLASSES:
                    ids, records = info[name], info[name + "-records"]
                    require(info[name + "-ceiling"] == limit and ids <= records and
                            bool(ids) == bool(records) and (cli == "claude" or not ids), "candidate-class")
                    accounted += records
                    over_ceiling |= ids > limit
            require(info["shell_records"] == accounted, "candidate-proof")
            if sized:
                sizes = info.get("snapshot_bytes")
                require(info[NO_ID] == info[DEFINITION] + info[OTHER] and isinstance(sizes, dict) and
                        sizes.keys() == info["snapshot"].keys() and
                        all(type(n) is int and 0 <= n <= sys.maxsize for n in sizes.values()), "snapshot-sizes")
        else:
            require(not any(k in info for k in fields), "partial-proof")
    if any("snapshot" in info for info in st.values()):
        for info in st.values():
            files = info["snapshot"]
            require(isinstance(files, dict) and len(files) == info["files"] and
                    all(HEX.fullmatch(key) and HEX.fullmatch(digest) for key, digest in files.items()) and
                    all(type(info[k]) is int and info[k] >= 0 for k in (VANISHED, UNRECOGNIZED)),
                    "snapshot-manifest")
        require(type(codex["oversize_context"]) is int and
                0 <= codex["oversize_context"] <= codex["opaque_exec"], "parser-context")
    recovered = set(codex["blocked_replay_ids"])
    require("blocked_pending" not in codex and
            len(recovered) == len(codex["blocked_replay_ids"]) == codex["blocked_recovered"] and
            codex["blocked_outputs"] == codex["blocked_recovered"] + codex["excluded"]["blocked-unresolved"]
            + codex["excluded"].get(OVERSIZE, 0)
            and codex["blocked_outputs"] <= codex["blocked_marker"], "blocked-counts")
    require(0 <= claude["api_request_cd"] <= claude["api_request_different"] <=
            claude["api_request_copies"] <= claude["excluded"]["duplicate"], "claude-copies")
    require(len(g["rules"]) == 70 and all(ID.fullmatch(k) and type(n) is int and 0 <= n <= 3705
            for k, n in g["rules"].items()), "rules")
    hits = Counter(dict.fromkeys(g["rules"], 0))
    tables = {side: {c: counters() for c in CLIS} for side in ("old", "new")}
    classes = {c: Counter() for c in CLIS}
    blocked, identities, bad = counters(), [], []
    require(raw and raw.endswith(b"\n"), "empty-or-truncated")
    for line in raw.splitlines():
        row = parse(line)
        require(encode(row) == line, "record-format")
        validate_record(row, hits)
        cli, uid, match = row["cli"], row["tool_use_id"], row["match"]
        before, after = row["old"], row["new"]
        if cli == "codex" and uid in recovered:
            require(before["decision"] in ("deny", "refuse"), "unconfirmed-block")
        identity = [cli, uid, row["input_sha256"]]
        identities.append(identity)
        if match == "unexplained":
            bad.append(identity)
        elif match != "equal":
            # A NUL refusal (replay_worker.nul_refusal) is checked byte for byte by the worker; the
            # record holds only hashes, so here: both exit 2, same refusal, different nonempty stderr.
            nul_refusal = (match == "bash-nul-warning" and before["exit"] == 2 and
                           before["decision"] in ("refuse", "deny") and
                           EMPTY != after["stderr_sha256"] != before["stderr_sha256"])
            require(((before["stderr_sha256"], after["stderr_sha256"], match) in allowed or nul_refusal)
                    and all(before[k] == after[k] for k in ("exit", "stdout_sha256", "decision"))
                    and (match != "cd-error-text" or (cli == "agy" and "refuse.cwd" in row["rule_ids"])),
                    "unrecognized-pin")
        classes[cli][match] += 1
        hits.update({name.partition(":")[0] for name in row["rule_ids"]})
        for side in ("old", "new"):
            verdict = row[side]["decision"]
            fields = ["calls", verdict]
            if match != "equal":
                fields.append("mismatches")
            if match == "unexplained":
                fields.append("unexplained")
            tables[side][cli].update(fields)
            if side == "new" and cli == "codex" and uid in recovered:
                blocked.update(fields)
    denominator(st, ((c, uid) for c, uid, _ in identities))
    for cli in CLIS:
        n, probes = st[cli]["replayed"], r["files"][cli]
        require(0 <= st[cli]["hook_command_equal"] <= st[cli]["hook_pairs"] <= n and
                set(probes) == {"fs-dependent", *PROBES} and
                all(type(v) is int and 0 <= v <= probes["fs-dependent"] <= n for v in probes.values()) and
                probes["fs-dependent"] <= sum(probes[k] for k in PROBES), "probe-counts")
    passed = not bad and not over_ceiling and not any(s.get(UNMATCHED, 0) for s in st.values())
    require(blocked["calls"] == len(recovered) and r["unexplained"] == bad and m["pass"] is passed,
            "result")
    for key, expected in (("per_cli", tables["new"]), ("old_per_cli", tables["old"]),
                          ("classes", classes), ("rules", hits), ("codex_blocked", blocked)):
        require(encode(r[key]) == encode(expected), "count-drift")
    require(r["controls"] == {"planted": dict.fromkeys(("stdout", "stderr", "exit"), identities[0]),
                              "dropped": "rejected", "duplicated": "rejected"}, "controls")


def read_verified(out, expected):
    require(not out.is_symlink() and {p.name for p in out.iterdir()} == {*NAMES, "SHA256SUMS"},
            "file-set")
    sums = read_file(out / "SHA256SUMS")
    require(expected is None or sha(sums) == expected, "untrusted-checksums")
    files = {name: read_file(out / name) for name in NAMES}
    require(sums == checksums(files), "checksum")
    summary = parse(files["summary.json"])
    require(files["summary.json"] == encode(summary) + b"\n", "summary-format")
    reconcile(summary, files["records.jsonl"])
    require(files["coverage.md"] == report(summary["replay"], summary["corpus"]).encode(), "coverage")
    return sha(sums), summary


def verify(out, expected=None):
    return read_verified(out, expected)[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--sha256", help="trusted SHA-256 of SHA256SUMS from the replay or sender")
    args = parser.parse_args()
    try:
        digest = verify(args.out, args.sha256)
        print("verified" if args.sha256 else "internally consistent, no external digest", digest)
    except Exception as exc:
        print("invalid report", str(exc) if isinstance(exc, Invalid) else type(exc).__name__, file=sys.stderr)
        sys.exit(1)
