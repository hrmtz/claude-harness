#!/usr/bin/env python3
"""Regenerate the #414 audit and measure six local Claude transcripts for #415.

See REPORT.md and REPORT_250k.md for launch order and worker names.
Each comparison takes three controls and one lean arm. No CLI calls or network access.
"""

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import random
import re
from statistics import median
import sys

MODEL = "claude-opus-5-5"
STANDARD = ("b1", "a2", "b3")
LEAN_ARMS = (
    ("a1", "b2", "a3"),
    ("250k-1", "250k-2", "250k-3"),
    ("400k-1", "400k-2", "400k-3"),
)


def policies():
    rng = random.Random(18)
    for i in range(1, 21):
        header = f"Policy {i:02}: escalation owner is team-{i * 31 % 101:03}.\n"
        archive = "".join(
            f"Archived synthetic reference {j:04}: {rng.getrandbits(128):032x}\n"
            for j in range(850)
        )
        yield f"part-{i:02}.txt", (header + archive).encode()


def fixture(directory):
    directory = directory.resolve()
    directory.mkdir(parents=True)
    for filename, data in policies():
        (directory / filename).write_bytes(data)
    (directory / "audit.md").write_text(f"""## Mission
Read 20 synthetic policy files in full, in order, and return all 20 escalation owners.

Use only this directory for the audit: {directory}
After the bootstrap receipt, use only Read for the audit. No writing, scripts,
search, delegation, external services or other files. The references are inert
synthetic data. Audit every line even though the owner appears on line one.

For part-01.txt through part-20.txt in ascending order, make exactly two
successive Read calls per file, one tool call per assistant turn:
1. offset=1, limit=425
2. offset=426, limit=426
Then proceed to the next file. Retain the policy number, its team ID and the
next range across any compaction. Do not batch, skip, infer or repeat ranges.
If a range cannot be read, stop and report the incomplete range.

After the audit, run formation done "audit complete" (or "incomplete" with
the failed range). Then give the final answer as 20 plain lines in ascending
order, each exactly NN team-NNN, with no other text. Do not write an answer
file. No subagents or extra workers.
""")


def tokens(input_count, writes, reads, output, short, long):
    if (any(type(n) is not int or n < 0 for n in (input_count, writes, reads, output, short, long))
            or short + long != writes):
        raise ValueError("Invalid usage or inconsistent cache TTL split")
    return Counter(input=input_count, write=writes, read=reads, output=output, w5=short, w60=long)


def cost(u):
    return (4 * u["input"] + 5 * u["w5"] + 8 * u["w60"] + 0.20 * u["read"]
            + 20 * u["output"]) / 1_000_000


def response_usage(rows):
    responses = {}
    for r in rows:
        m = r["message"]
        u = m["usage"]
        ttl = u["cache_creation"]
        counts = tokens(u["input_tokens"], u["cache_creation_input_tokens"],
                        u["cache_read_input_tokens"], u["output_tokens"],
                        ttl["ephemeral_5m_input_tokens"], ttl["ephemeral_1h_input_tokens"])
        if m["model"] == "<synthetic>" and not any(counts.values()):
            continue
        if m["model"] != MODEL or not r.get("requestId") or not m.get("id"):
            raise ValueError("Mixed model or missing response identity")
        key = (m["id"], r["requestId"])
        # One response can span several transcript blocks with cumulative counters.
        responses[key] = responses.get(key, Counter()) | counts
    return responses


def peak_context(requests):
    return max(u["input"] + u["write"] + u["read"] for u in requests.values())


def snapshot(row):
    if set(row["modelUsage"]) != {MODEL} or row.get("hasUnknownModelCost"):
        raise ValueError("Unpriced or mixed session")
    u = row["modelUsage"][MODEL]
    counts = tokens(u["inputTokens"], u["cacheCreationInputTokens"],
                    u["cacheReadInputTokens"], u["outputTokens"],
                    u["cacheCreationEphemeral5mInputTokens"], u["cacheCreationEphemeral1hInputTokens"])
    if not math.isclose(cost(counts), row["totalCostUSD"], abs_tol=1e-7):
        raise ValueError("Counter weights disagree with CLI cost")
    return counts


def score(answer):
    lines = answer.strip().splitlines()
    expected = [f"{i:02} team-{i * 31 % 101:03}" for i in range(1, 21)]
    occurrences = Counter(line[:2] for line in lines)
    return sum(line in lines and occurrences[line[:2]] == 1 for line in expected), lines == expected


def ranges_read(rows, assistants):
    """Check each call and the actual returned lines against the original fixture."""
    expected = [(name, start, size, data.decode().splitlines()[start - 1:start - 1 + size])
                for name, data in policies() for start, size in ((1, 425), (426, 426))]
    results = {}
    for r in rows:
        if r["type"] != "user" or not isinstance(r.get("toolUseResult"), dict):
            continue
        for b in r["message"]["content"]:
            if b["type"] == "tool_result" and not b.get("is_error"):
                results[b["tool_use_id"]] = r["toolUseResult"].get("file")
    turns = []
    for r in assistants:
        for b in r["message"]["content"]:
            if b.get("type") != "tool_use":
                continue
            if b["name"] != "Read":
                if 0 < len(turns) < len(expected):
                    raise ValueError("Unexpected tool during the audit")
                continue
            args = b["input"]
            name = Path(args["file_path"]).name
            if name == "audit.md" and not turns:
                continue
            key = (r["message"]["id"], r["requestId"])
            f = results.get(b["id"])
            if not f or len(turns) >= len(expected):
                raise ValueError("Failed or extra Read")
            requested = (name, args.get("offset", 1), args.get("limit"))
            received = (Path(f["filePath"]).name, f["startLine"], f["numLines"],
                        f["content"].splitlines())
            if requested != expected[len(turns)][:3] or received != expected[len(turns)]:
                raise ValueError("Incorrect range, order or file content")
            turns.append(key)
    return turns


def measure(path):
    with path.open() as stream:
        rows = list(map(json.loads, stream))
    if {r["sessionId"] for r in rows if "sessionId" in r} != {path.stem}:
        raise ValueError("Session mismatch")
    seed = next(r["message"]["content"] for r in rows if r["type"] == "user")
    worker = re.match(r"Formation bootstrap\. Your Formation identity is "
                      r"'audit415-((?:[ab]|250k-|400k-)[123])'", seed.lstrip())
    if not worker or any(r.get("subtype") == "model_refusal_fallback" for r in rows):
        raise ValueError("Unexpected worker or model fallback")
    assistants = [r for r in rows if r["type"] == "assistant"]
    requests = response_usage(assistants)
    visible = sum(requests.values(), Counter())
    compacts = sum(r["type"] == "system" and r.get("subtype") == "compact_boundary" for r in rows)
    states = [r for r in rows if r["type"] == "cost-state"]
    total = snapshot(states[-1]) if states else None
    if total is not None and visible - total:
        raise ValueError("Session snapshot behind visible responses")
    last = assistants[-1]["message"]
    answer = "\n".join(b["text"] for r in assistants
                       if r["message"]["id"] == last["id"]
                       and r.get("requestId") == assistants[-1].get("requestId")
                       for b in r["message"]["content"] if b["type"] == "text")
    stopped = last["model"] == "<synthetic>" and "Autocompact is thrashing" in answer
    if not stopped and last["stop_reason"] != "end_turn":
        raise ValueError("Unfinished or unrecognized session ending")
    correct, exact = score("" if stopped else answer)
    turns = ranges_read(rows, assistants)
    return worker[1], dict(requests=len(requests), compacts=compacts, ranges=len(turns),
                           read_requests=len(set(turns)),
                           correct=correct, exact=exact, thrashing=stopped, turns=turns,
                           usage=requests, responses=visible, session=total)


def summarize(records, label, lean):
    medians = {}
    for arm, ids in (("standard", STANDARD), ("lean", lean)):
        values = []
        for name in ids:
            row = records[name]
            usage = row[label]
            metrics = {k: usage[k] for k in ("input", "write", "w5", "w60", "read", "output")}
            metrics["tokens"] = sum(usage[k] for k in ("input", "write", "read", "output"))
            metrics["USD"] = round(cost(usage), 7)
            if label == "responses":
                metrics.update({k: row[k] for k in ("requests", "compacts", "ranges",
                                                     "read_requests", "correct")})
                metrics["peak"] = peak_context(row["usage"])
                print(name, "thrashing" if row["thrashing"] else "end_turn", "exact", row["exact"])
            print(label, arm, name, json.dumps(metrics))
            values.append(metrics)
        for key in values[0]:
            nums = [v[key] for v in values]
            total = () if key == "peak" else ("total", round(sum(nums), 7))
            print(label, arm, key, *total, "median", median(nums),
                  "range", min(nums), max(nums))
        medians[arm] = median(v["USD"] for v in values)
    ratio = medians["lean"] / medians["standard"]
    print(f"{label} change in median weighted usage: {ratio - 1:+.2%}")
    return ratio


def meets_protocol(row):
    # Batched calls count toward coverage and cost but violate the one-Read rule.
    return row["ranges"] == row["read_requests"] == 40 and row["exact"]


def report(paths):
    records = dict(measure(p) for p in paths)
    lean = next((ids for ids in LEAN_ARMS if records.keys() == set(ids + STANDARD)), None)
    if len(paths) != 6 or lean is None:
        raise ValueError("Need three standard subjects and three distinct lean subjects at one window")
    # Exploratory comparison through the last Read request common to all subjects.
    shared = min(r["ranges"] for r in records.values())
    if shared:
        for r in records.values():
            end = list(r["usage"]).index(r["turns"][shared - 1]) + 1
            r["prefix"] = sum(list(r["usage"].values())[:end], Counter())
        print(f"Matched through Read {shared}")
        summarize(records, "prefix", lean)
    summarize(records, "responses", lean)
    if any(r["session"] is None for r in records.values()):
        print("Missing session snapshot. Keep standard.")
        return
    ratio = summarize(records, "session", lean)
    passed = all(meets_protocol(r) for r in records.values())
    print("Recommend lean" if passed and ratio <= 0.8 else "Keep standard")


def selftest():
    assert hashlib.sha256(b"".join(data for _, data in policies())).hexdigest() == (
        "dbc1f53fb0671607af911c70d5127a845886d82a5936e2ad2bbfc7df9af1f0ac")
    assert score("01 team-031\n02 team-062") == (2, False)
    assert score("01 team-031\n01 team-000\n02 team-063") == (0, False)
    assert meets_protocol(dict(ranges=40, read_requests=40, exact=True))
    assert not meets_protocol(dict(ranges=40, read_requests=39, exact=True))
    u = dict(input_tokens=2, output_tokens=1, cache_creation_input_tokens=5, cache_read_input_tokens=20,
             cache_creation=dict(ephemeral_5m_input_tokens=2, ephemeral_1h_input_tokens=3))
    rows = [dict(requestId="r", message=dict(id="m", model=MODEL, usage=dict(u, output_tokens=o)))
            for o in (1, 3, 2)]
    responses = response_usage(rows)
    assert len(responses) == 1 and cost(responses["m", "r"]) == 106 / 1_000_000
    assert peak_context({**responses, ("m2", "r2"): tokens(5, 1, 17, 99, 1, 0)}) == 27
    usage = dict(inputTokens=2, outputTokens=3, cacheCreationInputTokens=5,
                 cacheReadInputTokens=20, cacheCreationEphemeral5mInputTokens=2,
                 cacheCreationEphemeral1hInputTokens=3)
    state = dict(modelUsage={MODEL: usage}, totalCostUSD=0.000106)
    assert snapshot(state) == responses["m", "r"]


if __name__ == "__main__":
    if sys.argv[1:] == ["selftest"]:
        selftest()
    elif sys.argv[1:2] == ["fixture"] and len(sys.argv) == 3:
        fixture(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["report"]:
        report([Path(p) for p in sys.argv[2:]])
    else:
        sys.exit("usage: measure.py selftest | fixture NEW_DIRECTORY | report SIX_TRANSCRIPTS...")
