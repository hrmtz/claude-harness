#!/usr/bin/env bash
# vastai_create_30min_check.sh — PostToolUse Bash hook
#
# When AI runs `vastai create instance`, auto-schedule a +30 min cron entry
# that checks instance status. If still NOT running (= image fail / stuck host
# / scheduler stall), discord-bot notify + emit AI-context reminder.
#
# Override via VASTAI_CHECK_MINUTES env var (default 15).
# Discord notification is opt-in via HARNESS_VASTAI_DISCORD_CHANNEL.
#
# Why structural: AI behavioral rule "10 min check after create" repeatedly
# fails under cognitive load (= 2026-05-22 incident: 3.5h stuck on image error,
# user had to intervene). Hook rail makes it impossible to skip — cron fires
# regardless of AI session state.
#
# Self-removing: each scheduled entry tags itself + greps itself out of crontab
# after firing once (= per existing 12h_hook_audit pattern).

set -uo pipefail

INPUT=$(cat)
TOOL_NAME=$(echo "$INPUT" | jq -r '.tool_name // ""' 2>/dev/null || true)
[ "$TOOL_NAME" != "Bash" ] && exit 0

CMD=$(echo "$INPUT" | jq -r '.tool_input.command // ""' 2>/dev/null || true)
[ -z "$CMD" ] && exit 0

# Trigger: vastai create instance (= ignore destroy, show, search)
echo "$CMD" | grep -qE '\bvastai\s+create\s+instance\b' || exit 0

# Extract new_contract IDs from tool output stdout
OUTPUT=$(echo "$INPUT" | jq -r '.tool_response.stdout // ""' 2>/dev/null || true)
# Patterns: 'new_contract': N  OR  "new_contract": N
IDS=$(echo "$OUTPUT" | grep -oE "['\"]new_contract['\"]:\s*[0-9]+" | grep -oE '[0-9]+' | sort -u)
[ -z "$IDS" ] && exit 0

mkdir -p "$HOME/.local/log"
SCHEDULED=()
NEW_LINES=()
CHECK_MIN="${VASTAI_CHECK_MINUTES:-30}"
DISCORD_CHANNEL="${HARNESS_VASTAI_DISCORD_CHANNEL:-}"

# A failure must reach the model (exit 2 shows stderr to it), never pass as scheduled.
fail() {
  echo "vastai_create_followup_check: $1; NO follow-up check scheduled for: $(echo $IDS). Check the instances by hand." >&2
  exit 2
}

# The crontab read-modify-write is serialized; two concurrent runs lost an entry (#379).
here=$(dirname "${BASH_SOURCE[0]}")
if [[ -f "$here/../lib/portable.sh" ]]; then
  source "$here/../lib/portable.sh"
elif [[ -f "$here/portable.sh" ]]; then
  source "$here/portable.sh"
fi
declare -F h_flock >/dev/null || fail "lock helper lib/portable.sh not found"
LOCK_DIR="$HOME/.local/state/harness"
mkdir -p "$LOCK_DIR" 2>/dev/null || fail "cannot create $LOCK_DIR"
{ exec 9>>"$LOCK_DIR/crontab.lock"; } 2>/dev/null || fail "cannot open crontab lock"
h_flock -x 9 10 2>/dev/null || fail "crontab lock not acquired in 10s"

ERR=$(mktemp) || fail "mktemp failed"
trap 'rm -f "$ERR"' EXIT
if ! EXISTING=$(crontab -l 2>"$ERR"); then
  # An empty crontab is normal; any other read error must not be followed by a
  # write, which would replace the whole crontab with this one entry.
  grep -qi 'no crontab' "$ERR" || fail "crontab -l failed: $(head -c 200 "$ERR")"
  EXISTING=""
fi

for id in $IDS; do
  tag="vastai_check_${id}"
  # Skip if already scheduled (= idempotent on retry). Anchored: id 1 is not id 12.
  if printf '%s\n' "$EXISTING" | grep -qE "# ${tag}\$"; then
    continue
  fi
  # Fire +CHECK_MIN from now
  fire_ts=$(date -d "+$CHECK_MIN minutes" '+%M %H %d %m' 2>/dev/null \
    || date -v+"$CHECK_MIN"M '+%M %H %d %m' 2>/dev/null)   # BSD/macOS date has no -d
  read fmin fhr fdom fmon <<< "$fire_ts"
  [ -n "${fmon:-}" ] || fail "cannot compute +${CHECK_MIN} min fire time"
  # Check cmd: log always, notify only when operator configured a channel.
  # The self-removal pattern is anchored to this entry's own tag.
  remove="(crontab -l 2>/dev/null | grep -v '# ${tag}\$') | crontab -"
  if [ -n "$DISCORD_CHANNEL" ]; then
    check_cmd="(s=\$(vastai show instance $id --raw 2>/dev/null | jq -r '.actual_status // \"missing\"'); cur=\$(vastai show instance $id --raw 2>/dev/null | jq -r '.cur_state // \"?\"'); if [ \"\$s\" != \"running\" ]; then discord-bot post '$DISCORD_CHANNEL' \"⚠️ vastai $id +${CHECK_MIN}min status=\$s cur=\$cur — STUCK? destroy + re-contract if image fail or host overcommit\" 2>/dev/null; else discord-bot post '$DISCORD_CHANNEL' \"✅ vastai $id +${CHECK_MIN}min running OK\" 2>/dev/null; fi; $remove) >> $HOME/.local/log/vastai_30min.log 2>&1 # $tag"
  else
    check_cmd="(s=\$(vastai show instance $id --raw 2>/dev/null | jq -r '.actual_status // \"missing\"'); cur=\$(vastai show instance $id --raw 2>/dev/null | jq -r '.cur_state // \"?\"'); echo \"vastai $id +${CHECK_MIN}min status=\$s cur=\$cur\"; $remove) >> $HOME/.local/log/vastai_30min.log 2>&1 # $tag"
  fi
  NEW_LINES+=("$fmin $fhr $fdom $fmon * $check_cmd")
  SCHEDULED+=("$id")
done

if [ ${#NEW_LINES[@]} -gt 0 ]; then
  { [ -n "$EXISTING" ] && printf '%s\n' "$EXISTING"; printf '%s\n' "${NEW_LINES[@]}"; } | crontab - \
    || fail "crontab write failed"
fi

if [ ${#SCHEDULED[@]} -gt 0 ]; then
  cat >&2 <<EOF
⏱ vastai_create_30min_check: scheduled +${CHECK_MIN} min auto-check for instances: ${SCHEDULED[*]}
  - cron entry will fire once + self-remove (tag=vastai_check_<id>)
  - Discord notify on stuck only if HARNESS_VASTAI_DISCORD_CHANNEL is set
  - log: $HOME/.local/log/vastai_30min.log
  - if STUCK at +${CHECK_MIN}min: destroy + re-contract from different offer, host overcommit pattern
EOF
fi
exit 0
