"""Private, append-only evidence for an interrupted offline replay."""
from contextlib import contextmanager
import fcntl
import os
import stat

from evidence import encode, parse, require, sha
from session_logs import DIR


@contextmanager
def checkpoint(path, resume, baseline, stats):
    # Bind the snapshot (including byte lengths), exclusions, runner, frozen
    # commit, image and binary. Worker count is deliberately independent.
    header = encode(sha(encode([baseline, stats]))) + b"\n"
    if not resume:
        path.mkdir(mode=0o700)
    directory = os.open(path, DIR)
    try:
        info = os.fstat(directory)
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700, "unsafe-checkpoint")
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        name = "completed.jsonl"
        require(os.listdir(directory) == ([name] if resume else []), "checkpoint-files")
        flags = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        if not resume:
            flags |= os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(name, flags, 0o600, dir_fd=directory), "r+b") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o600, "unsafe-checkpoint")
            if resume:
                require(stream.readline(len(header) + 1) == header, "checkpoint-drift")
            else:
                require(stream.write(header) == len(header), "checkpoint-write")
                stream.flush()
            yield stream
        require(os.path.samestat(info, os.stat(name, dir_fd=directory, follow_symlinks=False)), "checkpoint-changed")
        os.unlink(name, dir_fd=directory)
        path.rmdir()
    finally:
        os.close(directory)


def load(stream, calls):
    proofs = [None] * len(calls)
    if stream is not None:
        while line := stream.readline(65537):
            if not line.endswith(b"\n"):
                # Drop only a torn final append so a retry starts on a line boundary.
                require(len(line) < 65536 and not stream.read(1), "checkpoint-line")
                stream.seek(-len(line), os.SEEK_CUR)
                stream.truncate()
                break
            require(len(line) <= 65536, "checkpoint-line")
            seq, row, flags, seal, reason = parse(line)
            require(type(seq) is int and 0 <= seq < len(calls) and proofs[seq] is None and
                    "tool_use_id" not in row, "checkpoint-sequence")
            row["tool_use_id"] = calls[seq][1]
            # The normal validation path checks the seal against the rebuilt request.
            proofs[seq] = row, flags, seal, reason
    return proofs


def append(stream, seq, proof):
    row, flags, seal, reason = proof
    safe = {k: v for k, v in row.items() if k != "tool_use_id"}
    line = encode([seq, safe, flags, seal, reason]) + b"\n"
    require(len(line) <= 65536 and stream.write(line) == len(line), "checkpoint-write")
    stream.flush()
