#!/bin/bash
# #511. Kimi, Grok and agy workers on host 2: allow list, folder trust and launch lines.
set +x +a
set -Eeuo pipefail
trap 'echo "FAIL: test_remote_cli line $LINENO" >&2' ERR
# shellcheck source-path=SCRIPTDIR
# shellcheck source=remote_fixture.sh
source "$(dirname "$0")/remote_fixture.sh"

ln -s claude "$b/bin/grok"
ln -s claude "$b/bin/agy"
config() { jq ".fixture |= ($1)" "$a/config" >"$hosts"; }
reject() {
  expect 2 "$cli" spawn --host fixture "$@" "$brief" invalid
  [[ ! -s "$a/calls" ]] || fail "unexpected SSH at line ${BASH_LINENO[0]}"
}
for family in kimi grok agy; do
  reject --cli "$family"
  grep -Fq "host 'fixture' does not allow --cli $family (allowed: claude codex)" "$err"
done
config '.clis = ["grok"]'
for family in claude codex kimi agy; do reject --cli "$family"; done
grep -Fq '(allowed: grok)' "$err"
for value in '"grok"' '["grok", "qwen"]' '[1]' null; do
  config ".clis = $value"
  reject --cli grok
  grep -Fq "invalid \"clis\" for host 'fixture'" "$err"
done
config '.clis = ["claude", "codex", "kimi", "grok", "agy"]'
reject --cli qwen
reject --cli grok --sandbox
reject --cli agy --effort bogus
echo '1 PASS per-host CLI allow list before SSH, claude and codex by default'

grok_trust="$b/.grok/trusted_folders.toml" agy_trust="$b/.gemini/antigravity-cli/settings.json"
mkdir -p "${grok_trust%/*}" "${agy_trust%/*}"
untrusted() {
  spawn 2 "$1-untrusted" --cli "$1"
  grep -Fxq 'refused=2 verb=open reason=untrusted' "$err"
  [[ "$(<"$a/calls")" == open && ! -e "$data/w/$1-untrusted" ]]
}
untrusted grok
untrusted agy
printf '[folders."%s"]\ntrusted = false\n# trusted = true\n\n[folders."%s"]\ntrusted = true\n' \
  "$b/work" "$b" >"$grok_trust"
untrusted grok
for trust in '' '{bad' '{}' "{\"trustedWorkspaces\":\"$b/work\"}" "{\"trustedWorkspaces\":[\"$b\",\"$b/work2\"]}"; do
  printf '%s' "$trust" >"$agy_trust"
  untrusted agy
done
printf '[folders."%s"]\ntrusted = false\n\n[folders."%s"]\ndecided_at = 1\ntrusted = true\n' \
  "$b" "$b/work" >"$grok_trust"
printf '{"trustedWorkspaces":["%s"]}' "$b/work" >"$agy_trust"
echo '2 PASS untrusted, denied and unreadable folder grants stop grok and agy before a pane exists'

args() { mapfile -d '' -t words <"$b/$1.args"; }
check_seed() {
  [[ "$2" == "Formation bootstrap. "*"'$1'"*"$data/b/$(<"$data/w/$1").md"*"$client report"* ]] || fail "seed for $1"
}
# Login startup moves elsewhere. The CLI must still start in the checked folder.
mkdir "$b/other"
echo 'case "$FORMATION_SELF" in g-one|a-one) cd "$HOME/other" ;; esac' | tee -a "$b/.zprofile" >>"$b/.bash_profile"
# shellcheck disable=SC2016 # These metacharacters must survive both shells.
model='tier#1 $HOME "quoted"'
spawn 0 g-one --cli grok --model "$model"
check_active g-one grok
args g-one
[[ "${#words[@]}" == 7 && "${words[*]:0:5}" == '--no-leader --always-approve --sandbox disabled -m' &&
   "${words[5]}" == "$model" ]]
check_seed g-one "${words[6]}"
# A later edit of the list, even an invalid one, must not strand a running worker.
config '.clis = ["qwen"]'
close_worker g-one
[[ "$(<"$err")" != *host_cleanup=pending* && ! -e "$data/w/g-one" ]]
config '.clis = ["claude", "codex", "kimi", "grok", "agy"]'
spawn 0 a-one --cli agy --effort high
check_active a-one agy
args a-one
[[ "${#words[@]}" == 8 &&
   "${words[*]:0:7}" == '--no-server --dangerously-skip-permissions --model gemini-4-neon-high --effort high -i' ]]
check_seed a-one "${words[7]}"
latest a-one | jq -e '.model_family == "google"' >/dev/null
close_worker a-one
# The checked folder disappears during login startup. The failed start is cleaned up.
mkdir "$b/gone"
printf '{"trustedWorkspaces":["%s"]}' "$b/gone" >"$agy_trust"
echo 'if [[ "$FORMATION_SELF" == a-gone ]]; then /bin/rmdir "$HOME/gone"; fi' | tee -a "$b/.zprofile" >>"$b/.bash_profile"
config ".cwd = \"$b/gone\" | .clis = [\"agy\"]"
spawn 2 a-gone --cli agy
grep -Fxq 'refused=2 verb=launch reason=cli_exited' "$err"
[[ ! -e "$b/a-gone.args" ]]
no_worker a-gone "$(opened_id)"
# Claude has no folder check. tmux still falls back when cwd is missing.
config '.cwd += "/absent"'
spawn 0 c-one --cli claude
close_worker c-one
echo '3 PASS grok and agy launch lines, one prompt argument, close after the CLI is disallowed'

echo 'test_remote_cli: PASS'
