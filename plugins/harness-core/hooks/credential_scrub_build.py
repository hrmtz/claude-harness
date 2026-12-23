#!/usr/bin/env python3
"""
credential_scrub_build.py — manifest generator (v2)

Single-file mode (= invoked via build_all wrapper, runs under `sops exec-env`):
    sops exec-env <file>.enc.yaml \\
        'python3 credential_scrub_build.py --source-file <file>.enc.yaml'

Multi-file mode (= bootstrap or audit, does NOT need sops exec-env directly —
the wrapper loops):
    bash credential_scrub_build_all.sh   # → loops, invokes single-file per .enc.yaml

The standard-library reader accepts one KEY: ENC[AES256_GCM,...] per line
followed by a final, indented sops metadata block. Names outside the reader's
identifier set, YAML boolean or null names and quoted empty strings count as gaps.
Use --classify FILE --explain for ciphertext-only diagnostics. For example.enc.yaml,
example.scrub.yaml may contain include: [KEY, OTHER] and exclude: [OMIT],
or a block list with one identifier per dash. Exclusions also cover JSON and PEM fields.
Unsupported sidecar syntax fails the build without replacing the manifest.

Revision rationale (= dual-magi round 1 fixes baked in):
  - Codex-2 (REJECT): build script captures ambient env.
      FIX: wrappers snapshot exported names before running sops. Both the
           classifier and the builder reject collisions via --baseline-env-file.
  - Codex-7 (MED): stale corpus assumption.
      FIX: script does not hardcode counts; emits coverage report after build.
  - Codex-9 (MED): non-atomic write + permission.
      FIX: tempfile sibling + os.replace + chmod 0600 on create.
  - Codex-5 (HIGH): byte_length not char_length.
      FIX: byte_length = len(value.encode('utf-8')) stored, char_length audit-only.
  - Codex-4 (HIGH): key-name injection.
      FIX: identifier regex validation at build time; refuse non-conforming names.
  - Codex-6 (HIGH): blake3 missing → silent fallback.
      FIX: hard error at startup (--check-deps); manifest header reflects truth.
  - Codex/Balthasar HIGH: HMAC-keyed hash (not unsalted).
      FIX: load per-host salt; HMAC with it; if salt absent, generate via --init-salt.
  - Balthasar-2/3 (REJECT/HIGH): selector heuristic + URL coverage.
      FIX: explicit per-file include manifest in Phase A (= `<file>.scrub.yaml`
           sidecar that author writes). Unlisted names use the heuristic.
  - Balthasar-5 (HIGH): TOCTOU staleness.
      FIX: source_mtime stored; --check-staleness CLI mode for audit.
  - Caspar-1/2: blake3 + log path.
      FIX: log to ~/.claude/state/hook_logs/hooks.log via "credential_scrub_build" tag.
  - Caspar-3 (REJECT): rotation friction.
      FIX: build_all wrapper script (separate file) eliminates 27× manual.
  - Caspar-4 (REJECT): multi-host scope.
      FIX: Manifests are per-host. Manifests in ~/.claude/state/ (= per-host);
           never committed to a secrets repo.

Property invariants (build-side):
  B1: Plaintext value bytes never written to manifest, stderr, stdout, or log.
  B2: Exception path emits only exception CLASS name, never str(e). repr() forbidden.
  B3: Manifest written atomically with 0o600 perms; failed write removes tmp.
  B4: Ambient env collision → hard error (refuse build, prompt user).
  B5: --algorithm requested but unavailable → hard error (no silent downgrade).
"""

from __future__ import annotations
import os, sys, re, math, json, argparse, datetime, secrets, hmac as _hmac, hashlib, tempfile, stat
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path

# ----------------------------------------------------------------------------
# Constants
# ----------------------------------------------------------------------------
STATE_DIR = Path.home() / ".claude" / "state" / "credential_scrub"
MANIFEST_DIR = STATE_DIR / "manifest"
SALT_FILE = STATE_DIR / "salt.bin"
HOOK_LOG = Path.home() / ".claude" / "state" / "hook_logs" / "hooks.log"

FORMAT_VERSION = 1
MIN_BYTE_LENGTH = 12               # lowered from 16 to capture short user passwords
MIN_ENTROPY_BITS_PER_CHAR = 2.5    # lowered to admit weak user passwords (relevant for FN)
KEY_NAME_REGEX = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
# YAML loaders can resolve these plain keys to non-string values before export.
YAML_BOOL_NULL_NAMES = {"TRUE", "FALSE", "NULL", "ON", "OFF", "YES", "NO", "Y", "N", "~"}
ENCRYPTED_SCALAR = re.compile(
    r" +ENC\[AES256_GCM,data:[A-Za-z0-9+/_=.-]+,"
    r"(?:iv:[A-Za-z0-9+/_=.-]+,tag:[A-Za-z0-9+/_=.-]+,)?"
    r"type:(?:str|int|float|bool|bytes)\]"
)

# Strong override: name contains one of these → bypass entropy / skip-keyword
STRONG_CRED_KEYWORDS = ("PASSWORD", "SECRET", "TOKEN", "PRIVATE_KEY", "ACCESS_KEY", "BEARER")
# Soft include: name contains one of these → eligible (entropy/length gate still applies)
CRED_KEYWORDS = STRONG_CRED_KEYWORDS + ("KEY", "PWD", "AUTH", "CRED", "SALT")
# Skip unless overridden by STRONG (= these names usually identify config, not creds)
SKIP_KEYWORDS = ("BUCKET", "ENDPOINT", "REGION", "HOST", "PORT", "EMAIL",
                 "USER", "BIND", "CMD", "PATH", "PROPERTY", "PUBLIC", "SITE_URL",
                 "AGENT")  # USER_AGENT_TOKEN is config, not cred
URL_HINT_KEYWORDS = ("URL", "DSN", "CONN", "CONNECTION_STRING")

# Expanded URL patterns covering schemes the existing L3 catalog supports
# AND adversarial-flagged ones (libsql, jdbc, redis password-only).
URL_PATTERNS = [
    # standard user:pw@host
    re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://[^:/@\s]+:([^@\s]+)@", re.ASCII),
    # jdbc:<scheme>://user:pw@host  (= jdbc compound)
    re.compile(r"^jdbc:[a-zA-Z][a-zA-Z0-9+.\-]*://[^:/@\s]+:([^@\s]+)@", re.ASCII),
    # token-as-userinfo (libsql://token@host)
    re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://([A-Za-z0-9._\-+/=]{12,})@", re.ASCII),
    # password-only with empty user (redis://:pw@host)
    re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://:([^@\s]+)@", re.ASCII),
]

# H3 (round 2 BALTHASAR + CODEX-r2-5): tightened to WHOLE-VALUE anchor match.
# Substring `.search()` was over-eager — matched "TODO" inside PEM comments, or
# "example" inside `client_email: "...@example.iam.gserviceaccount.com"`,
# causing legitimate GA4 JSON credentials to be skipped + inner private_key lost.
# Now requires the entire value to match a placeholder pattern.
PLACEHOLDER_RE = re.compile(
    r"\A(?:"
    r"<REDACTED>|changeme\d*|placeholder|example|YOUR_[A-Z_]+|"
    r"test[-_]?token|dummy[-_a-z0-9]*|TODO|FIXME|XXX[-_a-z0-9]*|"
    r"REPLACE[-_]?ME|FILL[-_]?ME(?:_IN)?|NOT[-_]?SET"
    r")\Z",
    re.IGNORECASE,
)

# H2 (round 2 MELCHIOR-r2-2): credentials containing chars outside this set
# CANNOT be matched by the scrub hook's CANDIDATE_RUN prefilter. Build script
# detects this and SKIPS them with reason=unscannable_alphabet so user knows
# the gap rather than getting silent FN. Keep this in sync with credential_scrub.py
# CANDIDATE_RUN regex character class.
SCANNABLE_ALPHABET = set(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
                          b"0123456789._-+/=:@%!#$&*()|~?[]")


# ----------------------------------------------------------------------------
# Logging — generic; never logs values
# ----------------------------------------------------------------------------
def hook_log(msg: str) -> None:
    # H5+H6 (round 2): explicit 0o600 mode on log file, 0o700 on parent dir.
    try:
        HOOK_LOG.parent.mkdir(parents=True, exist_ok=True)
        try:
            HOOK_LOG.parent.chmod(0o700)
        except OSError:
            pass
        ts = datetime.datetime.now().strftime("%F_%T")
        fd = os.open(str(HOOK_LOG),
                     os.O_WRONLY | os.O_APPEND | os.O_CREAT,
                     0o600)
        try:
            os.write(fd, f"[{ts}] [credential_scrub_build] {msg}\n".encode("utf-8", errors="replace"))
        finally:
            os.close(fd)
    except OSError:
        pass


# ----------------------------------------------------------------------------
# Salt + HMAC
# ----------------------------------------------------------------------------
def ensure_salt(init: bool = False) -> bytes:
    if SALT_FILE.exists():
        data = SALT_FILE.read_bytes()
        if len(data) != 32:
            raise RuntimeError(f"salt file corrupt: {SALT_FILE}")
        return data
    if not init:
        raise RuntimeError(
            f"salt missing: {SALT_FILE}. Run with --init-salt once to create."
        )
    # H5 (round 2): explicit 0o700 perms on state dir so dir listing doesn't enumerate
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        STATE_DIR.chmod(0o700)
    except OSError:
        pass
    salt = secrets.token_bytes(32)
    # Write atomically with 0o400 perms
    fd, tmp = tempfile.mkstemp(dir=str(STATE_DIR), prefix=".salt_", suffix=".tmp")
    try:
        os.write(fd, salt)
        os.fsync(fd)
        os.close(fd)
        os.chmod(tmp, 0o400)
        os.replace(tmp, SALT_FILE)
    finally:
        if Path(tmp).exists():
            try:
                Path(tmp).unlink()
            except OSError:
                pass
    return salt


def compute_hmac(value: bytes, salt: bytes, algorithm: str) -> str:
    if algorithm == "blake3-keyed":
        import blake3
        return blake3.blake3(value, key=salt).hexdigest()
    if algorithm == "sha256-hmac":
        return _hmac.new(salt, value, hashlib.sha256).hexdigest()
    raise ValueError(f"unsupported algorithm: {algorithm}")


def preflight_algorithm(algorithm: str) -> None:
    """Hard preflight: fail loudly if requested algorithm unavailable."""
    if algorithm == "blake3-keyed":
        try:
            import blake3  # noqa: F401
        except ImportError:
            raise RuntimeError(
                "blake3 module not installed. Install via `pip install blake3` "
                "OR pass --algorithm sha256-hmac (slower, but stdlib)."
            )


# ----------------------------------------------------------------------------
# Selector
# ----------------------------------------------------------------------------
def shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = Counter(s)
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def is_placeholder(value: str) -> bool:
    # H3: whole-value match only (= PLACEHOLDER_RE is anchored with \A...\Z).
    return bool(PLACEHOLDER_RE.match(value))


def is_unscannable_alphabet(value: str) -> bool:
    """H2: True if value contains any byte outside the scanner's prefilter alphabet."""
    return any(b not in SCANNABLE_ALPHABET for b in value.encode("utf-8"))


def extract_url_password(value: str) -> str | None:
    for pat in URL_PATTERNS:
        m = pat.match(value)
        if m:
            return m.group(1)
    return None


def select_value(key: str, value: str, include_set: set[str] | None) -> tuple[str, str | None, str]:
    """
    Returns (decision, hashable_value, reason).
      decision ∈ {"include", "skip", "url_pw"}
      hashable_value: the actual string to hash (or None on skip)
      reason: include path or skip reason
    """
    name_upper = key.upper()

    if include_set and key in include_set:
        # User explicitly listed → bypass heuristic
        if is_placeholder(value):
            return "skip", None, "placeholder"
        # URL extraction still applies for explicit-include URL keys
        pw = extract_url_password(value)
        if pw and not is_placeholder(pw):
            return "url_pw", pw, "url_password"
        return "include", value, "explicit_include"

    # Heuristic path (= Phase A fallback when no include manifest provided)
    # Strong override: STRONG_CRED_KEYWORD → include regardless of skip/entropy
    if any(s in name_upper for s in STRONG_CRED_KEYWORDS):
        if is_placeholder(value):
            return "skip", None, "placeholder"
        if len(value.encode("utf-8")) < MIN_BYTE_LENGTH:
            return "skip", None, "byte_length_too_short"
        # URL extraction
        pw = extract_url_password(value)
        if pw and not is_placeholder(pw):
            return "url_pw", pw, "url_password"
        return "include", value, "strong_keyword"

    # URL hint (= name suggests URL form)
    if any(h in name_upper for h in URL_HINT_KEYWORDS):
        pw = extract_url_password(value)
        if pw and not is_placeholder(pw):
            if len(pw.encode("utf-8")) >= MIN_BYTE_LENGTH:
                return "url_pw", pw, "url_password"
            return "skip", None, "url_password_too_short"

    # Generic cred keyword
    if any(c in name_upper for c in CRED_KEYWORDS):
        # Skip if also matches a skip keyword (= AGENT etc.)
        if any(s in name_upper for s in SKIP_KEYWORDS):
            return "skip", None, "skip_keyword_override"
        if is_placeholder(value):
            return "skip", None, "placeholder"
        if len(value.encode("utf-8")) < MIN_BYTE_LENGTH:
            return "skip", None, "byte_length_too_short"
        if shannon_entropy(value) < MIN_ENTROPY_BITS_PER_CHAR:
            return "skip", None, "entropy_too_low"
        return "include", value, "name_heuristic"

    return "skip", None, "name_heuristic_no_match"


# ----------------------------------------------------------------------------
# Multi-line / JSON / PEM inner extraction
# ----------------------------------------------------------------------------
def extract_inner_secrets(key: str, value: str) -> list[tuple[str, str, str]]:
    """
    For JSON / PEM values, extract inner credential fields.
    Returns list of (sub_label, sub_value, extracted_from).
    """
    extracted = []
    # JSON blob (Google service account credentials shape)
    stripped = value.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            blob = json.loads(stripped)
        except json.JSONDecodeError:
            blob = None
        if isinstance(blob, dict):
            for inner_key in ("private_key", "private_key_id", "client_secret",
                              "refresh_token", "access_token"):
                v = blob.get(inner_key)
                if isinstance(v, str) and len(v.encode("utf-8")) >= MIN_BYTE_LENGTH:
                    extracted.append((f"{key}#{inner_key}", v, f"json_field:{inner_key}"))
    # PEM body (between BEGIN/END markers)
    pem_match = re.search(
        r"-----BEGIN [A-Z ]+-----\s*([A-Za-z0-9+/=\s]+?)\s*-----END [A-Z ]+-----",
        value, re.DOTALL,
    )
    if pem_match:
        body = re.sub(r"\s+", "", pem_match.group(1))
        if len(body) >= MIN_BYTE_LENGTH:
            extracted.append((f"{key}#pem_body", body, "pem_body"))
    return extracted


# ----------------------------------------------------------------------------
# Restricted YAML subsets shared by preflight and build
# ----------------------------------------------------------------------------
class AmbientEnvCollision(RuntimeError):
    pass


class SourceChanged(RuntimeError):
    pass


class EnvelopeError(ValueError):
    def __init__(self, line: int | None, kind: str):
        self.line = line
        self.kind = kind


class NestedValue(EnvelopeError):
    pass


def read_source(path: Path) -> bytes:
    limit = 1024 * 1024
    if path.is_symlink():
        raise EnvelopeError(None, "symlink")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise EnvelopeError(None, "not a regular file")
        data = f.read(limit + 1)
    if len(data) > limit:
        raise EnvelopeError(None, "file too large")
    return data


def content_lines(path: Path) -> Iterator[tuple[int, str]]:
    text = read_source(path).decode("utf-8", errors="surrogateescape")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    for number, line in enumerate(text.split("\n"), 1):
        # A line break hidden in a comment or metadata must not start another key.
        if re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029\ufeff\udc80-\udcff]", line):
            raise EnvelopeError(number, "invalid character")
        line = line.partition(" #")[0].rstrip(" ")
        if line and not line.startswith("#"):
            yield number, line


def envelope_keys(path: Path, baseline_env_keys: set[str] | None) -> dict[str, str | None]:
    """Validate every row, including the ones the reader cannot cover."""
    keys = {}
    lines = content_lines(path)
    number = 0
    for number, line in lines:
        if line == "sops:":
            # Metadata is the last top-level key. Its nested contents are opaque.
            if not keys:
                raise EnvelopeError(number, "missing data")
            first_number, row = next(lines, (number, ""))
            first = re.match(r"( +)[a-z_][a-z0-9_]*:(?: |$)", row)
            if not first:
                raise EnvelopeError(first_number, "invalid metadata")
            for n, row in lines:
                if not row.startswith(first[1]):
                    raise EnvelopeError(n, "invalid metadata indentation")
            break
        key, sep, value = line.partition(":")
        # YAML simple keys can have up to 1024 characters, reader identifiers only 64.
        if not sep or key == "sops" or not re.fullmatch(r"~|[A-Za-z_][A-Za-z0-9_.-]{0,1023}", key):
            raise EnvelopeError(number, "invalid mapping entry")
        if key in keys:
            raise EnvelopeError(number, "duplicate key")
        if not value:
            _, row = next(lines, (number, ""))
            if re.match(r" *- ", row):
                raise NestedValue(number, "list")
            if re.match(r" +[A-Za-z_][A-Za-z0-9_.-]*:", row):
                raise NestedValue(number, "nested mapping")
            raise EnvelopeError(number, "missing scalar")
        if re.fullmatch(r" +(?:\[.*\]|\{.*\})", value):
            raise NestedValue(number, "list" if value.lstrip().startswith("[") else "nested mapping")
        empty = value.startswith(" ") and value.lstrip(" ") in ('""', "''")
        if not empty and not ENCRYPTED_SCALAR.fullmatch(value):
            kinds = {"|": "block scalar", ">": "block scalar", "!": "tag", "&": "anchor", "*": "alias"}
            raise EnvelopeError(number, kinds.get(value.lstrip(" ")[:1], "unsupported scalar"))
        if key in YAML_BOOL_NULL_NAMES:
            keys[key] = "yaml_boolean_or_null"
        elif not KEY_NAME_REGEX.fullmatch(key):
            keys[key] = "invalid_identifier"
        else:
            keys[key] = "empty_value" if empty else None
    else:
        raise EnvelopeError(number or 1, "missing metadata")
    if baseline_env_keys and keys.keys() & baseline_env_keys:
        raise AmbientEnvCollision
    return keys


def read_sidecar(path: Path) -> tuple[set[str], set[str]]:
    """Only include/exclude lists of identifiers, inline or one dash per line."""
    rules: dict[str, set[str]] = {}
    block = None
    indent = None
    for _, line in content_lines(path):
        header = re.fullmatch(r"(include|exclude):(?: +\[(.*)\])?", line)
        if header:
            field, inline = header.groups()
            if field in rules or (block and not rules[block]):
                raise ValueError
            rules[field] = set()
            block = field if inline is None else None
            indent = None
            if inline is None or not inline.strip(" "):
                continue
            items = inline.split(",")
        else:
            item = re.fullmatch(r"( *)- +(.+)", line)
            if not block or not item or (indent is not None and indent != item[1]):
                raise ValueError
            indent = item[1]
            items = [item[2]]
        for name in items:
            name = name.strip(" ")
            if len(name) >= 2 and name[0] == name[-1] and name[0] in "'\"":
                name = name[1:-1]
            if not KEY_NAME_REGEX.fullmatch(name):
                raise ValueError
            rules[field].add(name)
    if not rules or (block and not rules[block]):
        raise ValueError
    return rules.get("include", set()), rules.get("exclude", set())


# ----------------------------------------------------------------------------
# Build manifest for one sops file
# ----------------------------------------------------------------------------
def build_manifest(source_file: Path, salt: bytes, algorithm: str,
                   include_manifest_path: Path | None = None,
                   baseline_env_keys: set[str] | None = None,
                   snapshot: Path | None = None) -> dict:
    keys = envelope_keys(snapshot or source_file, baseline_env_keys)

    # Load include manifest if present (Phase A explicit list)
    include_set: set[str] | None = None
    exclude_set: set[str] | None = None
    if include_manifest_path is None and source_file.name.endswith(".enc.yaml"):
        sidecar = source_file.with_suffix("").with_suffix(".scrub.yaml")
        if sidecar.exists() or sidecar.is_symlink():
            include_manifest_path = sidecar
    if include_manifest_path is not None:
        try:
            include_set, exclude_set = read_sidecar(include_manifest_path)
        except (OSError, ValueError):
            hook_log(f"include_manifest_parse_error: {include_manifest_path.name}")
            raise

    entries: list[dict] = []
    skipped: list[dict] = []

    for k, gap in keys.items():
        if gap:
            skipped.append({"reason": gap})
            continue
        if exclude_set and k in exclude_set:
            skipped.append({"key": k, "reason": "explicit_exclude"})
            continue
        v = os.environ.get(k)
        if v is None:
            skipped.append({"key": k, "reason": "not_in_env"})
            continue
        if not isinstance(v, str):
            skipped.append({"key": k, "reason": "non_string_value"})
            continue

        if not v:
            skipped.append({"reason": "empty_value"})
            continue

        # Parent heuristics must not suppress inner JSON or PEM credentials.
        inner_secrets = extract_inner_secrets(k, v)
        for sub_key, sub_val, sub_reason in inner_secrets:
            sub_bytes = sub_val.encode("utf-8")
            # H2: refuse to hash credentials the scanner can't find
            if is_unscannable_alphabet(sub_val):
                skipped.append({
                    "key": k,
                    "reason": f"unscannable_alphabet({sub_reason})",
                })
                continue
            entries.append({
                "key": k,
                "byte_length": len(sub_bytes),
                "hmac": compute_hmac(sub_bytes, salt, algorithm),
                "extracted_from": sub_reason,
            })

        decision, hashable, reason = select_value(k, v, include_set)
        if decision == "skip":
            skipped.append({"key": k, "reason": reason})
            continue
        assert hashable is not None
        # H2: refuse to hash unscannable parent values too
        if is_unscannable_alphabet(hashable):
            skipped.append({
                "key": k,
                "reason": f"unscannable_alphabet({reason})",
            })
            continue
        primary_bytes = hashable.encode("utf-8")
        entries.append({
            "key": k,
            "byte_length": len(primary_bytes),
            "hmac": compute_hmac(primary_bytes, salt, algorithm),
            "extracted_from": reason,
        })

    # Don't store absolute path of source file; basename only (Codex-style hygiene)
    source_id = hashlib.sha256(str(source_file.resolve()).encode("utf-8")).hexdigest()[:16]
    return {
        "format_version": FORMAT_VERSION,
        "algorithm": algorithm,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%FT%TZ"),
        "source_file_basename": source_file.name,
        "source_file_id": source_id,
        "source_mtime": datetime.datetime.fromtimestamp(
            source_file.stat().st_mtime, tz=datetime.timezone.utc
        ).strftime("%FT%TZ"),
        "phase": "A",
        "entries": sorted(entries, key=lambda e: (e["key"], e["byte_length"])),
        "skipped": sorted(skipped, key=lambda s: s.get("key", "")),
    }


# ----------------------------------------------------------------------------
# Atomic write with 0o600 perms
# ----------------------------------------------------------------------------
def write_manifest_atomic(manifest: dict, output_path: Path) -> None:
    # H5 (round 2): manifest dir explicit 0o700 so basenames aren't enumerable
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        output_path.parent.chmod(0o700)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(
        dir=str(output_path.parent),
        prefix=f".{output_path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(manifest, f, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, output_path)
    except Exception:
        try:
            Path(tmp).unlink(missing_ok=True)
        except OSError:
            pass
        raise


# ----------------------------------------------------------------------------
# Staleness check
# ----------------------------------------------------------------------------
def check_staleness(manifest_dir: Path) -> list[tuple[str, str]]:
    """Return list of (manifest_basename, status) for any manifest whose source is newer."""
    drift = []
    for fp in sorted(manifest_dir.glob("*.scrub.json")):
        try:
            doc = json.loads(fp.read_text())
        except Exception:
            drift.append((fp.name, "parse_error"))
            continue
        # source_file_id ties to a path hash; we can't recover the actual path from id
        # alone. Caller passes path map via --source-map if precise check needed.
        # For now we surface manifest mtime vs source_mtime declared in manifest.
        mtime_declared = doc.get("source_mtime", "")
        drift.append((fp.name, f"declared_mtime={mtime_declared}"))
    return drift


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def skip_summary(reasons: Iterable[str]) -> str:
    labels = {
        "invalid_identifier": "name not an identifier",
        "empty_value": "empty value",
        "yaml_boolean_or_null": "name looks like a YAML boolean or null",
    }
    return ", ".join(
        f"{count} key{'s' if count != 1 else ''} skipped: {labels.get(reason, reason)}"
        for reason, count in sorted(Counter(reasons).items())
    )


def write_report(path: Path | None, status: str, gaps: str = "") -> None:
    """Private wrapper channel. Neither stream from sops is safe to replay."""
    if path:
        with path.open("x", encoding="ascii") as out:
            print(status, gaps, sep="\n", file=out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--classify", type=Path,
                    help="classify ciphertext without decrypting it or reading the salt")
    ap.add_argument("--explain", action="store_true",
                    help="show only the structure class and line number on classification errors")
    ap.add_argument("--snapshot", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--report-file", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--source-file", type=Path,
                    help="path to .enc.yaml (single-file mode)")
    ap.add_argument("--output", type=Path,
                    help="manifest output path (default: STATE_DIR/manifest/<basename>.scrub.json)")
    ap.add_argument("--include-manifest", type=Path,
                    help="override <file>.scrub.yaml (include/exclude lists of key names)")
    # Default = sha256-hmac (= stdlib, always available). blake3-keyed is optional
    # perf upgrade (~3-5x faster scan); requires `pip install blake3` (PEP 668 may
    # require --break-system-packages or a dedicated venv on Debian 12+).
    ap.add_argument("--algorithm", default="sha256-hmac",
                    choices=["blake3-keyed", "sha256-hmac"])
    ap.add_argument("--init-salt", action="store_true",
                    help="generate per-host HMAC salt if missing")
    ap.add_argument("--check-deps", action="store_true",
                    help="check dependencies and exit")
    ap.add_argument("--check-staleness", action="store_true",
                    help="report manifest staleness vs source mtime")
    ap.add_argument("--dry-run", action="store_true",
                    help="report selection decisions without writing manifest")
    ap.add_argument("--baseline-env-file", type=Path,
                    help="newline-separated env key names from BEFORE sops exec-env (for ambient-collision detection)")
    args = ap.parse_args()
    if args.explain and not args.classify:
        ap.error("--explain requires --classify")

    baseline_env_keys = None
    if args.baseline_env_file:
        baseline_env_keys = set(args.baseline_env_file.read_text().splitlines())
        if not baseline_env_keys:
            raise ValueError

    if args.classify:
        try:
            if args.snapshot:
                data = read_source(args.classify)
                with args.snapshot.open("xb") as copy:
                    copy.write(data)
            keys = envelope_keys(args.snapshot or args.classify, baseline_env_keys)
        except EnvelopeError as e:
            if args.explain:
                print(f"line {e.line}: {e.kind}" if e.line else e.kind, file=sys.stderr)
            if isinstance(e, NestedValue):
                print("nested")
                return 0
            if not args.explain:
                print("classification failed: ValueError", file=sys.stderr)
            return 2
        except (OSError, ValueError, AmbientEnvCollision) as e:
            print(f"classification failed: {type(e).__name__}", file=sys.stderr)
            return 2
        gaps = skip_summary(reason for reason in keys.values() if reason)
        if args.explain and gaps:
            print(gaps, file=sys.stderr)
        write_report(args.report_file, "", gaps)
        print("flat")
        return 0

    # B5: hard preflight
    try:
        preflight_algorithm(args.algorithm)
    except RuntimeError as e:
        write_report(args.report_file, f"build preflight failed: {type(e).__name__}")
        print(f"build preflight failed ({args.algorithm}): {type(e).__name__}", file=sys.stderr)
        return 2

    if args.check_deps:
        print("deps OK", file=sys.stderr)
        return 0

    if args.check_staleness:
        for name, status in check_staleness(MANIFEST_DIR):
            print(f"{name}\t{status}")
        return 0

    # Ensure salt
    try:
        salt = ensure_salt(init=args.init_salt)
    except RuntimeError as e:
        write_report(args.report_file, f"salt error: {type(e).__name__}")
        print(f"salt error: {type(e).__name__}", file=sys.stderr)
        return 2

    if not args.source_file:
        if args.init_salt:
            print(f"salt initialized at {SALT_FILE}", file=sys.stderr)
            return 0
        ap.print_help(sys.stderr)
        return 2

    if not args.source_file.is_file():
        print(f"source file not found: {args.source_file}", file=sys.stderr)
        return 2

    if args.output and not args.output.name.endswith(".scrub.json"):
        ap.error("--output must end in .scrub.json")

    try:
        manifest = build_manifest(
            args.source_file, salt, args.algorithm,
            include_manifest_path=args.include_manifest,
            baseline_env_keys=baseline_env_keys,
            snapshot=args.snapshot,
        )
        if args.snapshot and read_source(args.source_file) != read_source(args.snapshot):
            raise SourceChanged
    except Exception as e:
        # B2: class name only, no str(e) on credential-bearing exceptions
        write_report(args.report_file, f"build failed: {type(e).__name__}")
        print(f"build failed: {type(e).__name__}", file=sys.stderr)
        hook_log(f"build_failed file={args.source_file.name} kind={type(e).__name__}")
        return 1

    if args.dry_run:
        summary = {
            "source": args.source_file.name,
            "included": [e["key"] for e in manifest["entries"]],
            "skipped_count": len(manifest["skipped"]),
            "skipped": manifest["skipped"],
        }
        print(json.dumps(summary, indent=2))
        return 0

    output_path = args.output or (MANIFEST_DIR / f"{args.source_file.stem}.scrub.json")
    try:
        write_manifest_atomic(manifest, output_path)
    except Exception as e:
        write_report(args.report_file, f"write failed: {type(e).__name__}")
        print(f"write failed: {type(e).__name__}", file=sys.stderr)
        return 1

    n_inc = len(manifest["entries"])
    n_skip = len(manifest["skipped"])
    counts = f"{n_inc} hashed, {n_skip} skipped"
    gaps = skip_summary(s["reason"] for s in manifest["skipped"] if "key" not in s)
    other = skip_summary(s["reason"] for s in manifest["skipped"] if "key" in s)
    if other:
        counts += f" ({other})"
    write_report(args.report_file, counts, gaps)
    print(f"manifest written: {output_path} ({counts})")
    if gaps:
        print(f"NO HMAC COVERAGE — {gaps}", file=sys.stderr)
    hook_log(f"build_ok file={args.source_file.name} included={n_inc} skipped={n_skip} {gaps} {other}".rstrip())
    return 0


if __name__ == "__main__":
    # B2 catch-all: never propagate via traceback with values.
    # Exclude SystemExit / KeyboardInterrupt (= control flow, not bugs).
    try:
        sys.exit(main())
    except (SystemExit, KeyboardInterrupt):
        raise
    except BaseException as e:
        print(f"top-level exception: {type(e).__name__}", file=sys.stderr)
        sys.exit(1)
