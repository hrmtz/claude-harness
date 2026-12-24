#!/usr/bin/env python3
"""Reconcile the complete 7a plan and all producer-bound results in private tmpfs."""
import collections
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bindings import verify
from evidence import (KILLED, Invalid, at, check_explain, check_ids, count, decision, encode,
                      parse, read_rules, require, sha)
from gen_inputs import FIXTURE_BLOB, FIXTURE_SHA256
from run_diff import case_context, payload_bytes

HERE = Path(__file__).resolve().parent
HOOKS = Path(at("/repo/plugins/harness-core/hooks"))
OUT = Path(at("/out"))
REASONS = {"no-dependency", "bash-nul-warning", "cd-error-text", "killed-body",
           "agy-timeout-stderr", "killed-by-test"}


def read(path):
    require(path.is_file() and not path.is_symlink(), "missing-file")
    return path.read_bytes()


def host(env, data, cli):
    try:
        obj = json.loads(data)
    except ValueError:
        obj = {}
    if (cli in ("agy", "agy-env") or env.get("ANTIGRAVITY_CONVERSATION_ID") or
            isinstance(obj, dict) and ("toolCall" in obj or {"conversationId", "hookEventName"} <= obj.keys())):
        return "agy"
    if env.get("GROK_SESSION_ID") or env.get("GROK_HOOK_EVENT"):
        return "grok"
    return cli


def answer(d, side):
    rc = read(d / (side + ".rc"))
    require(re.fullmatch(rb"-?[0-9]+", rc), "invalid-rc")
    return int(rc), read(d / (side + ".out")), read(d / (side + ".err"))


def pinform(a):
    return [a[0], sha(a[1]), sha(a[2])]


TIMEOUT_ERR = b"bash command guard run timed out or its watchdog could not start; refusing tool execution\n"


def race_answer(cid, old, races):
    """#753: a listed case's old answer may be either of two refusals of the shell guard that race
    each other: the total timeout or the named step's failure. Both match by full hash, both rc 2.
    The canonical one (the answer the case's pin and fault twin were sealed against) replaces the
    observed one, so every comparison and total is the same either way; which one occurred is
    returned. An unlisted case comes back unchanged and still needs its single pin."""
    race = races.get(cid)
    if race is None:
        return old, None
    step = f"bash command guard {race['step_name']} failed; refusing tool execution\n".encode()
    answers = {"timeout": (2, b"", TIMEOUT_ERR), "step": (2, b"", step)}
    require(race["canonical"] in answers and all(pinform(a) == race[k] for k, a in answers.items()), "race-pin")
    for k, a in answers.items():
        if old == a:
            return answers[race["canonical"]], k
    raise Invalid("race-drift " + cid)


def kind(k):
    return "block" if k in ("deny", "refuse") else k


def inputs(out):
    cases = [parse(line) for line in read(out / "cases.jsonl").splitlines()]
    calls = out / "calls"
    require(len(cases) == len({c["id"] for c in cases}) == 2451 and
            {p.name for p in calls.iterdir()} == {c["id"] for c in cases}, "gate-plan")
    for case in cases:
        d = calls / case["id"]
        stubs = at("/work/stubs/" + d.name) if case.get("stubs") else None
        env, cwd = case_context(case, stubs)
        data = payload_bytes(case)
        require((data or case["intent"] == "refuse.input.invalid") and read(d / "stdin") == data and
                parse(read(d / "env")) == env and read(d / "cwd") == cwd.encode() and
                read(d / "test") == d.name.encode(), "gate-input")
        if stubs:
            require({p.name: p.read_text() for p in (d / "stubs").iterdir()} ==
                    {k: "#!/bin/sh\n" + v + "\n" for k, v in case["stubs"].items()}, "gate-stubs")
        yield "gate/" + d.name, d, case["cli"], bool(stubs)

    cap = out / "capture"
    tests = read(out / "capture_tests_started.txt").decode().splitlines()
    results = parse(read(out / "capture_tests.json"))
    require(len(tests) == len(set(tests)) == 13 and set(tests) == set(results), "test-plan")
    for t, outcomes in results.items():
        a, b = outcomes["base"], outcomes["shim"]
        require(set(outcomes) == {"base", "shim"} and a["rc"] == b["rc"] and
                (a["rc"] == 0 or (t == "test_audit0803_guard_holes.py" and
                 a["rc"] == 1 and a["failures"])) and
                set(b["failures"]) <= set(a["failures"]), "test-regression")
    rows = [line.split("\t") for line in read(cap / "started.tsv").decode().splitlines()]
    names = {name for name, _ in rows}
    require(len(names) == len(rows) == 951 and
            {p.name for p in cap.iterdir()} == names | {"started.tsv"}, "capture-plan")
    ordinal = collections.Counter()
    empty_tests = []
    for name, test in sorted(rows):
        d = cap / name
        require(test in tests and read(d / "test") == test.encode(), "capture-test")
        if not read(d / "stdin"):
            empty_tests.append(test)
            require(answer(d, "old")[0] == 2, "empty-input-allowed")
        path = parse(read(d / "env"))["PATH"].split(":", 1)[0]
        from faults import SYSTEM_DIRS
        yield f"capture/{test}#{ordinal[test]:04d}", d, "raw", path not in SYSTEM_DIRS
        ordinal[test] += 1
    # test_credential_guard.sh deliberately sends zero bytes once.
    require(empty_tests == ["test_credential_guard.sh"], "capture-stdin")


def check_ere(out, plan):
    ere = parse(read(out / "ere_payloads.json"))
    excludes = read(out / "ere_excluded.tsv")
    lines = read(Path(at("/work/ere_lines.txt")))
    require(sha(excludes) == ere["excluded_sha256"] and sha(lines) == ere["lines_sha256"], "ere-binding")
    rows = [row.split("\t") for row in excludes.decode().splitlines()]
    valid = {(d.name if cid.startswith("gate/") else "capture-" + d.name): cid
             for cid, d, _, _ in plan}
    reasons = {"over-size-limit", "no-command", "jq-not-one-object-1",
               "jq-parse-error-4", "jq-parse-error-5", "jq-command-type-5"}
    require(all(k in valid and v in reasons for k, v in rows) and
            len({k for k, v in rows}) == len(rows) > 0, "ere-exclusions")
    require(ere["cases"] == 2451 and ere["captures"] == 951 and
            ere["with_command"] == len(plan) - len(rows) > 0 and
            ere["lines"] == lines.count(b"\n") > 0, "ere-coverage")
    log = read(out / "go_test.txt")
    require(not re.search(rb"^(--- )?(FAIL|SKIP)", log, re.M) and
            b"--- PASS: TestCatalogDrift" in log and b"--- PASS: TestEREMatchesGrep" in log and
            all(b"ok  \tharnesscheck/" + pkg in log for pkg in (b"guard", b"cmd/harness-check")) and
            re.findall(rb"\b([0-9]+) lines, [0-9]+ rule hits", log) == [str(ere["lines"]).encode()],
            "go-test")
    by_reason = collections.defaultdict(list)
    for key, reason in rows:
        by_reason[reason].append(valid[key])
    ere["exclusions"] = {k: {"count": len(ids), "ids": ids} for k, ids in by_reason.items()}
    return ere


VALUE_SCAN = r'''
source "$1/credential_patterns.sh" || exit 3
while IFS= read -r -d '' c; do
    hits=$(printf '%s' "$c" | grep -oE -f <(printf '%s\n' "${PATTERNS[@]%|*}"))
    rc=$?
    [ "$rc" -le 1 ] || exit 3
    if [ "$rc" = 1 ]; then echo 0; continue; fi
    printf '%s\n' "$hits" | grep -qvE "$ALLOWLIST_REGEX|://user:pass(word)?@"
    case $? in 0) echo 1 ;; 1) echo 0 ;; *) exit 3 ;; esac
done
'''


def check_values(todo):
    from ere_lines import command
    require(todo, "missing-value-coverage")
    data = b"".join((command(raw)[0] or b"") + b"\0" for raw, _ in todo)
    scan = subprocess.run(["bash", "-c", VALUE_SCAN, "_", HOOKS], input=data,
                          capture_output=True, check=True).stdout.split()
    require(len(scan) == len(todo), "value-count")
    for (_, ids), flag in zip(todo, scan):
        require(flag in (b"0", b"1") and
                ("value.leak" if flag == b"1" else "value.bodyfile") in ids, "value-attribution")


def summarize(out, baseline):
    evidence = parse(read(out / "baseline.json"))
    require(evidence == baseline and evidence["fixture_blob"] == FIXTURE_BLOB and
            evidence["fixture_sha256"] == FIXTURE_SHA256 and
            all(re.fullmatch("[a-f0-9]{40}", evidence[k]) for k in ("head", "dev")), "baseline")
    binary = at("/work/bin/harness-check")
    require(sha(read(Path(binary))) == evidence["binary_sha256"], "binary-drift")
    sources = subprocess.check_output([binary, "sources"])
    catalog = parse(read(Path(at("/runner/guard/catalog.json"))))
    expected = {n: sha(read(HOOKS / n)) for n in catalog["sources"]}
    require(len(expected) == 5 and expected == catalog["sources"] and
            sources == "".join(f"{v}  {k}\n" for k, v in sorted(expected.items())).encode(), "drift")

    rules = read_rules(subprocess.check_output([binary, "rules"]))
    plan = list(inputs(out))
    ere = check_ere(out, plan)
    pins = parse(read(HERE / "allowed_differences.json"))
    require(len(pins) == 335, "pin-count")
    races = parse(read(HERE / "allowed_races.json"))
    raced = {cid: collections.Counter(dict.fromkeys(("timeout", "step"), 0)) for cid in races}
    hits = collections.Counter(dict.fromkeys(rules, 0))
    unique = collections.defaultdict(set)
    reasons = collections.Counter()
    stats, previous, values = {}, {}, []
    totals = collections.Counter()
    for name, d, nominal, standin in plan:
        verify(d, standin)
        data, env = read(d / "stdin"), parse(read(d / "env"))
        cli = host(env, data, nominal)
        old, which = race_answer(name, answer(d, "old"), races)
        if which:
            raced[name][which] += 1
        if name == KILLED:
            require(old == (-9, b"", b""), "kill-not-observed")
            left = "killed"
        else:
            left = decision(cli, old)
        if name.startswith("gate/"):
            old_ids = parse(read(d / "old.ids"))
            check_ids(old_ids, rules)
        if standin:
            totals["standins"] += 1
        for side in (["new", "new_fault"] if standin else ["new"]):
            twin = side == "new_fault"
            cid = name + ("@fault" if twin else "")
            new = answer(d, side)
            right = decision(cli, new)
            ids, _ = check_explain(read(d / (side + ".explain")), new, right, rules)
            if (left == "timeout" or right == "timeout") and not standin:
                raise Invalid("unexpected-timeout")
            match = "equal"
            if old != new:
                pin = pins.pop(cid, None)
                require(pin and pin["old"] == pinform(old) and pin["new"] == pinform(new) and
                        pin["change"] == kind(left) + "->" + kind(right) and
                        pin["reason"] in REASONS, "pin-drift " + cid)
                match = pin["reason"]
                reasons[match] += 1
                if match == "no-dependency":
                    require(standin and not twin and pin.get("twin") == name + "@fault", "missing-twin")
                if kind(left) == "block" and kind(right) != "block":
                    require(match == "no-dependency", "lost-block")
                    totals["block_to_allow"] += 1
            if twin and kind(left) == "block":
                require(kind(right) == "block", "nonblocking-twin")
            if twin and left == "timeout":
                require(right in ("timeout", "refuse", "deny"), "timeout-twin")
            if {"value.leak", "value.bodyfile"} & set(ids):
                values.append((data, ids))
            count(stats, hits, cli, right, ids, match)
            count(previous, collections.Counter(), cli, left, (), match)
            totals["comparisons"] += 1
            totals["byte_equal"] += old == new
            if name.startswith("gate/"):
                key = (sha(data), read(d / "fault") if twin else b"")
                names = {i.partition(":")[0] for i in ids}
                for rid in names:
                    unique[rid].add(key)
                if not twin and old == new:
                    require(set(old_ids) == {"value.leak" if i == "value.bodyfile" else i for i in names},
                            "attribution " + cid)
    require(all(sum(c.values()) == 1 for c in raced.values()), "race-plan")
    require(not pins and totals["standins"] == 303 and totals["comparisons"] == 3705 and
            totals["byte_equal"] == 3370, "gate-denominator")
    require(all(len(unique[i]) >= 20 for i in rules), "rule-coverage")
    check_values(values)
    jq = subprocess.check_output(["jq", "--version"]).decode().strip()
    require(re.fullmatch(r"jq-[0-9]+(?:\.[0-9]+)+", jq), "jq-version")
    return {"baseline": evidence, "per_cli": stats, "old_per_cli": previous,
            "rules": hits, "pins": reasons, "races": raced, "totals": totals, "ere_lines": ere["lines"],
            "parsers": {"shell": jq, "ere": jq, "harness-check": "Go"},
            "plan_sha256": sha(read(out / "cases.jsonl")),
            "comparison_excluded": 0, "ere_candidates": len(plan), "ere_included": ere["with_command"],
            "ere_excluded": len(plan) - ere["with_command"], "ere_by_reason": ere["exclusions"]}


if __name__ == "__main__":
    try:
        print(encode(summarize(OUT, parse(sys.argv[1]))).decode())
    except Invalid as exc:
        print(str(exc), file=sys.stderr)
        print(f"stage7-step summarize:{str(exc).split(' ', 1)[0]}", file=sys.stderr)  # #753: code only, no case id
        sys.exit(1)
