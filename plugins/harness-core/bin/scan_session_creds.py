#!/usr/bin/env python3
"""scan_session_creds.py — periodic leak-safe backstop scan of Claude session transcripts.

The live PostToolUse hook (credential_scrub.py) detects KNOWN credentials by HMAC-manifest
match — precise, but blind to NOVEL secrets not in the manifest. This periodic scan is the
broad-net BACKSTOP: it flags credential-SHAPED strings in the jsonl transcripts that slipped
past the live hook, with a false-positive allowlist tuned from observed FPs (grep regex
char-classes, doc placeholders, env-var refs, SQL format specifiers, the scrubber's own
markers). It prints only {file, line, pattern, sha256[:8], len, ack} — NEVER the
matched value — so the audit log itself cannot leak.

Exit 0 when clean, 1 while hits remain, 2 on an incomplete scan without hits.
"""
import argparse
from collections import Counter
import fcntl
import hashlib
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple

# HIGH-SPECIFICITY provider-key formats ONLY. A periodic backstop must be near-zero-FP, so
# we DELIBERATELY drop generic `password=...`/`secret:...` assignment patterns (FP-hell: they
# fire on every code/doc/JSON field — that is exactly why the live hook is HMAC-manifest, not
# regex). These prefixed formats almost never appear except as a real leaked secret.
# `_B` = left word-boundary: the prefix must NOT be embedded inside a base64/identifier run
# (else `AIza`/`sk-` substrings inside binary/embedding blobs match — the observed FP class).
_B = r"(?<![A-Za-z0-9_/+=.-])"
PATS = {
    "anthropic_key": _B + r"sk-ant-(?:api|admin)?[0-9]{0,2}-[A-Za-z0-9_-]{80,}",
    "openai_key":    _B + r"sk-(?:proj-)?[A-Za-z0-9_-]{40,}",
    "stripe_live":   _B + r"(?:sk|rk)_live_[A-Za-z0-9]{20,}",
    "aws_akia":      _B + r"AKIA[0-9A-Z]{16}",
    "aws_secret":    r"aws_secret_access_key['\"]?\s*[=:]\s*['\"]?[A-Za-z0-9/+]{40}",
    "gh_token":      _B + r"(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})",
    "google_api":    _B + r"AIza[A-Za-z0-9_-]{35}",
    "slack_token":   _B + r"xox[baprs]-[0-9]{10,}-[A-Za-z0-9-]{20,}",
    "private_key":   r"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----",
    "jwt":           _B + r"eyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{30,}\.[A-Za-z0-9_-]{20,}",
}
# A hit is a FALSE POSITIVE if the matched span OR its immediate left-context contains any of
# these — i.e. it is a regex pattern / placeholder / env-ref / format-spec, not a real value.
BENIGN = (
    # placeholders / redaction markers
    "<", "«MASKED", "REDACTED", "example", "placeholder", "your-", "dummy", "changeme",
    "xxxx", "XXXX", "...", "<value>", "<PLAINTEXT>", "<your", "stripe_secret_key=sk_live_'",
    # regex / code artifacts (char-classes, quantifiers, compile calls)
    "[A-Za-z", "[a-z0-9", "[0-9A-Z", "{20,}", "{12,}", "{0,", "re.compile", "re.escape",
    "\\{", "[^", "grep -c", "grep -qiE", "oE '", "-oE",
    # env-var references / safe accessors (the VALUE is not present, only a reference)
    "${", "os.environ", "getenv", "sops exec-env", "PGPASSWORD=u", "PGPASSWORD\":", "=os.",
    # SQL / format specifiers
    "PASSWORD %L", "PASSWORD %%L", "PASSWORD '", "%L'", "%%L", "PASSWORD <",
    # this scanner's own pattern dict / docs
    "PATS =", "\"assignment\":", "pattern", "sha256",
)

MAX_BYTES = 8_000_000  # lines above this are windowed; they are not skipped
READ_CHUNK = 1_048_576
BENIGN_LEFT = 24
# Fixed widths only. A `{n,}` match that reaches the unread tail is extended
# until it ends, so the overlap stays finite and the fingerprint is complete.
_FIXED_WIDTHS = (len("-----BEGIN OPENSSH PRIVATE KEY-----"), len("AIza") + 35, len("AKIA") + 16)
WINDOW_OVERLAP = max(_FIXED_WIDTHS) + 1
WINDOW_CHARS = MAX_BYTES
_NEEDLES = ("sk-", "sk_live_", "rk_live_", "AKIA", "aws_secret_access_key", "github_pat_",
            "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "AIza", "xoxb-", "xoxa-", "xoxp-",
            "xoxr-", "xoxs-", "-----BEGIN ", ".eyJ")
_PREFILTER = re.compile("|".join(map(re.escape, sorted(_NEEDLES, key=len, reverse=True))))
_KEYS = [(name, re.compile(pat)) for name, pat in PATS.items() if name != "private_key"]
_PEM_RE = re.compile(PATS["private_key"])
PREFILTER_ENABLED = True


def is_benign(span: str, left: str) -> bool:
    ctx = left[-24:] + span
    return any(b in ctx for b in BENIGN)


DEFAULT_STATE = os.path.expanduser("~/.claude/state/session_cred_scan/seen.txt")


class Hit(NamedTuple):
    file_id: str
    line: int
    pattern: str
    sha: str
    size: int
    ack: str
    legacy_sha: str = ""


def ack_digest(file_id, line, offset, name, line_hash):
    identity = f"v1:{file_id}:{line}:{offset}:{name}:".encode()
    return hashlib.sha256(identity + line_hash).hexdigest()


class PendingPem(NamedTuple):
    line: int
    header: str
    ack: str
    evidence: str = ""


PEM_BOUNDARY = re.compile(r"(" + PATS["private_key"] + r")|(?<!\\)\\+(?:[rn]|u000[aAdD])|\Z")
PEM_CONTINUATION = re.compile(r"\s*(?:\\+(?:[rn]|u000[aAdD])|\Z)")
PEM_CLOSE = re.compile(r"""\\*(["'`)\]}])""")
PEM_PAIRS = {'"': '"', "'": "'", "`": "`", "(": ")", "[": "]", "{": "}"}
# #727: a marker is a hit only once a body line of 40+ base64 characters follows it.
# A search, not a full match: Read, cat -n, grep -n and diff prefix each line.
PEM_BODY = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/=]{40,}(?![A-Za-z0-9+/=])")
# An open marker in an over-limit line was not followed to its end: fail closed.
# The sentinel carries a digest of the line and position, not the path, so its
# fingerprint is unique per occurrence and survives a moved file. A body line
# found later replaces it.
PEM_UNSEEN = "\0"


def pem_unseen(line_hash, at):
    return PEM_UNSEEN + hashlib.sha256(line_hash + str(at).encode()).hexdigest()


def pem_literal_end(line, start, end):
    """Recognize only a whole delimited literal or a quoted, anchored pattern."""
    if start and line[start - 1] == "^" and line.startswith("$", end):
        start -= 1
        end += 1
    close = PEM_CLOSE.match(line, end)
    if start and close and PEM_PAIRS.get(line[start - 1]) == close[1]:
        return close.end()
    return None


def pem_hit(file_id, pending):
    value = pending.header
    if pending.evidence:
        value += "\n" + pending.evidence
    digest = hashlib.sha256(value.encode(errors="surrogateescape")).hexdigest()[:8]
    old = hashlib.sha256(pending.header.encode()).hexdigest()[:8]
    return Hit(file_id, pending.line, "private_key", digest, len(value), pending.ack, old)


def scan_pem(line, ln, file_id, pending):
    line_hash = hashlib.sha256(line.encode(errors="surrogateescape")).digest()
    if pending:
        # An independent JSONL record is not a continuation of a quoted example.
        if line.lstrip().startswith(("{", '"-----BEGIN ')):
            if pending.evidence:
                yield pem_hit(file_id, pending)
            pending = None
        else:
            # Bind the acknowledgement to every raw continuation, including blank lines.
            pending = pending._replace(ack=hashlib.sha256(bytes.fromhex(pending.ack) + line_hash).hexdigest())
    start = 0
    for boundary in PEM_BOUNDARY.finditer(line):
        if pending:
            segment = line[start:boundary.start()]
            body = re.sub(r"(?<!\\)\\+(?:t|u0009)", "\t", segment).strip()
            if body:
                footer = pending.header.replace("BEGIN", "END")
                if body == footer or (body.startswith(footer) and PEM_CLOSE.match(body, len(footer))):
                    if pending.evidence:
                        yield pem_hit(file_id, pending)
                    pending = None
                elif pending.evidence[:1] in ('', PEM_UNSEEN) and PEM_BODY.search(body):
                    pending = pending._replace(evidence=body)
            if boundary[1] and pending and pending.evidence:
                yield pem_hit(file_id, pending)
        start = boundary.end()
        if boundary[1]:
            end = pem_literal_end(line, boundary.start(), start)
            pending = None
            # A standalone quoted line can still introduce a separate body line.
            if end is None or PEM_CONTINUATION.match(line, end):
                ack = ack_digest(file_id, ln, boundary.start(), "private_key", line_hash)
                pending = PendingPem(ln, boundary[1], ack)
                start = end or start
    if pending and pending.evidence and line.lstrip().startswith("{"):
        yield pem_hit(file_id, pending)
        return None
    return pending


def _line_end(buf, pos):
    """Index just past the universal newline at or after pos, else None."""
    npos = buf.find("\n", pos)
    if npos < 0:
        rpos = buf.find("\r", pos)
        if rpos < 0 or rpos + 1 >= len(buf):
            return None
        return rpos + (2 if buf[rpos + 1] == "\n" else 1)
    rpos = buf.find("\r", pos, npos)
    if rpos < 0:
        return npos + 1
    return rpos + (2 if rpos + 1 == npos else 1)


def _read_chunk(handle, errors):
    try:
        return handle.read(READ_CHUNK)
    except OSError as exc:
        errors.append(exc)
        return None


def _fill(buf, pos, handle, errors):
    """Drop the consumed prefix once, then append one read. None means a read error."""
    if pos:
        buf = buf[pos:]
    nxt = _read_chunk(handle, errors)
    if nxt is None:
        return None, 0, None
    return buf + nxt, 0, nxt


def iter_lines(handle, errors):
    """Yield ('short', line) or ('chunk'/'long_end', text). Compact the buffer once per read."""
    buf, pos = "", 0
    while True:
        end = _line_end(buf, pos) if pos < len(buf) else None
        if end is not None and end - pos <= MAX_BYTES:
            yield "short", buf[pos:end]
            pos = end
            continue
        if end is None and len(buf) - pos <= MAX_BYTES:
            buf, pos, nxt = _fill(buf, pos, handle, errors)
            if nxt is None:
                return
            if nxt == "":
                if buf:
                    yield "short", buf
                return
            continue
        while True:
            end = _line_end(buf, pos) if pos < len(buf) else None
            if end is not None:
                if end > pos:
                    yield "chunk", buf[pos:end]
                buf, pos = buf[end:], 0
                yield "long_end", ""
                break
            limit = len(buf) - 1 if buf.endswith("\r") and len(buf) > pos else len(buf)
            if limit > pos:
                yield "chunk", buf[pos:limit]
            keep = buf[limit:]
            nxt = _read_chunk(handle, errors)
            if nxt is None:
                return
            if nxt == "":
                if keep:
                    yield "chunk", keep
                yield "long_end", ""
                return
            buf, pos = keep + nxt, 0


def _pem_closed(tail):
    """1 when the slice shows key material, 0 when a bare header is still open."""
    gen = scan_pem(tail[:512], 0, "", None)
    try:
        next(gen)
    except StopIteration as stop:
        return None if stop.value is None else int(bool(stop.value.evidence))
    return 1


class _LongLine:
    """Windowed scan of one over-limit line. Hits wait for the full-line hash."""

    def __init__(self, ln, file_id, pending):
        self.ln, self.file_id, self.pending = ln, file_id, pending
        self.hasher, self.buf, self.base, self.floor = hashlib.sha256(), "", 0, 0
        self.found, self.pem_at, self.open_pem, self.seen, self.lead = [], {}, {}, set(), None

    def feed(self, chunk):
        if not chunk:
            return
        self.hasher.update(chunk.encode(errors="surrogateescape"))
        if self.lead is None and (stripped := chunk.lstrip()):
            self.lead = stripped[:14]
        self.buf += chunk
        self._drain(False)

    def _drain(self, final):
        while final or len(self.buf) >= WINDOW_CHARS:
            stable = len(self.buf) if final else len(self.buf) - WINDOW_OVERLAP
            rel, hold = max(0, self.floor - self.base), None
            if not PREFILTER_ENABLED or _PREFILTER.search(self.buf):
                for name, cre in _KEYS:
                    for match in cre.finditer(self.buf):
                        start, end = match.start(), match.end()
                        if start < rel:
                            continue
                        if end > stable or (not final and end == len(self.buf)):
                            hold = start if hold is None else min(hold, start)
                            continue
                        at, text = self.base + start, match.group(0)
                        if (name, at) in self.seen or is_benign(text, self.buf[max(0, start - BENIGN_LEFT):start]):
                            continue
                        self.seen.add((name, at))
                        self.found.append((at, name, text))
                if "-----BEGIN " in self.buf:
                    for match in _PEM_RE.finditer(self.buf):
                        start = match.start()
                        if start < rel:
                            continue
                        if match.end() > stable:
                            hold = start if hold is None else min(hold, start)
                            continue
                        at = self.base + start
                        if at in self.pem_at:
                            continue
                        closed = _pem_closed(self.buf[start:])
                        if closed is None:
                            continue
                        if closed == 0 and not final and start + 128 > stable:
                            hold = start if hold is None else min(hold, start)
                            continue
                        if closed:
                            self.pem_at[at] = match.group(0)
                            self.open_pem.pop(at, None)
                        elif at not in self.open_pem:
                            self.open_pem[at] = match.group(0)
            if final:
                self.buf = ""
                return
            cut = stable if hold is None else min(stable, hold)
            drop = cut - BENIGN_LEFT
            if drop <= 0 or (hold is not None and cut <= rel):
                return
            self.floor, self.base, self.buf = self.base + cut, self.base + drop, self.buf[drop:]

    def finish(self):
        self._drain(True)
        line_hash, pending, lead = self.hasher.digest(), self.pending, self.lead or ""
        if pending and (lead.startswith("{") or lead.startswith('"-----BEGIN ')):
            if pending.evidence:
                yield pem_hit(self.file_id, pending)
            pending = None
        elif pending:
            # The over-limit line is not read for a body, so the open marker fails closed.
            ack = hashlib.sha256(bytes.fromhex(pending.ack) + line_hash).hexdigest()
            pending = pending._replace(ack=ack, evidence=pending.evidence or pem_unseen(line_hash, -1))
        rank = {name: i for i, name in enumerate(PATS)}
        rows = [(rank[name], at, name, text) for at, name, text in self.found]
        rows += [(rank["private_key"], at, "private_key", header) for at, header in self.pem_at.items()]
        for _, at, name, text in sorted(rows):
            ack = ack_digest(self.file_id, self.ln, at, name, line_hash)
            if name == "private_key":
                yield pem_hit(self.file_id, PendingPem(self.ln, text, ack))
            else:
                yield Hit(self.file_id, self.ln, name, hashlib.sha256(text.encode()).hexdigest()[:8], len(text), ack)
        if self.open_pem:
            if pending and pending.evidence:
                yield pem_hit(self.file_id, pending)
            # shortcut: only 512 characters after a marker are read, so an open marker
            # in an over-limit line is a hit even without a body line.
            opens = sorted(self.open_pem.items())
            for at, header in opens[:-1]:
                ack = ack_digest(self.file_id, self.ln, at, "private_key", line_hash)
                yield pem_hit(self.file_id, PendingPem(self.ln, header, ack, pem_unseen(line_hash, at)))
            at, header = opens[-1]
            ack = ack_digest(self.file_id, self.ln, at, "private_key", line_hash)
            pending = PendingPem(self.ln, header, ack, pem_unseen(line_hash, at))
        return pending


def scan_file(path, file_id, errors):
    pending, ln, long_line = None, 0, None
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
        for kind, data in iter_lines(f, errors):
            if kind == "chunk":
                if long_line is None:
                    ln += 1
                    long_line = _LongLine(ln, file_id, pending)
                long_line.feed(data)
                continue
            if kind != "short":
                pending = yield from long_line.finish()
                long_line = None
                continue
            ln += 1
            line = data
            if PREFILTER_ENABLED and pending is None and _PREFILTER.search(line) is None:
                continue
            line_hash = None
            for name, pat in PATS.items():
                if name == "private_key":
                    if pending or "-----BEGIN " in line:
                        pending = yield from scan_pem(line, ln, file_id, pending)
                    continue
                for m in re.finditer(pat, line):
                    s = m.group(0)
                    if not is_benign(s, line[max(0, m.start() - 24):m.start()]):
                        if line_hash is None:
                            line_hash = hashlib.sha256(line.encode(errors="surrogateescape")).digest()
                        ack = ack_digest(file_id, ln, m.start(), name, line_hash)
                        yield Hit(file_id, ln, name, hashlib.sha256(s.encode()).hexdigest()[:8], len(s), ack)
    if pending and pending.evidence:
        # A truncated paste that kept a body line is still key material.
        yield pem_hit(file_id, pending)


def load_ack(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="ascii") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError
            digests = {line.rstrip("\n") for line in f}
        if any(not re.fullmatch("[0-9a-f]{64}", value) for value in digests):
            raise ValueError
        return digests
    except (OSError, ValueError):
        print("WARNING: acknowledgement file unavailable or invalid, suppressing nothing", file=sys.stderr)
        return set()


def load_state(path):
    pending, reported = {}, set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                # Legacy entries have only a reported digest, no file ID.
                match = re.fullmatch(r"([0-9a-f]{8})(?: ([0-9a-f]{16}) ([01]))?", line.strip())
                if not match:
                    raise ValueError("invalid scan state")
                sha, file_id, sent = match.groups()
                pending.setdefault(file_id, set()).add(sha)
                if sent != "0":
                    reported.add(sha)
    except FileNotFoundError:
        pass
    return pending, reported


def save_state(path, pending, reported):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w") as out:
            for file_id, shas in pending.items():
                for sha in sorted(shas):
                    row = f"{sha} {file_id} {int(sha in reported)}" if file_id else sha
                    out.write(row + "\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _collect_root(root, files, visited, errors):
    for directory, dirs, names in os.walk(root, onerror=errors.append, followlinks=True):
        real = os.path.realpath(directory)
        if real in visited:
            dirs.clear()
            continue
        visited.add(real)
        for name in names:
            if name.endswith(".jsonl"):
                path = os.path.join(directory, name)
                file_id = hashlib.sha256(os.fsencode(os.path.abspath(path))).hexdigest()[:16]
                files[file_id] = path


def scan(roots, days, pending, errors, partial):
    if isinstance(roots, (str, bytes)):
        roots = [roots]
    cutoff = time.time() - days * 86400 if days else 0
    files = {}
    visited = set()
    for root in roots:
        _collect_root(root, files, visited, errors)

    # Old caches and moved files need one lookup outside the normal window.
    missing = set().union(*(pending[key] for key in pending.keys() - files.keys()))
    for file_id, path in files.items():
        before = len(errors)
        try:
            info = os.stat(path)
            if not stat.S_ISREG(info.st_mode):
                errors.append("not a regular transcript")
                continue
            aged = cutoff and file_id not in pending and info.st_mtime < cutoff
            if aged and not missing:
                continue
            for hit in scan_file(path, file_id, errors):
                # A legacy header digest can locate a key, never suppress its delivery.
                if not aged or hit.sha in missing or hit.legacy_sha in missing:
                    yield hit
        except OSError as exc:
            errors.append(exc)
        if len(errors) > before:
            partial.add(file_id)


def report(hits):
    lines = [f"Session transcript backstop: {len(hits)} unresolved hit(s)"]
    for h in hits:
        lines.append(f"file={h.file_id} line={h.line} {h.pattern} sha256={h.sha} len={h.size} ack={h.ack}")
    return "\n".join(lines)


def send(cmd):
    try:
        subprocess.run(cmd, check=True, timeout=40, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (OSError, subprocess.SubprocessError):
        print(f"WARNING: {cmd[0]} notification failed", file=sys.stderr)
        return False


def notify(args, hits, reported):
    if not args.gh_repo and not args.discord_channel:
        print("WARNING: unresolved hits with no external notification destination. "
              "Configure --gh-repo or --discord-channel.", file=sys.stderr)
    if args.gh_repo:
        # Deduplicate issue creation only. Failed and unsent digests remain eligible.
        fresh = {h.sha: h for h in hits if h.sha not in reported}
        if fresh:
            # Bound command and issue size. Any remainder is eligible next run.
            batch = list(fresh.values())[:100]
            body = ("Possible credential exposure in a session transcript. Values omitted. "
                    "File IDs are the first 16 hex digits of SHA-256 of the absolute path.\n\n"
                    f"```\n{report(batch)}\n```\n\n"
                    "- [ ] Verify real exposure vs false positive without printing the value\n"
                    "- [ ] Rotate any exposed credential through SOPS\n"
                    "- [ ] Scrub the transcript and verify with a fresh scan\n"
                    "- [ ] Close when resolved")
            title = f"Credential backstop: {len(batch)} new finding(s) in session transcripts"
            if send(["gh", "issue", "create", "--repo", args.gh_repo, "--title", title, "--body", body]):
                reported.update(h.sha for h in batch)
    if args.discord_channel:
        send(["discord-bot", "post", args.discord_channel, report(hits)[:1500]])


def run(args):
    pending, reported = ({}, set()) if args.all_hits else load_state(args.state)
    errors, partial = [], set()
    observed = list(scan(args.root, args.days, pending, errors, partial))
    hits = observed
    if args.ack_file:
        accepted = set() if args.all_hits else load_ack(args.ack_file)
        # A file read only in part may hold content its acknowledgements never covered.
        hits = [h for h in observed if h.file_id in partial or h.ack not in accepted]
        print(f"Acknowledged hits suppressed: {len(observed) - len(hits)}")
        if accepted and not errors:
            reported.intersection_update(h.sha for h in hits)
    if errors:
        # Class names only: exception text can carry transcript paths.
        kinds = Counter(e if isinstance(e, str) else type(e).__name__ for e in errors)
        summary = ", ".join(f"{kind}={n}" for kind, n in sorted(kinds.items()))
        print(f"WARNING: scan incomplete ({len(errors)} errors: {summary}), previous findings retained",
              file=sys.stderr)
        if args.seed:
            return 2
    if args.seed:
        reported.update(h.sha for h in hits)
        print(f"Seeded {len(hits)} hit(s) for issue deduplication. Subsequent scans still alert.")
    elif hits:
        print(report(hits))
        notify(args, hits, reported)
    elif not errors and not args.quiet and not observed:
        print("clean — no credential-shaped hits in scanned transcripts")
    if not args.all_hits and (observed or not errors):
        # Only a complete scan can retire old findings. Remember new ones
        # even on partial scans so they cannot age out of the next window.
        if not errors:
            pending.clear()
        # Acknowledgements are reversible, including outside the --days window.
        for hit in observed:
            pending.setdefault(hit.file_id, set()).add(hit.sha)
        try:
            save_state(args.state, pending, reported)
        except OSError:
            print("WARNING: scan state could not be saved", file=sys.stderr)
            errors.append("state write")
    if hits and not args.seed:
        return 1
    return 2 if errors else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", action="append", default=None,
                    help="transcript directory; repeat to scan more than one "
                         "(default: ~/.claude/projects)")
    ap.add_argument("--days", type=float, default=0, help="recent days plus unresolved files (0=all)")
    ap.add_argument("--state", default=DEFAULT_STATE, help="pending file IDs and reported digests")
    ap.add_argument("--ack-file", default=os.getenv("SESSION_CRED_SCAN_ACK_FILE"),
                    help="reviewed false positives, one exact ack digest per line")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--all-hits", action="store_true", help="ignore the cache and leave it unchanged")
    mode.add_argument("--seed", action="store_true", help="baseline without alerting on this run")
    ap.add_argument("--quiet", action="store_true", help="omit clean reports")
    ap.add_argument("--no-discord", action="store_true")
    ap.add_argument("--no-gh", action="store_true")
    ap.add_argument("--gh-repo", default=os.getenv("SESSION_CRED_SCAN_GH_REPO"))
    ap.add_argument("--discord-channel", default=os.getenv("SESSION_CRED_SCAN_DISCORD_CHANNEL"))
    ap.add_argument("--gh-issue", help="explicit issue number for --selftest only")
    ap.add_argument("--selftest", action="store_true", help="send a labelled test to configured destinations")
    args = ap.parse_args()
    if not args.root:
        args.root = [os.path.expanduser("~/.claude/projects")]
    if not math.isfinite(args.days) or args.days < 0:
        ap.error("--days must be finite and non-negative")
    if args.no_gh:
        args.gh_repo = None
    if args.no_discord:
        args.discord_channel = None
    if args.selftest:
        msg = "[SELFTEST] Session credential backstop notification test"
        if not args.gh_repo and not args.discord_channel:
            ap.error("selftest requires a notification destination")
        if args.gh_repo and not (args.gh_issue and args.gh_issue.isdigit()):
            ap.error("selftest with GitHub requires --gh-issue")
        ok = True
        if args.gh_repo:
            ok = send(["gh", "issue", "comment", args.gh_issue, "--repo", args.gh_repo, "-b", msg])
        if args.discord_channel:
            ok = send(["discord-bot", "post", args.discord_channel, msg]) and ok
        return 0 if ok else 2
    try:
        if args.all_hits:
            return run(args)
        args.state = os.path.abspath(args.state)
        if args.ack_file and os.path.realpath(args.ack_file) in (
            os.path.realpath(args.state), os.path.realpath(args.state + ".lock")
        ):
            ap.error("--ack-file must be separate from the state file and its lock")
        if os.path.lexists(args.state) and not stat.S_ISREG(os.lstat(args.state).st_mode):
            ap.error("--state must be a regular file")
        os.makedirs(os.path.dirname(args.state), mode=0o700, exist_ok=True)
        with open(args.state + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return run(args)
    except (OSError, ValueError) as exc:
        print(f"WARNING: backstop incomplete ({type(exc).__name__})", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
