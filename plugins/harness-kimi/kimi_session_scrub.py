#!/usr/bin/env python3
"""
kimi_session_scrub.py — periodic credential scrubber for Kimi Code CLI sessions.

Kimi's native PostToolUse hook (>= 0.28) is observe-only — it cannot block and
fires per tool call — so this script runs out-of-band (cron or systemd
timer) as the standing detective layer, scanning changed Kimi wire.jsonl files
for known credential literals.
Matches are redacted in-place with a generic <REDACTED> marker.

It reuses the HMAC manifest and salt from the adjacent harness-core plugin.

Performance note: instead of scanning the entire raw wire.jsonl (which includes
large system prompts), we parse JSONL and extract only the credential-bearing
fields (Bash command, tool stdout/stderr/output, message content). This keeps
the HMAC budget bounded.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import io
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------
KIMI_SESSIONS = Path.home() / ".kimi-code" / "sessions"
KILL_SWITCH = Path.home() / ".kimi-code" / "harness-scrub.disabled"
STATE_FILE = KIMI_SESSIONS.parent / "harness-guard" / "scrub.state"

# Keep the quiet period as a debounce. Even an old wire may have a live writer.
QUIESCENCE_SECONDS = float(os.environ.get("HARNESS_KIMI_SCRUB_QUIESCENCE", "120"))
# Soft limit between wires. Leave room for the last scan in the minute.
RUN_BUDGET_SECONDS = 15.0
# The one-minute timer gets about 360 chances to retry a busy wire.
BUSY_GRACE_SECONDS = 6 * 3600
NOTICE_PERIOD_SECONDS = 3 * 86400

CORE_HOOKS = Path(__file__).resolve().parents[1] / "harness-core" / "hooks"
sys.path.insert(0, str(CORE_HOOKS))

try:
    import credential_scrub as cs  # type: ignore
except Exception as exc:
    # Fail-safe: if the dependency is missing, log and exit 0.
    print(f"kimi_session_scrub: failed to import credential_scrub: {exc}", file=sys.stderr)
    sys.exit(0)


# ----------------------------------------------------------------------------
# Corpus extraction
# ----------------------------------------------------------------------------
def _collect_strings(node: Any, out: list[str]) -> None:
    """Recursively collect all string leaves from a JSON value."""
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, list):
        for item in node:
            _collect_strings(item, out)
    elif isinstance(node, dict):
        for v in node.values():
            _collect_strings(v, out)


# Record types that never carry user/tool credential text and are either large
# (static system prompt) or pure metrics/schema — skipped wholesale to bound the
# HMAC budget. Everything NOT in this set is scanned by collecting all string
# leaves, so the scrubber is robust to Kimi wire.jsonl schema drift (the earlier
# version dispatched on record types — tool_call/tool_response/user/assistant —
# that do not exist in real wire.jsonl, so it scanned nothing: code-review #52).
_SKIP_RECORD_TYPES = frozenset({
    "config.update",            # systemPrompt: large + static
    "usage.record",            # token metrics
    "tools.update_store",       # tool schema definitions
    "tools.set_active_tools",   # tool name lists
    "metadata",                 # session metadata
    "permission.set_mode",
    "permission.record_approval_result",
})

# Within context.append_loop_event, these .event.type values are pure timing /
# control with no credential text.
_SKIP_EVENT_TYPES = frozenset({
    "step.begin",
    "step.end",
})


def _extract_record_corpus(record: dict[str, Any]) -> str:
    """Extract the credential-bearing text from a wire.jsonl record.

    Denylist approach: skip known-noise record types entirely, otherwise collect
    every string leaf. Real Kimi record types carry credential text as:
      - context.append_loop_event / .event  (tool.call args incl. Bash .command,
        Write .content, Edit .old/new_string; tool.result .output; content.part
        .text/.think)
      - context.append_message / .message   (assistant content + toolCalls)
      - turn.prompt / .input                 (user prompt)
    Collecting all string leaves from these keeps us correct even if the nested
    shapes change again.
    """
    rec_type = record.get("type")
    if rec_type in _SKIP_RECORD_TYPES:
        return ""

    parts: list[str] = []

    if rec_type == "context.append_loop_event":
        event = record.get("event")
        if isinstance(event, dict):
            if event.get("type") in _SKIP_EVENT_TYPES:
                return ""
            _collect_strings(event, parts)
        else:
            _collect_strings(event, parts)
    else:
        # append_message, turn.prompt, and any unknown/new type: scan the whole
        # record except the type tag. Unknown types are scanned deliberately so
        # a future schema change cannot silently drop credentials.
        for key, val in record.items():
            if key == "type":
                continue
            _collect_strings(val, parts)

    return "\n".join(parts)


def _read_wire(path: Path) -> tuple[os.stat_result, bytes]:
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise OSError("not a regular wire")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream:
        return before, stream.read()


def _read_corpus(path: Path, raw: bytes | None = None) -> tuple[bytes, bool]:
    """Return the scan corpus and whether every non-blank row parsed."""
    if raw is None:
        _, raw = _read_wire(path)
    lines = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="surrogateescape")
    complete = True
    parts: list[str] = []
    for line in lines:
        stripped = line.rstrip("\n")
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            complete = False
            continue
        if isinstance(record, dict):
            corpus = _extract_record_corpus(record)
            if corpus:
                parts.append(corpus)
        else:
            complete = False

    # Lone JSON surrogate escapes must not prevent scanning other text.
    return "\n".join(parts).encode("utf-8", errors="surrogatepass"), complete


def extract_corpus(path: Path) -> bytes:
    return _read_corpus(path)[0]


# ----------------------------------------------------------------------------
# Scrubbing
# ----------------------------------------------------------------------------
def scan_rules():
    salt = cs.load_salt()
    if salt is None:
        return None

    by_length, algorithm = cs.load_manifests()
    if not by_length or not algorithm:
        return None

    if not cs.algorithm_available(algorithm):
        cs.hook_log(f"kimi_scrub algorithm_unavailable {algorithm}")
        return None
    return by_length, salt, algorithm


class ScanProgress(cs.ScanCursor):
    """Resume only when the wire contents, file stamp and scan rules match."""

    def __init__(self, key: bytes, pending: dict[bytes, bytes]):
        # Never expose the complete-file proof for an unfinished scan.
        self.key = key
        self.label = b"+" + hashlib.sha256(key).hexdigest().encode()
        record = pending.get(self.label, b"")
        match = re.fullmatch(rb"\+[0-9a-f]{64}:(\d{1,19}):[0-9a-f]{64}", record)
        if match:
            self.windows = int(match.group(1))
            if not hmac.compare_digest(record, self.record()):
                self.windows = None

    def record(self) -> bytes:
        cursor = b"%s:%d" % (self.label, self.windows)
        return cursor + b":" + hmac.digest(self.key, cursor, "sha256").hex().encode()


def scan_file(path: Path, rules=None, progress=None, raw=None) -> tuple[list[tuple[bytes, list[str]]], bool]:
    rules = rules or scan_rules()
    if not rules:
        return [], False
    content, parsed = _read_corpus(path, raw)
    hits, complete = cs.scan_output(content, *rules, progress)
    if not parsed:
        cs.hook_log("kimi_scrub incomplete_json")
    return hits, parsed and complete


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _wire_edits(path: Path, literals: list[bytes]):
    # Re-serializing a whole row can expand numbers (e.g. 1e5) or lose duplicate
    # keys. Decode just the string tokens of valid JSON, preserving every offset.
    decoder = json.JSONDecoder()
    key_separator = re.compile(r"\s*:")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream:
        while raw := stream.readline():
            line = raw.decode("utf-8", "surrogateescape")
            try:
                decoder.decode(line)
            except json.JSONDecodeError:
                continue
            offset = stream.tell() - len(raw)
            end = consumed = 0
            while (start := line.find('"', end)) >= 0:
                value, end = decoder.raw_decode(line, start)
                if key_separator.match(line, end):
                    continue
                clean, count = cs.redact_string(value, literals)
                if not count:
                    continue
                offset += len(line[consumed:start].encode("utf-8", "surrogateescape"))
                old = line[start:end].encode("utf-8", "surrogateescape")
                new = json.dumps(clean, ensure_ascii=False).encode("utf-8", "backslashreplace")
                if len(new) > len(old):
                    raise ValueError("redacted string exceeds its original width")
                yield offset, old, new.ljust(len(old)), count
                offset += len(old)
                consumed = end


_LSOF_MOUNT_WARNING = re.compile(
    rb"lsof: WARNING: can't stat\(\) [\w.+-]+ file system(?: /[^\x00]*)?"
)


def _only_mount_warnings(stderr: bytes) -> bool:
    # Darwin's readmnt() can add two indented lines in this order after each warning.
    lines = iter(stderr.splitlines())
    line = next(lines, None)
    while line is not None:
        if not _LSOF_MOUNT_WARNING.fullmatch(line):
            return False
        line = next(lines, None)
        if line == b"      Output information may be incomplete.":
            line = next(lines, None)
            if line and re.fullmatch(rb'      assuming "dev=[0-9a-f]+" from mount table', line):
                line = next(lines, None)
    return True


def _check_wire_owner(path: Path, fd: int) -> None:
    # lsof -t cannot distinguish our locked descriptor from another local writer.
    with os.scandir("/dev/fd") as entries:
        descriptors = (int(entry.name) for entry in entries if entry.name.isdigit())
        local = {other for other in descriptors if os.path.sameopenfile(fd, other)}
    if fd not in local:
        raise OSError("wire ownership unknown")
    if local != {fd}:
        raise BlockingIOError("wire busy")

    # cron's PATH can omit /usr/sbin on macOS.
    lsof = "/usr/sbin/lsof" if sys.platform == "darwin" else "lsof"
    probe = subprocess.run([lsof, "-nP", "-t", "-p", f"^{os.getpid()}", "--", str(path)],
                           capture_output=True, timeout=5)
    # A failed process inspection can also exit 1 with empty stdout.
    if not _only_mount_warnings(probe.stderr):
        raise OSError("wire ownership unknown")
    if probe.returncode == 1 and not probe.stdout:
        return
    if probe.returncode in (0, 1) and re.fullmatch(rb"\d+(?:\n\d+)*\n?", probe.stdout):
        raise BlockingIOError("wire busy")
    raise OSError("wire ownership unknown")


def _check_wire_stamp(path: Path, fd: int, before) -> None:
    if _stamp(os.fstat(fd)) != _stamp(before) or _stamp(path.lstat()) != _stamp(before):
        raise BlockingIOError("wire changed")


def _redact_idle(path: Path, before, literals: list[bytes]) -> int:
    # Plan edits before acquiring a lease, so new writers wait only for the
    # actual writes. Never rename or truncate an append-only wire.
    edits = list(_wire_edits(path, literals))
    if not edits:
        return 0
    # macOS exposes F_SETLEASE but rejects Linux write leases.
    lease = sys.platform == "linux" and hasattr(fcntl, "F_SETLEASE")
    if lease:
        previous = signal.signal(signal.SIGIO, signal.SIG_IGN)
    try:
        with os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK), "r+b") as stream:
            fd = stream.fileno()
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if lease:
                # The kernel refuses this even for an idle, non-locking writer.
                fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
            _check_wire_stamp(path, fd, before)
            if not lease:
                _check_wire_owner(path, fd)
                _check_wire_stamp(path, fd, before)
            for offset, old, new, _ in edits:
                if lease and fcntl.fcntl(fd, fcntl.F_GETLEASE) != fcntl.F_WRLCK:
                    raise BlockingIOError("lease break requested")
                if os.pread(fd, len(old), offset) != old:
                    raise BlockingIOError("wire changed")
                remaining = memoryview(new)
                while remaining:
                    n = os.pwrite(fd, remaining, offset)
                    if not n:
                        raise OSError("short wire write")
                    remaining = remaining[n:]
                    offset += n
    finally:
        if lease:
            signal.signal(signal.SIGIO, previous)
    return sum(edit[3] for edit in edits)


@contextmanager
def _incident_file(path: Path):
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags, 0o600), "ab") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise OSError("unsafe incident file")
        yield stream


def _notice_marker(path: Path | None, *, busy: bool = False) -> Path:
    directory = cs.STATE_DIR / "kimi_warnings"
    if cs.STATE_DIR.is_symlink() or directory.is_symlink():
        raise OSError("unsafe notice directory")
    if path is None:
        return directory / "kimi-registry"
    session = hashlib.sha256(os.fsencode(path)).hexdigest()[:32]
    kind = "busy" if busy else "redact"
    return directory / f"kimi-{kind}-{session}"


def _clear_notice(path: Path | None = None) -> None:
    try:
        _notice_marker(path).unlink(missing_ok=True)
        if path is not None:
            _notice_marker(path, busy=True).unlink(missing_ok=True)
    except OSError as exc:
        cs.hook_log(f"kimi_scrub marker cleanup error: {type(exc).__name__}")


def _report_once(path: Path | None = None, *, busy: bool = False) -> None:
    # The timer has no interactive hook. Registry failures affect all wires.
    try:
        notice = _notice_marker(path, busy=busy)
        cs.STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        notice.parent.mkdir(mode=0o700, exist_ok=True)
        now = time.time()
        cutoff = now - NOTICE_PERIOD_SECONDS
        with _incident_file(notice) as marker:
            fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
            info = os.fstat(marker.fileno())
            # An empty busy marker dates the first deferral, even for a very old wire.
            if busy and not info.st_size and now - info.st_mtime < BUSY_GRACE_SECONDS:
                return
            if info.st_size and info.st_mtime > cutoff:
                return
            if path is None:
                detail = "registry_unavailable scan=skipped"
            else:
                session = notice.name.rsplit("-", 1)[1]
                reason = "wire_busy" if busy else "redact_error"
                detail = f"{reason} replacements=unconfirmed session={session} transcript_sanitized=unconfirmed"
            timestamp = time.strftime("%Y-%m-%d_%H:%M:%S")
            with _incident_file(cs.STATE_DIR / "incidents.log") as log:
                log.write(f"[{timestamp}] source=kimi_scrub detail={detail}\n".encode())
            # A failed append must leave the next timer run free to retry.
            marker.write(b"1")
        for old in notice.parent.iterdir():
            try:
                # Let busy wires due together report before pruning resets their grace period.
                expiry = cutoff - BUSY_GRACE_SECONDS if old.name.startswith("kimi-busy-") else cutoff
                if re.fullmatch(r"kimi-(?:redact|busy)-[0-9a-f]{32}", old.name) and old.lstat().st_mtime <= expiry:
                    old.unlink()
            except OSError:
                pass
    except OSError as exc:
        cs.hook_log(f"kimi_scrub incident error: {type(exc).__name__}")


def scrub_file(path: Path, rules=None, progress=None, snapshot=None) -> tuple[int, bool]:
    """Scan a single Kimi wire.jsonl and redact any matched credential literals.

    Returns (replaced_count, scan_complete).
    """
    try:
        before, raw = snapshot or _read_wire(path)
        hits, scan_complete = scan_file(path, rules, progress, raw)
    except Exception as exc:
        cs.hook_log(f"kimi_scrub scan error on {path}: {type(exc).__name__}")
        return 0, False

    if not hits:
        if scan_complete:
            _clear_notice(path)
        return 0, scan_complete

    if time.time() - before.st_mtime < QUIESCENCE_SECONDS:
        _report_once(path, busy=True)
        return 0, False

    literals = [w for w, _ in hits]
    try:
        replaced = _redact_idle(path, before, literals)
    except BlockingIOError:
        cs.hook_log(f"kimi_scrub deferred busy wire {path}")
        _report_once(path, busy=True)
        return 0, False
    except Exception as exc:
        cs.hook_log(f"kimi_scrub redact error on {path}: {type(exc).__name__}")
        _report_once(path)
        return 0, False

    if replaced > 0:
        _clear_notice(path)
        key_names = sorted({k for _, names in hits for k in names})
        cs.hook_log(
            f"kimi_scrub redacted path={path} matches={len(hits)} "
            f"replaced={replaced} keys={','.join(key_names[:20])}"
        )

    return replaced, scan_complete and replaced > 0


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def _scan_sessions(rules, state) -> int:
    # Cache only opaque proofs of clean, complete scans. A change to either
    # scanner, the manifest, the salt or the file invalidates the proof.
    manifests, salt, algorithm = rules
    scope = hmac.new(salt, digestmod=hashlib.sha256)
    scope.update(json.dumps([algorithm, manifests], sort_keys=True).encode())
    records = []
    start_at = 0
    if state:
        try:
            for source in (__file__, cs.__file__):
                scope.update(hashlib.sha256(Path(source).read_bytes()).digest())
            records = state.read().splitlines()
            # An optional first line rotates the queue, never authorizes a skip.
            if records and re.fullmatch(rb"@[0-9]{1,10}", records[0]):
                start_at = int(records[0][1:])
        except OSError:
            cs.hook_log("kimi_scrub state unreadable; scanning without cache")
            state = None
    known = set(records)
    pending = {line.partition(b":")[0]: line for line in records if line.startswith(b"+")}
    retained = set()
    total_replaced = 0
    files_scanned = 0
    incomplete = 0
    skipped = 0
    deferred = 0
    partial = 0
    resume_at = None

    start = time.monotonic()
    wires = sorted(KIMI_SESSIONS.glob("*/*/agents/main/wire.jsonl"))
    for offset in range(len(wires)):
        index = (start_at + offset) % len(wires)
        wire = wires[index]
        try:
            info, raw = _read_wire(wire)
            before = _stamp(info)
            progress = None
            if state:
                tag = scope.copy()
                tag.update(repr(before).encode())
                # Same-tick rewrites can preserve the stamp. Authenticate the exact bytes we scan.
                tag.update(raw)
                key = tag.hexdigest().encode()
                if key in known:
                    retained.add(key)
                    skipped += 1
                    continue
                progress = ScanProgress(key, pending)
            # Without writable state there is no way to resume. After the
            # cutoff, keep valid proofs even for wires later in the list.
            if state and files_scanned and time.monotonic() - start >= RUN_BUDGET_SECONDS:
                if resume_at is None:
                    resume_at = index
                if progress.windows is not None:
                    retained.add(progress.record())
                deferred += 1
                continue
            files_scanned += 1
            replaced, scan_complete = scrub_file(wire, rules, progress, (info, raw))
            total_replaced += replaced
            if not scan_complete:
                incomplete += 1
            if state and not replaced and _stamp(wire.lstat()) == before:
                if not scan_complete:
                    if progress.windows is None:
                        continue
                    partial += 1
                    key = progress.record()
                retained.add(key)
                if key not in known:
                    # Publish each checkpoint before the next expensive scan.
                    state.write(key + b"\n")
                    state.flush()
                    known.add(key)
        except Exception as exc:
            incomplete += 1
            cs.hook_log(f"kimi_scrub unexpected error on {wire}: {type(exc).__name__}")

    if state and (known != retained or resume_at is not None):
        state.seek(0)
        if resume_at is not None:
            state.write(f"@{resume_at}\n".encode())
        state.writelines(key + b"\n" for key in sorted(retained))
        state.truncate()
    elapsed = time.monotonic() - start
    cs.hook_log(
        f"kimi_scrub done files={files_scanned} replaced={total_replaced} "
        f"incomplete={incomplete} skipped={skipped} deferred={deferred} partial={partial} elapsed={elapsed:.2f}s"
    )
    return 0


def main() -> int:
    if KILL_SWITCH.exists() or not KIMI_SESSIONS.is_dir():
        return 0
    try:
        rules = scan_rules()
    except Exception as exc:
        cs.hook_log(f"kimi_scrub registry error: {type(exc).__name__}")
        rules = None
    if not rules:
        _report_once()
        return 0
    _clear_notice()
    try:
        STATE_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        state = os.fdopen(os.open(STATE_FILE, flags, 0o600), "r+b")
    except OSError:
        cs.hook_log("kimi_scrub state unavailable; scanning without cache")
        return _scan_sessions(rules, None)
    with state:
        info = os.fstat(state.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            return _scan_sessions(rules, None)
        try:
            fcntl.flock(state, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            cs.hook_log("kimi_scrub another scan is running")
            return 0
        except OSError:
            return _scan_sessions(rules, None)
        return _scan_sessions(rules, state)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (SystemExit, KeyboardInterrupt):
        raise
    except BaseException:
        try:
            cs.hook_log("kimi_scrub top_level_exception suppressed")
        except Exception:
            pass
        sys.exit(0)
