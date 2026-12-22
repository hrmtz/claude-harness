#!/usr/bin/env bash
# Runs the lease_state function printed in skills/formation/patterns.md (#288): a monitor must
# decide from exact-ID mailbox rows, not from a worker's last report string.
set -Eeuo pipefail
trap 'echo "FAIL: test_lease_state_runbook line $LINENO" >&2' ERR
HERE="$(cd "$(dirname "$0")" && pwd)"
FIXTURE="$(mktemp -d)"
trap 'rm -r "$FIXTURE"' EXIT
export FORMATION_HOME="$FIXTURE/home"
unset FORMATION_MAILBOX FORMATION_SESSION_ID MAILBOX_IDENTITY_NOTE

sed -n '/<!-- lease-state:begin/,/<!-- lease-state:end/p' "$HERE/../skills/formation/patterns.md" |
  sed '/^<!--/d; /^```/d' >"$FIXTURE/runbook.sh"
grep -q '^lease_state() {' "$FIXTURE/runbook.sh"
source "$FIXTURE/runbook.sh"
source "$HERE/../lib/mailbox.sh"

id=FIX-20260822-04
check() { # <expected> <args...>
  local want="$1" got; shift
  got="$(lease_state "$@")"
  [[ "$got" == "$want" ]] || { echo "want=$want got=$got args=$*" >&2; return 1; }
}

# No mailbox to read is UNKNOWN, never a pending ACK.
check UNKNOWN "$id" lead writer-a writer-b
mailbox_append writer-a lead 'unrelated report' >/dev/null
check UNKNOWN "$id" lead writer-a writer-b

# ACKs or a request to someone else do not stand in for the request rows.
mailbox_append lead manager "LEASE C2" >/dev/null
check UNKNOWN C2 lead writer-a writer-b
mailbox_append writer-a lead "ACK C3" >/dev/null
check UNKNOWN C3 lead writer-a

mailbox_append lead writer-a "LEASE $id four paths" >/dev/null
check UNKNOWN "$id" lead writer-a writer-b
mailbox_append lead writer-b "LEASE $id four paths" >/dev/null
# The string that formation status keeps showing for the requester.
mailbox_append lead observer "waiting for ACK on $id" >/dev/null
check ACK_WAIT "$id" lead writer-a writer-b

# Near misses: longer ID, wrong recipient, wrong sender, ID only in prose.
mailbox_append writer-a lead "ACK ${id}2" >/dev/null
mailbox_append writer-a observer "ACK $id" >/dev/null
mailbox_append stranger lead "ACK $id" >/dev/null
mailbox_append writer-b lead "I will ACK $id later" >/dev/null
check ACK_WAIT "$id" lead writer-a writer-b
mailbox_append writer-a lead "ACK $id" >/dev/null
check ACK_WAIT "$id" lead writer-a writer-b

# Stale status text plus the complete ACK set is ACKED.
mailbox_append writer-b lead $'ACK '"$id"$'\nsecond line' >/dev/null
[[ "$(mailbox_last_report lead '')" == "waiting for ACK on $id" ]]
check ACKED "$id" lead writer-a writer-b
check UNKNOWN "$id" lead

mailbox_append writer-a lead "RELEASE $id" >/dev/null
check ACKED "$id" lead writer-a writer-b
mailbox_append lead manager "RELEASE $id" >/dev/null
mailbox_append lead writer-a "RELEASE $id" >/dev/null
check ACKED "$id" lead writer-a writer-b
mailbox_append lead writer-b "RELEASE $id" >/dev/null
check RELEASED "$id" lead writer-a writer-b
echo 'PASS: test_lease_state_runbook'
