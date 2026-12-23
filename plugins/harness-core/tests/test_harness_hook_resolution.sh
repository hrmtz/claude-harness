#!/bin/bash
# The dispatcher must resolve the same plugin root however it is invoked:
# by absolute path, through symlinks, by a name without a slash, with a
# doubled slash, and from a checkout that was moved. Its dirname-free fast
# path must give the same exit status and output as the original
# $(dirname ...) code, which a reference copy with the fast path disabled
# still runs.
set -euo pipefail
# Byte characters for every expectation; cases that need a locale set their own.
export LC_ALL=C

HERE="$(cd "$(dirname "$0")" && pwd)"
SOURCE_HOOK="$HERE/../bin/harness-hook"
FIXTURE="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$FIXTURE"' EXIT

REF_HOOK="$FIXTURE/ref-hook"
sed -e 's/^if hh_fast_path_ok /if false \&\& hh_fast_path_ok /' "$SOURCE_HOOK" >"$REF_HOOK"
[[ "$(grep -c '^if false && hh_fast_path_ok ' "$REF_HOOK")" -eq 2 ]] || {
  echo "FAIL could not disable both fast paths in the reference copy"
  exit 1
}

REPO="$FIXTURE/repo"
CORE="$REPO/plugins/harness-core"
mkdir -p "$CORE/bin" "$CORE/hooks" "$REPO/plugins/harness-rails/hooks" "$FIXTURE/links"
cp "$SOURCE_HOOK" "$CORE/bin/harness-hook"
chmod +x "$CORE/bin/harness-hook"
for plugin in harness-core harness-rails; do
  printf '%s\n' '#!/bin/bash' 'printf "%s|%s\n" "$CLAUDE_PLUGIN_ROOT" "$*"' \
    >"$REPO/plugins/$plugin/hooks/probe.sh"
done
printf '%s\n' '#!/bin/bash' 'printf "%s\n" "${REPLY-unset}"' >"$CORE/hooks/reply.sh"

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

# same NAME DISPATCHER_FILE CMD...: run CMD with DISPATCHER_FILE holding the
# reference copy, then the dispatcher under test (cp keeps the inode, so hard
# links follow), and compare exit status and stdout.
same() {
  local name="$1" file="$2" ref new rc
  shift 2
  cp "$REF_HOOK" "$file"
  rc=0; ref="$("$@" 2>/dev/null)" || rc=$?; ref="$rc|$ref"
  cp "$SOURCE_HOOK" "$file"
  rc=0; new="$("$@" 2>/dev/null)" || rc=$?; new="$rc|$new"
  check "same: $name ($ref)" "$ref" "$new"
}

H="$CORE/bin/harness-hook"
want="$CORE|a b"
check absolute-path "$want" "$("$H" harness-core hooks/probe.sh 'a b')"
check doubled-slash "$want" "$("$CORE/bin//harness-hook" harness-core hooks/probe.sh 'a b')"
check no-slash "$want" "$(cd "$CORE/bin" && bash harness-hook harness-core hooks/probe.sh 'a b')"
check dot-slash "$want" "$(cd "$CORE/bin" && ./harness-hook harness-core hooks/probe.sh 'a b')"

ln -s "$H" "$FIXTURE/links/abs"
check absolute-symlink "$want" "$("$FIXTURE/links/abs" harness-core hooks/probe.sh 'a b')"
ln -s ../repo/plugins/harness-core/bin/harness-hook "$FIXTURE/links/rel"
ln -s rel "$FIXTURE/links/chain"
check relative-symlink-chain "$want" "$("$FIXTURE/links/chain" harness-core hooks/probe.sh 'a b')"
check symlink-no-slash "$want" "$(cd "$FIXTURE/links" && bash chain harness-core hooks/probe.sh 'a b')"
check other-plugin "$REPO/plugins/harness-rails|" "$("$FIXTURE/links/abs" harness-rails hooks/probe.sh)"

# An ordinary absolute path takes the fast path: no dirname on PATH needed.
mkdir -p "$FIXTURE/bash-only"
ln -s "$(command -v bash)" "$FIXTURE/bash-only/bash"
check fast-path-without-dirname "$want" \
  "$(PATH="$FIXTURE/bash-only" "$H" harness-core hooks/probe.sh 'a b')"

# The caller's REPLY is neither needed nor changed, even read-only.
printf '%s\n' 'readonly REPLY=caller' >"$FIXTURE/bash_env"
check readonly-reply "$want" "$(BASH_ENV="$FIXTURE/bash_env" "$H" harness-core hooks/probe.sh 'a b')"
check exported-reply caller "$(REPLY=caller "$H" harness-core hooks/reply.sh)"
same readonly-reply "$H" env BASH_ENV="$FIXTURE/bash_env" "$H" harness-core hooks/probe.sh x

# readlink -f "$(...)" drops a newline-only filename with the output
# terminator, so the resolved self ends in "cache/".
mkdir -p "$CORE/bin/cache"
ln "$H" "$CORE/bin/cache/"$'\n'
ln -s "$CORE/bin/cache/"$'\n' "$FIXTURE/links/newline-name"
check self-trailing-slash "$want" "$("$FIXTURE/links/newline-name" harness-core hooks/probe.sh 'a b')"
same self-trailing-slash "$H" "$FIXTURE/links/newline-name" harness-core hooks/probe.sh x

# A parent named "plugins<LF>": command substitution stripped the LF, so the
# original tree is selected, not the sibling.
mkdir -p "$REPO/plugins"$'\n'"/harness-core/hooks"
ln -s "$CORE/bin" "$REPO/plugins"$'\n'"/harness-core/bin"
printf '%s\n' '#!/bin/bash' 'echo sibling' >"$REPO/plugins"$'\n'"/harness-core/hooks/probe.sh"
check parent-trailing-newline "$want" \
  "$("$REPO/plugins"$'\n'"/harness-core/bin/harness-hook" harness-core hooks/probe.sh 'a b')"
same parent-trailing-newline "$H" "$REPO/plugins"$'\n'"/harness-core/bin/harness-hook" harness-core hooks/probe.sh x

# Option-like relative names: dirname rejected them, so no plugin was found.
ln "$H" "$CORE/bin/-probe"
rc=0; (cd "$CORE/bin" && bash -- -probe harness-core hooks/probe.sh) >/dev/null 2>&1 || rc=$?
check option-like-name 127 "$rc"
ln -s repo "$FIXTURE/-checkout"
rc=0; (cd "$FIXTURE" && bash -- -checkout/plugins/harness-core/bin/harness-hook harness-core hooks/probe.sh) >/dev/null 2>&1 || rc=$?
check option-like-dir 127 "$rc"
same option-like-dir "$H" bash -c 'cd "$1" && bash -- -checkout/plugins/harness-core/bin/harness-hook harness-core hooks/probe.sh' _ "$FIXTURE"
rm "$FIXTURE/-checkout"
rm -rf "$CORE/bin/cache" "$CORE/bin/-probe" "$REPO/plugins"$'\n'

# The fast path's length limit: a recording dirname shim counts the slow
# path. self at 166 characters takes the fast path twice (0 calls); 167 sends
# self to dirname but not core_root (1); core_root crosses at 183/184 (1, 2).
REAL_DIRNAME="$(command -v dirname)"
mkdir -p "$FIXTURE/shim"
printf '%s\n' '#!/bin/bash' 'echo x >>"$DIRNAME_LOG"' "exec '$REAL_DIRNAME' \"\$@\"" >"$FIXTURE/shim/dirname"
chmod +x "$FIXTURE/shim/dirname"
tail_part=/plugins/harness-core/bin/harness-hook
for case_spec in 166:0 167:1 183:1 184:2; do
  len="${case_spec%:*}" calls="${case_spec#*:}"
  base="$FIXTURE/len$len/"
  name="$(printf '%*s' $((len - ${#base} - ${#tail_part})) '' | tr ' ' x)"
  dir="$base$name/plugins/harness-core"
  mkdir -p "$dir/bin" "$dir/hooks"
  cp "$H" "$dir/bin/harness-hook"
  cp "$CORE/hooks/probe.sh" "$dir/hooks/probe.sh"
  [[ "${#dir}" -eq $((len - 17)) ]] || { echo "FAIL length fixture $len"; exit 1; }
  : >"$FIXTURE/dirname.log"
  check "length-$len" "$dir|" "$(DIRNAME_LOG="$FIXTURE/dirname.log" PATH="$FIXTURE/shim:$PATH" \
    "$dir/bin/harness-hook" harness-core hooks/probe.sh)"
  check "length-$len dirname calls" "$calls" "$(wc -l <"$FIXTURE/dirname.log" | tr -d ' ')"
  same "length-$len" "$dir/bin/harness-hook" "$dir/bin/harness-hook" harness-core hooks/probe.sh
done

# A path that is not plain ASCII always takes the original dirname lines, in
# any locale, including a composite LC_ALL and a LANG/LC_CTYPE mix: exit
# status, output and dirname call count must equal the reference's.
fallback() {
  local name="$1" file="$2" ref new rc
  shift 2
  cp "$REF_HOOK" "$file"; : >"$FIXTURE/dirname.log"
  rc=0; ref="$(DIRNAME_LOG="$FIXTURE/dirname.log" PATH="$FIXTURE/shim:$PATH" "$@" 2>/dev/null)" || rc=$?
  ref="$rc|$ref|calls=$(wc -l <"$FIXTURE/dirname.log" | tr -d ' ')"
  cp "$SOURCE_HOOK" "$file"; : >"$FIXTURE/dirname.log"
  rc=0; new="$(DIRNAME_LOG="$FIXTURE/dirname.log" PATH="$FIXTURE/shim:$PATH" "$@" 2>/dev/null)" || rc=$?
  new="$rc|$new|calls=$(wc -l <"$FIXTURE/dirname.log" | tr -d ' ')"
  check "fallback: $name ($ref)" "$ref" "$new"
}
for dname in 中 α; do
  # A multibyte directory beside the dispatcher, and as an ancestor of the tree.
  beside="$FIXTURE/beside-$dname"
  mkdir -p "$beside/plugins/harness-core/$dname" "$beside/plugins/harness-core/hooks" "$beside/harness-core/hooks"
  printf '%s\n' '#!/bin/bash' 'echo local-probe' >"$beside/plugins/harness-core/hooks/probe.sh"
  printf '%s\n' '#!/bin/bash' 'echo sibling-probe' >"$beside/harness-core/hooks/probe.sh"
  cp "$H" "$beside/plugins/harness-core/$dname/harness-hook"
  above="$FIXTURE/above-$dname/plugins/harness-core"
  mkdir -p "$above/bin" "$above/hooks"
  printf '%s\n' '#!/bin/bash' 'echo local-probe' >"$above/hooks/probe.sh"
  cp "$H" "$above/bin/harness-hook"
  for f in "$beside/plugins/harness-core/$dname/harness-hook" "$above/bin/harness-hook"; do
    layout=beside; [[ "$f" == "$above"/* ]] && layout=above
    for envset in "LC_ALL=C" "LC_ALL=en_US.UTF-8" "LC_ALL=ja_JP.eucJP" \
      "LC_ALL=C/ja_JP.eucJP/C/C/C/en_US.UTF-8" "LANG=ja_JP.eucJP LC_CTYPE=en_US.utf8" \
      "LC_CTYPE=ko_KR.eucKR" "LANG=zh_CN.eucCN"; do
      # envset is deliberately split into NAME=value words.
      fallback "$layout $dname $envset" "$f" env -u LC_ALL -u LC_CTYPE -u LANG $envset /bin/bash "$f" harness-core hooks/probe.sh
    done
  done
  : >"$FIXTURE/dirname.log"
  check "above $dname" "local-probe" \
    "$(DIRNAME_LOG="$FIXTURE/dirname.log" PATH="$FIXTURE/shim:$PATH" "$above/bin/harness-hook" harness-core hooks/probe.sh)"
  check "above $dname dirname calls" 2 "$(wc -l <"$FIXTURE/dirname.log" | tr -d ' ')"
done

# BSD dirname fails once the parent it would print reaches 1024 bytes; GNU
# does not. Whatever this platform does, the dispatcher must do the same, at
# 1023 and 1024 bytes. The working directory is padded to 929 bytes.
deep="$FIXTURE"
while [[ $((929 - ${#deep})) -gt 202 ]]; do deep="$deep/$(printf '%200s' '' | tr ' ' y)"; done
deep="$deep/$(printf '%*s' $((929 - ${#deep} - 1)) '' | tr ' ' y)"
[[ ${#deep} -eq 929 ]] || { echo "FAIL deep fixture is ${#deep} bytes"; exit 1; }
# Paths past 1024 bytes only work relatively, so build and run from "$deep".
mkdir -p "$deep/app/harness-core/hooks"
printf '%s\n' '#!/bin/bash' 'echo sibling-probe' >"$deep/app/harness-core/hooks/probe.sh"
for lf in 90 91; do
  d=app
  for ((i = 0; i < lf; i++)); do d="$d"$'\n'; done
  (
    cd "$deep"
    mkdir -p "$d/harness-core/bin" "$d/harness-core/hooks"
    printf '%s\n' '#!/bin/bash' 'echo local-probe' >"$d/harness-core/hooks/probe.sh"
    ref=0; cp "$REF_HOOK" "$d/harness-core/bin/harness-hook"
    out_ref="$(/bin/bash "$d/harness-core/bin/harness-hook" harness-core hooks/probe.sh 2>/dev/null)" || ref=$?
    new=0; cp "$SOURCE_HOOK" "$d/harness-core/bin/harness-hook"
    out_new="$(/bin/bash "$d/harness-core/bin/harness-hook" harness-core hooks/probe.sh 2>/dev/null)" || new=$?
    printf '%s\n' "$ref|$out_ref" "$new|$out_new"
  ) >"$FIXTURE/long.out"
  { read -r ref_line; read -r new_line; } <"$FIXTURE/long.out"
  check "same: parent-$((929 + 4 + lf))-bytes ($ref_line)" "$ref_line" "$new_line"
done

mv "$REPO" "$FIXTURE/moved"
check moved-checkout "$FIXTURE/moved/plugins/harness-core|a b" \
  "$("$FIXTURE/moved/plugins/harness-core/bin/harness-hook" harness-core hooks/probe.sh 'a b')"
same moved-checkout "$FIXTURE/moved/plugins/harness-core/bin/harness-hook" \
  "$FIXTURE/moved/plugins/harness-core/bin/harness-hook" harness-core hooks/probe.sh x

[[ "$fail" -eq 0 ]] || exit 1
printf 'test_harness_hook_resolution: PASS\n'
