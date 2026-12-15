"""Apply the hook's sed rules without replacing an active JSONL writer's inode."""

import fcntl
import os
import stat
import subprocess
import sys
import time


def filter_rows(data, program, count):
    # Always terminate sed input so GNU and BSD agree on an unterminated tail.
    result = subprocess.run(["sed", "-E", program], input=data + b"\n",
                            stdout=subprocess.PIPE, check=True)
    rows = result.stdout.split(b"\n")
    if rows.pop() or len(rows) != count:
        raise ValueError("unexpected row count from scrub filter")
    return rows


def rewrite(path, rules):
    normal, compact = (";".join(rules[i::2]) for i in (0, 1))
    changed = False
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
            filtered = filter_rows(data, normal, len(rows))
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
                        shorter = filter_rows(data, compact, len(rows))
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
                changed = True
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
        if not os.path.samestat(snapshot, final) or final.st_size != end or not changed:
            raise OSError("transcript changed or no confirmed redactions")


if __name__ == "__main__":
    try:
        rewrite(sys.argv[1], sys.argv[2:])
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Transcript scrub failed ({type(error).__name__})")
