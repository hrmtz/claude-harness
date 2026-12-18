#!/bin/bash
# Host 2, including Bash 3.2. One invocation owns one immutable retry frame.
set +x
set -euo pipefail
export LC_ALL=C
umask 077
unset token
token="${FORMATION_REMOTE_TOKEN:-}"
unset FORMATION_REMOTE_TOKEN
target="${FORMATION_REMOTE_TARGET:-}"
ingest="${FORMATION_REMOTE_INGEST_CMD:-}"
transport="${FORMATION_REMOTE_SSH:-ssh}"
watch="${FORMATION_REMOTE_WATCHDOG_S:-30}"
if [[ $# != 2 || ! "$1" =~ ^(report|done)$ || ${#2} -lt 1 || ${#2} -gt 65536 ]]; then
  echo 'usage: formation-remote.sh report|done "<text>"' >&2
  exit 2
fi
if [[ -z "$target" || "$target" == -* || "$ingest" != /* ||
      ! "$token" =~ ^[0-9a-f]{64}$ || ! "$watch" =~ ^[1-9][0-9]{0,2}$ ||
      ! "${FORMATION_SELF:-}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ||
      ! "${FORMATION_HOST_LABEL:-}" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ||
      ! "${TMUX_PANE:-}" =~ ^%[0-9]+$ ]]; then
  echo 'formation-remote: missing or invalid transport, registration or pane' >&2
  exit 2
fi
# SSH joins remote arguments for a login shell. Keep the path a single word.
printf -v ingest '%q' "$ingest"

stop_child() {
  [[ -n "$1" ]] || return 0
  kill -KILL "$1" 2>/dev/null || :
  wait "$1" 2>/dev/null || :
}

# shellcheck disable=SC2317 # Invoked by the EXIT trap.
cleanup() {
  stop_child "$timer"
  stop_child "$sender"
  rm -f "$work/frame" "$work/reply" "$work/watch"
  rmdir "$work"
}

sender="" timer=""
work="$(mktemp -d "${TMPDIR:-/tmp}/formation-remote.XXXXXXXX")"
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
mkfifo "$work/watch"
nonce="$(od -An -v -N16 -tx1 /dev/urandom | tr -d ' \n')"
[[ "${#nonce}" == 32 ]] || exit 2
msg_id="$(date +%s)-$$-$nonce"
printf 'FORMATION-REMOTE 1\nverb=%s\nworker=%s\nhost=%s\npane=%s\nmsg_id=%s\ntoken=%s\nlen=%s\n\n%s' \
  "$1" "$FORMATION_SELF" "$FORMATION_HOST_LABEL" "$TMUX_PANE" "$msg_id" "$token" "${#2}" "$2" >"$work/frame"
unset token

reply_line='^.*(ok seq=.*|refused=.*)$'
ok='^ok seq=[1-9][0-9]* dup=[01] signal=(sent|unavailable|failed)$'
refusal='^refused=([238])( reason=[a-z_]{1,24})?$'
for attempt in 1 2 3; do
  "$transport" -T -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 \
    -o ServerAliveCountMax=2 "$target" "$ingest" remote-ingest <"$work/frame" >"$work/reply" &
  sender=$!
  # A timed builtin on a private FIFO leaves no sleeping grandchild to reap.
  (
    IFS= read -r -t "$watch" _ <>"$work/watch" || kill -KILL "$sender"
  ) </dev/null >/dev/null 2>&1 &
  timer=$!
  rc=0
  wait "$sender" 2>/dev/null || rc=$?
  sender=
  stop_child "$timer"
  timer=

  reply=
  while IFS= read -r line || [[ -n "$line" ]]; do
    # A login shell may print a terminal title without a trailing newline.
    if [[ "$line" =~ $reply_line ]]; then reply="${BASH_REMATCH[1]}"; fi
  done <"$work/reply"
  if [[ "$reply" =~ $ok && ( "$rc" == 0 || "$rc" == 4 ) ]]; then
    printf '%s\n' "$reply"
    exit "$rc"
  fi
  if [[ "$reply" =~ $refusal && "$rc" == "${BASH_REMATCH[1]}" ]]; then
    # Closing an id between attempts cannot disprove an earlier commit.
    [[ "$attempt" == 1 ]] || break
    printf '%s\n' "$reply"
    exit "$rc"
  fi
done
printf 'msg_id=%s outcome unknown, do not resend; parent can check inbox\n' "$msg_id" >&2
exit 75
