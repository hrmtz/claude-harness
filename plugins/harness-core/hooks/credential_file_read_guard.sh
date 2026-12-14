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

GUARD_START=$SECONDS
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

if ! TOOL_NAME=$(parse_tool_name) || ! FILE_PATH=$(parse_tool_file_path_strict); then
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
    REMOTE) [ "$TOOL_NAME" = Grep ] || exit 0 ;;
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
# Keep this check even when no matching file currently exists.
if [ "$CLASSIFICATION" -ne 0 ]; then
  GLOB_HIT=1
  GREP_GLOB=$(_hook_input | jq -r '
    (.tool_input.glob // .toolInput.glob // "") |
    if type == "string" and utf8bytelength <= 4096 then . else error("invalid glob") end
  ' 2>/dev/null) || GLOB_HIT=0
  if [ -n "$GREP_GLOB" ]; then
    # Process substitution hid matcher errors. A timeout or incomplete expansion must deny.
    GLOB_CANDIDATES=$(python3 -IS - "$GREP_GLOB" <<'PY' 2>/dev/null
import re, signal, sys
from fnmatch import fnmatchcase
from functools import lru_cache

# Reserve 3s for rg and the rest of the 5s hook for parsing and the deny response.
signal.signal(signal.SIGALRM, lambda *_: sys.exit(1))
signal.setitimer(signal.ITIMER_REAL, 0.5)

def expand(g, depth=0):
    m = re.search(r"\{([^{}]*)\}", g)
    if not m:
        return [g]
    if depth >= 32:
        sys.exit(1)
    out = []
    for alt in m.group(1).split(","):
        out += expand(g[:m.start()] + alt + g[m.end():], depth + 1)
        if len(out) > 64:
            sys.exit(1)
    return out
# Sample names stand in for "any credential file"; the classifier then
# confirms each. A glob that also matches ordinary files (`*`, `*e*`) is a
# broad search, handled by enumerating the files below.
CRED = [".env", ".env.prod", ".env.local", "x.pem", "x.key", "x.p12", "x.pfx",
        "credentials.json", "credentials.yaml", "rclone.conf", ".netrc"]
CRED_PATHS = [".aws/credentials", ".cloudflared/x.json"]
ORDINARY = ["x.py", "README.md", "main.go", "a.txt", "index.ts", "x.sh"]
NAME_DEFINED = {"credentials.json", "credentials.yaml", "rclone.conf", ".netrc",
                ".env", ".env.prod", ".env.local"}
STEM = re.compile(r"cred|rclone|netrc|env", re.I)
range_budget = 65536
@lru_cache(maxsize=128)
def gtokens(g):
    """Glob -> tokens: ('*',) | ('?',) | ('c', ch) | ('set', chars, negated)."""
    global range_budget
    out, i = [], 0
    while i < len(g):
        ch = g[i]
        if ch == "*":
            if not (out and out[-1] == ("*",)):
                out.append(("*",))
            i += 1
        elif ch == "?":
            out.append(("?",)); i += 1
        elif ch == "[" and "]" in g[i + 2:]:
            j = g.index("]", i + 2)
            body = g[i + 1:j]
            neg = body[:1] in ("!", "^")
            if neg:
                body = body[1:]
            chars, k = set(), 0
            while k < len(body):
                if k + 2 < len(body) and body[k + 1] == "-":
                    codes = range(ord(body[k]), ord(body[k + 2]) + 1)
                    range_budget -= len(codes)
                    if range_budget < 0:
                        sys.exit(1)
                    chars.update(map(chr, codes))
                    k += 3
                else:
                    chars.add(body[k]); k += 1
            out.append(("set", frozenset(chars), neg)); i = j + 1
        else:
            out.append(("c", ch)); i += 1
    return out
def one_char_overlap(a, b):
    if a[0] == "?" or b[0] == "?":
        return not (a[0] == "set" and not a[2] and not a[1]) and not (b[0] == "set" and not b[2] and not b[1])
    sa = ({a[1]}, False) if a[0] == "c" else (a[1], a[2])
    sb = ({b[1]}, False) if b[0] == "c" else (b[1], b[2])
    if not sa[1] and not sb[1]:
        return bool(sa[0] & sb[0])
    if sa[1] and sb[1]:
        return True
    pos, neg = (sa[0], sb[0]) if not sa[1] else (sb[0], sa[0])
    return bool(pos - neg)
def intersects(a, b):
    """Is there one string both globs match? DP over (i, j) positions."""
    seen, todo = set(), [(0, 0)]
    while todo:
        i, j = todo.pop()
        if (i, j) in seen:
            continue
        seen.add((i, j))
        if i == len(a) and j == len(b):
            return True
        ai = a[i] if i < len(a) else None
        bj = b[j] if j < len(b) else None
        if ai == ("*",):
            todo += [(i + 1, j)] + ([(i, j + 1)] if bj and bj != ("*",) else [])
        if bj == ("*",):
            todo += [(i, j + 1)] + ([(i + 1, j)] if ai and ai != ("*",) else [])
        if ai and bj and ai != ("*",) and bj != ("*",) and one_char_overlap(ai, bj):
            todo.append((i + 1, j + 1))
    return False
# Credential name families as globs, each with a classifier-confirmable sample.
BASE_FAMILIES = [(".env", ".env"), (".env.*", ".env.x"), ("credentials.*", "credentials.x"),
                 ("rclone.conf", "rclone.conf"), (".netrc", ".netrc"),
                 ("*.pem", "x.pem"), ("*.key", "x.key"), ("*.p12", "x.p12"), ("*.pfx", "x.pfx")]
PATH_FAMILIES = [("*.aws/credentials", ".aws/credentials"),
                 ("*.cloudflared/*.json", "x/.cloudflared/x.json")]
TEMPLATE = re.compile(r"\.env\.(example|sample|template|dist|test|local-example)$")
if "\\" in sys.argv[1]:
    print(".env")  # escapes are not modelled by the matchers below: fail closed
    sys.exit(0)
for g in expand(sys.argv[1]):
    if g.startswith("!"):
        continue  # ripgrep exclusion: selects nothing
    base = g.rstrip("/").rsplit("/", 1)[-1]
    if any(fnmatchcase(o, base) for o in ORDINARY):
        continue
    # Exact: could any name this glob selects be a credential name? Catches
    # `.e?v.staging`, `.e[!a]v.x`, `.e*v.prod` that a representative misses.
    bt, gt = gtokens(base), gtokens(g.strip("/"))
    for fam, sample in BASE_FAMILIES:
        if fam.startswith(".env") and TEMPLATE.search(base):
            continue  # template files (.env.example ...) are not credentials
        if not fam.startswith("*") and base.startswith("*"):
            # A leading `*` may absorb only a proper prefix of the family stem:
            # `*ials.json` reaches credentials.json, `*.e?v.x` reaches .env.x,
            # but `*.environment.ts` does not become credentials.environment.ts
            # (that would make every `*.<ext>` glob a credential glob).
            rest = gtokens(base.lstrip("*"))
            # stem = the name part before the extension/suffix (`.env`,
            # `credentials`, `rclone`, `.netrc`); tail = the rest (`.*`, `.conf`)
            dot = fam.find(".", 1)
            stem = fam if dot < 0 else fam[:dot]
            tail = fam[len(stem):]
            # the part left to the glob must still hold a stem character, so
            # `*.conf` / `*.json` (extension only) do not count
            if any(intersects(rest, gtokens(stem[k:] + tail))
                   for k in range(len(stem)) if re.search(r"[A-Za-z0-9]", stem[k:])):
                print(sample)
            continue
        if intersects(bt, gtokens(fam)):
            print(sample)
    for fam, sample in PATH_FAMILIES:
        # Leave a bare `*.json` to the actual file enumeration below.
        if "/" not in g.strip("/"):
            continue
        if intersects(gt, gtokens(fam)):
            print(sample)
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
) || GLOB_HIT=0
    while IFS= read -r _cand; do
      [ -n "$_cand" ] || continue
      classify_credential_path "$_cand" && { GLOB_HIT=0; break; }
    done <<< "$GLOB_CANDIDATES"
  fi
  if [ "$GLOB_HIT" -eq 0 ]; then
    CLASSIFICATION=0
    REASON="credential file glob"
    FILE_PATH="(Grep glob)"
  fi
fi

# Issue #364: Grep includes hidden files, and a positive glob can override ignores.
# An empty NUL record is proof of completion. EOF alone may mean a failed helper.
if [ "$TOOL_NAME" = Grep ]; then
  REASON="credential file"
  if [ "$CLASSIFICATION" -ne 0 ]; then
    CLASSIFICATION=0
    REASON="unverified Grep scope (try a narrower path or glob)"
    while LC_ALL=C IFS= read -r -d '' candidate; do
      if [ -z "$candidate" ]; then
        CLASSIFICATION=10
        break
      fi
      classify_credential_path "$candidate"
      case $? in
        10|11) ;;
        *) REASON="credential file"; break ;;
      esac
    done < <(_hook_input | python3 -IS "$(dirname "$0")/grep_files.py" \
      "$FILE_PATH" "$((SECONDS - GUARD_START))" 2>/dev/null)
  fi
  FILE_PATH="(Grep glob)"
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
