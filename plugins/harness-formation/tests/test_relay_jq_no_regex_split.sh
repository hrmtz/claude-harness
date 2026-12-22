#!/usr/bin/env bash
# Regression guard for the WSL-host-heavy incident (2026-09-18):
# mailbox_relay.sh computed the mailbox seq high-water with
#   jq -Rs '[splits("\n") | ...]'
# jq 1.7's splits() is the ONIGURUMA regex splitter; on a slurped ~1MB log it
# took ~4s/call vs ~0.01s for the literal split("\n")[] (~400x). The relay
# driver re-runs this every <=1s (inotify -t 1 backstop), so a 4s scan burns
# one core continuously. Two live relays pegged two cores for days.
#
# The pathology is invisible on small fixtures (a tiny log parses fast even with
# splits), so this is a STATIC guard: no jq call in bin/ or lib/ may use the
# regex splits() at all. Use the literal split("\n") instead.
#
# Run: bash plugins/harness-formation/tests/test_relay_jq_no_regex_split.sh
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$HERE/.."
FAIL=0

# Match every call of the regex splitter, whatever its argument: splits( or
# splits ( with whitespace before the parenthesis. Nothing in bin/ or lib/
# needs it (#332). Not matched: a longer name ending in "splits" (nosplits()
# and the literal split(.
PATTERN='(^|[^A-Za-z0-9_])splits[[:space:]]*[(]'

# Self-check: each regex spelling is flagged, the safe forms are not.
for bad in 'splits("\n")' 'splits ("\\n")' "splits('\\u000a')" 'x|splits($re)'; do
  printf '%s\n' "$bad" | grep -qE "$PATTERN" || { echo "FAIL guard misses: $bad"; FAIL=1; }
done
for ok in 'split("\n")[]' 'nosplits(1)' '.splitsize'; do
  if printf '%s\n' "$ok" | grep -qE "$PATTERN"; then echo "FAIL guard flags: $ok"; FAIL=1; fi
done

hits="$(grep -rnE "$PATTERN" "$ROOT/bin" "$ROOT/lib" 2>/dev/null || true)"
if [[ -n "$hits" ]]; then
  printf '\033[31mFAIL\033[0m regex splits() reintroduced — use split("\\n")[] (jq splits() is ~400x slower on large slurp):\n%s\n' "$hits"
  FAIL=1
else
  printf '\033[32mPASS\033[0m no jq regex splits() in bin/ or lib/\n'
fi

exit "$FAIL"
