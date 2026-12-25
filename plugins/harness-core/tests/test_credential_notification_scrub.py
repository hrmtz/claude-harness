"""Claude Code 2.1.352 task delivery shapes (#539). No CLI, account or real keys."""
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
SCRIPT = "credential_notification_scrub.py"
VALUE = "aB2" * 12  # synthetic, like test_scrub_deferred.py
TEXT = "SERVICE_" + "TOKEN=" + VALUE
STATE = Path(".claude/state/credential_scrub")


def notification(text, busy=False):
    prompt = ("<task-notification>\n<task-id>t</task-id>\n<tool-use-id>launch</tool-use-id>\n"
              f"<event>{text}</event>\n</task-notification>")
    wrapped = f"<system-reminder>\nTask update\n{prompt}\n</system-reminder>"
    yield {"type": "queue-operation", "operation": "enqueue", "content": prompt}
    if busy:
        yield {"type": "queue-operation", "operation": "remove", "content": prompt}
        yield {"type": "attachment", "attachment": {"prompt": prompt},
               "rendered": [{"content": wrapped}], "renderedInHumanTurn": [{"content": wrapped}]}
    else:
        yield {"type": "user", "message": {"role": "user", "content": prompt}}
    yield {"type": "api-request-blob", "message": {"role": "user", "content": [
        {"type": "text", "text": wrapped}]}}


def lines(rows):
    return "".join(json.dumps(row) + "\n" for row in rows)


def install_manifest(home, value, algorithm="sha256-hmac"):
    state = home / STATE
    (state / "manifest").mkdir(parents=True)
    salt = bytes(range(32))
    (state / "salt.bin").write_bytes(salt)
    (state / "manifest/test.scrub.json").write_text(json.dumps({
        "format_version": 1, "algorithm": algorithm,
        "entries": [{"key": "TEST_KEY", "byte_length": len(value),
                     "hmac": hmac.new(salt, value.encode(), hashlib.sha256).hexdigest()}]}))


@pytest.fixture
def session(tmp_path):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    # Exercise both real detectors and writers without detached incident reporting.
    for name in (SCRIPT, "credential_scrub.sh", "credential_scrub.py", "credential_value_scrub.sh",
                 "credential_value_scrub.py", "credential_patterns.sh", "lib.sh", "hook_compat.py"):
        shutil.copyfile(HOOKS / name, hooks / name)
    path = tmp_path / "session.jsonl"
    path.touch()

    def run(event="Stop", *, host="claude", raw=False, **fields):
        payload = dict(session_id="session", transcript_path=str(path), hook_event_name=event)
        payload.update(fields)
        result = subprocess.run([sys.executable, hooks / SCRIPT], input=json.dumps(payload),
                                env={"HOME": str(tmp_path), "PATH": os.environ["PATH"], "HARNESS_CHASSIS": host},
                                text=True, capture_output=True, timeout=30, check=True)
        assert not result.stderr and VALUE not in result.stdout
        return result.stdout if raw else json.loads(result.stdout or "{}")

    return path, run


@pytest.fixture
def hash_reply(session, tmp_path):
    # Observe the real detector's private reply without changing the adapter input.
    hook = tmp_path / "hooks/credential_scrub.sh"
    hook.rename(str(hook) + ".real")
    hook.write_text('set -o pipefail\nbash "$0.real" | tee "$HOME/hash.reply"\n')
    return tmp_path / "hash.reply"


def test_registration():
    groups = json.loads((HOOKS / "hooks.json").read_text())["hooks"]
    assert [(event, block.get("matcher")) for event, blocks in groups.items()
            for block in blocks for hook in block["hooks"] if SCRIPT in hook["command"]] == [
                ('Stop', None), ('SessionEnd', None), ('PostToolUse', 'Read'), ('SessionStart', None)]


@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize("text", [TEXT, VALUE, "build complete"])
def test_all_copies(session, tmp_path, busy, text):
    path, run = session
    if text == VALUE:  # manifest only, no assignment label
        install_manifest(tmp_path, VALUE)
    original = lines(notification(text, busy))
    path.write_text(original)
    before = path.stat()
    output = run()
    after = path.read_text()
    if VALUE in text:
        assert checked_to(tmp_path, path) == path.stat().st_size  # every row checked
    else:
        assert not tail_marker(tmp_path, path).exists()  # nothing redacted: no recheck
    assert (before.st_ino, before.st_size) == (path.stat().st_ino, path.stat().st_size)
    if VALUE in text:
        assert set(output) == {"systemMessage"}
        assert VALUE not in after and after.count("<REDACTED>") == (6 if busy else 3)
        assert list(map(json.loads, after.splitlines())) == list(notification(text.replace(VALUE, "<REDACTED>"), busy))
    else:
        assert "no salt" in output["systemMessage"]
        assert after == original and path.stat().st_mtime_ns == before.st_mtime_ns
    assert not run("SessionEnd")
    assert path.read_text() == after
    assert all(VALUE not in f.read_text() for f in (tmp_path / STATE / "notifications").iterdir())


def test_detectors_are_independent_and_retry(session, tmp_path):
    path, run = session
    known = "qA8" * 12
    install_manifest(tmp_path, known)
    original = lines(notification(TEXT + "\n" + known))
    script = tmp_path / "hooks/credential_value_scrub.sh"
    moved = script.rename(script.with_suffix(".disabled"))
    path.write_text(original)
    message = run()["systemMessage"]
    assert "failed" in message and known not in message
    assert known not in path.read_text() and VALUE in path.read_text()
    moved.rename(script)
    assert "systemMessage" in run() and VALUE not in path.read_text()
    with path.open("a") as stream:
        stream.write(original)
    assert "systemMessage" in run()
    assert known not in path.read_text() and VALUE not in path.read_text()
    assert path.read_text().count("<REDACTED>") == 12


def test_skipped_scan_warns_once_per_new_batch(session, tmp_path):
    path, run = session
    install_manifest(tmp_path, VALUE, algorithm="blake3-keyed")
    (tmp_path / "hooks/blake3.py").write_text("raise ImportError\n")
    original = lines(notification("build complete"))
    path.write_text(original)
    assert "Scan SKIPPED" in run()["systemMessage"]
    assert not run() and not run("SessionEnd")
    assert path.read_text() == original
    with path.open("a") as writer:
        writer.write(original)
    assert "Scan SKIPPED" in run()["systemMessage"]
    assert not run()


def ordinary_hash_hook(tmp_path, path, **extra_env):
    payload = dict(session_id="session", transcript_path=str(path), hook_event_name="PostToolUse",
                   tool_name="Bash", tool_response={"stdout": "build complete"})
    env = dict(HOME=str(tmp_path), PATH=os.environ["PATH"], HARNESS_CHASSIS="claude", **extra_env)
    result = subprocess.run(["bash", tmp_path / "hooks/credential_scrub.sh"], input=json.dumps(payload),
                            env=env, text=True, capture_output=True, timeout=30, check=True)
    assert not result.stderr
    return result.stdout


def test_skip_status_stays_private_to_the_swept_transcript(session, tmp_path):
    path, _ = session
    install_manifest(tmp_path, VALUE, algorithm="blake3-keyed")
    (tmp_path / "hooks/blake3.py").write_text("raise ImportError\n")
    other = str(tmp_path / "another.jsonl")
    output = json.loads(ordinary_hash_hook(tmp_path, path, HARNESS_NOTIFICATION_SWEEP=other))
    assert set(output) == {"hookSpecificOutput"}
    assert "Scan SKIPPED" in output["hookSpecificOutput"]["additionalContext"]


def test_empty_paths_do_not_enable_private_status(session, tmp_path):
    first = ordinary_hash_hook(tmp_path, "", HARNESS_NOTIFICATION_SWEEP="")
    assert "no salt" in first and set(json.loads(first)) == {"hookSpecificOutput"}
    assert ordinary_hash_hook(tmp_path, "", HARNESS_NOTIFICATION_SWEEP="") == ""


@pytest.mark.parametrize("reason", ["no salt", "no manifests"])
def test_missing_registry_reports_every_skip_but_warns_once(session, tmp_path, hash_reply, reason):
    path, run = session
    state = tmp_path / STATE
    if reason == "no manifests":
        (state / "manifest").mkdir(parents=True)
        (state / "salt.bin").write_bytes(os.urandom(32))
    original = ""
    for index, event in enumerate(("Stop", "SessionEnd")):
        batch = lines([next(notification(f"build complete {index}"))])
        with path.open("a") as writer:
            writer.write(batch)
        original += batch
        public = run(event, raw=True)
        private = json.loads(hash_reply.read_bytes())
        assert private["scanSkipped"] is True
        message = private["hookSpecificOutput"]["additionalContext"]
        if index == 0:
            assert reason in message and json.loads(public) == {"systemMessage": message}
            assert ordinary_hash_hook(tmp_path, path) == ""
        else:
            assert message == public == ""
        cursor, = (state / "notifications").glob("[0-9a-f]" * 64)
        assert int(cursor.read_bytes().split()[1]) == path.stat().st_size
        assert path.read_text() == original
    log = tmp_path / ".claude/state/hook_logs/hooks.log"
    assert log.read_text().count(f"{reason}, hash scan did not run") == 3
    assert (state / "incidents.log").read_text().count(reason) == 1


@pytest.mark.parametrize("text", [VALUE, TEXT])
def test_match_keeps_retry_even_if_other_detector_skips(session, tmp_path, hash_reply, text):
    path, run = session
    clean = lines(notification("build complete"))
    path.write_text(clean)
    if text == VALUE:
        install_manifest(tmp_path, VALUE)
        assert run(raw=True) == ""
    else:
        assert "no salt" in run()["systemMessage"]
    assert path.read_text() == clean
    start = path.stat().st_size
    with path.open("a") as writer:
        writer.write(lines([next(notification(text))]))
    assert run()["systemMessage"].strip()
    reply = json.loads(hash_reply.read_bytes())
    if text == VALUE:
        assert "scanSkipped" not in reply
    else:
        assert reply["scanSkipped"] is True
    assert VALUE not in path.read_text() and "<REDACTED>" in path.read_text()
    cursor, = (tmp_path / STATE / "notifications").glob("[0-9a-f]" * 64)
    assert int(cursor.read_bytes().split()[1]) == start
    assert run("SessionEnd", raw=True) == ""
    assert int(cursor.read_bytes().split()[1]) == path.stat().st_size


@pytest.mark.parametrize("text", [TEXT, VALUE])
def test_complete_event_before_partial_tail(session, tmp_path, text):
    path, run = session
    if text == VALUE:
        install_manifest(tmp_path, VALUE)
    record = lines([next(notification(text))])
    cut = record.index(VALUE) + (22 if text == TEXT else len(VALUE))
    with path.open("a") as writer:
        writer.write(record + record[:cut])
        writer.flush()
        # The manifest writer converts its path to a Path before rewriting.
        sweep = {"transcript_path": f"{path.parent}/./{path.name}"}
        assert "systemMessage" in run(**sweep)
        first, tail = path.read_text().split("\n")
        assert VALUE not in first and "<REDACTED>" in first
        assert tail == record[:cut]
        assert not run(**sweep)
        cursor, = (tmp_path / STATE / "notifications").glob("[0-9a-f]" * 64)
        assert int(cursor.read_bytes().split()[1]) == len(record)
        writer.write(record[cut:])
        writer.flush()
        assert "systemMessage" in run("SessionEnd", **sweep)
    expected = next(notification(text.replace(VALUE, "<REDACTED>")))
    assert list(map(json.loads, path.read_text().splitlines())) == [expected, expected]


def test_late_copies_and_partial_tail(session):
    path, run = session
    rows = list(notification(TEXT, busy=True))
    with path.open("a") as writer:
        for row in (rows[0], rows[2], rows[-1]):
            data = lines([row])
            cut = data.index(VALUE) + 18
            writer.write(data[:cut])
            writer.flush()
            assert not run()
            assert path.read_text().endswith(data[:cut])
            writer.write(data[cut:])
            writer.flush()
            assert "systemMessage" in run("SessionEnd")
            assert VALUE not in path.read_text()
            assert not run()
    assert path.read_text().count("<REDACTED>") == 5


def test_session_end_handles_an_isolated_user_row(session):
    path, run = session
    path.write_text(lines([list(notification(TEXT))[1]]).rstrip())
    assert "systemMessage" in run("SessionEnd")
    assert VALUE not in path.read_text()
    assert not run()


def test_ignore_unrelated_turns_and_other_hosts(session):
    path, run = session
    event = next(notification(TEXT))["content"]
    original = lines([{"type": "assistant", "message": {"content": event}},
                      {"type": "user", "message": {"content": "Explain " + event}},
                      {"type": "user", "message": {"content": [{"type": "tool_result", "content": event}]},
                       "toolUseResult": {"file": {"content": event}}},
                      {"type": "queue-operation", "content": "<task-notification>done</task-notification>"}])
    path.write_text(original)
    assert not run() and path.read_text() == original
    path.write_text(lines(notification(TEXT)))
    assert not run(host="codex") and VALUE in path.read_text()
    assert not run("UserPromptSubmit") and VALUE in path.read_text()
    assert "systemMessage" in run() and VALUE not in path.read_text()


def test_rotation_and_unavailable_cursor(session, tmp_path):
    path, run = session
    path.write_text(lines(notification("x" * 240)))
    assert "no salt" in run()["systemMessage"]
    assert not run()
    path.rename(tmp_path / "old")
    path.write_text(lines(notification(TEXT + " " * 300)))
    assert "systemMessage" in run() and VALUE not in path.read_text()
    cursor, = (tmp_path / STATE / "notifications").glob("[0-9a-f]" * 64)
    target = tmp_path / "unrelated"
    target.write_text("untouched")
    cursor.unlink()
    cursor.symlink_to(target)
    path.write_text(lines(notification(TEXT)))
    assert "systemMessage" in run() and VALUE not in path.read_text()
    assert target.read_text() == "untouched"


@pytest.mark.parametrize("name,text", [
    ("/work/session/tasks/t.output", TEXT), ("/work/session/tasks/t.output", "ordinary"),
    ("/work/session/t.output", TEXT), ("/work/different/tasks/t.output", TEXT),
    ("/work/session/tasks/t.output.txt", TEXT), ("/work/session/tasks/sub/t.output", TEXT),
    ("session/tasks/t.output", TEXT), ("/work/../session/tasks/t.output", TEXT)])
def test_deferred_read_only_for_this_sessions_task_output(session, tmp_path, name, text):
    path, run = session
    response = {"type": "text", "file": {"filePath": name, "content": text}}
    result = run("PostToolUse", tool_name="Read", tool_use_id="read-id",
                 tool_input={"file_path": name}, tool_response=response)
    row = {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "read-id", "content": text}]}, "toolUseResult": response}
    original = lines([row])
    path.write_text(original)
    if name == "/work/session/tasks/t.output" and text == TEXT:
        context = result["hookSpecificOutput"]
        assert context["hookEventName"] == "PostToolUse" and "background pass" in context["additionalContext"]
        state, = (tmp_path / STATE / "deferred").iterdir()
        deadline = time.monotonic() + 10
        while not state.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert state.read_text() == "done"
        assert VALUE not in path.read_text() and path.read_text().count("<REDACTED>") == 2
    else:
        assert not result and not run() and path.read_text() == original


def shorten_wait(tmp_path, seconds=1):
    # Keep CI fast; test_wait_fits_the_registered_timeout checks the real value.
    hook = tmp_path / "hooks" / SCRIPT
    hook.write_text(hook.read_text().replace("\nWAIT = 30 ", f"\nWAIT = {seconds} ", 1))
    assert f"WAIT = {seconds} " in hook.read_text()


def test_wait_fits_the_registered_timeout():
    groups = json.loads((HOOKS / "hooks.json").read_text())["hooks"]
    limits = {hook["timeout"] for event in ("Stop", "SessionEnd") for block in groups[event]
              for hook in block["hooks"] if SCRIPT in hook["command"]}
    source = (HOOKS / SCRIPT).read_text()
    assert "\nWAIT = 30 " in source and limits == {40}  # 10 s for start-up and the reply


def hook_env(tmp_path):
    return {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "HARNESS_CHASSIS": "claude"}


def start_hook(tmp_path, path, event="Stop"):
    payload = dict(session_id="session", transcript_path=str(path), hook_event_name=event)
    hook = subprocess.Popen([sys.executable, tmp_path / "hooks" / SCRIPT], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=hook_env(tmp_path),
                            start_new_session=True)
    hook.stdin.write(json.dumps(payload).encode())
    hook.stdin.close()
    return hook


def wait_clean(path, *values, limit=60):
    deadline = time.monotonic() + limit
    while any(value.encode() in path.read_bytes() for value in values):
        assert time.monotonic() < deadline, "background sweep did not finish"
        time.sleep(0.2)


def echo(text):
    return {"type": "assistant", "message": {"role": "assistant", "content": text}}


@pytest.mark.parametrize("sweeping", [True, False])
def test_interrupted_rewrite_keeps_the_trigger_for_the_next_sweep(session, monkeypatch, sweeping):
    # An interrupted rewrite must not remove the row that leads the next sweep to the
    # other copies (#593). The negative control writes rows in file order.
    path, run = session
    monkeypatch.syspath_prepend(str(HOOKS))
    import credential_value_scrub
    monkeypatch.setattr(credential_value_scrub, "NOTIFICATION_SWEEP", str(path) if sweeping else None)
    clean = json.dumps(echo("x" * 1000)) + "\n"
    path.write_text(lines(notification(TEXT)) + clean * 3000 + lines([echo(TEXT)]))
    size = path.stat().st_size
    calls = []

    def killed_after_first_chunk(data, count):
        calls.append(count)
        if len(calls) > 1:
            raise OSError("simulated kill")
        return data.replace(VALUE.encode(), b"<REDACTED>").split(b"\n")

    with pytest.raises(OSError, match="simulated kill"):
        credential_value_scrub.rewrite(path, killed_after_first_chunk, killed_after_first_chunk, "skip")
    assert path.read_text().count(VALUE) == (4 if sweeping else 1)
    run()
    assert path.read_text().count(VALUE) == (0 if sweeping else 1)
    assert path.stat().st_size == size and all(map(json.loads, path.read_text().splitlines()))


def redact(data, count):
    return data.replace(VALUE.encode(), b"<REDACTED>").split(b"\n")


def import_value_scrub(monkeypatch, path):
    monkeypatch.syspath_prepend(str(HOOKS))
    import credential_value_scrub
    monkeypatch.setattr(credential_value_scrub, "NOTIFICATION_SWEEP", str(path))
    return credential_value_scrub


@pytest.mark.parametrize("kill_after", range(6))
def test_every_kill_point_leaves_a_trigger_for_the_rest(session, monkeypatch, kill_after):
    # Rows that only quote a notification are not triggers and go in the first pass.
    path, run = session
    scrub = import_value_scrub(monkeypatch, path)
    quoted = echo(next(notification(TEXT))["content"])
    path.write_text(lines(notification(TEXT)) + lines([quoted, echo("x"), echo(TEXT)]))
    real, writes = os.pwrite, []

    def pwrite(fd, data, offset):
        if len(writes) == kill_after:
            raise OSError("simulated kill")
        writes.append(offset)
        return real(fd, data, offset)

    monkeypatch.setattr(scrub.os, "pwrite", pwrite)
    try:
        scrub.rewrite(path, redact, redact, "skip")
    except OSError:
        pass
    monkeypatch.setattr(scrub.os, "pwrite", real)
    assert len(writes) == min(kill_after, 5)
    run("SessionEnd")
    assert VALUE not in path.read_text() and path.read_text().count("<REDACTED>") == 5


def test_a_row_appended_while_triggers_are_written_is_scanned(session, monkeypatch):
    path, _ = session
    scrub = import_value_scrub(monkeypatch, path)
    path.write_text(lines([echo(TEXT)]) + lines(notification(TEXT)))
    real, appended = os.pwrite, []

    def pwrite(fd, data, offset):
        if b"task-notification" in data and not appended:
            with path.open("a") as writer:
                writer.write(lines([echo(TEXT)]))  # lands after the last scan of the tail
            appended.append(offset)
        return real(fd, data, offset)

    monkeypatch.setattr(scrub.os, "pwrite", pwrite)
    assert scrub.rewrite(path, redact, redact, "skip") == 5
    assert VALUE not in path.read_text() and all(map(json.loads, path.read_text().splitlines()))


def test_a_sweep_that_dies_is_reported_and_redone(session, tmp_path):
    path, run = session
    detector = tmp_path / "hooks/credential_value_scrub.sh"
    detector.rename(str(detector) + ".real")
    detector.write_text('kill -9 $PPID\n')  # the sweep dies before it saves the cursor
    path.write_text(lines(notification(TEXT)))
    assert run()["systemMessage"] == "Task output credential scan failed. Check the transcript."
    assert VALUE in path.read_text()
    Path(str(detector) + ".real").rename(detector)
    assert "systemMessage" in run() and VALUE not in path.read_text()


def test_a_late_sweep_that_dies_is_reported(session, tmp_path):
    path, run = session
    detector = tmp_path / "hooks/credential_value_scrub.sh"
    detector.rename(str(detector) + ".real")
    detector.write_text('echo $PPID > "$HOME/sweep.pid"\nexec bash "$0.real"\n')
    known = "qA8" * 12
    install_manifest(tmp_path, known)  # the manifest writer then waits for the lock
    shorten_wait(tmp_path)
    path.write_text(lines(notification(TEXT + "\n" + known)))
    with path.open("rb") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        hook = start_hook(tmp_path, path)
        assert hook.wait(40) == 0 and "background" in json.loads(hook.stdout.read())["systemMessage"]
        os.kill(int((tmp_path / "sweep.pid").read_text()), 9)
    hook.stdout.close(), hook.stderr.close()
    assert VALUE in path.read_text()
    message = run()["systemMessage"]
    assert "stopped early" in message and VALUE not in path.read_text() and known not in path.read_text()


@pytest.mark.parametrize("stop, marker", [("killed after the last trigger", "kept"),
                                          ("killed after the last trigger", "lost"),
                                          ("append before the final check", "kept")])
def test_an_append_during_the_trigger_write_is_never_left_unchecked(session, tmp_path, monkeypatch,
                                                                    stop, marker):
    # A row appended while triggers are written is scanned before the next trigger
    # goes, so even a lost marker leaves nothing behind. A row appended after the
    # last trigger fails the final check; the marker leads the next sweep to it.
    path, run = session
    known = "qA8" * 12
    install_manifest(tmp_path, known)
    scrub = import_value_scrub(monkeypatch, path)
    monkeypatch.setenv("HOME", str(tmp_path))  # where the tail marker goes

    def both(data, count):
        return data.replace(VALUE.encode(), b"<REDACTED>").replace(known.encode(), b"<REDACTED>").split(b"\n")
    copy = TEXT + "\n" + known
    path.write_text(lines(notification(copy)) + lines([echo(copy)]))
    real_write, real_lstat, triggers = os.pwrite, os.lstat, []

    def append():
        with path.open("a") as writer:
            writer.write(lines([echo(copy)]))

    def pwrite(fd, data, offset):
        if b"task-notification" in data:
            if not triggers and stop.startswith("killed"):
                append()
            triggers.append(offset)
        elif len(triggers) == 3 and stop.startswith("killed"):
            raise OSError("simulated kill")  # the first write after the last trigger
        return real_write(fd, data, offset)

    def lstat(name):
        if len(triggers) == 3:
            if stop.startswith("killed"):
                raise OSError("simulated kill")  # right after the last trigger
            append()
        return real_lstat(name)

    monkeypatch.setattr(scrub.os, "pwrite", pwrite)
    monkeypatch.setattr(scrub.os, "lstat", lstat)
    with pytest.raises(OSError):
        scrub.rewrite(path, both, both, "skip")
    monkeypatch.setattr(scrub.os, "pwrite", real_write)
    monkeypatch.setattr(scrub.os, "lstat", real_lstat)
    data = path.read_text()
    left = 0 if stop.startswith("killed") else 1
    assert data.count(VALUE) == data.count(known) == left and data.count("<REDACTED>") == 8 + 2 * (1 - left)
    markers = list((tmp_path / STATE / "notifications").glob("*.tail"))
    assert len(markers) == 1
    if marker == "lost":
        markers[0].unlink()
    run("SessionEnd")
    data = path.read_text()
    assert VALUE not in data and known not in data and all(map(json.loads, data.splitlines()))


@pytest.mark.parametrize("boundary", range(16))
def test_an_append_at_any_step_of_the_rewrite_is_found_later(session, tmp_path, monkeypatch, boundary):
    # Append a copy before the n-th write, sync, rename or final check of the rewrite
    # (or after it returns, for n past the last step). Later sweeps must find it.
    path, run = session
    known = "qA8" * 12
    install_manifest(tmp_path, known)
    scrub = import_value_scrub(monkeypatch, path)
    monkeypatch.setenv("HOME", str(tmp_path))
    copy = TEXT + "\n" + known
    path.write_text(lines(notification(copy)) + lines([echo(copy)]))
    steps = []

    def step(real):
        def call(*args):
            steps.append(real.__name__)
            if len(steps) == boundary + 1:
                with path.open("a") as writer:
                    writer.write(lines([echo(copy)]))
            return real(*args)
        return call

    for name in ("pwrite", "lstat", "fsync", "replace"):
        monkeypatch.setattr(scrub.os, name, step(getattr(os, name)))

    def both(data, count):
        return data.replace(VALUE.encode(), b"<REDACTED>").replace(known.encode(), b"<REDACTED>").split(b"\n")
    try:
        scrub.rewrite(path, both, both, "skip")
    except OSError:
        pass  # the final check saw the append
    monkeypatch.undo()
    if len(steps) <= boundary:
        with path.open("a") as writer:
            writer.write(lines([echo(copy)]))  # after the rewrite returned
    run("SessionEnd"), run(), run()
    data = path.read_text()
    assert VALUE not in data and known not in data and all(map(json.loads, data.splitlines()))


def mixed_copies(tmp_path):
    known = "qA8" * 12
    install_manifest(tmp_path, known)
    return known, TEXT + "\n" + known


def settle(path, run, *values):
    # A sweep may redact, the next confirms and moves the marker; one more checks.
    for _ in range(3):
        time.sleep(0.5)
        run()
    data = path.read_text()
    assert not any(value in data for value in values) and all(map(json.loads, data.splitlines()))
    return data


def test_appends_while_the_sweep_waits_for_the_lock(session, tmp_path):
    path, run = session
    known, copy = mixed_copies(tmp_path)
    shorten_wait(tmp_path)
    path.write_text(lines(notification(copy)) + lines([echo(copy)]))
    with path.open("rb") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        hook = start_hook(tmp_path, path)
        for _ in range(5):
            with path.open("a") as writer:
                writer.write(lines([echo(copy)]))
            time.sleep(0.3)
        assert hook.wait(10) == 0
    hook.stdout.close(), hook.stderr.close()
    wait_clean(path, VALUE, known)
    assert settle(path, run, VALUE, known).count("<REDACTED>") == 2 * 6 + 3 * 2


def test_a_second_process_appends_during_the_whole_sweep(session, tmp_path):
    path, run = session
    known, copy = mixed_copies(tmp_path)
    clean = lines([echo("x" * 1000)])
    path.write_text(lines(notification(copy)) + clean * 2000 + lines([echo(copy)]))
    appender = subprocess.Popen([sys.executable, "-c", (
        "import sys, time\n"
        "row = sys.argv[2].encode()\n"
        "with open(sys.argv[1], 'ab', buffering=0) as out:\n"
        "    for _ in range(400):\n"
        "        out.write(row)\n"
        "        time.sleep(0.01)\n"), str(path), lines([echo(copy)])])
    try:
        run(), run("SessionEnd")
    finally:
        assert appender.wait(30) == 0
    data = settle(path, run, VALUE, known)
    assert data.count("<REDACTED>") == 2 * 401 + 3 * 2


def test_a_later_rewrite_never_moves_the_marker_forward(session, tmp_path, monkeypatch):
    # Rows after the marker may hold a value whose trigger is gone. A rewrite for
    # another value must not skip them; only a sweep that read them may.
    path, run = session
    known = "qA8" * 12
    install_manifest(tmp_path, known)
    path.write_text(lines([echo("x"), echo(TEXT)]) + lines(notification(known)))
    marker = dead_marker(tmp_path, path, len(lines([echo("x")])))
    scrub = import_value_scrub(monkeypatch, path)
    monkeypatch.setenv("HOME", str(tmp_path))

    def known_only(data, count):
        return data.replace(known.encode(), b"<REDACTED>").split(b"\n")
    scrub.rewrite(path, known_only, known_only, "skip")
    monkeypatch.undo()
    assert checked_to(tmp_path, path) == len(lines([echo("x")]))
    run(), run()
    assert VALUE not in path.read_text() and known not in path.read_text() and marker.exists()


def test_a_failed_recheck_keeps_the_marker(session, tmp_path):
    path, run = session
    path.write_text(lines([echo("x"), echo(TEXT)]))
    dead_marker(tmp_path, path, len(lines([echo("x")])))
    detector = tmp_path / "hooks/credential_value_scrub.sh"
    moved = detector.rename(detector.with_suffix(".disabled"))
    assert "failed" in run()["systemMessage"].lower()
    assert checked_to(tmp_path, path) == len(lines([echo("x")]))
    moved.rename(detector)
    run(), run()
    assert VALUE not in path.read_text() and checked_to(tmp_path, path) == path.stat().st_size


def tail_marker(tmp_path, path):
    return tmp_path / STATE / "notifications" / (hashlib.sha256(os.fsencode(str(path))).hexdigest() + ".tail")


def dead_marker(tmp_path, path, offset):
    # A tail marker left by an earlier sweep (see tail_marker in credential_value_scrub).
    marker = tail_marker(tmp_path, path)
    marker.parent.mkdir(parents=True, exist_ok=True)
    info = path.stat()
    marker.write_text(f"{offset} {info.st_size} {info.st_ino}")
    return marker


def checked_to(tmp_path, path):
    offset, size, inode = map(int, tail_marker(tmp_path, path).read_text().split())
    assert inode == path.stat().st_ino and offset <= size <= path.stat().st_size
    return offset


def test_tail_recheck_keeps_partial_rows_and_reads_malformed_ones(session, tmp_path):
    path, run = session
    clean = lines([echo("x")])
    malformed = '{"type": "assistant", "text": "' + TEXT + '"\n'
    partial = lines([echo(TEXT)])
    cut = partial.index(VALUE) + 4
    path.write_text(clean + malformed + partial[:cut])
    marker = dead_marker(tmp_path, path, len(clean) + 3)  # inside the malformed row
    run(), run()  # redact, then confirm without a retry
    assert VALUE not in path.read_text()[:len(clean) + len(malformed)]
    assert marker.read_text().split()[0] == str(len(clean) + len(malformed))  # the partial row is pending
    with path.open("a") as writer:
        writer.write(partial[cut:])
    run(), run()
    assert VALUE not in path.read_text() and checked_to(tmp_path, path) == path.stat().st_size


def test_tail_recheck_finds_the_start_of_a_long_row(session, tmp_path):
    path, run = session
    long_row = lines([echo(TEXT + " " + "y" * (3 << 19))])  # longer than one 1 MiB read
    path.write_text(lines([echo("x")]) + long_row)
    marker = dead_marker(tmp_path, path, path.stat().st_size - 10)
    run()
    wait_clean(path, VALUE)  # a slow scan finishes in the background
    run()
    assert checked_to(tmp_path, path) == path.stat().st_size
    assert all(map(json.loads, path.read_text().splitlines()))


@pytest.mark.parametrize("state", ["empty", "text", "unreadable", "offset only",
                                   "offset past its size", "other transcript"])
def test_a_marker_that_cannot_be_read_means_a_full_recheck(session, tmp_path, state):
    path, run = session
    path.write_text(lines([echo(TEXT), echo("x")]))
    marker = dead_marker(tmp_path, path, path.stat().st_size)
    if state == "unreadable":
        marker.unlink()
        marker.mkdir()
    else:
        size, inode = path.stat().st_size, path.stat().st_ino
        marker.write_text({"empty": "", "text": "x", "offset only": str(size),  # an EOF that looks right
                           "offset past its size": f"{size} {size - 1} {inode}",
                           "other transcript": f"0 0 {inode + 1}"}.get(state, ""))
    assert "unreadable" in run()["systemMessage"]
    assert VALUE not in path.read_text()


@pytest.mark.parametrize("newline", [False, True])
def test_a_row_still_being_written_is_rechecked_after_the_rewrite(session, tmp_path, newline):
    # #670: the rewrite leaves a partial last row alone and must mark it for later.
    path, run = session
    row = lines([echo(TEXT)])
    cut = row.index(VALUE) + 4
    path.write_text(lines(notification(TEXT)) + row[:cut])
    assert "systemMessage" in run()
    assert path.read_text().endswith("\n" + row[:cut]) and VALUE not in path.read_text()
    assert list((tmp_path / STATE / "notifications").glob("*.tail"))  # the partial row is pending
    with path.open("a") as writer:
        writer.write(row[cut:] if newline else row[cut:-1])
    run(), run()
    assert VALUE not in path.read_text() and all(map(json.loads, path.read_text().splitlines()))
    if newline:
        assert checked_to(tmp_path, path) == path.stat().st_size


def test_an_unwritable_marker_keeps_the_triggers_until_state_recovers(session, tmp_path):
    path, run = session
    state = tmp_path / STATE / "notifications"
    state.mkdir(parents=True)
    path.write_text(lines(notification(TEXT)))
    state.chmod(0o500)
    try:
        assert "failed" in run()["systemMessage"].lower()
        assert path.read_text().count(VALUE) == 3  # every trigger kept
    finally:
        state.chmod(0o700)
    with path.open("a") as writer:
        writer.write(lines([echo(TEXT)]))
    run(), run()
    assert VALUE not in path.read_text()


def test_a_sweep_waiting_for_the_cursor_keeps_its_own_record(session, tmp_path):
    path, run = session
    detector = tmp_path / "hooks/credential_value_scrub.sh"
    detector.rename(str(detector) + ".real")
    detector.write_text('kill -9 $PPID\n')  # dies after it read the late records
    shorten_wait(tmp_path)
    path.write_text(lines(notification(TEXT)))
    state = tmp_path / STATE / "notifications"
    state.mkdir(parents=True)
    cursor = state / hashlib.sha256(os.fsencode(str(path))).hexdigest()
    with cursor.open("wb") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        hook = start_hook(tmp_path, path)
        assert hook.wait(10) == 0 and "background" in json.loads(hook.stdout.read())["systemMessage"]
    hook.stdout.close(), hook.stderr.close()
    deadline = time.monotonic() + 10
    while list(state.glob("*.taken")) or not (state / (cursor.name + ".late")).exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    time.sleep(1)  # the sweep reads the records, then dies in its detector
    Path(str(detector) + ".real").rename(detector)
    message = run()["systemMessage"]
    assert "stopped early" in message and VALUE not in path.read_text()


def test_detached_sweep_survives_a_killed_hook(session, tmp_path):
    path, _ = session
    detector = tmp_path / "hooks/credential_value_scrub.sh"
    detector.rename(str(detector) + ".real")
    detector.write_text('sleep 2\nexec bash "$0.real"\n')  # slower than the kill below
    path.write_text(lines(notification(TEXT)) + lines([echo(TEXT)]))
    inode = path.stat().st_ino
    hook = start_hook(tmp_path, path)
    time.sleep(0.5)
    os.killpg(hook.pid, 9)  # the CLI kills a hook at its timeout or exit
    assert hook.wait(5) == -9 and VALUE in path.read_text()
    wait_clean(path, VALUE)
    assert path.read_text().count("<REDACTED>") == 4 and path.stat().st_ino == inode


def test_both_hooks_return_within_budget_while_the_transcript_is_locked(session, tmp_path):
    path, run = session
    known = "qA8" * 12
    install_manifest(tmp_path, known)
    path.write_text(lines([echo(TEXT + " " + known)]) + lines(notification(TEXT + "\n" + known)))
    shorten_wait(tmp_path)
    with path.open("rb") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)  # e.g. a slow writer from an earlier pass
        started = time.monotonic()
        hooks = [start_hook(tmp_path, path, event) for event in ("Stop", "SessionEnd")]
        replies = [(hook.wait(40), hook.stdout.read(), hook.stderr.read()) for hook in hooks]
        elapsed = time.monotonic() - started
        assert VALUE in path.read_text() and known in path.read_text()
    assert elapsed < 10, elapsed  # WAIT plus start-up
    for code, out, err in replies:
        assert code == 0 and not err and "background" in json.loads(out)["systemMessage"]
    wait_clean(path, VALUE, known)
    assert all(map(json.loads, path.read_text().splitlines()))
    for hook in hooks:
        hook.stdout.close(), hook.stderr.close()
    time.sleep(1)  # let the second sweep record its result
    late = run()["systemMessage"]
    assert "background" not in late and known not in late and VALUE not in late
    assert not run()  # reported once


@pytest.mark.skipif(not os.environ.get("HARNESS_LARGE_SCRUB_TEST"),
                    reason="writes a 97 MiB transcript; set HARNESS_LARGE_SCRUB_TEST=1")
def test_large_mixed_transcript_within_budget(session, tmp_path):
    path, _ = session
    known = "qA8" * 12
    install_manifest(tmp_path, known)
    mixed = TEXT + "\n" + known
    clean = (json.dumps(echo("x" * 1000)) + "\n").encode()
    with path.open("wb") as out:
        out.write(lines([echo(mixed)]).encode())
        for half in range(2):
            out.write(clean * (97 * 2**20 // len(clean) // 2))
            out.write(lines([echo(mixed)] if half == 0 else notification(mixed)).encode())
    before = path.stat()
    started = time.monotonic()
    hook = start_hook(tmp_path, path)
    code = hook.wait(40)
    elapsed = time.monotonic() - started
    print(f"hook returned in {elapsed:.3f} s for {before.st_size} B")
    assert elapsed < 40 and code == 0 and not hook.stderr.read()
    wait_clean(path, VALUE, known, limit=600)
    after = path.stat()
    assert (after.st_ino, after.st_size) == (before.st_ino, before.st_size)
    rows = path.read_bytes().splitlines()
    assert sum(row.count(b"<REDACTED>") for row in rows) == 10
    assert all(map(json.loads, rows))



def project(tmp_path, name="-work-project"):
    folder = tmp_path / ".claude/projects" / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def register(path, state):
    """Record the session of `path` as a session start would: "dead" (its process is
    gone), "live" (this test process), or nothing for an unseen file."""
    if state is None:
        return
    if state == "dead":
        child = subprocess.Popen(["true"])
        child.wait()
        pid, started = child.pid, "gone"
    else:
        pid = os.getpid()
        started = process_start(pid)
    home = path.parents[3]  # <home>/.claude/projects/<project>/<file>
    folder = home / STATE / "notifications"
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(os.fsencode(str(path))).hexdigest()
    (folder / f"{digest}.live").write_text(f"{pid} {started}")


def process_start(pid, tz="UTC"):
    return " ".join(subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                                   env=dict(os.environ, LC_ALL="C", TZ=tz)).stdout.split())


def transcript(folder, rows, index=0, session="dead"):
    path = folder / f"{index:08x}-0000-4000-8000-{index:012x}.jsonl"
    path.write_text(lines(rows))
    register(path, session)
    return path


def start(session, current, *, wait=None):
    """Run the SessionStart hook for `current` with the fixture's hooks and HOME."""
    path, run = session
    return run("SessionStart", transcript_path=str(current), session_id=current.name[:-6], source="startup")


def test_session_start_sweeps_earlier_transcripts_of_the_project_only(session, tmp_path):
    folder = project(tmp_path)
    killed = transcript(folder, notification(TEXT), 1)  # a session killed before its Stop
    other = transcript(project(tmp_path, "-other"), notification(TEXT), 2)
    current = transcript(folder, notification(TEXT), 3)  # the live session's own file
    named = folder / "notes.jsonl"
    named.write_text(lines(notification(TEXT)))  # not a session transcript name
    linked = folder / "00000004-0000-4000-8000-000000000004.jsonl"
    linked.symlink_to(other)
    message = start(session, current)["systemMessage"]
    assert VALUE not in message
    assert VALUE not in killed.read_text() and killed.read_text().count("<REDACTED>") == 3
    for untouched in (other, current, named):
        assert untouched.read_text().count(VALUE) == 3, untouched.name
    assert not start(session, current)  # swept files are not scanned again
    print("earlier 3/3 redacted; other project, live file, other names, link untouched")


def test_session_start_is_bounded_newest_first_and_says_what_it_left(session, tmp_path):
    # The notice is checked in the synchronous reply, so a loaded host must not push
    # the reply into the background: this copy of the hook waits longer.
    hook = tmp_path / "hooks" / SCRIPT
    hook.write_text(hook.read_text().replace("START_WAIT = 3 ", "START_WAIT = 25 ", 1))
    folder = project(tmp_path)
    files = []
    for index in range(1, 11):
        files.append(transcript(folder, notification(TEXT), index))
        stamp = 1_700_000_000 + index
        os.utime(files[-1], (stamp, stamp))
    current = transcript(folder, [], 99)
    message = start(session, current)["systemMessage"]
    assert "left 2 earlier transcript(s)" in message
    assert [VALUE in f.read_text() for f in files] == [True, True] + [False] * 8  # the newest 8
    message = start(session, current)["systemMessage"]
    assert "left" not in message and not any(VALUE in f.read_text() for f in files)


def test_session_start_byte_limit(session, tmp_path):
    hook = tmp_path / "hooks" / SCRIPT
    hook.write_text(hook.read_text().replace("EARLIER_BYTES = 256 << 20", "EARLIER_BYTES = 2000", 1))
    folder = project(tmp_path)
    small_new = transcript(folder, notification(TEXT), 1)
    big = transcript(folder, list(notification(TEXT)) + [echo("x" * 3000)], 2)
    small_old = transcript(folder, notification(TEXT), 3)
    for path, stamp in ((small_new, 1_800_000_003), (big, 1_800_000_002), (small_old, 1_800_000_001)):
        os.utime(path, (stamp, stamp))
    current = transcript(folder, [], 4)
    message = start(session, current)["systemMessage"]
    # Never read past the budget: the oversized file is reported once and not read;
    # smaller files around it still fit.
    assert big.name in message and "more unchecked bytes than one session start" in message
    assert VALUE not in small_new.read_text() and VALUE not in small_old.read_text()
    assert big.read_text().count(VALUE) == 3
    assert big.name not in start(session, current).get("systemMessage", "")  # once per file state


def test_session_start_follows_a_tail_marker_past_the_cursor(session, tmp_path):
    folder = project(tmp_path)
    earlier = transcript(folder, notification("build complete"), 1)
    current = transcript(folder, [], 2)
    start(session, current)  # cursor at the end, nothing found
    with earlier.open("a") as writer:
        writer.write(lines([echo(TEXT)]))  # appended after the trigger was redacted
    cursor_end = earlier.stat().st_size
    state = tmp_path / STATE / "notifications"
    digest = hashlib.sha256(os.fsencode(str(earlier))).hexdigest()
    (state / digest).write_text(f"{earlier.stat().st_dev}:{earlier.stat().st_ino} {cursor_end}")
    info = earlier.stat()
    (state / f"{digest}.tail").write_text(f"{cursor_end - len(lines([echo(TEXT)]))} {info.st_size} {info.st_ino}")
    start(session, current)
    assert VALUE not in earlier.read_text()


def test_session_start_reports_an_unfinished_last_row_once(session, tmp_path):
    folder = project(tmp_path)
    row = lines([echo(TEXT)])
    earlier = folder / "00000001-0000-4000-8000-000000000001.jsonl"
    earlier.write_text(lines(notification("build complete")) + row[: row.index(VALUE) + 4])
    register(earlier, "dead")
    current = transcript(folder, [], 2)
    first = start(session, current).get("systemMessage", "")
    second = start(session, current).get("systemMessage", "")
    third = start(session, current).get("systemMessage", "")
    named = "cannot check the unfinished last row"
    assert [named in m for m in (first, second, third)].count(True) == 1, (first, second, third)
    assert earlier.name in first + second + third
    with earlier.open("a") as writer:
        writer.write("more")  # it changed: say so again
    assert named in start(session, current).get("systemMessage", "")


def test_session_start_failure_is_a_notice(session, tmp_path):
    folder = project(tmp_path)
    locked = transcript(folder, notification(TEXT), 1)
    locked.chmod(0)
    try:
        message = start(session, transcript(folder, [], 2))["systemMessage"]
    finally:
        locked.chmod(0o600)
    assert "cannot be opened" in message or os.geteuid() == 0


def test_session_start_on_a_clean_project_says_nothing(session, tmp_path):
    folder = project(tmp_path)
    clean = transcript(folder, notification("build complete"), 1)
    original = clean.read_text()
    output = start(session, transcript(folder, [], 2))
    assert "systemMessage" not in output or "no salt" in output["systemMessage"]
    assert clean.read_text() == original


def test_session_start_unreadable_file_does_not_stop_the_others(session, tmp_path):
    folder = project(tmp_path)
    locked = transcript(folder, notification(TEXT), 1)
    readable = transcript(folder, notification(TEXT), 2)
    locked.chmod(0)
    try:
        message = start(session, transcript(folder, [], 3))["systemMessage"]
    finally:
        locked.chmod(0o600)
    assert VALUE not in readable.read_text()
    assert "cannot be opened" in message or os.geteuid() == 0


def test_session_start_reads_a_complete_last_row_without_newline(session, tmp_path):
    folder = project(tmp_path)
    earlier = folder / "00000001-0000-4000-8000-000000000001.jsonl"
    earlier.write_text(lines(notification(TEXT)).rstrip("\n"))  # complete JSON, no final newline
    register(earlier, "dead")
    message = start(session, transcript(folder, [], 2)).get("systemMessage", "")
    assert VALUE not in earlier.read_text() and "unfinished last row" not in message


def test_session_start_late_record_outranks_an_unfinished_row(session, tmp_path):
    folder = project(tmp_path)
    row = lines([echo(TEXT)])
    earlier = folder / "00000001-0000-4000-8000-000000000001.jsonl"
    earlier.write_text(lines(notification("build complete")) + row[: row.index(VALUE) + 4])
    register(earlier, "dead")
    current = transcript(folder, [], 2)
    start(session, current)  # cursor before the unfinished row, reported once
    state = tmp_path / STATE / "notifications"
    digest = hashlib.sha256(os.fsencode(str(earlier))).hexdigest()
    (state / f"{digest}.late").write_text("? run\n")  # a late sweep never reported back
    message = start(session, current).get("systemMessage", "")
    assert "stopped early" in message


def test_session_start_leaves_unseen_and_live_sessions_alone(session, tmp_path):
    # Nothing retroactive, and never another running session's file (#609, #623).
    folder = project(tmp_path)
    old = transcript(folder, notification(TEXT), 1, session=None)  # from before the rollout
    live = transcript(folder, notification(TEXT), 2, session="live")  # still being written
    killed = transcript(folder, notification(TEXT), 3)
    output = start(session, transcript(folder, [], 4))
    assert old.read_text().count(VALUE) == 3 and live.read_text().count(VALUE) == 3
    assert VALUE not in killed.read_text()
    assert old.name not in output.get("systemMessage", "") and live.name not in output.get("systemMessage", "")


def test_session_start_reports_once_when_it_cannot_tell(session, tmp_path):
    folder = project(tmp_path)
    earlier = transcript(folder, notification(TEXT), 1, session=None)
    state = tmp_path / STATE / "notifications"
    state.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(os.fsencode(str(earlier))).hexdigest()
    (state / digest).write_text(f"{earlier.stat().st_dev}:{earlier.stat().st_ino} 0")  # seen at a Stop
    current = transcript(folder, [], 2)
    messages = [start(session, current).get("systemMessage", "") for _ in range(3)]
    assert [earlier.name in m for m in messages] == [True, False, False]
    assert "cannot tell whether" in messages[0] and earlier.read_text().count(VALUE) == 3


def test_session_start_with_hundreds_of_old_transcripts_is_quiet(session, tmp_path):
    folder = project(tmp_path)
    for index in range(1, 301):
        transcript(folder, notification(TEXT), index, session=None)
    current = transcript(folder, [], 999)
    began = time.monotonic()
    outputs = [start(session, current) for _ in range(3)]
    elapsed = (time.monotonic() - began) / 3
    assert outputs == [{}, {}, {}]
    print(f"300 unseen transcripts: {elapsed * 1000:.0f} ms per start, no notice")


def live_record(tmp_path, path, record):
    folder = tmp_path / STATE / "notifications"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / (hashlib.sha256(os.fsencode(str(path))).hexdigest() + ".live")).write_text(record)


@pytest.mark.parametrize("case", ["no start recorded", "pid only", "reader in another timezone",
                                  "start unreadable now", "same"])
def test_session_start_never_sweeps_a_live_or_unjudgeable_session(session, tmp_path, case):
    # A live process counts as running unless its start time provably differs.
    folder = project(tmp_path)
    live = transcript(folder, notification(TEXT), 1, session=None)
    pid = os.getpid()
    record = {"no start recorded": f"{pid} ", "pid only": f"{pid}"}.get(case, f"{pid} {process_start(pid)}")
    live_record(tmp_path, live, record)
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "HARNESS_CHASSIS": "claude"}
    if case == "reader in another timezone":
        env["TZ"] = "Asia/Tokyo"  # the writer recorded UTC
    if case == "start unreadable now":
        tools = tmp_path / "broken_ps"
        tools.mkdir()
        (tools / "ps").write_text("#!/bin/sh\nexit 1\n")  # prints no start time
        (tools / "ps").chmod(0o755)
        env["PATH"] = f"{tools}:{os.environ['PATH']}"
    payload = dict(session_id="x", transcript_path=str(transcript(folder, [], 2)),
                   hook_event_name="SessionStart", source="startup")
    subprocess.run([sys.executable, tmp_path / "hooks" / SCRIPT], input=json.dumps(payload), text=True,
                   capture_output=True, env=env, timeout=60, check=True)
    assert live.read_text().count(VALUE) == 3, case


def test_session_start_skips_a_hard_link_and_reports_it(session, tmp_path):
    folder = project(tmp_path)
    other = transcript(project(tmp_path, "-other"), notification(TEXT), 7, session=None)
    linked = folder / "00000001-0000-4000-8000-000000000001.jsonl"
    os.link(other, linked)
    register(linked, "dead")
    before = other.stat()
    message = start(session, transcript(folder, [], 2))["systemMessage"]
    assert other.read_text().count(VALUE) == 3 and other.stat().st_mtime_ns == before.st_mtime_ns
    assert linked.name in message and "more than one link" in message
    assert linked.name not in start(session, transcript(folder, [], 3)).get("systemMessage", "")


def test_session_start_unreadable_newest_files_do_not_starve_older_ones(session, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root reads unreadable files")
    folder = project(tmp_path)
    locked = []
    for index in range(1, 9):
        path = transcript(folder, notification(TEXT), index)
        os.utime(path, (1_800_000_000 + index, 1_800_000_000 + index))
        locked.append(path)
    readable = transcript(folder, notification(TEXT), 20)
    os.utime(readable, (1_700_000_000, 1_700_000_000))  # the oldest
    for path in locked:
        path.chmod(0)
    try:
        message = start(session, transcript(folder, [], 99))["systemMessage"]
        again = start(session, transcript(folder, [], 98)).get("systemMessage", "")
    finally:
        for path in locked:
            path.chmod(0o600)
    assert VALUE not in readable.read_text() and "cannot be opened" in message
    assert "cannot be opened" not in again  # once per file state


def test_session_start_reports_an_unfinished_row_on_the_first_pass(session, tmp_path):
    folder = project(tmp_path)
    row = lines([echo(TEXT)])
    earlier = folder / "00000001-0000-4000-8000-000000000001.jsonl"
    earlier.write_text(lines(notification(TEXT)) + row[: row.index(VALUE) + 4])
    register(earlier, "dead")
    message = start(session, transcript(folder, [], 2))["systemMessage"]
    assert "unfinished last row" in message and earlier.name in message  # on this start


def test_session_start_stops_when_the_session_is_resumed_under_the_lock(session, tmp_path):
    # A resume between the selection and the cursor lock: the sweep re-reads the
    # start record under the lock and leaves the file alone.
    folder = project(tmp_path)
    earlier = transcript(folder, notification(TEXT), 1)
    cursor = tmp_path / STATE / "notifications" / hashlib.sha256(os.fsencode(str(earlier))).hexdigest()
    cursor.touch()
    hook = tmp_path / "hooks" / SCRIPT
    hook.write_text(hook.read_text().replace("START_WAIT = 3 ", "START_WAIT = 25 ", 1))
    with cursor.open("rb") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        path, run = session
        payload = dict(session_id="x", transcript_path=str(transcript(folder, [], 2)),
                       hook_event_name="SessionStart", source="startup")
        proc = subprocess.Popen([sys.executable, tmp_path / "hooks" / SCRIPT], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True,
                                env={"HOME": str(tmp_path), "PATH": os.environ["PATH"], "HARNESS_CHASSIS": "claude"})
        proc.stdin.write(json.dumps(payload))
        proc.stdin.close()
        time.sleep(1.5)  # the sweep has chosen the file and waits for the lock
        live_record(tmp_path, earlier, f"{os.getpid()} {process_start(os.getpid())}")  # resumed
    proc.wait(30)
    assert earlier.read_text().count(VALUE) == 3


def run_start(tmp_path, current, *, wait=25, extra_env=None):
    """Start the SessionStart hook in the background with a longer wait (synchronous reply)."""
    hook = tmp_path / "hooks" / SCRIPT
    text = hook.read_text()
    if "START_WAIT = 3 " in text:
        hook.write_text(text.replace("START_WAIT = 3 ", f"START_WAIT = {wait} ", 1))
    payload = dict(session_id="x", transcript_path=str(current), hook_event_name="SessionStart", source="startup")
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "HARNESS_CHASSIS": "claude", **(extra_env or {})}
    proc = subprocess.Popen([sys.executable, hook], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                            env=env)
    proc.stdin.write(json.dumps(payload))
    proc.stdin.close()
    return proc


def reply(proc):
    proc.wait(60)
    out = proc.stdout.read()
    return json.loads(out).get("systemMessage", "") if out.strip() else ""


def record_path(tmp_path, path):
    return tmp_path / STATE / "notifications" / (hashlib.sha256(os.fsencode(str(path))).hexdigest() + ".live")


def test_session_start_a_record_it_cannot_rewrite_is_undecided(session, tmp_path):
    folder = project(tmp_path)
    earlier = transcript(folder, notification(TEXT), 1)  # dead process recorded
    record = record_path(tmp_path, earlier)
    record.chmod(0o444)  # a resumed session could not have updated it
    try:
        message = start(session, transcript(folder, [], 2))["systemMessage"]
    finally:
        record.chmod(0o600)
    assert earlier.read_text().count(VALUE) == 3 and earlier.name in message
    assert "cannot tell whether" in message


def test_session_start_resume_replaces_a_read_only_record(session, tmp_path):
    folder = project(tmp_path)
    earlier = transcript(folder, notification(TEXT), 1)
    record = record_path(tmp_path, earlier)
    record.chmod(0o444)
    start(session, earlier)  # the session resumes: its start replaces the record by rename
    assert str(os.getpid()) == record.read_text().split()[0]  # this test is the resumed CLI
    start(session, transcript(folder, [], 2))
    assert earlier.read_text().count(VALUE) == 3  # running: left to its own sweeps


@pytest.mark.parametrize("record", ["{pid} Thu Dec 24", "{pid} Thu Dec 24 05:46:41 20", "", "garbage"])
def test_session_start_partial_or_empty_records_are_reported_not_swept(session, tmp_path, record):
    folder = project(tmp_path)
    earlier = transcript(folder, notification(TEXT), 1, session=None)
    live_record(tmp_path, earlier, record.format(pid=os.getpid()))
    current = transcript(folder, [], 2)
    first = start(session, current).get("systemMessage", "")
    second = start(session, current).get("systemMessage", "")
    assert earlier.read_text().count(VALUE) == 3
    assert earlier.name in first and earlier.name not in second  # reported once, never silent


def test_session_start_hard_link_added_after_selection_is_reported_on_that_start(session, tmp_path):
    folder = project(tmp_path)
    earlier = transcript(folder, notification(TEXT), 1)
    other = project(tmp_path, "-other") / "elsewhere.jsonl"
    cursor = tmp_path / STATE / "notifications" / hashlib.sha256(os.fsencode(str(earlier))).hexdigest()
    cursor.touch()
    with cursor.open("rb") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        proc = run_start(tmp_path, transcript(folder, [], 2))
        time.sleep(1.5)  # selected, waiting for the cursor lock
        os.link(earlier, other)
    message = reply(proc)
    assert earlier.read_text().count(VALUE) == 3 and other.read_text().count(VALUE) == 3
    assert earlier.name in message and "more than one link" in message


@pytest.mark.parametrize("change", ["resume", "hard link"])
def test_session_start_never_writes_after_a_change_during_the_held_lock(session, tmp_path, change):
    # rev-664 r2: the change lands while the transcript lock is held, after the checks.
    folder = project(tmp_path)
    earlier = transcript(folder, notification(TEXT), 1)
    other = project(tmp_path, "-other") / "elsewhere.jsonl"
    with earlier.open("rb") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        proc = run_start(tmp_path, transcript(folder, [], 2))
        time.sleep(2.5)  # the writer waits for the transcript lock
        if change == "resume":
            live_record(tmp_path, earlier, f"{os.getpid()} {process_start(os.getpid())}")
        else:
            os.link(earlier, other)
        before = earlier.read_text()
    reply(proc)
    time.sleep(8)  # a detector moved to the background finishes meanwhile
    assert earlier.read_text() == before and earlier.read_text().count(VALUE) == 3
    if change == "hard link":
        assert other.read_text() == before


def test_session_start_a_single_line_over_the_cap_is_not_read(session, tmp_path):
    folder = project(tmp_path)
    huge = folder / "00000001-0000-4000-8000-000000000001.jsonl"
    with huge.open("wb") as out:
        out.truncate((256 << 20) + 70)  # sparse: one line, no newline, just over the cap
    register(huge, "dead")
    began = time.monotonic()
    message = start(session, transcript(folder, [], 2))["systemMessage"]
    assert time.monotonic() - began < 5 and huge.name in message
    assert "more unchecked bytes than one session start" in message


@pytest.mark.parametrize("change", ["resume", "hard link"])
def test_writer_drops_its_copy_after_a_change_between_check_and_write(tmp_path, monkeypatch, change):
    # The change lands after the writer took the transcript lock and checked, before it
    # writes (rev-664 r2 TOCTOU). The filter runs exactly in that gap.
    monkeypatch.syspath_prepend(str(HOOKS))
    import credential_value_scrub
    path = tmp_path / "00000001-0000-4000-8000-000000000001.jsonl"
    path.write_text(lines(notification(TEXT)))
    record = tmp_path / "record.live"
    record.write_text("1 ended")
    other = tmp_path / "elsewhere.jsonl"
    monkeypatch.setattr(credential_value_scrub, "NOTIFICATION_SWEEP", str(path))
    monkeypatch.setenv("HARNESS_SWEEP_OWNER", str(record))
    monkeypatch.setenv("HARNESS_SWEEP_RECORD", "1 ended")

    def change_then_redact(data, count):
        if change == "resume":
            record.write_text("2 resumed")
        elif not other.exists():
            os.link(path, other)
        return data.replace(VALUE.encode(), b"<REDACTED>").split(b"\n")

    before = path.read_text()
    with pytest.raises(OSError, match="left alone"):
        credential_value_scrub.rewrite(path, change_then_redact, change_then_redact, "skip")
    assert path.read_text() == before and path.read_text().count(VALUE) == 3
    if change == "hard link":
        assert other.read_text() == before
    assert not list(tmp_path.glob(".scrub-*"))  # the private copy is gone


KILL_WRITER = r"""
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import credential_value_scrub as scrub
path, at, value = sys.argv[2], sys.argv[3], sys.argv[4].encode()
scrub.NOTIFICATION_SWEEP = path
calls = []

def redact(data, count):
    calls.append(1)
    if at == "copy" and len(calls) == 2:
        os.kill(os.getpid(), signal.SIGKILL)  # the first chunk is in the copy, the rest is not
    return data.replace(value, b"<REDACTED>").split(b"\n")

if at == "rename":
    scrub.os.rename = lambda *_: os.kill(os.getpid(), signal.SIGKILL)  # copy written and synced
scrub.rewrite(path, redact, redact, "skip")
"""


@pytest.mark.parametrize("at", ["copy", "rename"])
def test_writer_killed_before_the_rename_leaves_no_plaintext_copy(tmp_path, at):
    # Held fix (1) of #706: the private copy holds only filtered rows. Killed while
    # writing it or right before the rename: no file but the original has the value,
    # and the next session start removes the unlocked orphan at once.
    folder = project(tmp_path)
    path = folder / "00000001-0000-4000-8000-000000000001.jsonl"
    filler = lines([echo("x" * 4096)] * 300)  # over 1 MiB: the copy is written in chunks
    path.write_text(lines(notification(TEXT)) + filler + lines(notification(TEXT)))
    record = tmp_path / "record.live"
    record.write_text("1 ended")
    env = dict(os.environ, HARNESS_SWEEP_OWNER=str(record), HARNESS_SWEEP_RECORD="1 ended")
    proc = subprocess.run([sys.executable, "-c", KILL_WRITER, str(HOOKS), str(path), at, VALUE],
                          env=env, capture_output=True, timeout=60)
    assert proc.returncode == -9, proc.stderr
    strays = list(folder.glob(".scrub-*.tmp"))
    assert len(strays) == 1 and strays[0].stat().st_size
    leaked = [f for f in tmp_path.rglob("*") if f.is_file() and f != path and VALUE.encode() in f.read_bytes()]
    assert not leaked
    assert path.read_text().count(VALUE) == 6  # the original is untouched
    sys.path.insert(0, str(HOOKS))
    try:
        import credential_notification_scrub as hook
    finally:
        sys.path.remove(str(HOOKS))
    assert hook.remove_stray_copies(folder) == 1 and not list(folder.glob(".scrub-*"))  # at once, not after 10 min


def test_a_locked_private_copy_is_left_to_its_writer(tmp_path, session):
    folder = project(tmp_path)
    held = folder / ".scrub-held.tmp"
    held.write_text("redacted rows")
    orphan = folder / ".scrub-orphan.tmp"
    orphan.write_text("redacted rows")
    with held.open("rb") as writer:
        fcntl.flock(writer, fcntl.LOCK_EX)  # a running rewrite
        message = start(session, transcript(folder, [], 2)).get("systemMessage", "")
    assert held.exists() and not orphan.exists()
    assert "removed 1 private copy file(s)" in message


def test_session_start_a_long_unfinished_row_is_reported_once_and_skipped(session, tmp_path):
    # Held fix (2) of #706: an unterminated last row longer than TAIL_READ (64 KiB).
    # One sweep checks the rows before it, then the file state is reported once and
    # skipped, so it neither repeats nor holds a place over an older file.
    hook = tmp_path / "hooks" / SCRIPT
    hook.write_text(hook.read_text().replace("EARLIER_FILES = 8 ", "EARLIER_FILES = 1 ", 1))
    folder = project(tmp_path)
    older = transcript(folder, notification(TEXT), 1)
    long = folder / "00000003-0000-4000-8000-000000000003.jsonl"
    long.write_text(lines(notification(TEXT)) + '{"type": "user", "message": "' + "y" * (70 << 10))
    register(long, "dead")
    os.utime(older, (1_800_000_001, 1_800_000_001))
    os.utime(long, (1_800_000_002, 1_800_000_002))
    current = transcript(folder, [], 4)
    first = start(session, current)["systemMessage"]
    named = "cannot check the unfinished last row"
    assert named in first and long.name in first and "left 1 earlier transcript(s)" in first
    assert VALUE not in long.read_text() and older.read_text().count(VALUE) == 3
    second = start(session, current).get("systemMessage", "")
    assert named not in second and VALUE not in older.read_text()  # skipped: the older file ran
    assert named not in start(session, current).get("systemMessage", "")
    with long.open("a") as writer:
        writer.write("more")  # it changed: one more sweep and one more notice
    assert named in start(session, current).get("systemMessage", "")


def long_row_file(folder):
    path = folder / "00000001-0000-4000-8000-000000000001.jsonl"
    path.write_text(lines(notification(TEXT)) + '{"type": "user", "message": "' + "y" * (70 << 10))
    register(path, "dead")
    return path


def test_session_start_a_long_row_after_a_detector_failure_is_retried(session, tmp_path):
    # A failed detector leaves the cursor short of the long row: that is not "only the
    # unfinished row is left", so the next start sweeps the file again and redacts it.
    hooks = tmp_path / "hooks"
    (hooks / "credential_value_scrub.sh").rename(hooks / "value_real.sh")
    (hooks / "credential_value_scrub.sh").write_text(
        'if [ ! -e "$HOME/failed-once" ]; then : > "$HOME/failed-once"; exit 1; fi\n'
        'exec bash "$(dirname "$0")/value_real.sh" "$@"\n')
    folder = project(tmp_path)
    long = long_row_file(folder)
    current = transcript(folder, [], 2)
    first = start(session, current)["systemMessage"]
    assert "scan failed" in first and "unfinished last row" not in first  # cursor left behind
    second = start(session, current)["systemMessage"]
    assert VALUE not in long.read_text() and "unfinished last row" in second


def test_session_start_a_late_record_outranks_a_long_unfinished_row(session, tmp_path):
    folder = project(tmp_path)
    long = long_row_file(folder)
    current = transcript(folder, [], 2)
    assert "unfinished last row" in start(session, current)["systemMessage"]
    digest = hashlib.sha256(os.fsencode(str(long))).hexdigest()
    (tmp_path / STATE / "notifications" / f"{digest}.late").write_text("? run\n")  # never reported back
    assert "stopped early" in start(session, current).get("systemMessage", "")


def test_session_start_a_record_folder_it_cannot_write_is_undecided(session, tmp_path):
    # rev-706 r3 hole A: with the record folder at 0555 a resume can neither replace
    # nor remove the dead-pid record. The live holder's file must not be swept.
    if os.geteuid() == 0:
        pytest.skip("root writes read-only folders")
    folder = project(tmp_path)
    earlier = transcript(folder, notification(TEXT), 1)  # dead process recorded
    current = transcript(folder, [], 2)
    records = tmp_path / STATE / "notifications"
    records.chmod(0o555)
    try:
        resumed = start(session, earlier)["systemMessage"]  # this test process resumes it
        message = start(session, current)
    finally:
        records.chmod(0o700)
    assert "could not record" in resumed
    assert earlier.read_text().count(VALUE) == 3 and earlier.name in message.get("systemMessage", "")


RSS_PROBE = r"""
import json, os, resource, subprocess, sys
hook, home, current = sys.argv[1:4]
payload = dict(session_id="x", transcript_path=current, hook_event_name="SessionStart", source="startup")
out = subprocess.run([sys.executable, hook], input=json.dumps(payload), text=True, capture_output=True,
                     env={"HOME": home, "PATH": os.environ["PATH"], "HARNESS_CHASSIS": "claude"}).stdout
peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
print(json.dumps({"message": json.loads(out).get("systemMessage", "") if out.strip() else "",
                  "peak_kib": peak // 1024 if sys.platform == "darwin" else peak}))
"""


def test_session_start_a_cursor_off_a_row_start_budgets_from_zero(session, tmp_path):
    # rev-706 r3 hole B: cursor 128 inside a 256 MiB + 70 B newline-free file. The
    # reader would start at 0, so the budget does too: oversize, reported once, unread.
    folder = project(tmp_path)
    huge = folder / "00000001-0000-4000-8000-000000000001.jsonl"
    with huge.open("wb") as out:
        out.truncate((256 << 20) + 70)
    register(huge, "dead")
    info = huge.stat()
    cursor = tmp_path / STATE / "notifications" / hashlib.sha256(os.fsencode(str(huge))).hexdigest()
    cursor.write_text(f"{info.st_dev}:{info.st_ino} 128")
    current = transcript(folder, [], 2)
    probe = lambda: json.loads(subprocess.run(
        [sys.executable, "-c", RSS_PROBE, tmp_path / "hooks" / SCRIPT, tmp_path, current],
        capture_output=True, text=True, timeout=60, check=True).stdout)
    first, second = probe(), probe()
    assert huge.name in first["message"] and "more unchecked bytes than one session start" in first["message"]
    assert huge.name not in second["message"]  # once per file state
    assert max(first["peak_kib"], second["peak_kib"]) < 128 << 10, (first, second)  # never read whole
    assert huge.stat().st_blocks == info.st_blocks


def test_sweep_never_reads_a_row_past_the_read_limit(session, tmp_path):
    # rev-706 r3 hole B (b): whatever the cursor says, one reader pass reads at most
    # READ_LIMIT; a longer row is reported once per file state, never silently passed.
    hook = tmp_path / "hooks" / SCRIPT
    hook.write_text(hook.read_text().replace("READ_LIMIT = EARLIER_BYTES ", "READ_LIMIT = 4096 ", 1))
    path, run = session
    path.write_text(lines([echo("x" * 8192)]) + lines(notification(TEXT)))
    named = "longer than 256 MiB"
    first = run("Stop").get("systemMessage", "")
    assert named in first and path.name in first
    assert named not in run("Stop").get("systemMessage", "")  # once per file state
    assert path.read_text().count(VALUE) == 3  # not read past the long row, and said so
