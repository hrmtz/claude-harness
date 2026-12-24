"""Pull-only parent decisions and read-only verification of #604 startup turns."""

from collections import defaultdict
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess

from codex_deploy_host import UUID, executable, fingerprint
from codex_deploy_release import binary_digest, require


LIB = Path(__file__).resolve().parents[2] / "plugins/harness-formation/lib"
APPEND = 'mailbox_append "$1" "$2" "$3" "" 0 "$4"'
INSTRUCTIONS = {
    "announce": "Check every loaded thread. Close admission. Finish the turn, save and verify each "
                "handoff and job disposition, then reap the named stops. Keep exceptions paused. "
                "Confirm quiet only after all of these steps.",
    "reopen": "Restart each named stop with the same worker ID, original briefing plus handoff, "
              "in its original worktree. Use fresh Formation spawns. Keep tasks held. Confirm only "
              "after each startup gate passes and each named exception has been reviewed and proved.",
}


def mailbox(fleet, command, *args):
    env = dict(HOME=str(Path.home()), PATH=os.environ["PATH"], FORMATION_HOME=fleet)
    if os.environ.get("FORMATION_TEST_FIXTURE") == "1":
        env["FORMATION_TEST_FIXTURE"] = "1"
    script = ('source "$1/requests.sh"\nsource "$1/mailbox.sh"\nshift\n'
              'formation_route_lock\nformation_route_ready "*"\n' + command)
    return subprocess.check_output(["/bin/bash", "-euo", "pipefail", "-c", script, "deploy",
                                    LIB, *args], env=env, stderr=subprocess.DEVNULL, timeout=30)


def subject(row):
    return f"{row['worker']}@{row['pane']}/{row['thread']}"


def roster_digest(state):
    # Bind every parent to the entire inventory, including other parents and process identities.
    return fingerprint([state["id"], state["host"], state["repo"], state["commit"],
                        state["before"], state["exceptions"], state.get("carry"),
                        state.get("carried"), state.get("retired")])


def switch_hold(state, run, *, record=False):
    sender = "deploy-" + state["id"][:16]
    body = f"[HOLD] #528 switch stopped before move. Stay paused. run={run} roster={roster_digest(state)}"
    for fleet, parent in sorted({(r["fleet"], r["parent"]) for r in state["before"]}):
        msg = "deploy-" + fingerprint([state["id"], "hold", fleet, parent])[:24]
        if record:
            mailbox(fleet, APPEND, sender, parent, body, msg)
        else:
            found = mailbox(fleet, """[[ -f "$MAILBOX_LOG" ]] || exit 0
                jq -n --rawfile log "$MAILBOX_LOG" --arg sender "$1" \
                --arg parent "$2" --arg body "$3" --arg msg "$4" "$MAILBOX_ROWS_JQ"'
                [mailbox_rows | select(.from == $sender and .msg_id == $msg)]
                | length == 1 and (.[0] | .to == $parent and .body == $body)'""",
                sender, parent, body, msg)
            require(found.strip() == b"true", "carry-hold-unverified")


def ask(state, phase, *, create=False, retry=False):
    groups = defaultdict(list)
    for row in state["before"]:
        action = "except" if row in state["exceptions"] else "stop"
        if phase == "announce" and row["thread"] in state.get("carried", ()):
            action = "stopped"
        reason = state.get("retired", {}).get(row["thread"])
        item = f"retire={subject(row)} reason={reason}" if reason else f"{action}={subject(row)}"
        groups[row["fleet"], row["parent"]].append(item)
    sender = "deploy-" + state["id"][:16]
    approvals = state.setdefault("requests", {})
    require(groups or not (approvals or state.get("carry")), "approval-roster-empty")
    instruction = INSTRUCTIONS[phase]
    if state.get("carry"):
        if phase == "announce":
            instruction += " Reap only stop= entries. Verify handoffs for stopped= and retire= entries."
        instruction += " Confirm each retire= reason and leave those workers stopped."
    confirmed = 0
    digest = roster_digest(state)
    for (fleet, parent), subjects in groups.items():
        binding = fingerprint([digest, phase, fleet, parent, subjects])
        entry = approvals.setdefault(binding, {"attempt": 0})
        if retry and entry.get("status") == "declined":
            entry["attempt"] += 1
            entry.pop("request", None)
        msg = "deploy-" + fingerprint([binding, entry["attempt"]])[:24]
        answer = f"{phase}-{msg[7:]}"
        question = (f"#528 {phase} owner={state['owner']} commit={state['commit']} at={state['at']} "
                    f"{' '.join(subjects)} {instruction} "
                    f"If agreed, run formation resolve REQUEST_ID {answer}")
        if "request" not in entry:
            require(create, "approval-not-requested")
            result = mailbox(fleet, 'if is_credential_like "$3"; then exit 3; fi\n'
                             'request_create "$1" "$2" "$3" RUNNING "$4"',
                             sender, parent, question, msg)
            request = json.loads(result)["request_id"]
            require(re.fullmatch("req-[a-f0-9]{32}", request), "invalid-request")
            mailbox(fleet, APPEND, sender, parent,
                    f"[ASK request_id={request}] " + question.replace("REQUEST_ID", request), msg)
            entry["request"] = request
        request = entry["request"]
        current = mailbox(fleet, 'request_current_one "$1" --existing', request)
        require(current.strip(), "request-missing")
        event = json.loads(current)
        expected = dict(request_id=request, msg_id=msg, parent_id=parent,
                        worker_id=sender, question=question, next_state="RUNNING")
        require(all(event.get(key) == value for key, value in expected.items()), "request-mismatch")
        accepted = (event["closed"] is True and event["event"] == "resolve"
                    and event.get("actor") == parent and event.get("summary") == answer)
        entry["status"] = "confirmed" if accepted else "declined" if event["closed"] else "pending"
        confirmed += int(accepted)
        print(f"{phase} parent={parent} request={request} status={entry['status']}")
    print(f"{phase} parents={confirmed}/{len(groups)}")
    return confirmed == len(groups)


def paired(row, since, nonce=None):
    """Only inspect a completed challenge. Never emit transcript or model text."""
    import codex_gate as gate

    with Path(row["path"]).open("rb") as stream:
        meta = json.loads(stream.readline(1024 * 1024))
        if (meta["type"] != "session_meta" or meta["payload"]["id"] != row["thread"]
                or meta["payload"]["source"] != "cli"):
            return False
        if nonce:
            # A named long-running exception may already have a very large log.
            tail = os.fstat(stream.fileno()).st_size - 8 * 1024 * 1024
            if tail > stream.tell():
                stream.seek(tail - 1)
                stream.readline(8 * 1024 * 1024 + 1)
        elif not row["has_briefing"]:
            return False
        first = True
        attempt = None
        turn = []
        limit = stream.tell() + 8 * 1024 * 1024
        while stream.tell() < limit:
            raw = stream.readline(limit - stream.tell())
            if not raw.endswith(b"\n"):
                break
            event = json.loads(raw)
            payload = event["payload"]
            kind = payload.get("type") if event["type"] == "event_msg" else None
            if kind == "task_started":
                turn, attempt = [], None
            turn.append(event)
            if kind == "item_completed" and payload["item"]["type"] == "UserMessage":
                content = payload["item"]["content"]
                text = content[0].get("text", "") if len(content) == 1 else ""
                found = re.match(r"Formation hook check (" + UUID + r")\.", text)
                if nonce and text != gate.prompt(nonce):
                    continue
                if not found or text != gate.prompt(found[1]):
                    return False
                if first and not nonce and found[1] != row["spawn"]:
                    return False
                timestamp = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
                if timestamp.tzinfo is None or timestamp.timestamp() < since:
                    return False
                first, attempt = False, found[1]
            if kind == "task_complete" and attempt:
                # A failed first turn can be followed by a parent's 'formation gate' retry.
                if gate.proof(turn, row["thread"], attempt) == "pass":
                    return True
                if nonce:
                    return False
        return False


def verify(rows, since, expected_digest, challenges=None):
    passed = 0
    for row in rows:
        nonce = challenges[row["thread"]] if challenges is not None else None
        digest = "unknown"
        try:
            digest = binary_digest(executable(row))
            ok = digest == expected_digest and paired(row, since, nonce)
        except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError, subprocess.SubprocessError):
            ok = False
        print(f"worker={row['worker']} thread={row['thread']} native_sha256={digest} "
              f"pair={'pass' if ok else 'unverified'}")
        passed += ok
    return passed
