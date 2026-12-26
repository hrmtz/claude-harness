#!/bin/bash
# mailbox_notify.sh - non-destructive mailbox notification primitives.
#
# Sourced by mailbox-send and mailbox_relay.sh. A successful signal means the
# durable mailbox row has been reflected into a pane option; it does NOT mean
# the recipient received or read the message.

# shellcheck source=/dev/null
source "${BASH_SOURCE[0]%/*}/portable.sh"
# shellcheck source=/dev/null
source "${BASH_SOURCE[0]%/*}/wake.sh"

# Only return fixed labels. Never pass the captured screen to argv, logs or
# the mailbox. A failed observation is distinct from a cleared dialog.
mailbox_approval_prompt() (
  local pane="$1" worker="$2" cli="$3" live
  [[ "$pane" =~ ^%[0-9]+$ && "$worker" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || return 1
  case "$cli" in codex|claude|kimi) ;; *) return 1 ;; esac
  live="$(formation_tmux display-message -p -t "$pane" \
    '#{pane_dead}|#{@formation_identity_locked}|#{@formation_cli}|#{@formation_status}' 2>/dev/null)" || return 1
  [[ "$live" == "0|$worker|$cli|"* ]] || return 1
  case "${live#*|*|*|}" in ✅*|DONE|'[DONE]'*) return 0 ;; esac
  set -o pipefail
  formation_tmux capture-pane -p -J -t "$pane" 2>/dev/null | awk -v cli="$cli" '
    function mark(label) { found=label; at=n }
    {
      line=tolower($0)
      sub(/^([[:space:]]|│|┃|║)+/, "", line)
      sub(/([[:space:]]|│|┃|║)+$/, "", line)
      if (!length(line)) next
      n++
      # A newer editor or activity footer displaces old dialog text.
      if ((line ~ /^(›|❯|>)( |$)/ && line !~ /^(›|❯|>) +([0-9]+[.)]|yes|no|approve once|allow once|deny|reject|cancel)( |$)/) ||
          line ~ /[?] for shortcuts|esc to interrupt|^working([ .]|$)/) {
        found=""; folder=0; daybreak=0; next
      }
      if (cli == "codex") {
        if (line == "folder access") folder=n
        if (line ~ /^turn on .+ for this chat[?]$/) daybreak=n
        if (line ~ /^(do you )?trust (this folder|the contents of this (folder|directory))[?]$/ ||
            (folder && n-folder < 16 && line ~ /enter (to )?continue.*esc (to )?back/))
          mark("class=codex-folder action=Review folder trust")
        else if (line ~ /^allow .+ to .+[?]$/)
          mark("class=codex-app action=Review app access")
        else if (line ~ /^would you like to run the following command[?]$/)
          mark("class=codex-command action=Review command approval")
        # Shown after the content-filter hold notice (#739). The model switch it
        # offers is an owner decision: report it, never answer it. Require the
        # option line so a quoted question alone does not page the parent.
        else if (daybreak && n-daybreak < 4 && line ~ /^((›|❯|>) +)?1[.)] +switch to /)
          mark("class=codex-model-switch action=Content-filter model-switch dialog; choose in the pane (switching models is an owner decision)")
      } else if (cli == "claude" &&
                 line ~ /^(this (command|tool) requires approval[.]?|do you want to (allow .+|proceed|make this edit to .+)[?])$/)
        mark("class=claude-tool action=Review tool approval")
      else if (cli == "kimi" &&
               line ~ /^(approval (request|required)|confirm (execution|this action)|approve this action|do you want to (approve .+|proceed))[?]?([[:space:]]*(\[y\/n\]|\(y\/n\)))?$/)
        mark("class=kimi-confirm action=Review confirmation")
    }
    END {
      if (!n) exit 1
      if (found && n-at < 16) print found
    }'
)

# Args: <pane> <seq> <from> [expected Formation identity]
# With an expected identity (needs mailbox_delivery.sh), returns 3 and leaves
# the pane alone when it belongs to someone else.
mailbox_signal_pane() {
  local pane="$1" seq="$2" from="$3" owner="${4:-}"
  local lock_path current
  # display-message expands tmux formats, so #(...) in a name would run (#915).
  [[ "$seq" =~ ^[0-9]+$ ]] || return 1
  [[ "$from" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || from=unknown
  lock_path="$(mailbox_notify_lock_path "$pane")"
  (
    h_flock -x 201 || exit 1
    current="$(formation_tmux show-options -p -v -t "$pane" @formation_mail_pending 2>/dev/null || true)"
    # Never move the badge backwards when two senders signal concurrently.
    # A badge from before a restore may move down (#905). mailbox.sh defines
    # the check; without it the badge stays monotonic.
    if [[ "$current" =~ ^[0-9]+$ && "$current" -ge "$seq" ]] &&
       ! { declare -F mailbox_seq_stale >/dev/null && mailbox_seq_stale "$current"; }; then
      return 0
    fi
    # tmux reuses pane ids (#399). Check here, not in the caller: the wait for
    # the lock above can outlast the pane's owner.
    if [[ -n "$owner" && "$(mailbox_resolve_formation_pane_identity "$pane")" != "$owner" ]]; then
      return 3
    fi
    # This pane option is the durable, inspectable signal and therefore the
    # required success point. display-message is only a short human-facing flash.
    formation_tmux set-option -p -t "$pane" @formation_mail_pending "$seq" 2>/dev/null || return 1
    formation_tmux display-message -t "$pane" \
      "✉ mail seq=${seq} from=${from} — formation inbox / mailbox pull" \
      2>/dev/null || true
  ) 201>"$lock_path"
}

mailbox_notify_lock_path() {
  local pane="$1"
  local lock_dir="${MAILBOX_DIR:-${FORMATION_HOME:-$HOME/.formation}/mailbox}/notify-locks"
  local safe_pane="${pane//[^A-Za-z0-9_.-]/_}"
  mkdir -p "$lock_dir"
  printf '%s/%s.lock\n' "$lock_dir" "$safe_pane"
}

mailbox_relay_alive() {
  local pid="$1" agent="$2"
  local -a argv=()
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  # A live PID is insufficient: PID reuse once made reap capable of killing an
  # unrelated process. Require the exact daemon argv shape from the kernel.
  if [[ "$OSTYPE" == darwin* ]]; then
    python3 -I "${BASH_SOURCE[0]%/*}/darwin_process.py" relay "$pid" "$agent"
    return
  fi
  [[ -r "/proc/$pid/cmdline" ]] || return 1
  mapfile -d '' -t argv < "/proc/$pid/cmdline"
  # Supported real launch shapes:
  #   /path/mailbox_relay.sh AGENT PANE
  #   bash /path/mailbox_relay.sh AGENT PANE
  local exe0="${argv[0]:-}" exe1="${argv[1]:-}"
  if [[ "${exe0##*/}" == "mailbox_relay.sh" ]]; then
    [[ "${argv[1]:-}" == "$agent" ]]
    return
  fi
  if [[ "${exe0##*/}" =~ ^(ba|z|da)?sh$ &&
        "${exe1##*/}" == "mailbox_relay.sh" ]]; then
    [[ "${argv[2]:-}" == "$agent" ]]
    return
  fi
  return 1
}
