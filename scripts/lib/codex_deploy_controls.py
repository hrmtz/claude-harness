"""Parent-only authorization and fresh controls for already running Codex threads."""

from collections import defaultdict
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

import codex_cache_safe as cache
from codex_deploy_host import fingerprint
from codex_deploy_release import require


LIB = Path(__file__).resolve().parents[2] / "plugins/harness-formation/lib"
INSTRUCTIONS = {
    "baseline": "Confirm all loaded threads and active generations, at a turn boundary. Allow one queued DENY/ALLOW per thread.",
    "pause": "Confirm all listed workers and background tasks paused. Hold work and new launches until explicit release.",
    "repair": "Keep paused. Account for departures. Review /hooks in each current thread and trust only verified changes. Confirm complete coverage and allow the queued wake and DENY/ALLOW.",
}


def mailbox(fleet, command, *args):
    env = dict(HOME=str(cache.HOME), PATH=os.environ["PATH"], FORMATION_HOME=fleet)
    if os.environ.get("FORMATION_TEST_FIXTURE") == "1":
        env["FORMATION_TEST_FIXTURE"] = "1"
    script = ('source "$1/requests.sh"\nsource "$1/mailbox.sh"\nshift\n'
              'formation_route_lock\nformation_route_ready "*"\n' + command)
    return subprocess.check_output(["/bin/bash", "-euo", "pipefail", "-c", script, "deploy",
                                    LIB, *args], env=env, stderr=subprocess.DEVNULL, timeout=30)


def subject(row):
    return f"{row['worker']}@{row['pane']}/{row['thread']}"


def ask(state, phase, rows, *, create=False, retry=False):
    groups = defaultdict(list)
    generations = state["published" if phase == "repair" else "generations"]
    for row in rows:
        versions = ",".join(f"{name}={version}" for name, version in sorted(generations[row["home"]].items()))
        groups[row["fleet"], row["parent"]].append(f"live={subject(row)} {versions}")
    if phase == "repair":
        for old in state["before"]:
            if old not in rows:
                groups[old["fleet"], old["parent"]].append("departed=" + subject(old))
    sender = "deploy-" + state["id"][:16]
    approvals = state.setdefault("requests", {})
    confirmed = 0
    for (fleet, parent), subjects in groups.items():
        binding = fingerprint([state["id"], state["commit"], phase, fleet, parent, rows])
        entry = approvals.setdefault(binding, {"attempt": 0})
        failed = any(history and history[-1]["result"] not in ("pass", "waiting")
                     for history in state.get(phase, {}).values())
        if retry and (entry.get("status") == "declined" or
                      (entry.get("status") == "confirmed" and failed and state.get("retry") != phase)):
            entry["attempt"] += 1
            entry.pop("request", None)
        msg = "deploy-" + fingerprint([binding, entry["attempt"]])[:24]
        answer = f"{phase}-{msg[7:]}"
        question = (f"#528 {phase} owner=fm-orch commit={state['commit']} "
                    f"{' '.join(subjects)} {INSTRUCTIONS[phase]} "
                    f"If agreed, run formation resolve REQUEST_ID {answer}")
        if "request" not in entry:
            require(create, "approval-not-requested")
            result = mailbox(fleet, 'if is_credential_like "$3"; then exit 3; fi\n'
                             'request_create "$1" "$2" "$3" RUNNING "$4"',
                             sender, parent, question, msg)
            request = json.loads(result)["request_id"]
            require(re.fullmatch("req-[a-f0-9]{32}", request), "invalid-request")
            mailbox(fleet, 'mailbox_append "$1" "$2" "$3" "" 0 "$4"', sender, parent,
                    f"[ASK request_id={request}] " + question.replace("REQUEST_ID", request), msg)
            entry["request"] = request
        request = entry["request"]
        event = json.loads(mailbox(fleet, 'request_current_one "$1" --existing', request))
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


def cursor(stream, thread):
    meta = json.loads(stream.readline(1024 * 1024))
    require(meta["type"] == "session_meta" and meta["payload"]["id"] == thread and
            meta["payload"]["source"] == "cli", "wrong-rollout")
    info = os.fstat(stream.fileno())
    return [info.st_dev, info.st_ino, info.st_size]


def observe(gate, row, probe):
    with Path(row["path"]).open("rb") as stream:
        device, inode, offset = probe["cursor"]
        dev, ino, size = cursor(stream, row["thread"])
        require((dev, ino) == (device, inode) and size >= offset, "rollout-changed")
        stream.seek(offset)
        data = stream.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        return "oversize"
    if data.endswith(b"\n"):
        return gate.proof(map(json.loads, data.splitlines()), row["thread"], probe["nonce"])
    return None


def prove(state, phase, rows, save, retry=False):
    # Use exactly the startup gate's challenge and verifier. Its CLI retry
    # releases a held briefing, so it cannot be used on working threads.
    import codex_gate as gate
    attempts = state.setdefault(phase, {})
    pending = []
    for row in rows:
        history = attempts.setdefault(fingerprint(row), [])
        if not history or (retry and history[-1]["result"] not in ("pass", "waiting")):
            with Path(row["path"]).open("rb") as stream:
                position = cursor(stream, row["thread"])
            probe = dict(cursor=position, nonce=str(uuid.uuid4()), deadline=time.time() + 60,
                         result="waiting")
            history.append(probe)
            save()  # An interrupted queue call has an uncertain outcome. Never replay it.
            try:
                gate.queue(dict(home=row["home"], launcher=cache.native_binary()),
                           row["thread"], gate.prompt(probe["nonce"]))
            except (OSError, subprocess.SubprocessError):
                probe["result"] = "queue-unconfirmed"
                save()
        if history[-1]["result"] == "waiting":
            pending.append((row, history[-1]))
    while pending:
        for row, probe in pending.copy():
            result = "timeout" if time.time() >= probe["deadline"] else observe(gate, row, probe)
            if time.time() >= probe["deadline"]:
                result = "timeout"
            if result:
                probe["result"] = result
                pending.remove((row, probe))
                save()
        if pending:
            time.sleep(.4)


def counts(state, phase, rows):
    passed = failed = retries = first_failed = 0
    for row in rows:
        history = state.get(phase, {}).get(fingerprint(row), [])
        if history:
            passed += history[-1]["result"] == "pass"
            failed += history[-1]["result"] not in ("waiting", "pass")
            retries += len(history) - 1
            first_failed += history[0]["result"] not in ("waiting", "pass")
    print(f"{phase} passed={passed}/{len(rows)} failed={failed} unknown={len(rows)-passed-failed} "
          f"first_failed={first_failed} retries={retries}")
    return passed
