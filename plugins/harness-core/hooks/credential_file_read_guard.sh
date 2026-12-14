#!/bin/bash
# PreToolUse Read hook: block full-file Read of plain credential SoT files.
#
# 背景: 2026-05-11 incident #21 で Read tool が .env 全 32 行を会話ログに dump、
# 7 key 漏洩 (TURSO_TOKEN / CLOUDFLARE_TUNNEL_TOKEN / R2 secret / etc)。
# scrub hook (= PostToolUse credential_value_scrub) は 4 key 未登録で覆えなかった。
#
# 防御方針: そもそも credential SoT を Read tool に流さない。 構造把握は
# `grep -c <KEY> <file>` (件数のみ) / `cut -d= -f1 <file>` (key 名のみ) に置換。
# ⚠ `grep -n <KEY>` は match 行全体 (= 値込み) を出すので NG (gh #15 訂正)。
#
# Issue #108: read acknowledgement is not disclosure authorization. A legacy
# ~/.claude/state/cred_read_ack marker never permits tool/model-visible output.
#
# coverage: .env / .env.<suffix> / rclone.conf / .netrc / .aws/credentials /
#           .cloudflared/*.json / *.pem / *.key / *.p12

classify_credential_path() {
  local path="$1"

  case "$path" in
    *.env.example | *.env.template | *.env.sample | *.env.dist | *.env.test | *.env.local-example)
      return 11
      ;;
  esac

  case "$path" in
    .env | */.env)
      REASON=".env (= plain credential SoT)"
      return 0
      ;;
    .env.* | */.env.*)
      REASON=".env.<suffix> (= environment-specific credentials)"
      return 0
      ;;
    credentials.* | */credentials.*)
      REASON="credentials.<suffix> (= credential artifact)"
      return 0
      ;;
    rclone.conf | */rclone.conf | *.config/rclone/rclone.conf)
      REASON="rclone.conf (= R2/S3 secret access key)"
      return 0
      ;;
    .aws/credentials | */.aws/credentials)
      REASON="AWS credentials"
      return 0
      ;;
    .netrc | */.netrc)
      REASON=".netrc (= HTTP basic auth credentials)"
      return 0
      ;;
    */.cloudflared/*.json)
      REASON="cloudflared tunnel credentials"
      return 0
      ;;
    *.pem | *.key | *.p12 | *.pfx)
      REASON="private key file"
      return 0
      ;;
  esac

  return 10
}

if [ "$#" -gt 0 ]; then
  if [ "$#" -ne 2 ] || [ "$1" != "--classify-path" ] || [ -z "$2" ]; then
    printf '%s\n' "CREDENTIAL_CLASSIFIER_INVALID_INVOCATION" >&2
    exit 64
  fi
  classify_credential_path "$2"
  exit $?
fi

source "$(dirname "$0")/lib.sh"

MAX_HOOK_INPUT_BYTES=4194304
if ! HOOK_INPUT=$(head -c $((MAX_HOOK_INPUT_BYTES + 1))); then
  printf '%s\n' "credential read guard input acquisition failed; refusing tool execution" >&2
  exit 2
fi
HOOK_INPUT_BYTES=$(LC_ALL=C printf '%s' "$HOOK_INPUT" | wc -c)
if [ "$HOOK_INPUT_BYTES" -gt "$MAX_HOOK_INPUT_BYTES" ]; then
  printf '%s\n' "credential read guard input exceeds size limit; refusing tool execution" >&2
  exit 2
fi
if [ -z "$HOOK_INPUT" ] || ! printf '%s' "$HOOK_INPUT" \
    | jq -e -s 'length == 1 and (.[0] | type == "object")' >/dev/null 2>&1; then
  printf '%s\n' "credential read guard input validation failed; refusing tool execution" >&2
  exit 2
fi

if ! FILE_PATH=$(parse_tool_file_path_strict); then
  printf '%s\n' "credential read guard path parsing failed; refusing tool execution" >&2
  exit 2
fi
# Grep may omit path (searches cwd); keep going so its glob is still checked.
[ -z "$FILE_PATH" ] && FILE_PATH="."

# MCP filesystem tools commonly use file:// URIs. URI schemes and hostnames are
# case-insensitive. Decode only local file URIs; remote resources remain outside
# this local-file guard. Decoder failure is distinct from an intentional remote.
if [[ "$FILE_PATH" == *://* ]]; then
  if ! URI_RESULT=$(python3 - "$FILE_PATH" <<'PY' 2>/dev/null
import sys
from urllib.parse import unquote, urlparse
u = urlparse(sys.argv[1])
scheme = u.scheme.lower()
if scheme != "file":
    print("REMOTE")
elif u.netloc and (u.hostname or "").lower() != "localhost":
    print("REMOTE")
elif not u.path:
    raise ValueError("local file URI has no path")
else:
    decoded = unquote(u.path)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
        raise ValueError("local file URI contains unsupported control characters")
    print("LOCAL:" + decoded)
PY
  ); then
    printf '%s\n' "credential read guard URI decoding failed; refusing tool execution" >&2
    exit 2
  fi
  case "$URI_RESULT" in
    LOCAL:*) FILE_PATH="${URI_RESULT#LOCAL:}" ;;
    REMOTE) exit 0 ;;
    *)
      printf '%s\n' "credential read guard URI classification failed; refusing tool execution" >&2
      exit 2
      ;;
  esac
fi

classify_credential_path "$FILE_PATH"
CLASSIFICATION=$?

# Issue #363 (audit 2026-08-03 #3): the lexical name may be an alias. Classify the
# resolved target too, so `notes.txt -> .env` (or a symlinked parent directory)
# is refused like the direct path. The resolved path is never printed.
if [ "$CLASSIFICATION" -eq 10 ] || [ "$CLASSIFICATION" -eq 11 ]; then
  RESOLVED=$(python3 -c 'import os,sys; p=os.path.expanduser(sys.argv[1]); print(os.path.realpath(p) if os.path.lexists(p) else "")' "$FILE_PATH" 2>/dev/null)
  if [ -n "$RESOLVED" ] && [ "$RESOLVED" != "$FILE_PATH" ]; then
    classify_credential_path "$RESOLVED"
    RC=$?
    if [ "$RC" -eq 0 ]; then
      CLASSIFICATION=0
      REASON="$REASON (via symlink)"
    fi
  fi
fi

# Issue #362 (audit 2026-08-03 #2): Grep returns matching lines, so a glob that
# selects credential files inside a directory is the same read as Read on them.
# The glob is expanded ({a,b} alternatives) and matched (fnmatch) against sample
# credential names, each confirmed by classify_credential_path, so `**/.env*`,
# `.e?v` and `*.pem` deny while `*.environment.ts` or `test_credentials.py` do not.
# ponytail: a bare directory search still relies on ripgrep's hidden/ignored
# skipping plus the PostToolUse scrubbers.
if [ "$CLASSIFICATION" -ne 0 ]; then
  GREP_GLOB=$(_hook_input | jq -r '.tool_input.glob // .toolInput.glob // empty' 2>/dev/null)
  GLOB_HIT=1
  if [ -n "$GREP_GLOB" ]; then
    while IFS= read -r _cand; do
      [ -n "$_cand" ] || continue
      classify_credential_path "$_cand" && { GLOB_HIT=0; break; }
    done < <(python3 - "$GREP_GLOB" <<'PY' 2>/dev/null
import re, sys
from fnmatch import fnmatchcase
def expand(g):
    m = re.search(r"\{([^{}]*)\}", g)
    if not m:
        return [g]
    out = []
    for alt in m.group(1).split(","):
        out += expand(g[:m.start()] + alt + g[m.end():])
    return out[:64]
# Sample names stand in for "any credential file"; the classifier then
# confirms each. A glob that also matches ordinary files (`*`, `*e*`) is a
# broad search, handled like a directory search (see ponytail note above).
CRED = [".env", ".env.prod", ".env.local", "x.pem", "x.key", "x.p12", "x.pfx",
        "credentials.json", "credentials.yaml", "rclone.conf", ".netrc"]
CRED_PATHS = [".aws/credentials", ".cloudflared/x.json"]
ORDINARY = ["x.py", "README.md", "main.go", "a.txt", "index.ts", "x.sh"]
NAME_DEFINED = {"credentials.json", "credentials.yaml", "rclone.conf", ".netrc",
                ".env", ".env.prod", ".env.local"}
STEM = re.compile(r"cred|rclone|netrc|env", re.I)
for g in expand(sys.argv[1]):
    if g.startswith("!"):
        continue  # ripgrep exclusion: selects nothing
    base = g.rstrip("/").rsplit("/", 1)[-1]
    if any(fnmatchcase(o, base) for o in ORDINARY):
        continue
    for name in CRED:
        # Extension-defined samples (x.pem, x.key...) match on extension alone.
        # Name-defined ones need the glob to point at the name, so `*.json` or
        # `*.conf` (generic extensions) do not stand for credentials.json.
        if name in NAME_DEFINED and base.startswith("*") and not STEM.search(base):
            continue
        if fnmatchcase(name, base):
            print(name)
    for path in CRED_PATHS:
        if fnmatchcase(path, g) or fnmatchcase("x/" + path, g):
            print(path)
    # Literal names go to the classifier as-is (a literal .env.<suffix>, a/credentials.toml),
    # and a wildcard glob also sends its de-wildcarded remainder, so names
    # outside the sample list still classify.
    if not re.search(r"[*?\[]", g):
        print(g.strip("/"))
        print(base)
    else:
        # De-wildcarded remainder of the whole glob and of its basename, kept
        # alongside the sample probe (deny if either hits): `*.env.staging` ->
        # `.env.staging`. Negated classes become a neutral char, a class its
        # first char, `?` a neutral char.
        for cand in (g, base):
            c = re.sub(r"\[[!^][^\]]*\]", "x", cand)
            c = re.sub(r"\[([^\]])[^\]]*\]", r"\1", c)
            c = c.replace("?", "x").replace("*", "").strip("/")
            if c:
                print(c)
PY
)
  fi
  if [ "$GLOB_HIT" -eq 0 ]; then
    CLASSIFICATION=0
    REASON="credential file glob"
    FILE_PATH="(Grep glob)"
  fi
fi

case "$CLASSIFICATION" in
  0) ;;
  10|11) exit 0 ;;
  *)
    printf '%s\n' "credential read guard classification failed; refusing tool execution" >&2
    exit 2
    ;;
esac

# ----------------------------------------
# Block + alternative action
# ----------------------------------------
if [ -e "$STATE_DIR/cred_read_ack" ]; then
  hook_log "credential_file_read_guard" \
    "legacy read marker ignored for classified path (READ_ACK_DOES_NOT_AUTHORIZE_OUTPUT)"
fi
MSG="READ_ACK_DOES_NOT_AUTHORIZE_OUTPUT — Read of $REASON refused: $FILE_PATH
To check a key without exposing its value: use a count-only check or list key names only. For real use, inject with 'sops exec-env <file> <repo-baked-consumer>' and keep the consumer from printing the value. Never use a matching-line grep because it prints the value.
For Edit: locate line numbers without reading values, then Edit with bounded surrounding context.
Destination-bound delivery is not part of this slice; handle emergency access outside agent tool output."
emit_deny "$MSG"
