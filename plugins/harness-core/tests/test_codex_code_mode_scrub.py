#!/usr/bin/env python3
"""Codex code mode: the deferred scrub must find the outer exec output (#578).

In Codex 0.179.0 code mode the PostToolUse Bash event carries the inner
exec_command id. The rollout has that id only as the item id of an event_msg
item_completed row; the output is the custom_tool_call_output of the outer `exec`
call of the same turn. Synthetic rollouts only, private HOME.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
HOME = tempfile.mkdtemp()
os.environ["HOME"] = HOME  # STATE_DIR is read from HOME at import
_spec = importlib.util.spec_from_file_location("cvs", HOOKS / "credential_value_scrub.py")
cvs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cvs)

CANARY = "postgresql://probe578:" + "Zq8xK2mWv9TfLp3R@127.0.0.1/db"
SECRET = "Qw7Er9Ty2Ui4Op6As8Df1Gh3"  # synthetic
EXAMPLE = "postgresql://user:" + "changeme@db/app"  # the match holds an allow-listed word
TURN = "turn-1"


def meta(turn):
    return {} if turn is None else {"internal_chat_message_metadata_passthrough": {"turn_id": turn}}


def call(cid, turn=TURN):
    return {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": cid, "name": "exec",
                                                 "input": "text(await tools.exec_command({}))", **meta(turn)}}


def item(inner, turn=TURN, text="x"):
    payload = {"type": "item_completed", "item": {"type": "CommandExecution", "id": inner,
                                                  "aggregated_output": text}}
    if turn is not None:
        payload["turn_id"] = turn
    return {"type": "event_msg", "payload": payload}


def output(cid, text, turn=TURN):
    texts = text if isinstance(text, list) else [text]
    return {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": cid,
                                                 "output": [{"type": "input_text", "text": t} for t in texts],
                                                 **meta(turn)}}


def plain(cid, text):
    return [{"type": "response_item", "payload": {"type": "function_call", "call_id": cid, "name": "exec_command",
                                                  "arguments": "{}"}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": cid,
                                                  "output": text}}]


def rollout(rows) -> str:
    fd, path = tempfile.mkstemp(suffix=".jsonl", dir=HOME)
    with os.fdopen(fd, "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    return path


def texts(parts):
    return [n for n in cvs.nodes(parts) if isinstance(n, str) and n.startswith(("out", "postgresql"))]


CASES = []


def case(name, got, want):
    CASES.append((name, got == want, got, want))


def check_resolution():
    one = rollout([call("call_1"), item("exec-a"), output("call_1", "out1")])
    case("one candidate", texts(cvs.codex_outer_result(one, "exec-a")), ["out1"])
    case("unknown inner id", cvs.codex_outer_result(one, "exec-zz"), None)
    waiting = rollout([call("call_1"), item("exec-a")])
    case("output not yet written", cvs.codex_outer_result(waiting, "exec-a"), None)
    two = rollout([call("call_1"), call("call_2"), item("exec-a"), output("call_2", "out2"),
                   output("call_1", "out1")])
    case("two in flight: both", sorted(texts(cvs.codex_outer_result(two, "exec-a"))), ["out1", "out2"])
    half = rollout([call("call_1"), call("call_2"), item("exec-a"), output("call_1", "out1")])
    case("two in flight, one answered: wait", cvs.codex_outer_result(half, "exec-a"), None)
    done_before = rollout([call("call_0"), output("call_0", "out0"), call("call_1"), item("exec-a"),
                           output("call_1", "out1")])
    case("earlier answered call excluded", texts(cvs.codex_outer_result(done_before, "exec-a")), ["out1"])
    other_turn = rollout([call("call_9", "turn-0"), call("call_1"), item("exec-a"), output("call_9", "out9"),
                          output("call_1", "out1")])
    case("other turn excluded", texts(cvs.codex_outer_result(other_turn, "exec-a")), ["out1"])
    later = rollout([call("call_1"), item("exec-a"), output("call_1", "out1"), call("call_2"),
                     output("call_2", "out2")])
    case("later call excluded", texts(cvs.codex_outer_result(later, "exec-a")), ["out1"])
    no_turn = rollout([call("call_1"), item("exec-a", None), output("call_1", "out1")])
    case("item without turn id: none", cvs.codex_outer_result(no_turn, "exec-a"), None)
    no_meta = rollout([call("call_1", None), item("exec-a"), output("call_1", "out1", None)])
    case("call without turn id: none", cvs.codex_outer_result(no_meta, "exec-a"), None)
    out_of_order = rollout([call("call_1"), output("call_1", "out1"), item("exec-a")])
    case("output before item: none", cvs.codex_outer_result(out_of_order, "exec-a"), None)


def check_plain_path_unchanged():
    path = rollout(plain("call_1", "out1"))
    case("plain lookup = find_result", cvs.lookup_result(path, "call_1"), cvs.find_result(path, "call_1")[0])
    case("plain has no outer result", cvs.codex_outer_result(path, "call_1"), None)


def redact_canary(p, tail):
    data = Path(p).read_text()
    Path(p).write_text(data.replace(CANARY, "postgresql://<REDACTED>"))
    return data.count(CANARY)


def check_deferred_redaction():
    cvs.RESULT_TIMEOUT = 2
    code = rollout([call("call_1"), item("exec-a"), output("call_1", "row " + CANARY)])
    n = cvs.redact_result(code, "exec-a", "value", redact_canary, "s", deferred=True)
    case("code mode: confirmed", bool(n), True)
    case("code mode: canary gone", CANARY in Path(code).read_text(), False)
    path = rollout(plain("call_1", "row " + CANARY))
    case("plain: confirmed", bool(cvs.redact_result(path, "call_1", "value", redact_canary, "s", deferred=True)),
         True)
    case("plain: canary gone", CANARY in Path(path).read_text(), False)
    # Without the outer output the pass still gives up and queues the recheck (last resort).
    missing = rollout([call("call_1"), item("exec-a")])
    case("missing output: nothing confirmed",
         cvs.redact_result(missing, "exec-a", "value", redact_canary, "s", deferred=True), None)
    case("missing output: state", cvs.state_file(missing, "exec-a", "value").read_text(), "queued")


def scan_rules_for(text):
    import subprocess
    path = rollout([])
    payload = json.dumps({"tool_response": [text], "tool_output": text}).encode()
    out = subprocess.run(["bash", str(HOOKS / "credential_value_scrub.sh"), "--scan", path, "--rules"],
                         input=payload, capture_output=True, env=dict(os.environ, HOME=HOME)).stdout
    return out.decode().rstrip("\0").split("\0") if out.strip(b"\0") else []


def deferred_cli(rows, target_text, rules=None):
    """Run the regex scrubber's real deferred pass on a synthetic rollout; return its rows.
    rules: this call's own rules as the hook would pass them (default: a real scan)."""
    import subprocess
    path = rollout(rows)
    env = dict(os.environ, HOME=HOME)
    payload = json.dumps({"tool_response": [target_text], "tool_output": target_text}).encode()
    rules = rules or subprocess.run(
        ["bash", str(HOOKS / "credential_value_scrub.sh"), "--scan", path, "--rules"],
        input=payload, capture_output=True, env=env).stdout.decode().rstrip("\0").split("\0")
    assert rules and rules[0], "the target must be detected"
    alone = json.dumps({"tool_response": ["doc " + EXAMPLE], "tool_output": "doc " + EXAMPLE}).encode()
    assert not subprocess.run(["bash", str(HOOKS / "credential_value_scrub.sh"), "--scan", path, "--rules"],
                              input=alone, capture_output=True, env=env).stdout.strip(b"\0"), \
        "control: a standalone scan of the example finds nothing"
    # The hook pipes this call's own output to the deferred pass.
    subprocess.run([sys.executable, "-I", str(HOOKS / "credential_value_scrub.py"), "--deferred", "exec-a",
                    path, *rules], env=env, capture_output=True, timeout=120, input=target_text.encode())
    state = cvs.state_file(path, "exec-a", "value")
    return [json.loads(l) for l in Path(path).read_text().splitlines()], state.read_text()


def check_allowlisted_example_on_another_candidate():
    """#698 r1 probe: an allow-listed example in another candidate row is left as the
    plain path would leave it; the target row is redacted; identical copies are too."""
    example = EXAMPLE
    target = "row " + CANARY
    rows, state = deferred_cli([call("call_1"), call("call_2"), item("exec-a"),
                                output("call_2", "doc " + example), output("call_1", target)], target)
    by_call = {r["payload"]["call_id"]: json.dumps(r) for r in rows if r["payload"]["type"].endswith("_output")}
    case("probe: target redacted", CANARY in by_call["call_1"], False)
    case("probe: example kept", example in by_call["call_2"], True)
    case("probe: state", state, "done")
    rows, state = deferred_cli([call("call_1"), call("call_2"), item("exec-a"),
                                output("call_2", "copy " + CANARY), output("call_1", target)], target)
    case("copy in other candidate: redacted", any(CANARY in json.dumps(r) for r in rows), False)
    case("copy in other candidate: state", state, "done")
    rows, state = deferred_cli([call("call_1"), item("exec-a"), output("call_1", "doc " + example + " " + target)],
                               target)
    case("example beside target in one row: target redacted", any(CANARY in json.dumps(r) for r in rows), False)
    # #698 r2 probe: a labelled copy and a bare copy of the same value in two candidates.
    labelled = "API_TOKEN=" + SECRET
    rows, state = deferred_cli([call("call_1"), call("call_2"), item("exec-a"),
                                output("call_2", "bare " + SECRET), output("call_1", labelled)], labelled)
    case("bare copy in other candidate: redacted", any(SECRET in json.dumps(r) for r in rows), False)
    case("bare copy in other candidate: state", state, "done")
    rows, state = deferred_cli([call("call_1"), call("call_2"), item("exec-a"),
                                output("call_2", "doc " + example + " bare " + SECRET), output("call_1", labelled)],
                               labelled)
    by_call = {r["payload"]["call_id"]: json.dumps(r) for r in rows if r["payload"]["type"].endswith("_output")}
    case("bare copy beside example: value redacted", SECRET in by_call["call_2"], False)
    case("bare copy beside example: example kept", example in by_call["call_2"], True)
    # #698 r2: labelled and bare copies, two candidates, every combination.
    value = "aB2" * 12
    text = "SERVICE_" + "TOKEN" + "=" + value
    for first, second in ((text, text), (value, value), (text, value), (value, text)):
        name = "+".join("labelled" if t == text else "bare" for t in (first, second))
        rows, state = deferred_cli([call("call_1"), call("call_2"), item("exec-a"),
                                    output("call_1", first), output("call_2", second)], text)
        case(f"{name}: value gone", any(value in json.dumps(r) for r in rows), False)
        case(f"{name}: state", state, "done")
    # One candidate, two text parts (labelled and bare), both orders.
    for parts in ([text, value], [value, text]):
        rows, state = deferred_cli([call("call_1"), item("exec-a"), output("call_1", parts)], text)
        name = "one row " + "+".join("labelled" if t == text else "bare" for t in parts)
        case(f"{name}: value gone", any(value in json.dumps(r) for r in rows), False)
        case(f"{name}: state", state, "done")
    # A value made of the marker's letters must go whole: no fragment may be left (review).
    rich = "REDACTEDRACTEDTEDCARDTEA" + "1"
    labelled_rich = "SERVICE_" + "TOKEN" + "=" + rich
    rows, state = deferred_cli([call("call_1"), call("call_2"), item("exec-a"),
                                output("call_1", labelled_rich), output("call_2", "bare " + rich)], labelled_rich)
    blob = "".join(json.dumps(r) for r in rows)
    fragments = [rich[i:i + 8] for i in range(len(rich) - 7) if rich[i:i + 8] in blob
                 and rich[i:i + 8] not in "<REDACTED>" * 3]
    case("marker-letter value: no fragment left", fragments, [])
    case("marker-letter value: state", state, "done")
    # #698 r3: only the secret part is a literal. A shares its user name with B (another
    # host, an allow-listed example, no value) and with an ordinary sentence.
    user = "probe578"
    other = "postgresql://" + user + ":" + "changeme@db.invalid/app"
    sentence = "the " + user + " role owns the schema"
    rows, state = deferred_cli([call("call_1"), call("call_2"), item("exec-a"),
                                output("call_1", "row " + CANARY), output("call_2", [other, sentence])],
                               "row " + CANARY)
    by_call = {r["payload"]["call_id"]: r for r in rows if r["payload"]["type"].endswith("_output")}
    texts = [part["text"] for part in by_call["call_2"]["payload"]["output"]]
    case("r3: B unchanged", texts, [other, sentence])
    case("r3: A password gone", CANARY in json.dumps(by_call["call_1"]), False)
    case("r3: state", state, "done")
    sentence_row = {"type": "response_item", "payload": {"type": "message", "content": [{"text": sentence}]}}
    rows, state = deferred_cli([call("call_1"), item("exec-a"), sentence_row, output("call_1", "row " + CANARY)],
                               "row " + CANARY)
    case("r3: sentence elsewhere unchanged", any(sentence in json.dumps(r) for r in rows), True)
    case("r3: literals are secret parts only", cvs.matched_values(
        HOME, ["row " + CANARY], scan_rules_for("row " + CANARY)).values, {CANARY.split(":")[2].split("@")[0]})
    low = cvs.matched_values(HOME, ["API_TOKEN=" + "a" * 20], scan_rules_for("API_TOKEN=" + "a" * 20))
    case("r3: low-entropy span is no literal", (low.values, low.short), (set(), {"a" * 20}))
    # Review: every marker variant is a mark (a JWT is written as a JWT marker).
    jwt = "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiJwcm9iZSJ9." + "Qw7Er9Ty2Ui4Op6As8Df1Gh3Jk5"
    if scan_rules_for("jwt " + jwt):
        rows, state = deferred_cli([call("call_1"), call("call_2"), item("exec-a"),
                                    output("call_1", "jwt " + jwt), output("call_2", "copy " + jwt)], "jwt " + jwt)
        case("jwt: bare copy gone", any(jwt in json.dumps(r) for r in rows), False)
        case("jwt: state", state, "done")
    else:
        case("jwt fixture is detected", False, True)
    # #698 r4: a secret under the literal floor (10, the marker length: an in-place
    # rewrite cannot grow a row) is redacted by rule but never confirmed.
    def labelled(v):
        return "postgresql://probe578:" + v + "@127.0.0.1/db"

    for size, first, second, want in (
            (7, "labelled", "bare", "failed"), (7, "bare", "labelled", "failed"),
            (7, "labelled", "labelled", "failed"), (7, "bare", "bare", "failed"),
            (8, "labelled", "bare", "failed"), (8, "bare", "labelled", "failed"),
            (10, "labelled", "bare", "done"), (10, "bare", "labelled", "done")):
        v = "Zq8xK2m" + "W" * (size - 7)
        text = {"labelled": labelled(v), "bare": "bare " + v}
        target = labelled(v)
        rows, state = deferred_cli([call("call_1"), call("call_2"), item("exec-a"),
                                    output("call_1", text[first]), output("call_2", text[second])], target)
        name = f"{size}-char {first}+{second}"
        case(f"{name}: state", state, want)
        if want == "done":
            case(f"{name}: value gone", any(v in json.dumps(r) for r in rows), False)
    # A 12-char value with only 2 distinct characters fails the floor too: never confirmed,
    # in two candidates or in two parts of one row, both orders.
    v = "ab" * 6
    text = {"labelled": labelled(v), "bare": "bare " + v}
    for first, second in (("labelled", "bare"), ("bare", "labelled")):
        rows, state = deferred_cli([call("call_1"), call("call_2"), item("exec-a"),
                                    output("call_1", text[first]), output("call_2", text[second])], labelled(v))
        case(f"12-char/2-distinct {first}+{second}: state", state, "failed")
        rows, state = deferred_cli([call("call_1"), item("exec-a"),
                                    output("call_1", [text[first], text[second]])], labelled(v))
        case(f"12-char/2-distinct one row {first}+{second}: state", state, "failed")
    # Review: a value equal to a structural field is never replaced: rows keep their type.
    structural = "API_TOKEN=" + "custom_tool_call_output"
    rows, state = deferred_cli([call("call_1"), item("exec-a"), output("call_1", structural)], structural)
    case("structural value: row types intact",
         sum(r["payload"]["type"] == "custom_tool_call_output" for r in rows), 1)
    case("structural value: not confirmed", state, "failed")
    # Copies outside the candidate rows still get the whole-transcript pass (automated review).
    echo = {"type": "response_item", "payload": {"type": "message", "content": [{"text": "saw " + CANARY}]}}
    rows, state = deferred_cli([call("call_1"), item("exec-a", text=CANARY), echo, output("call_1", target)],
                               target)
    case("copy in item_completed and an echo: redacted", any(CANARY in json.dumps(r) for r in rows), False)
    case("copy in item_completed and an echo: state", state, "done")


def echo_row(text):
    return {"type": "response_item", "payload": {"type": "message", "content": [{"text": text}]}}


def point(name, cases):
    """Record one #716 point's controls and print its k/n (names and states only)."""
    passed = 0
    for label, got, want in cases:
        case(f"#716 {name}: {label}", got, want)
        passed += got == want
    print(f"#716 {name}: {passed}/{len(cases)}")


def check_716_rewrite_without_span():
    """(3): a rule that changes a text but yields no secret span never confirms."""
    probe = "probe" + "716" + "Xy"
    markless = ["s~" + probe + "~gone~g"] * 2  # rewrites without a redaction marker
    rows, state = deferred_cli([call("call_1"), item("exec-a"), output("call_1", "row " + probe),
                                echo_row("saw " + probe)], "row " + probe, markless)
    positive = [("markless rewrite: state", state, "failed")]
    v = "Qw7Er9Ty" + "2Ui4Op6As8Df1Gh3"
    text = json.dumps({"API_" + "TOKEN": v})
    rows, state = deferred_cli([call("call_1"), item("exec-a"), output("call_1", text),
                                echo_row("saw " + v)], text)
    negative = [("json-key form + bare copy: state", state, "done"),
                ("json-key form + bare copy: value gone", any(v in json.dumps(r) for r in rows), False)]
    point("(3)", positive + negative)


def check_716_unencodable_span():
    """(1): a span holding a lone surrogate is skipped; the other spans still go."""
    good = "Qw7Er9Ty" + "2Ui4Op6As8Df1Gh3"
    labelled = "API_" + "TOKEN=" + good
    bad = "postgresql://probe716:" + "Zq8x\ud800K2mWv9TfLp3R" + "@127.0.0.1/db"
    cases = []
    for name, extra, want in (("surrogate in a span", bad, "failed"),
                              ("surrogate outside any span", "note \ud800 here", "done")):
        rows, state = deferred_cli([call("call_1"), item("exec-a"), output("call_1", [extra, labelled]),
                                    echo_row("saw " + good)], labelled)
        cases += [(f"{name}: state", state, want),
                  (f"{name}: good value gone", any(good in json.dumps(r) for r in rows), False)]
    point("(1)", cases)


def check_716_structural_containment():
    """(2): a value inside (or around) a structural value is never replaced."""
    row_type = "custom_tool_call_output"
    cases = []
    for name, value, want in (("inside the row type", row_type[1:17], "failed"),
                              ("around the row type", "Zq8" + row_type + "x", "failed"),
                              ("unrelated value", "Qw7Er9Ty" + "2Ui4Op6As8Df1Gh3", "done")):
        labelled = "API_" + "TOKEN=" + value
        rows, state = deferred_cli([call("call_1"), item("exec-a"), output("call_1", labelled)], labelled)
        types = [r["payload"]["type"] for r in rows]
        cases += [(f"{name}: row types intact", types, ["custom_tool_call", "item_completed", row_type]),
                  (f"{name}: state", state, want)]
        if value != row_type[1:17]:
            cases.append((f"{name}: value gone", any(value in json.dumps(r) for r in rows), False))
    # A short structural value inside a secret keeps the pass failed, but the bare copy
    # of the secret is still replaced (security review of the (2) head).
    value = "Qw7Er9Ty" + "2Ui4Op6As8Df1Gh3"
    labelled = "API_" + "TOKEN=" + value
    short_id = {"type": "response_item", "payload": {"type": "message", "id": "1", "content": []}}
    rows, state = deferred_cli([call("call_1"), item("exec-a"), short_id, output("call_1", labelled),
                                echo_row("saw " + value)], labelled)
    cases += [("short structural id inside the value: state", state, "failed"),
              ("short structural id inside the value: bare copy gone",
               any(value in json.dumps(r) for r in rows), False),
              ("short structural id inside the value: id kept",
               [r["payload"].get("id") for r in rows if r["payload"]["type"] == "message"], ["1", None])]
    point("(2)", cases)


def check_716_planted_structure():
    """(4): an "id" inside tool content is no structural value; an envelope id still is."""
    value = "Qw7Er9Ty" + "2Ui4Op6As8Df1Gh3"
    labelled = "API_" + "TOKEN=" + value
    planted = {"type": "event_msg", "payload": {"type": "mcp_tool_call_end", "call_id": "call_9",
                                                "result": {"Ok": {"structuredContent": {"id": value}}}}}
    rows, state = deferred_cli([call("call_1"), item("exec-a"), planted, output("call_1", labelled)], labelled)
    cases = [("planted content id: state", state, "done"),
             ("planted content id: value gone", any(value in json.dumps(r) for r in rows), False)]
    for key in ("arguments", "input", "content_items", "tools", "_meta"):
        row = {"type": "response_item", "payload": {"type": "function_call", "call_id": "call_8",
                                                    key: [{"id": value, "name": value, "type": value}]}}
        rows, state = deferred_cli([call("call_1"), item("exec-a"), row, output("call_1", labelled)], labelled)
        cases += [(f"planted under {key}: state", state, "done"),
                  (f"planted under {key}: value gone", any(value in json.dumps(r) for r in rows), False)]
    envelope = {"type": "response_item", "payload": {"type": "message", "id": value, "content": []}}
    rows, state = deferred_cli([call("call_1"), item("exec-a"), envelope, output("call_1", labelled)], labelled)
    cases += [("envelope id: state", state, "failed"),
              ("envelope id: kept", [r["payload"].get("id") for r in rows if r["payload"]["type"] == "message"]
               == [value], True)]
    # Nested transcript structure outside tool content stays protected (security review).
    policy = "danger-" + "full-access"
    labelled = "API_" + "TOKEN=" + policy
    context = {"type": "turn_context", "payload": {"sandbox_policy": {"type": policy}}}
    rows, state = deferred_cli([context, call("call_1"), item("exec-a"), output("call_1", labelled)], labelled)
    cases += [("nested policy type: state", state, "failed"),
              ("nested policy type: kept", rows[0]["payload"]["sandbox_policy"]["type"] == policy, True)]
    point("(4)", cases)


def check_716_trailing_punctuation():
    """(5): a span ending in punctuation also yields its trimmed form."""
    cases = []
    value = "Qw7Er9Ty" + "2Ui4Op6As8Df1Gh3"
    for name, end, want in (("period-terminated", ".", "done"), ("ends in !", "!", "done"),
                            ("ends in ?", "?", "done"), ("ends in :", ":", "done"),
                            ("no punctuation", "", "done")):
        labelled = "API_" + "TOKEN=" + value + end
        rows, state = deferred_cli([call("call_1"), item("exec-a"), output("call_1", labelled),
                                    echo_row("saw " + value + " here")], labelled)
        cases += [(f"{name}: state", state, want),
                  (f"{name}: bare copy gone", any(value in json.dumps(r) for r in rows), False)]
    short = "Zq8xK2mW"  # under the literal floor once the dots are trimmed
    labelled = "API_" + "TOKEN=" + short + "." * 8
    rows, state = deferred_cli([call("call_1"), item("exec-a"), output("call_1", labelled)], labelled)
    cases.append(("trimmed under the floor: state", state, "failed"))
    point("(5)", cases)


def main():
    checks_716 = [check_716_rewrite_without_span, check_716_unencodable_span,
                  check_716_structural_containment, check_716_planted_structure,
                  check_716_trailing_punctuation]
    tests = [check_resolution, check_plain_path_unchanged, check_deferred_redaction,
             check_allowlisted_example_on_another_candidate, *checks_716]
    if sys.argv[1:] == ["--716-only"]:
        tests = checks_716
    if sys.argv[1:] == ["--deferred-only"]:  # also runs against the hook before #578
        tests = [check_deferred_redaction]
    for test in tests:
        test()
    bad = [c for c in CASES if not c[1]]
    for name, _, got, want in bad:
        print(f"FAIL {name}: got {got!r}, want {want!r}")
    print(f"{len(CASES) - len(bad)}/{len(CASES)} cases")
    return 1 if bad else 0


def test_all():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
