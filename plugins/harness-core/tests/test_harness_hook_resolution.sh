#!/bin/bash
# The dispatcher must resolve the same plugin root however it is invoked:
# by absolute path, through symlinks, by a name without a slash, with a
# doubled slash, and from a checkout that was moved.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SOURCE_HOOK="$HERE/../bin/harness-hook"
FIXTURE="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$FIXTURE"' EXIT

REPO="$FIXTURE/repo"
CORE="$REPO/plugins/harness-core"
mkdir -p "$CORE/bin" "$CORE/hooks" "$REPO/plugins/harness-rails/hooks" "$FIXTURE/links"
cp "$SOURCE_HOOK" "$CORE/bin/harness-hook"
chmod +x "$CORE/bin/harness-hook"
for plugin in harness-core harness-rails; do
  printf '%s\n' '#!/bin/bash' 'printf "%s|%s\n" "$CLAUDE_PLUGIN_ROOT" "$*"' \
    >"$REPO/plugins/$plugin/hooks/probe.sh"
done

fail=0
check() {
  local name="$1" expected="$2" actual="$3"
  if [[ "$actual" == "$expected" ]]; then
    printf 'ok   %s\n' "$name"
  else
    printf 'FAIL %s\n  expected: %s\n  actual:   %s\n' "$name" "$expected" "$actual"
    fail=1
  fi
}

want="$CORE|a b"
check absolute-path "$want" "$("$CORE/bin/harness-hook" harness-core hooks/probe.sh 'a b')"
check doubled-slash "$want" "$("$CORE/bin//harness-hook" harness-core hooks/probe.sh 'a b')"
check no-slash "$want" "$(cd "$CORE/bin" && bash harness-hook harness-core hooks/probe.sh 'a b')"
check dot-slash "$want" "$(cd "$CORE/bin" && ./harness-hook harness-core hooks/probe.sh 'a b')"

ln -s "$CORE/bin/harness-hook" "$FIXTURE/links/abs"
check absolute-symlink "$want" "$("$FIXTURE/links/abs" harness-core hooks/probe.sh 'a b')"
ln -s ../repo/plugins/harness-core/bin/harness-hook "$FIXTURE/links/rel"
ln -s rel "$FIXTURE/links/chain"
check relative-symlink-chain "$want" "$("$FIXTURE/links/chain" harness-core hooks/probe.sh 'a b')"
check symlink-no-slash "$want" "$(cd "$FIXTURE/links" && bash chain harness-core hooks/probe.sh 'a b')"

check other-plugin "$REPO/plugins/harness-rails|" \
  "$("$FIXTURE/links/abs" harness-rails hooks/probe.sh)"

mv "$REPO" "$FIXTURE/moved"
check moved-checkout "$FIXTURE/moved/plugins/harness-core|a b" \
  "$("$FIXTURE/moved/plugins/harness-core/bin/harness-hook" harness-core hooks/probe.sh 'a b')"

[[ "$fail" -eq 0 ]] || exit 1
printf 'test_harness_hook_resolution: PASS\n'
