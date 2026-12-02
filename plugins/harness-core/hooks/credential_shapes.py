"""Credential shapes shared with hippocampus.parsers.credential_shapes.

The canonical file lives in claude-harness, plugins/harness-core/hooks.
Offsets refer to the original text; callers can count or redact without logging it.
"""
from __future__ import annotations

import re
from typing import Iterator, NamedTuple


class Hit(NamedTuple):
    kind: str
    start: int
    end: int
    value_start: int
    value_end: int


# Cheap literal guards avoid running every regex over every message. If the
# guard is empty, a separator or other dedicated guard is checked below.
def _rule(kind: str, needle: str, expression: str):
    return kind, needle, re.compile(expression, re.ASCII)


_RULES = (
    _rule("anthropic-key", "sk-ant-", r"sk-ant-[A-Za-z0-9_-]{20,}"),
    _rule("openrouter-key", "sk-or-", r"sk-or-[A-Za-z0-9_-]{20,}"),
    _rule("openai-proj-key", "sk-proj-", r"sk-proj-[A-Za-z0-9_-]{20,}"),
    _rule("openai-key", "sk-", r"sk-[A-Za-z0-9]{32,}"),
    _rule("google-key", "AIza", r"AIza[A-Za-z0-9_-]{35}"),
    _rule("github-finegrained", "github_pat_", r"github_pat_[A-Za-z0-9_]{50,}"),
    _rule("github-refresh", "ghr_", r"ghr_[A-Za-z0-9]{36,}"),
    _rule("github-pat", "gh", r"gh[posu]_[A-Za-z0-9]{30,}"),
    _rule("aws-akid", "A", r"(?:AKIA|ASIA)[0-9A-Z]{16}"),
    _rule("cloudflare-user", "cfut_", r"cfut_[A-Za-z0-9_-]{20,}"),
    _rule("cloudflare-api", "cfat_", r"cfat_[A-Za-z0-9]{20,}"),
    _rule("stripe", "k_live_", r"[sr]k_live_[A-Za-z0-9]{20,}"),
    _rule("tailscale", "tskey-", r"tskey-[A-Za-z0-9_-]{20,}"),
    _rule("huggingface", "hf_", r"\bhf_[A-Za-z0-9]{30,}"),
    _rule("age-secret", "AGE-SECRET-KEY-1", r"AGE-SECRET-KEY-1[0-9A-Z]{50,}"),
    _rule("slack", "x", r"(?:xoxe[.-](?:xox[bp]-|xapp-)?|xox[abposr]-|xapp-|xwfp-)[A-Za-z0-9._-]{10,}"),
    _rule("supabase", "-auth-token", r"sb-[a-z0-9]{8,}-auth-token"),
    _rule("clinic-mcp", "cmcp_", r"cmcp_(?=[A-Za-z0-9_-]*[A-Z])[A-Za-z0-9_-]{11,}"),
    _rule("jwt", "eyJ", r"eyJ[A-Za-z0-9_=-]{10,}\.(?:eyJ[A-Za-z0-9_=-]{10,}|[A-Za-z0-9_-]{20,})\.[A-Za-z0-9_=-]{10,}"),
    _rule("discord-webhook", "/api/webhooks/", r"https?://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\d+/(?P<value>[A-Za-z0-9_-]{40,})"),
    _rule("discord-bot", ".", r"\b[MNO][A-Za-z0-9_-]{22,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}"),
    _rule("telegram-bot", ":", r"(?<!\d)\d{6,12}:[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])"),
    _rule("private-key-block", "PRIVATE KEY-----", r"-----BEGIN (?P<type>(?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?)PRIVATE KEY-----[\s\S]*?-----END (?P=type)PRIVATE KEY-----"),
    _rule("bearer-token", "", r"(?i:\bbearer)[ \t]+(?P<value>[A-Za-z0-9_.+/=-]{20,})"),
    _rule("url-creds", "://", r"(?i:https?|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp|ftp|libsql)://[^:/@\s<>]+:(?P<value>[^@\s<>]+)@"),
    _rule("url-creds-path", "", r"(?i:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp|libsql)[-:_]{2,3}[^:/@\s<>]+:(?P<value>[^@/\s<>]+)@"),
)
_ASSIGN_KINDS = ("env-secret-assign", "hex-secret-assign", "line-channel-assign",
                 "password-assign", "api-key-assign")
KINDS = tuple(kind for kind, _, _ in _RULES) + _ASSIGN_KINDS
# Match a whole identifier once, including prefixes/suffixes and optional
# quotes around keys in JSON/YAML. A word boundary avoids quadratic retries
# on long opaque strings (logs routinely contain base64-encoded attachments).
_ASSIGN = re.compile(r"""\b([a-zA-Z_][a-zA-Z0-9_-]*)(?:\\?["'])?[ \t]*[=:][ \t]*""", re.ASCII)
_VALUE = re.compile(r"""[^\s'"`;<>]+""")
_VARIABLE = re.compile(r"\$(?:[A-Za-z_]\w*|\{[A-Za-z_]\w*\})")
_GENERIC = re.compile(r"token|secret|passw(?:or)?d|api[_-]?key|private[_-]?key|access[_-]?key", re.I | re.ASCII)
_LEGACY = re.compile(r"^[A-Z_]*(?:KEY|CREDENTIAL|PWD|AUTH|CERT|PRIVATE)[A-Z_]*$")
_LINE = re.compile(r"(?:line[_-]?)?channel[_-]?(?:access[_-]?token|secret)$", re.I | re.ASCII)
_HEX = re.compile(r"[a-fA-F0-9]{32,}")
_PLACEHOLDER = re.compile(r"(?i:your[_-].*[_-]here|x{4,}|changeme|placeholder|dummy|example|test-token)")
_ASSIGN_WORDS = ("token", "secret", "passw", "key", "credential", "pwd", "auth", "cert", "private")


_END_QUOTE = {q: re.compile(f"[{q}\\r\\n]") for q in ('"', "'")}


def _quoted_end(text: str, start: int, quote: str, escaped: bool) -> int:
    # Binary quotes in serialized JSON have one extra escaping layer.
    position = start
    while True:
        match = _END_QUOTE[quote].search(text, position)
        if not match:
            return len(text)
        stop = match.start()
        if text[stop] != quote:
            return stop
        before = stop
        while before > start and text[before - 1] == "\\":
            before -= 1
        if (stop - before) % (4 if escaped else 2) == (1 if escaped else 0):
            return stop - int(escaped)
        position = stop + 1


def _assignment_hits(text: str) -> Iterator[Hit]:
    for match in _ASSIGN.finditer(text):
        label = match[1]
        lower = label.lower()
        is_hex_key = lower in {"key", "token", "secret", "password"}
        if lower == "nopasswd" or not (is_hex_key or _GENERIC.search(label) or _LEGACY.fullmatch(label) or lower.endswith("pwd")):
            continue
        start = match.end()
        if start == len(text):
            continue
        escaped = text.startswith(('\\"', "\\'"), start)
        quote = text[start + int(escaped)]
        if quote in "\"'":
            start += 1 + int(escaped)
            end = _quoted_end(text, start, quote, escaped)
        else:
            value = _VALUE.match(text, start)
            if value is None:
                continue
            end = value.end()
        value = text[start:end]
        if (value.startswith(("[REDACTED", "<REDACTED")) or
                _PLACEHOLDER.fullmatch(value) or _VARIABLE.fullmatch(value)):
            continue
        if is_hex_key and quote not in "\"'":
            # Prose punctuation after a digest is outside the scalar.
            hex_match = _HEX.match(text, start, end)
            if hex_match and all(c in ".,:)]}" for c in text[hex_match.end():end]):
                end = hex_match.end()
                value = text[start:end]
        if _LINE.fullmatch(label):
            kind = "line-channel-assign"
        elif is_hex_key and _HEX.fullmatch(value):
            kind = "hex-secret-assign"
        elif lower.endswith(("password", "passwd", "pwd")) and lower != "nopasswd":
            kind = "password-assign"
        elif lower.replace("-", "").replace("_", "") in {"apikey", "secretkey", "accesstoken", "authtoken"}:
            kind = "api-key-assign"
        elif _GENERIC.search(label) or _LEGACY.fullmatch(label):
            kind = "env-secret-assign"
        else:
            continue
        if len(value) >= (6 if kind == "password-assign" else 16):
            yield Hit(kind, match.start(), end, start, end)


def iter_hits(text: str | None) -> Iterator[Hit]:
    """Yield non-overlapping secret spans in source order, with context spans."""
    if not text:
        return
    hits = []
    folded = text.lower()
    for kind, needle, pattern in _RULES:
        if needle and needle not in text:
            continue
        if kind == "url-creds-path" and "@" not in text:
            continue
        if kind == "bearer-token" and "bearer" not in folded:
            continue
        for match in pattern.finditer(text):
            start, end = match.span("value") if "value" in pattern.groupindex else match.span()
            value = text[start:end]
            if value.startswith(("[REDACTED", "<REDACTED")) or _PLACEHOLDER.fullmatch(value):
                continue
            hits.append(Hit(kind, match.start(), match.end(), start, end))
    if ("=" in text or ":" in text) and any(word in folded for word in _ASSIGN_WORDS):
        hits.extend(_assignment_hits(text))
    # Providers precede assignments for equal spans. Merge partial overlaps
    # so a wider quoted assignment or multiline PEM can never leak a suffix.
    pending = None
    for hit in sorted(hits, key=lambda h: (h.value_start, -h.value_end)):
        if pending and hit.value_start < pending.value_end:
            if hit.value_end > pending.value_end:
                pending = Hit(pending.kind, min(pending.start, hit.start), max(pending.end, hit.end),
                              pending.value_start, hit.value_end)
            continue
        if pending:
            yield pending
        pending = hit
    if pending:
        yield pending


def scrub_text(text: str | None) -> str | None:
    if not text:
        return text
    chunks = []
    pos = 0
    for hit in iter_hits(text):
        chunks.extend((text[pos:hit.value_start], f"[REDACTED:{hit.kind}]"))
        pos = hit.value_end
    return "".join(chunks) + text[pos:] if chunks else text


def has_credential(text: str | None) -> bool:
    return next(iter_hits(text), None) is not None
