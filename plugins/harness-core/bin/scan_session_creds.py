#!/usr/bin/env python3
"""scan_session_creds.py — periodic leak-safe backstop scan of Claude session transcripts.

The live PostToolUse hook (credential_scrub.py) detects KNOWN credentials by HMAC-manifest
match — precise, but blind to NOVEL secrets not in the manifest. This periodic scan is the
broad-net BACKSTOP: it flags credential-SHAPED strings in the jsonl transcripts that slipped
past the live hook, with a false-positive allowlist tuned from observed FPs (grep regex
char-classes, doc placeholders, env-var refs, SQL format specifiers, the scrubber's own
markers). It is leak-safe: it prints only {file, line, pattern, sha256[:8], len} — NEVER the
matched value — so the audit log itself cannot leak.

Exit 0 when clean, 1 while hits remain, 2 on an incomplete scan without hits.
"""
import argparse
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

MAX_BYTES = 8_000_000  # skip pathological lines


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
    legacy_sha: str = ""


PEM_BOUNDARY = re.compile(r"(" + PATS["private_key"] + r")|(?<!\\)\\+(?:[rn]|u000[aAdD])|\Z")
PEM_QUOTE = re.compile(r"""\\*(["'`])""")
PEM_CONTINUATION = re.compile(r"\s*(?:\\+(?:[rn]|u000[aAdD])|\Z)")
PEM_CODE = re.compile(
    r"""[\\'"`()\[\]{},:;\s]+|(?:[\w.]+\s*=\s*)?[\w.]+\([^\n]*\)[,;]?"""
    r"""|\[REDACTED\]|<REDACTED>"""
)


def pem_fragment(header, raw):
    """Return evidence, an empty string for a closed mention, or None to keep looking."""
    raw = re.sub(r"(?<!\\)\\+(?:t|u0009)", "\t", raw)
    quoted_body = re.fullmatch(r'\s*"([A-Za-z0-9+/=]+)"?\s*', raw)
    if quoted_body:
        return quoted_body[1]
    closing = re.search(r'(?<!\\)"', raw)
    text = raw[:closing.start() if closing else None].strip()
    if text.startswith(header.replace("BEGIN", "END")):
        return ""
    # A quoted mention or ordinary prose can precede a later body line.
    # Keep looking until the string ends. Ambiguous fragments remain hits.
    if not text:
        return "" if closing else None
    if len(text) < 1024 and not re.search(r"[A-Za-z0-9+/]{16,}", text):
        words = re.findall(r"\b[A-Za-z]{1,15}\b", text)
        prose = (len(words) >= 2 and re.search(r"\s", text)
                 and any(word.islower() or word.istitle() for word in words))
        if prose or PEM_CODE.fullmatch(text):
            return "" if closing else None
    return text


def scan_pem(line, ln, file_id, pending):
    start = 0
    for boundary in PEM_BOUNDARY.finditer(line):
        if pending:
            source_line, header = pending
            body = pem_fragment(header, line[start:boundary.start()])
            if body:
                value = header + "\n" + body
                digest = hashlib.sha256(value.encode()).hexdigest()[:8]
                old = hashlib.sha256(header.encode()).hexdigest()[:8]
                yield Hit(file_id, source_line, "private_key", digest, len(value), old)
            if body is not None:
                pending = None
        start = boundary.end()
        if boundary[1]:
            pending = ln, boundary[1]
            # A standalone quoted line can still introduce another line of key material.
            quote = PEM_QUOTE.match(line, boundary.end())
            if quote and boundary.start() and line[boundary.start() - 1] == quote[1]:
                if PEM_CONTINUATION.match(line, quote.end()):
                    start = quote.end()
                else:
                    pending = None
    return pending


def scan_file(path, file_id, errors):
    pending = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for ln, line in enumerate(f, 1):
            if len(line) > MAX_BYTES:
                errors.append("oversized line")
                if pending:
                    source_line, header = pending
                    sha = hashlib.sha256(header.encode()).hexdigest()[:8]
                    yield Hit(file_id, source_line, "private_key", sha, len(header))
                    pending = None
                continue
            for name, pat in PATS.items():
                if name == "private_key":
                    if pending or "-----BEGIN " in line:
                        pending = yield from scan_pem(line, ln, file_id, pending)
                    continue
                for m in re.finditer(pat, line):
                    s = m.group(0)
                    if not is_benign(s, line[:m.start()]):
                        yield Hit(file_id, ln, name, hashlib.sha256(s.encode()).hexdigest()[:8], len(s))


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


def scan(root, days, pending, errors):
    cutoff = time.time() - days * 86400 if days else 0
    files = {}
    visited = set()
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

    # Old caches and moved files need one lookup outside the normal window.
    missing = set().union(*(pending[key] for key in pending.keys() - files.keys()))
    for file_id, path in files.items():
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


def report(hits):
    lines = [f"Session transcript backstop: {len(hits)} unresolved hit(s)"]
    for h in hits:
        lines.append(f"file={h.file_id} line={h.line} {h.pattern} sha256={h.sha} len={h.size}")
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
    errors = []
    hits = list(scan(args.root, args.days, pending, errors))
    if errors:
        print(f"WARNING: scan incomplete ({len(errors)} errors), previous findings retained", file=sys.stderr)
        if args.seed:
            return 2
    if args.seed:
        reported.update(h.sha for h in hits)
        print(f"Seeded {len(hits)} hit(s) for issue deduplication. Subsequent scans still alert.")
    elif hits:
        print(report(hits))
        notify(args, hits, reported)
    elif not errors and not args.quiet:
        print("clean — no credential-shaped hits in scanned transcripts")
    if not args.all_hits and (hits or not errors):
        # Only a complete scan can retire old findings. Remember new ones
        # even on partial scans so they cannot age out of the next window.
        if not errors:
            pending.clear()
        for hit in hits:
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
    ap.add_argument("--root", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--days", type=float, default=0, help="recent days plus unresolved files (0=all)")
    ap.add_argument("--state", default=DEFAULT_STATE, help="pending file IDs and reported digests")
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
