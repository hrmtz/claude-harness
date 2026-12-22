"""Apply the hook's sed rules without replacing an active JSONL writer's inode.

PostToolUse hooks run before the CLI writes the tool result row, so one pass over
the transcript cannot see the value it was called for (#450). --pending exits 3
while that row is missing. The caller then starts --deferred, which waits for the row
outside the hook timeout, rewrites the transcript and records the outcome through
credential_leak_followup.sh.
"""

import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time


PENDING = 3
RESULT_TIMEOUT = 600  # a slower parallel tool call can hold back this row
CALL_ID_FIELDS = ("tool_use_id", "tool_call_id", "toolCallId", "call_id")


def is_result(node, call_id):
    if isinstance(node, list):
        return any(is_result(item, call_id) for item in node)
    if not isinstance(node, dict):
        return False
    if (any(node.get(field) == call_id for field in CALL_ID_FIELDS)
            and str(node.get("type")).endswith(("tool_result", "tool.result", "_output"))):
        return True
    return any(is_result(item, call_id) for item in node.values())


def find_result(path, call_id, offset=0):
    """Return (result row or None, offset of the first row not read completely)."""
    with open(path, "rb") as stream:
        if os.fstat(stream.fileno()).st_size < offset:
            offset = 0
        stream.seek(offset)
        for row in stream:
            if not row.endswith(b"\n"):
                break
            offset += len(row)
            if call_id.encode("utf-8", "replace") in row:
                try:
                    if is_result(json.loads(row), call_id):
                        return row, offset
                except ValueError:
                    pass
    return None, offset


def wait_for_result(path, call_id):
    deadline = time.monotonic() + RESULT_TIMEOUT
    offset = 0
    while True:
        row, offset = find_result(path, call_id, offset)
        if row or time.monotonic() >= deadline:
            return bool(row)
        time.sleep(0.25)


def result_redacted(path, call_id):
    """The other scrubber may have redacted this result first."""
    return b"<REDACTED" in (find_result(path, call_id)[0] or b"")


def failed_marker(path):
    """The next credential_value_scrub.sh run reports and removes this file."""
    state = Path.home() / ".claude/state/credential_scrub/deferred_failed"
    return state / str(path).replace("/", "%")[-200:]


def finish_deferred(path, confirmed, env=None):
    if not confirmed:
        marker = failed_marker(path)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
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


def rewrite(path, normal, compact):
    """Rewrite rows in place with filters (data, row count) -> rows. Return rows changed."""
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
                if index == len(rows) - 1 and os.fstat(fd).st_size > end:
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
            if stream.tell() >= end and os.fstat(fd).st_size > end:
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


def sed_rewrite(path, rules, call_id=None):
    """Return whether the transcript is confirmed free of the matched values."""
    normal, compact = (";".join(rules[i::2]) for i in (0, 1))
    try:
        if (rewrite(path, lambda data, count: filter_rows(data, normal, count),
                    lambda data, count: filter_rows(data, compact, count))
                or call_id and result_redacted(path, call_id)):
            return True
        error = "no confirmed redactions"
    except (OSError, ValueError, subprocess.CalledProcessError) as failure:
        error = type(failure).__name__
    print(f"Transcript scrub failed ({error})", file=sys.stderr)
    return False


def main(argv):
    mode = call_id = None
    if argv[0] in ("--pending", "--result", "--deferred"):
        mode, call_id, *argv = argv
    path, *rules = argv
    try:
        if mode == "--pending":
            return 0 if find_result(path, call_id)[0] else PENDING
        found = mode != "--deferred" or wait_for_result(path, call_id)
    except OSError:
        if mode == "--pending":
            return 1
        found = False
    confirmed = sed_rewrite(path, rules, call_id) and found
    if mode == "--deferred":
        finish_deferred(path, confirmed)
        return 0
    return int(not confirmed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
