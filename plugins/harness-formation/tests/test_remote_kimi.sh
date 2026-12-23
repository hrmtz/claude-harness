#!/bin/bash
# #511. Kimi on host 2 has no prompt argument. The helper pastes the bootstrap.
set +x +a
set -Eeuo pipefail
trap 'echo "FAIL: test_remote_kimi line $LINENO" >&2' ERR
# shellcheck source-path=SCRIPTDIR
# shellcheck source=remote_fixture.sh
source "$(dirname "$0")/remote_fixture.sh"

for tool in seq stty; do ln -s "$(command -v "$tool")" "$b/bin/$tool"; done
# A small TUI. Raw mode keeps the paste brackets and the submitting Enter visible.
cat >"$b/bin/kimi" <<'SH'
#!/bin/bash
case "$FORMATION_SELF" in
  k-dialog) echo '❯ Trust and continue'; exec sleep 600 ;;
  k-exit) sleep 4.5; echo '│ >'; exit 0 ;;
  k-race) stty raw -echo; printf '\033[?2004h│ >'; IFS= read -r -n 1 _; exit 0 ;;
esac
stty raw -echo
printf '\033[?2004h│ >'
[[ "$FORMATION_SELF" != k-mute ]] || exec sleep 600
# Bash's read changes CR handling on a tty, so take the bytes with Perl.
perl -e '
  my $in = "";
  until ($in =~ /\e\[200~.*\e\[201~\r/s) { sysread(STDIN, $in, 4096, length $in) or exit 1 }
  my ($paste) = $in =~ /\e\[200~(.*)\e\[201~/s;
  $paste =~ tr/\r/\n/;
  print $paste;
' >"$HOME/$FORMATION_SELF.seed" || exit 1
stty sane
echo 'Session: session_fixture'
exec "$HOME/bin/claude" "$@"
SH
chmod +x "$b/bin/kimi"
# Only the shell that follows the CLI is interactive.
echo '[[ $- != *i* ]] || : >"$HOME/$FORMATION_SELF.shell"' >>"$b/.bash_profile"

config() { jq ".fixture |= ($1)" "$a/config" >"$hosts"; }
config '.clis = ["kimi"]'
args() { mapfile -d '' -t words <"$b/$1.args"; }
check_seed() {
  [[ "$2" == "Formation bootstrap. "*"'$1'"*"$data/b/$(<"$data/w/$1").md"*"$client report"* ]] || fail "seed for $1"
}
spawn 0 k-one --cli kimi --model k3
[[ "$(<"$a/calls")" == $'open\nlaunch\nseed' ]]
check_active k-one kimi
args k-one
[[ "${words[*]}" == '--auto -m k3' ]]
check_seed k-one "$(<"$b/k-one.seed")"
[[ "$(<"$b/k-one.seed")" == *'Keep credentials out of messages.' ]]
sid="$(<"$data/w/k-one")"
rc=0
printf 'FORMATION-SEED 1\nlen=3\n\nabc' | env -i HOME="$b" PATH="$b/bin" TMUX_TMPDIR="$b" TMPDIR="$b/tmp" \
  /bin/bash "$helper" "$b/mux" seed k-one "$(uuid)" >"$out" || rc=$?
[[ "$rc" == 2 && "$(<"$out")" == 'refused=2 verb=seed reason=owner' ]]
close_worker k-one
no_worker k-one "$sid"
spawn 0 k-ask --cli kimi --sandbox
args k-ask
[[ "${words[*]}" == -y ]]
close_worker k-ask
echo '1 PASS kimi bootstrap pasted once the prompt is drawn, foreign spawn refused'

seed_fails() {
  spawn 2 "$1" --cli kimi
  grep -Fxq "refused=2 verb=seed reason=$2" "$err"
  latest "$1" | jq -e '.state == "closed"' >/dev/null
  no_worker "$1" "$(opened_id)"
}
# Shorten only the waits in a private copy of the helper and its library.
mkdir -p "$b/short/bin" "$b/short/lib"
cp "$helper" "$b/short/bin/"
sed 's/SECONDS + 30/SECONDS + 4/; s/ATTEMPTS:-3/ATTEMPTS:-1/; s/CHECKS:-10/CHECKS:-2/' "$bin/../lib/wake.sh" >"$b/short/lib/wake.sh"
config ".clis = [\"kimi\"] | .helper = \"$b/short/bin/formation-remote-pane.sh\""
# Neither an exit before the paste nor one during it may hand the text to a shell.
for id in k-exit k-race; do
  seed_fails "$id" cli_exited
  [[ ! -e "$b/$id.shell" ]] || fail "login shell opened after $id"
done
seed_fails k-dialog not_ready
seed_fails k-mute unsubmitted
# Every capture runs into the helper's five-second limit.
touch "$b/hang-capture-pane"
seed_fails k-stuck not_ready
echo '2 PASS kimi exit, trust dialog and unconfirmed paste close the worker'
echo 'test_remote_kimi: PASS'
