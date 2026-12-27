#!/bin/bash
# Host 2, including Bash 3.2. Each request retries the same frame.
set +x +a
set -euo pipefail
export LC_ALL=C
umask 077
unset token
declare +x token
dir="${FORMATION_REMOTE_DIR:-}"
if [[ -z "$dir" ]]; then token="${FORMATION_REMOTE_TOKEN:-}"; fi
unset FORMATION_REMOTE_TOKEN
target="${FORMATION_REMOTE_TARGET:-}"
ingest="${FORMATION_REMOTE_INGEST_CMD:-}"
transport="${FORMATION_REMOTE_SSH:-ssh}"
watch="${FORMATION_REMOTE_WATCHDOG_S:-30}"
verb="${1:-}"
recipient=''
inbox_mode=unread
if [[ "$verb" == heartbeat-loop ]]; then
  [[ $# == 3 && "$dir" == /* && "$2" =~ ^[0-9a-f-]{36}$ && "$3" =~ ^[1-9][0-9]{0,4}$ ]] || exit 2
  state="$dir/s/$2"
  tick=0
  alive() { [[ -f "$state/started" && ! -e "$state/exited" ]] && kill -0 "$PPID" 2>/dev/null; }
  # A fresh client proves the pane on every tick. Never keep a token across sleeps.
  # Sleep in 1 s steps so the loop ends within a second of the CLI exiting (#446).
  while alive; do
    tick=$((tick + 1))
    "$0" heartbeat "$2" "$tick" || :
    for ((left = $3; left > 0; left--)); do
      sleep 1 && alive || exit 0
    done
  done
  exit 0
elif [[ "$verb" == heartbeat && $# == 3 && -n "$dir" && "$3" =~ ^[1-9][0-9]{0,14}$ ]]; then
  : # One tick of the launcher's loop.
elif [[ "$verb" == inbox && $# == 1 && -n "$dir" ]]; then
  : # The proven spawn supplies the cursor below.
elif [[ "$verb" == inbox && $# == 2 && -n "$dir" && "$2" == --follow ]]; then
  inbox_mode=follow
elif [[ "$verb" == inbox && $# == 3 && -n "$dir" && "$2" == --from && "$3" =~ ^[1-9][0-9]{0,17}$ ]]; then
  inbox_mode=replay
elif [[ "$verb" == msg && $# == 3 && -n "$dir" && "$2" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$ &&
        ${#3} -ge 1 && ${#3} -le 65536 ]]; then
  printf -v recipient 'to=%s\n' "$2"
  set -- msg "$3"
elif [[ "$verb" =~ ^(ack|object|resolve)$ && $# == 3 && -n "$dir" && "$2" =~ ^ord-[1-9][0-9]{0,17}$ &&
        "$3" =~ [^[:space:]] && ${#3} -le 65000 ]]; then
  # A Codex child shares the pane and its proof. Only the root thread may answer (#891).
  if [[ -n "${CODEX_SESSION_ID:-}" && -n "${CODEX_THREAD_ID:-}" && "$CODEX_THREAD_ID" != "$CODEX_SESSION_ID" ]]; then
    echo 'formation-remote: a Codex subagent cannot answer orders. Return results to the parent worker' >&2
    exit 8
  fi
  set -- answer "$verb $2 $3"
  verb=answer
elif [[ $# != 2 || ! "$verb" =~ ^(report|done|ask)$ || ${#2} -lt 1 || ${#2} -gt 65536 ||
        ( "$verb" == ask && -z "$dir" ) ]]; then
  echo 'usage: formation-remote.sh report|done|ask "<text>" | msg <id> "<text>" | inbox [--follow | --from <seq>] | ack|object|resolve ord-N "<text>"' >&2
  exit 2
fi
# Follow the same session rule as mailbox_prove_caller_pane on host 1.
prove_pane() {
  local mux="${FORMATION_REMOTE_TMUX:-}" pid="$$" panes candidate root dead
  local n sid sessions='' other='' number='^[[:space:]]*([1-9][0-9]*)[[:space:]]*$'
  local server rc=0
  [[ "$mux" == /* && "$dir" == /* ]] || return 1
  panes="$("$mux" list-panes -a -F '#{pane_id} #{pane_pid} #{pane_dead}')" || return 1
  for ((n=0; n<64; n++)); do
    [[ "$pid" =~ ^[1-9][0-9]*$ && "$pid" != 1 ]] || return 1
    if [[ "$OSTYPE" == darwin* ]]; then
      sid="$(/usr/bin/perl -e 'print syscall(310, 0+$ARGV[0])' "$pid")" || return 1  # Homebrew Perl can lack syscall (#929).
    else
      sid="$(ps -o sid= -p "$pid")" || return 1
    fi
    [[ "$sid" =~ $number ]] || return 1
    sid="${BASH_REMATCH[1]}"
    while read -r candidate root dead; do
      if [[ "$candidate" =~ ^%[0-9]+$ && "$root" == "$pid" && "$dead" == 0 ]]; then
        pane="$candidate"
        break 2
      fi
    done <<<"$panes"
    sessions="$sessions $sid"
    pid="$(ps -o ppid= -p "$pid")" || return 1
    [[ "$pid" =~ $number ]] || return 1
    pid="${BASH_REMATCH[1]}"
  done
  [[ -n "$pane" ]] || return 1
  for candidate in $sessions; do
    [[ "$candidate" != "$sid" ]] || continue
    [[ -z "$other" || "$other" == "$candidate" ]] || return 1
    other="$candidate"
  done

  worker="$("$mux" show-options -p -q -v -t "$pane" @formation_identity_locked)" || return 1
  spawn="$("$mux" show-options -p -q -v -t "$pane" @formation_spawn_id)" || return 1
  server="$("$mux" display-message -p -t "$pane" '#{pid}')" || return 1
  [[ "$worker" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$ && "${FORMATION_SELF-$worker}" == "$worker" &&
     "$spawn" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
     "$server" =~ ^[1-9][0-9]*$ ]] || return 1
  state="$dir/s/$spawn"
  [[ -f "$dir/w/$worker" && "$(<"$dir/w/$worker")" == "$spawn" &&
     -f "$state/pane" && "$(<"$state/pane")" == "$server $pane" &&
     -f "$state/token" && ! -L "$state/token" ]] || return 1
  IFS= read -r -d '' -n 66 token <"$state/token" || rc=$?
  token="${token%$'\n'}"
  [[ "$rc" == 1 && "$token" =~ ^[0-9a-f]{64}$ ]]
}

require_pane() {
  pane=''
  if ! prove_pane 2>/dev/null || [[ -n "${1:-}" && "$1" != "$spawn" ]]; then
    echo 'formation-remote: cannot prove the spawned pane and registration' >&2
    exit 8
  fi
}
if [[ -n "$dir" ]]; then
  require_pane
else
  worker="${FORMATION_SELF:-}"
  pane="${TMUX_PANE:-}"
fi
if [[ -z "$target" || "$target" == -* || "$ingest" != /* ||
      ! "$token" =~ ^[0-9a-f]{64}$ || ! "$watch" =~ ^[1-9][0-9]{0,2}$ ||
      ! "$worker" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ||
      ! "${FORMATION_HOST_LABEL:-}" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ||
      ! "$pane" =~ ^%[0-9]+$ ]]; then
  echo 'formation-remote: missing or invalid transport, registration or pane' >&2
  exit 2
fi
# SSH joins remote arguments for a login shell. Keep the path a single word.
printf -v ingest '%q' "$ingest"

# Reads see either side of an atomic rename. Merge only under the same Perl
# lock as open/close, after checking that this UUID still owns the claim.
cursor() {
  perl '-MFcntl=:flock,:DEFAULT' -e '
    my ($dir, $id, $spawn, $through) = @ARGV;
    my $file = "$dir/s/$spawn/cursor";
    local $/;
    my $lock;
    if (defined $through) {
      open $lock, ">>", "$dir/lock" or exit 1;
      alarm 20;
      flock($lock, LOCK_EX) or exit 1;
      alarm 0;
      open my $claim, "<", "$dir/w/$id" or exit 1;
      exit 1 unless <$claim> eq "$spawn\n";
    }
    my $after = 0;
    if (-e $file || -l $file) {
      exit 1 unless -f $file && !-l $file;
      open my $in, "<", $file or exit 1;
      <$in> =~ /\A(0|[1-9][0-9]{0,17})\n?\z/ or exit 1;
      $after = $1;
    }
    if (!defined $through) { print $after; exit 0 }
    exit 0 if $through <= $after;
    my $tmp = "$file.$$";
    sysopen my $out, $tmp, O_WRONLY | O_CREAT | O_EXCL, 0600 or exit 1;
    (print {$out} "$through\n") && close($out) && rename($tmp, $file)
      or do { unlink $tmp; exit 1 };
  ' "$dir" "$worker" "$spawn" "$@"
}

if [[ "$verb" == inbox ]]; then
  if [[ "$inbox_mode" == replay ]]; then
    after=$(($3 - 1))
  else
    after="$(cursor)" || { echo 'formation-remote: unreadable cursor' >&2; exit 2; }
  fi
  if [[ "$inbox_mode" == follow ]]; then
    set -- inbox "meta_after=$after"
  else
    set -- inbox "after=$after"
  fi
fi

# Strict like print_page. The ledger section has no cursor.
print_orders() {
  printf '%s' "$1" | perl -MMIME::Base64 -e '
    local $/;
    my $data = <STDIN> // "";
    exit 2 if length($data) % 4;
    my $text = decode_base64($data);
    exit 2 unless encode_base64($text, "") eq $data && $text !~ /[\x00-\x08\x0b-\x1f\x7f]/;
    print $text or exit 1;
    close(STDOUT) or exit 1;
  '
}

# MIME::Base64 decodes permissively. Require a canonical round trip before
# writing any bytes, and distinguish invalid input from a failed stdout.
print_page() {
  printf '%s' "$4" | perl -MMIME::Base64 -e '
    my ($through, $more, $bytes, $after, $mode) = @ARGV;
    local $/;
    my $data = <STDIN> // "";
    exit 2 if length($data) % 4 or $through < $after;
    my $text = decode_base64($data);
    exit 2 unless length($text) == $bytes && encode_base64($text, "") eq $data;
    exit 2 if $bytes ? $through == $after : $more;
    if ($mode eq "follow") {
      # Validate the entire page before emitting any Monitor notifications.
      my $last = $after;
      for (split /(?<=\n)/, $text) {
        /\Aseq=([1-9][0-9]{0,17}) from=[A-Za-z0-9][A-Za-z0-9._-]{0,127} kind=[A-Z-]{1,16} bytes=[0-9]{1,18}\n\z/
          && $1 > $last or exit 2;
        $last = $1;
      }
      exit 2 if $bytes && $last != $through;
      print $text or exit 1;
    } else {
      print($bytes ? $text : "(empty)\n") or exit 1;
      print($mode eq "replay" ? "(more: run inbox --from ".($through+1).")\n"
                              : "(more unread: run inbox again)\n") or exit 1 if $more;
    }
    close(STDOUT) or exit 1;
  ' "$1" "$2" "$3" "$after" "$inbox_mode"
}

stop_child() {
  [[ -n "$1" ]] || return 0
  kill -KILL "$1" 2>/dev/null || :
  wait "$1" 2>/dev/null || :
}

# shellcheck disable=SC2317,SC2329 # Invoked by the EXIT trap.
cleanup() {
  stop_child "$timer"
  stop_child "$sender"
  rm -f "$work/frame" "$work/reply" "$work/watch" "$work/page"
  rmdir "$work"
}

sender="" timer=""
work="$(mktemp -d "${TMPDIR:-/tmp}/formation-remote.XXXXXXXX")"
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
mkfifo "$work/watch"
new_msg_id() {
  local nonce
  nonce="$(od -An -v -N16 -tx1 /dev/urandom | tr -d ' \n')"
  [[ "${#nonce}" == 32 ]] || exit 2
  # The prefix tells host 1 that this client reads and answers orders (#891).
  msg_id="orders1-$(date +%s)-$$-$nonce"
}
if [[ "$verb" == heartbeat ]]; then
  [[ "$2" == "$spawn" ]] || exit 8
  msg_id="$spawn.$3"
  set -- heartbeat alive
else
  new_msg_id
fi
frame() {
  printf 'FORMATION-REMOTE 1\nverb=%s\nworker=%s\nhost=%s\npane=%s\nmsg_id=%s\ntoken=%s\n%slen=%s\n\n%s' \
    "$1" "$worker" "$FORMATION_HOST_LABEL" "$pane" "$msg_id" "$token" "$recipient" "${#2}" "$2"
}
if [[ -z "$dir" ]]; then
  frame "$@" >"$work/frame"
  unset token
fi

send=("$transport" -T -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5
  -o ServerAliveCountMax=2 "$target" "$ingest" remote-ingest)
delivery='seq=[1-9][0-9]* dup=[01] signal=(sent|unavailable|failed)'
case "$verb" in
  heartbeat) ok='ok verb=heartbeat' ;;
  inbox) ok='ok verb=inbox through=(0|[1-9][0-9]{0,17}) more=([01]) bytes=(0|[1-9][0-9]{0,17}) data=([A-Za-z0-9+/]*={0,2})( orders=([A-Za-z0-9+/]*={0,2}))?' ;;
  answer) ok='ok verb=answer order=(ord-[1-9][0-9]{0,17}) state=([A-Z_]{1,16})' ;;
  ask) ok="ok verb=ask request_id=(req-[a-z0-9-]+) $delivery" ;;
  *) ok="ok $delivery" ;;
esac
attempt=0
while (( attempt < 3 )); do
  attempt=$((attempt + 1))
  if [[ "$verb" == heartbeat && ( ! -f "$state/started" || -e "$state/exited" ) ]]; then exit 8; fi
  if [[ -n "$dir" ]]; then
    "${send[@]}" < <(frame "$@") >"$work/reply" &
  else
    "${send[@]}" <"$work/frame" >"$work/reply" &
  fi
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

  case "$rc" in
    0) pattern="$ok" ;;
    4) [[ "$verb" != heartbeat ]] || continue; pattern="$ok" ;;
    2|3|6|8) pattern="refused=$rc reason=[a-z_]{1,24}" ;;
    *) continue ;;
  esac
  # A terminal title may end in BEL without a newline. Preserve NUL as a
  # control byte so Bash cannot silently join pieces of a damaged receipt.
  pattern="(^|[[:space:][:cntrl:]])($pattern)$"
  reply=()
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" =~ $pattern ]] || continue
    # A later page must also pass the byte count and base64 checks before
    # it can replace a previous candidate.
    if [[ "$verb" == inbox && "$rc" == 0 && -n "${reply[2]:-}" ]]; then
      print_page "${BASH_REMATCH[@]:3}" >/dev/null || continue
    fi
    reply=("${BASH_REMATCH[@]}")
  done < <(tr '\000' '\001' <"$work/reply")
  [[ -n "${reply[2]:-}" ]] || continue
  if [[ "$rc" != 0 && "$rc" != 4 ]]; then
    if [[ "$inbox_mode" == follow ]]; then
      if [[ "${reply[2]}" == 'refused=2 reason=after' ]]; then
        echo 'formation-remote: update the host 1 ingest before using inbox --follow (meta_after unsupported)' >&2
      else
        printf '%s\n' "${reply[2]}" >&2
      fi
      exit "$rc"
    fi
    # Closing an id between attempts cannot disprove an earlier commit.
    [[ "$attempt" == 1 ]] || break
    printf '%s\n' "${reply[2]}"
    exit "$rc"
  fi
  if [[ "$verb" == inbox ]]; then
    [[ "$rc" == 0 ]] || continue
    if print_page "${reply[@]:3}" >"$work/page"; then
      if [[ -n "${reply[8]:-}" ]]; then
        # Validate before any output. A damaged section retries the whole page.
        print_orders "${reply[8]}" >/dev/null || { [[ $? == 2 ]] || exit 1; continue; }
        print_orders "${reply[8]}" || exit 1
      fi
      cat "$work/page" || exit 1
      if [[ "$inbox_mode" == follow ]]; then
        # Only this watcher moves forward. Re-prove the same spawn on every poll.
        after="${reply[3]}"
        set -- inbox "meta_after=$after"
        unset token
        if [[ "${reply[4]}" == 0 ]]; then
          sleep 15 &
          timer=$!
          wait "$timer"
          timer=''
        fi
        require_pane "$spawn"
        new_msg_id
        attempt=0
        continue
      fi
      if [[ "$inbox_mode" == unread ]]; then
        cursor "${reply[3]}" || { echo 'formation-remote: cursor update failed' >&2; exit 1; }
      fi
      exit 0
    else
      [[ $? == 2 ]] || exit 1
    fi
  elif [[ "$verb" == ask ]]; then
    printf '%s\n' "${reply[3]}"
    exit "$rc"
  else
    printf '%s\n' "${reply[2]}"
    exit "$rc"
  fi
done
if [[ "$verb" == heartbeat ]]; then exit 75; fi
if [[ "$verb" == inbox ]]; then
  echo 'formation-remote: nothing was marked read; retry is safe' >&2
  exit 75
fi
printf 'msg_id=%s outcome unknown, do not resend; parent can check inbox\n' "$msg_id" >&2
exit 75
