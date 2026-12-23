"""Apply the hook's sed rules without replacing an active JSONL writer's inode.

PostToolUse hooks run before the CLI writes the tool result row, so one pass over
the transcript cannot see the value it was called for (#450). --pending exits 3
while that row is missing. The caller then starts --deferred, which waits for the row
outside the hook timeout, rewrites the transcript and records the outcome through
credential_leak_followup.sh.
"""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time


PENDING = 3
NOTIFICATION_SWEEP = os.environ.get("HARNESS_NOTIFICATION_SWEEP")
RESULT_TIMEOUT = 600  # a slower parallel tool call can hold back this row
SCAN_TIMEOUT = 7  # leave time to warn before the CLI's 10-second hook timeout
SCAN_LIMIT = 180  # bound the scanner and all of its grep/sed children
STATE_DIR = Path.home() / ".claude/state/credential_scrub/deferred"
CALL_ID_FIELDS = ("tool_use_id", "tool_call_id", "toolCallId", "call_id")


def nodes(value):
    yield value
    for item in (value.values() if isinstance(value, dict)
                 else value if isinstance(value, list) else ()):
        yield from nodes(item)


def result_parts(row, call_id):
    """Return the decoded parts of a row that belong to this call's result, or None.
    One row can carry the results of several calls."""
    results = [node for node in nodes(row) if isinstance(node, dict)
               and any(field in node for field in CALL_ID_FIELDS)
               and str(node.get("type")).endswith(("tool_result", "tool.result", "_output"))]
    own = [node for node in results
           if any(node.get(field) == call_id for field in CALL_ID_FIELDS)]
    if own and len(results) == 1 and isinstance(row, dict):
        own.append(row.get("toolUseResult"))  # Claude's structured copy names no call
    return own or None


def find_result(path, call_id, offset=0):
    """Return (result_parts or None, offset of the first row not read completely)."""
    with open(path, "rb") as stream:
        if os.fstat(stream.fileno()).st_size < offset:
            offset = 0
        stream.seek(offset)
        for row in stream:
            if row.endswith(b"\n"):
                offset += len(row)
            if call_id.encode("utf-8", "replace") in row:
                try:
                    parts = result_parts(json.loads(row), call_id)
                    if parts:
                        return parts, offset
                except ValueError:
                    pass
    return None, offset


def wait_for_result(path, call_id):
    deadline = time.monotonic() + RESULT_TIMEOUT
    offset = 0
    while True:
        row, offset = find_result(path, call_id, offset)
        if row or time.monotonic() >= deadline:
            return row
        time.sleep(0.25)


def state_file(path, call_id, source):
    """A deferred pass goes from empty to 'failed' or 'done'. A late scanner
    leaves a one-shot 'failed' or 'confirmed' notice for the same transcript."""
    transcript, call = (hashlib.sha256(os.fsencode(str(value))).hexdigest()[:32]
                        for value in (path, call_id))
    return STATE_DIR / f"{transcript}.{call}.{source}"


def write_state(path, call_id, source, text):
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        state_file(path, call_id, source).write_text(text)
    except OSError:
        pass  # The incident log must still get the outcome.


def mark_pending(path, call_id, source):
    """Record the job before detaching, so a killed pass cannot disappear."""
    write_state(path, call_id, source, "")


def report_failures(path):
    """Consume notices for this transcript. Keep 'done' for the other scrubber."""
    failed = confirmed = False
    own = state_file(path, "", "").name.split(".")[0]
    for state in STATE_DIR.glob("*.*.*"):
        try:
            text = state.read_text()
            stale = time.time() - state.stat().st_mtime > RESULT_TIMEOUT + 60
            if text == "done":
                if stale:
                    state.unlink()
            elif state.name.startswith(own) and (text or stale):
                state.unlink()
                if text == "confirmed":
                    confirmed = True
                else:
                    failed = True
        except OSError:
            pass
    if confirmed and not failed:
        print("An earlier credential scan finished and confirmed an in-place redaction. ")
    return failed


def redacted_by_other(path, call_id, source):
    """Whether the other scrubber confirmed a redaction for this very call."""
    other = state_file(path, call_id, "hash" if source == "value" else "value")
    for _ in range(20):
        try:
            state = other.read_text()
        except OSError:
            return False
        if state:
            return state == "done"
        time.sleep(0.25)  # It holds the same result and may still be finishing.
    return False


def redact_result(path, call_id, source, before, redact):
    """Run redact, then tell whether this very result lost a value. A change anywhere
    else proves nothing: the CLI may have stored this result in a side file."""
    redact()
    after = find_result(path, call_id)[0]
    if not before or not after or any(isinstance(node, str) and node.startswith("<persisted-output>")
                                      for node in nodes(before)):
        return False
    return after != before or redacted_by_other(path, call_id, source)


def finish_deferred(path, call_id, source, confirmed, env=None):
    write_state(path, call_id, source, "done" if confirmed else "failed")
    followup = Path(__file__).resolve().parent / "credential_leak_followup.sh"
    if followup.is_file():
        env = {**os.environ, **(env or {})}
        env["LEAK_REPLACED"] = "see-log" if confirmed else "unconfirmed"
        subprocess.run(["bash", str(followup)], env=env)


def filter_rows(data, program, count):
    # Always terminate sed input so GNU and BSD agree on an unterminated tail.
    result = subprocess.run(["sed", "-E", program], input=data + b"\n",
                            stdout=subprocess.PIPE, check=True)
    rows = result.stdout.split(b"\n")
    if rows.pop() or len(rows) != count:
        raise ValueError("unexpected row count from scrub filter")
    return rows


def is_json(row):
    try:
        json.loads(row)
    except ValueError:
        return False
    return True


def rewrite(path, normal, compact, tail="redact"):
    """Rewrite rows in place with filters (data, row count) -> rows. Return rows changed.

    Redacting the first half of a value hides the second half from every later pass,
    so tail="skip" leaves a match in an incomplete last row to a later pass, and
    tail="wait" gives that row a moment to finish, then raises.
    """
    if tail == "redact" and NOTIFICATION_SWEEP == os.fspath(path):
        tail = "skip"  # The notification cursor will revisit the partial row.
    changed = 0
    with os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW), "r+b") as stream:
        fd = stream.fileno()
        fcntl.flock(fd, fcntl.LOCK_EX)
        snapshot = os.fstat(fd)
        if not stat.S_ISREG(snapshot.st_mode):
            raise ValueError("expected a regular transcript")
        end = snapshot.st_size
        rechecks = 0
        while stream.tell() < end:
            unfinished = False
            offset = stream.tell()
            data = b"".join(stream.readlines(1024 * 1024))[:end - offset]
            if not data:
                raise OSError("transcript truncated during scrub")
            rows = data.split(b"\n")
            filtered = normal(data, len(rows))
            shorter = None
            for index, (before, after) in enumerate(zip(rows, filtered)):
                start = offset
                offset += len(before) + 1
                if before == after:
                    continue
                # Do not redact just the prefix of a value that grew while sed read it.
                if index == len(rows) - 1 and (os.fstat(fd).st_size > end
                                               or tail != "redact" and not is_json(before)):
                    unfinished = tail == "wait"
                    break
                # Some short DSNs are smaller than the normal two-marker replacement.
                if len(after) > len(before):
                    if shorter is None:
                        shorter = compact(data, len(rows))
                    after = shorter[index]
                if len(after) > len(before) or os.pread(fd, len(before), start) != before:
                    raise OSError("cannot safely update transcript row")
                # Pad before an unfinished record so a split escape or UTF-8 sequence stays intact.
                if index == len(rows) - 1 or before.endswith(b"\r"):
                    after = after.rjust(len(before))
                else:
                    after = after.ljust(len(before))
                if os.pwrite(fd, after, start) != len(before):
                    raise OSError("short transcript write")
                changed += 1
            if stream.tell() >= end and (unfinished or os.fstat(fd).st_size > end):
                # Revisit the unfinished row as well as new rows. Coalesce bursts
                # within 1.275s of total backoff under the 10s hook timeout.
                if rechecks >= 8:
                    raise OSError("transcript kept growing during scrub")
                stream.seek(end - len(rows[-1]))
                time.sleep(0.005 * 2**rechecks)
                rechecks += 1
                end = os.fstat(fd).st_size
        final = os.lstat(path)
        if not os.path.samestat(snapshot, final) or final.st_size != end:
            raise OSError("transcript changed during scrub")
    return changed


def sed_rewrite(path, rules, tail):
    # BSD sed truncates long script lines when adjacent rules share a line.
    normal, compact = ("\n".join(rules[i::2]) for i in (0, 1))
    return rewrite(path, lambda data, count: filter_rows(data, normal, count),
                   lambda data, count: filter_rows(data, compact, count), tail)


def finish_slow_scan(worker, transcript):
    """Retain the worker's pipes and process group until it finishes or expires."""
    try:
        output, _ = worker.communicate(timeout=SCAN_LIMIT - SCAN_TIMEOUT)
        state = output.partition(b"\n")[0]
    except subprocess.TimeoutExpired:
        try:
            os.killpg(worker.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        worker.wait()
        state = b"expired"
    if not worker.returncode and state in (b"", b"pending"):
        return  # No match, or the existing deferred pass owns the result.
    confirmed = not worker.returncode and state == b"done"
    write_state(transcript, str(time.time_ns()), "scan", "confirmed" if confirmed else "failed")
    if not confirmed and state != b"failed":  # The worker logs normal rewrite failures.
        try:
            with (Path.home() / ".claude/state/hook_logs/hooks.log").open("a") as log:
                print("[credential_value_scrub] in-place rewrite FAILED: background scan stopped", file=log)
        except OSError:
            pass


def supervise(shell, hook, transcript):
    """A detached parent reaps the scanner even after the hook has replied."""
    payload = sys.stdin.buffer.read()
    reader, writer = os.pipe()
    if os.fork():
        os.close(writer)
        with os.fdopen(reader, "rb") as status:
            return 0 if status.read(1) else 124
    os.close(reader)
    os.setsid()
    worker = subprocess.Popen([shell, hook, "--scan", transcript], start_new_session=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        reply, errors = worker.communicate(payload, timeout=SCAN_TIMEOUT)
    except subprocess.TimeoutExpired:
        # Release every pipe to the caller before waiting for the late result.
        with open(os.devnull, "wb") as null:
            os.dup2(null.fileno(), 1)
            os.dup2(null.fileno(), 2)
        os.close(writer)
        finish_slow_scan(worker, transcript)
        return 0
    sys.stderr.buffer.write(errors)
    if worker.returncode == 0:
        sys.stdout.buffer.write(reply.partition(b"\n")[2])
        sys.stdout.buffer.flush()
        os.write(writer, b"1")
    return worker.returncode


def main(argv):
    mode = call_id = None
    if argv[0] == "--supervise":
        return supervise(*argv[1:])
    if argv[0] == "--report":
        return int(report_failures(argv[1]))
    if argv[0] in ("--pending", "--now", "--result", "--deferred"):
        mode, call_id, *argv = argv
    path, *rules = argv
    if mode == "--pending":
        if find_result(path, call_id)[0]:
            return 0
        mark_pending(path, call_id, "value")
        return PENDING
    confirmed, error = False, "no confirmed redactions"
    try:
        if mode == "--now":
            confirmed = sed_rewrite(path, rules, "skip") > 0
        elif mode:
            find = wait_for_result if mode == "--deferred" else lambda *a: find_result(*a)[0]
            confirmed = redact_result(path, call_id, "value", find(path, call_id),
                                      lambda: sed_rewrite(path, rules, "wait"))
        else:
            confirmed = sed_rewrite(path, rules, "redact") > 0
    except Exception as failure:
        error = type(failure).__name__
    if mode == "--deferred":
        finish_deferred(path, call_id, "value", confirmed)
        return 0
    if not confirmed:
        print(f"Transcript scrub failed ({error})", file=sys.stderr)
    return int(not confirmed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
