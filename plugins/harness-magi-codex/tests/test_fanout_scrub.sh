#!/usr/bin/env bash
# Fan-out regression: raw reviewer bytes travel through FIFOs and only scrubbed artifacts persist.
set -uo pipefail
# Model a stale inherited TMUX_PANE without binding the fixture to the
# developer's current tmux server.
unset TMUX
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FANOUT="$HERE/../scripts/magi_fanout_codex.sh"
unset HARNESS_CROSS_CLI_GUARD
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin" "$TMP/out" "$TMP/deja"
# A stale guard on PATH must not override the current checkout.
ln -s /bin/false "$TMP/bin/harness-cross-cli"
export DEJA_REVIEW_STATE_ROOT="$TMP/deja"
DOC="$TMP/design.md"; printf '%s\n' 'a test design' > "$DOC"

cat > "$TMP/bin/codex" <<'STUB'
#!/usr/bin/env bash
if [ "${1:-}" = "exec" ] && [ "${2:-}" = "--help" ]; then
  printf '%s\n' '--output-schema --output-last-message --ephemeral --json'
  exit 0
fi
if [ -n "${STUB_TMUX_LOG:-}" ]; then
  [ -z "${TMUX+x}${TMUX_PANE+x}" ] && [ -d "${TMUX_TMPDIR:-}" ] || exit 70
  printf '%s\n' "$TMUX_TMPDIR" >> "$STUB_TMUX_LOG"
fi
out=""
schema=""
while [ $# -gt 0 ]; do
  if [ "$1" = "-o" ]; then out="$2"; shift 2
  elif [ "$1" = "--output-schema" ]; then schema="$2"; shift 2
  elif [ "$1" = "-C" ]; then
    [ -z "${STUB_ARGS_LOG:-}" ] || printf '%s\n' "$2" >> "$STUB_ARGS_LOG"
    shift 2
  else shift; fi
done
[ -z "${STUB_CALLED:-}" ] || printf 'called\n' >> "$STUB_CALLED"
[ -z "$schema" ] || ! grep -q '"allOf"' "$schema" || {
  printf '%s\n' "invalid_json_schema: In context=('properties', 'findings', 'items'), 'allOf' is not permitted." >&2
  exit 1
}
[ -z "${STUB_SCHEMA_REJECT:-}" ] || {
  printf '%s\n' "invalid_json_schema: In context=('properties', 'findings', 'items'), 'required' is invalid." >&2
  exit 1
}
[ -n "$out" ] || exit 64
if [ -n "${STUB_INVALID:-}" ]; then printf '{}\n' > "$out"; exit 0; fi
if [ -n "${STUB_HANG:-}" ]; then sleep 60; exit 1; fi
prompt="$(cat)"
artifact_id="$(printf '%s\n' "$prompt" | sed -n 's/^ARTIFACT ID: //p' | head -n 1)"
artifact_sha="$(printf '%s\n' "$prompt" | sed -n 's/^ARTIFACT SHA256: //p' | head -n 1)"
reviewer="$(printf '%s\n' "$prompt" | sed -n 's/^You are the \([^ ]*\) reviewer.*/\1/p' | head -n 1 | tr '[:lower:]' '[:upper:]')"
[ -z "${STUB_WRONG_REVIEWER:-}" ] || reviewer="WRONG"
marker="Bearer "
marker="${marker}AAAAAAAAAAAA"
grounding="${STUB_GROUNDING:-PASS}"
commands='["'"$marker"'"]'
[ -z "${STUB_EMPTY_COMMANDS:-}" ] || commands='[]'
printf '{"reviewer":"%s","round":1,"artifact_id":"%s","artifact_sha":"%s","verdict":"GO","schema_grounding_verdict":"%s","verify_commands_executed":%s,"source_artifacts":[],"dispositions":[],"findings":[]}\n' \
  "$reviewer" "$artifact_id" "$artifact_sha" "$grounding" "$commands" > "$out"
printf '%s\n' "$marker"
[ -z "${STUB_EXIT:-}" ] || exit 70
if [ -n "${STUB_CANCEL:-}" ] && printf '%s\n' "$prompt" | grep -q 'You are the CASPAR reviewer'; then
  sleep 60
fi
STUB
chmod +x "$TMP/bin/codex"

pass=0; fail=0
ok()  { echo "  ok   - $1"; pass=$((pass+1)); }
bad() { echo "  FAIL - $1"; fail=$((fail+1)); }

# The strict provider schema, not the backward-compatible local schema, must pass Codex preflight.
# Live provider drift is covered below at the claim-scoped recovery boundary.
INCOMPAT_DOC="$TMP/incompatible.md"; printf '%s\n' 'unsupported schema fixture' > "$INCOMPAT_DOC"
INCOMPAT_OUT="$TMP/incompatible-out"; mkdir -p "$INCOMPAT_OUT"
python3 "$HERE/../scripts/magi_codex_schema_preflight.py" \
  "$HERE/../schemas/finding.codex.schema.json" \
  >"$TMP/incompatible.stdout" 2>"$TMP/incompatible.stderr"
incompat_rc=$?
if [ "$incompat_rc" -eq 0 ] \
    && [ ! -s "$TMP/incompatible.stderr" ] \
    && [ ! -d "$TMP/.dual-magi" ]; then
  ok "strict Codex finding schema passes deterministic provider-schema preflight"
else
  bad "strict Codex finding schema failed deterministic preflight (rc=$incompat_rc)"
fi

DEPENDENT_SCHEMA="$TMP/dependent-schema.json"
printf '%s\n' \
  '{"type":"object","properties":{"value":{"type":"string"}},"required":["value"],"additionalProperties":false,"dependentRequired":{"value":["other"]}}' \
  > "$DEPENDENT_SCHEMA"
python3 "$HERE/../scripts/magi_codex_schema_preflight.py" "$DEPENDENT_SCHEMA" \
  >"$TMP/dependent.stdout" 2>"$TMP/dependent.stderr"
dependent_rc=$?
if [ "$dependent_rc" -eq 64 ] \
    && grep -q 'provider-incompatible.*dependentRequired' "$TMP/dependent.stderr"; then
  ok "dependent schema keywords fail provider preflight"
else
  bad "schema preflight accepted a dependent schema keyword"
fi

MISSING_REQUIRED_SCHEMA="$TMP/missing-required.json"
printf '%s\n' \
  '{"type":"object","properties":{"kept":{"type":"string"},"missing":{"type":"string"}},"required":["kept"],"additionalProperties":false}' \
  > "$MISSING_REQUIRED_SCHEMA"
python3 "$HERE/../scripts/magi_codex_schema_preflight.py" "$MISSING_REQUIRED_SCHEMA" \
  >"$TMP/missing-required.stdout" 2>"$TMP/missing-required.stderr"
missing_required_rc=$?
if [ "$missing_required_rc" -eq 64 ] \
    && grep -q 'required missing provider-required properties missing' \
      "$TMP/missing-required.stderr"; then
  ok "provider-required property omissions fail schema preflight"
else
  bad "schema preflight accepted a property omitted from required"
fi

OPEN_OBJECT_SCHEMA="$TMP/open-object.json"
printf '%s\n' \
  '{"type":"object","properties":{"value":{"type":"string"}},"required":["value"]}' \
  > "$OPEN_OBJECT_SCHEMA"
python3 "$HERE/../scripts/magi_codex_schema_preflight.py" "$OPEN_OBJECT_SCHEMA" \
  >"$TMP/open-object.stdout" 2>"$TMP/open-object.stderr"
open_object_rc=$?
if [ "$open_object_rc" -eq 64 ] \
    && grep -q 'additionalProperties must be false' "$TMP/open-object.stderr"; then
  ok "open object schemas fail provider preflight"
else
  bad "schema preflight accepted an open object"
fi

KEYWORD_PROPERTY_SCHEMA="$TMP/keyword-property.json"
printf '%s\n' \
  '{"type":"object","properties":{"if":{"type":"string"}},"required":["if"],"additionalProperties":false}' \
  > "$KEYWORD_PROPERTY_SCHEMA"
python3 "$HERE/../scripts/magi_codex_schema_preflight.py" "$KEYWORD_PROPERTY_SCHEMA" \
  >"$TMP/keyword-property.stdout" 2>"$TMP/keyword-property.stderr"
keyword_property_rc=$?
if [ "$keyword_property_rc" -eq 0 ]; then
  ok "property names matching schema keywords remain valid"
else
  bad "schema preflight confused a property name with a schema keyword"
fi

NON_OBJECT_SCHEMA="$TMP/non-object.json"
printf '%s\n' '{"type":"string"}' > "$NON_OBJECT_SCHEMA"
python3 "$HERE/../scripts/magi_codex_schema_preflight.py" "$NON_OBJECT_SCHEMA" \
  >"$TMP/non-object.stdout" 2>"$TMP/non-object.stderr"
non_object_rc=$?
if [ "$non_object_rc" -eq 64 ] \
    && grep -q 'root type must be object' "$TMP/non-object.stderr"; then
  ok "non-object provider schemas fail preflight"
else
  bad "schema preflight accepted a non-object root"
fi

STUB_TMUX_LOG="$TMP/tmux-env" TMUX_PANE="%57" \
  PATH="$TMP/bin:$PATH" "$FANOUT" "$DOC" 1 "$TMP/out" >/dev/null 2>&1
rc=$?
[ $rc -eq 0 ] && ok "stub fan-out completes" || bad "stub fan-out rc=$rc"
ledger="$(find "$TMP/.dual-magi" -maxdepth 1 -name 'CAMPAIGN.*.json' -type f | head -n 1)"
if python3 - "$ledger" <<'PY'
import json, sys
launch = json.load(open(sys.argv[1]))["campaigns"][-1]["launches"][-1]
owner = launch.get("owner") or {}
raise SystemExit(
    0 if owner.get("adapter_kind") == "fanout" and type(owner.get("pid")) is int else 1
)
PY
then
  ok "fan-out claim records adapter ownership"
else
  bad "fan-out claim did not record adapter ownership"
fi
if [ "$(sort -u "$TMP/tmux-env" | wc -l)" -eq 3 ]; then
  ok "three reviewers run without tmux identity in distinct socket directories"
else
  bad "reviewers did not get independent tmux environments"
fi

json_count="$(find "$TMP/out" -maxdepth 1 -name 'round_1_*.json' -type f | wc -l)"
[ "$json_count" -eq 3 ] && ok "three persona JSON artifacts persist" \
                         || bad "expected 3 JSON artifacts, got $json_count"

marker="Bearer "; marker="${marker}AAAAAAAAAAAA"
if rg -F "$marker" "$TMP/out" >/dev/null 2>&1; then
  bad "unscrubbed reviewer bytes reached a durable artifact"
elif rg -F 'REDACTED' "$TMP/out" >/dev/null 2>&1; then
  ok "JSON and log artifacts are scrubbed before persistence"
else
  bad "scrub marker missing from durable artifacts"
fi

if find "$TMP/out" -maxdepth 1 \( -name '*.fifo' -o -name '*.safe.*' -o -name '.claim-*' \) \
    | grep -q .
then
  bad "fan-out left FIFO, safe-temp, or claim-staging residue"
else
  ok "fan-out leaves no FIFO, safe-temp, or claim-staging residue"
fi

PATH="$TMP/bin:$PATH" "$FANOUT" "$DOC" 1 "$TMP/out" >/dev/null 2>&1
[ $? -eq 5 ] && ok "existing sibling artifacts reject rerun" \
              || bad "existing sibling artifacts did not return exit 5"

# A genuine document revision also restarts at round 1, but the old round_1 basenames remain
# exact-revision evidence for the prior successful launch. Reusing their directory must refuse
# before another claim/provider launch; a revision-scoped directory preserves both histories.
ledger="$TMP/.dual-magi/CAMPAIGN.$(printf '%s' "$(realpath "$DOC")" | sha256sum | cut -c1-16).json"
ledger_before_revision_rerun="$(sha256sum "$ledger" | cut -d' ' -f1)"
printf '%s\n' 'a revised design' > "$DOC"
revision_sha="$(sha256sum "$DOC" | cut -d' ' -f1)"
PATH="$TMP/bin:$PATH" "$FANOUT" "$DOC" 1 "$TMP/out" >/dev/null 2>&1
revision_same_dir_rc=$?
ledger_after_revision_rerun="$(sha256sum "$ledger" | cut -d' ' -f1)"
if [ "$revision_same_dir_rc" -eq 5 ] \
    && [ "$ledger_before_revision_rerun" = "$ledger_after_revision_rerun" ]; then
  ok "revised round 1 refuses stale canonical basenames before accounting"
else
  bad "revised round 1 reused stale canonical basenames or changed accounting"
fi

revision_out="$TMP/revisions/${revision_sha:0:16}"
mkdir -p "$revision_out"
PATH="$TMP/bin:$PATH" "$FANOUT" "$DOC" 1 "$revision_out" >/dev/null 2>&1
revision_scoped_rc=$?
if [ "$revision_scoped_rc" -eq 0 ] \
    && [ "$(jq -r '.campaigns | length' "$ledger")" -eq 2 ] \
    && [ "$(jq -r '.campaigns[-1].launches[0].artifact_sha' "$ledger")" = "$revision_sha" ] \
    && [ "$(jq -r '.campaigns[-1].launches[0].state_dir' "$ledger")" = "$revision_out" ]; then
  ok "revision-scoped state preserves old artifacts and admits new round 1"
else
  bad "revision-scoped round 1 failed to preserve exact-revision history"
fi

mkdir -p "$TMP/invalid"
INVALID_DOC="$TMP/invalid-design.md"; printf '%s\n' 'another design' > "$INVALID_DOC"
STUB_INVALID=1 PATH="$TMP/bin:$PATH" "$FANOUT" "$INVALID_DOC" 1 "$TMP/invalid" >/dev/null 2>&1
invalid_rc=$?
invalid_diag="$(find "$TMP/invalid" -maxdepth 1 -name 'round_1_fanout.*.FAILED.json' -type f | head -n 1)"
if [ "$invalid_rc" -ne 0 ] \
    && ! find "$TMP/invalid" -maxdepth 1 \( -name 'round_1_melchior.json' -o \
        -name 'round_1_balthasar.json' -o -name 'round_1_caspar.json' \) | grep -q . \
    && [ -s "$invalid_diag" ] \
    && [ "$(jq -r '[.reviewers[].classification] | unique | join(",")' "$invalid_diag")" \
         = "json-schema-rejection" ]; then
  ok "invalid partials clear while bounded schema diagnostics persist"
else
  bad "schema-invalid output was published or not durably classified"
fi

mkdir -p "$TMP/wrong-identity"
WRONG_DOC="$TMP/wrong-identity-design.md"; printf '%s\n' 'identity fixture' > "$WRONG_DOC"
STUB_WRONG_REVIEWER=1 PATH="$TMP/bin:$PATH" \
  "$FANOUT" "$WRONG_DOC" 1 "$TMP/wrong-identity" >/dev/null 2>&1
wrong_rc=$?
wrong_diag="$(
  find "$TMP/wrong-identity" -maxdepth 1 -name 'round_1_fanout.*.FAILED.json' \
    -type f | head -n 1
)"
if [ "$wrong_rc" -ne 0 ] && [ -s "$wrong_diag" ] \
    && [ "$(jq -r '[.reviewers[] | .classification + ":" + .identity_field] | unique | join(",")' \
        "$wrong_diag")" = "artifact-identity-rejection:reviewer" ]; then
  ok "reviewer identity mismatch is fail-closed and classified"
else
  bad "reviewer identity mismatch escaped or was misclassified"
fi

for grounding in PASS PARTIAL FAIL; do
  grounding_dir="$TMP/grounding-$grounding"
  grounding_doc="$TMP/grounding-$grounding.md"
  mkdir -p "$grounding_dir"
  printf 'grounding fixture %s\n' "$grounding" > "$grounding_doc"
  STUB_GROUNDING="$grounding" STUB_EMPTY_COMMANDS=1 PATH="$TMP/bin:$PATH" \
    "$FANOUT" "$grounding_doc" 1 "$grounding_dir" >"$grounding_dir/run.log" 2>&1
  grounding_rc=$?
  grounding_diag="$(
    find "$grounding_dir" -maxdepth 1 -name 'round_1_fanout.*.FAILED.json' \
      -type f | head -n 1
  )"
  if [ "$grounding_rc" -ne 0 ] && [ -s "$grounding_diag" ] \
      && [ "$(jq -r '[.reviewers[].classification] | unique | join(",")' \
          "$grounding_diag")" = "convergence-rule-rejection" ] \
      && jq -e '[.reviewers[].diagnostic] | all(test("grounding|verification"))' \
          "$grounding_diag" >/dev/null; then
    ok "$grounding with empty verification commands is rejected with diagnostics"
  else
    bad "$grounding with empty verification commands escaped grounding validation"
  fi
done

mkdir -p "$TMP/provider-exit"
EXIT_DOC="$TMP/provider-exit-design.md"; printf '%s\n' 'provider exit fixture' > "$EXIT_DOC"
STUB_EXIT=1 PATH="$TMP/bin:$PATH" \
  "$FANOUT" "$EXIT_DOC" 1 "$TMP/provider-exit" >/dev/null 2>&1
exit_rc=$?
exit_diag="$(
  find "$TMP/provider-exit" -maxdepth 1 -name 'round_1_fanout.*.FAILED.json' \
    -type f | head -n 1
)"
if [ "$exit_rc" -ne 0 ] && [ -s "$exit_diag" ] \
    && [ "$(jq -r '[.reviewers[].classification] | unique | join(",")' "$exit_diag")" \
         = "provider-exit" ] \
    && ! rg -F 'Bearer' "$TMP/provider-exit" >/dev/null 2>&1 \
    && ! rg -F 'REDACTED' "$TMP/provider-exit" >/dev/null 2>&1; then
  ok "provider failure persists metadata only, without scrubbed payload content"
else
  bad "provider failure diagnostic retained content or lost its classification"
fi

mkdir -p "$TMP/startup-recovery"
RECOVERY_DOC="$TMP/startup-recovery-design.md"
printf '%s\n' 'startup recovery fixture' > "$RECOVERY_DOC"
STUB_SCHEMA_REJECT=1 PATH="$TMP/bin:$PATH" \
  "$FANOUT" "$RECOVERY_DOC" 1 "$TMP/startup-recovery" >/dev/null 2>&1
recovery_rc=$?
recovery_ledger="$(
  find "$TMP/.dual-magi" -maxdepth 1 -name 'CAMPAIGN.*.json' -type f \
    -exec jq -r 'select(.doc_path | endswith("startup-recovery-design.md")) | input_filename' {} \; \
    | head -n 1
)"
if [ "$recovery_rc" -ne 0 ] && python3 - "$recovery_ledger" <<'PY'
import json, sys
launch = json.load(open(sys.argv[1]))["campaigns"][-1]["launches"][-1]
raise SystemExit(
    0 if launch.get("status") == "startup-failed-recoverable"
    and launch.get("model_launches") == 3
    and launch.get("recovery", {}).get("reason_code")
        == "PROVIDER_SCHEMA_STARTUP_REJECTION"
    else 1
)
PY
then
  ok "all-provider schema startup rejection authorizes one audited replacement"
else
  bad "schema startup rejection was charged without bounded recovery"
fi
PATH="$TMP/bin:$PATH" \
  "$FANOUT" "$RECOVERY_DOC" 1 "$TMP/startup-recovery" >/dev/null 2>&1
retry_rc=$?
if [ "$retry_rc" -eq 0 ] && python3 - "$recovery_ledger" <<'PY'
import json, sys
launches = json.load(open(sys.argv[1]))["campaigns"][-1]["launches"]
gross = sum(item["model_launches"] for item in launches)
effective = sum(
    item["model_launches"] for item in launches if "replacement_for" not in item
)
raise SystemExit(
    0 if len(launches) == 2
    and launches[1].get("replacement_for") == launches[0].get("claim_id")
    and launches[1].get("status") == "success"
    and gross == 6 and effective == 3
    else 1
)
PY
then
  ok "corrected retry consumes replacement without lowering immutable gross history"
else
  bad "corrected retry minted or failed to consume replacement credit"
fi

mkdir -p "$TMP/repeated-startup"
REPEATED_DOC="$TMP/repeated-startup-design.md"
printf '%s\n' 'repeated startup fixture' > "$REPEATED_DOC"
STUB_SCHEMA_REJECT=1 PATH="$TMP/bin:$PATH" \
  "$FANOUT" "$REPEATED_DOC" 1 "$TMP/repeated-startup" >/dev/null 2>&1
STUB_SCHEMA_REJECT=1 PATH="$TMP/bin:$PATH" \
  "$FANOUT" "$REPEATED_DOC" 1 "$TMP/repeated-startup" >/dev/null 2>&1
second_startup_rc=$?
PATH="$TMP/bin:$PATH" \
  "$FANOUT" "$REPEATED_DOC" 1 "$TMP/repeated-startup" >/dev/null 2>&1
third_startup_rc=$?
repeated_ledger="$(
  find "$TMP/.dual-magi" -maxdepth 1 -name 'CAMPAIGN.*.json' -type f \
    -exec jq -r 'select(.doc_path | endswith("repeated-startup-design.md")) | input_filename' {} \; \
    | head -n 1
)"
if [ "$second_startup_rc" -ne 0 ] && [ "$third_startup_rc" -eq 64 ] \
    && python3 - "$repeated_ledger" <<'PY'
import json, sys
launches = json.load(open(sys.argv[1]))["campaigns"][-1]["launches"]
raise SystemExit(
    0 if len(launches) == 2
    and launches[0].get("status") == "startup-failed-recoverable"
    and launches[1].get("status") == "failed"
    and launches[1].get("replacement_for") == launches[0].get("claim_id")
    and "recovery" not in launches[1]
    else 1
)
PY
then
  ok "repeated startup failures cannot chain replacement credits"
else
  bad "repeated startup failures minted credit or escaped retry bound"
fi

mkdir -p "$TMP/broken-bin" "$TMP/preflight"
cat > "$TMP/broken-bin/codex" <<'STUB'
#!/usr/bin/env bash
exit 127
STUB
chmod +x "$TMP/broken-bin/codex"
PREFLIGHT_DOC="$TMP/preflight-design.md"; printf '%s\n' 'preflight fixture' > "$PREFLIGHT_DOC"
preflight_launches_before="$(python3 - "$TMP/.dual-magi" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
print(sum(
    len(campaign.get("launches") or [])
    for path in root.glob("CAMPAIGN.*.json")
    for campaign in (json.loads(path.read_text()).get("campaigns") or [])
))
PY
)"
PATH="$TMP/broken-bin:$PATH" "$FANOUT" "$PREFLIGHT_DOC" 1 "$TMP/preflight" \
  >/dev/null 2>&1
preflight_rc=$?
preflight_diag="$TMP/preflight/round_1_fanout.PREFLIGHT_FAILED.json"
preflight_launches_after="$(python3 - "$TMP/.dual-magi" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
print(sum(
    len(campaign.get("launches") or [])
    for path in root.glob("CAMPAIGN.*.json")
    for campaign in (json.loads(path.read_text()).get("campaigns") or [])
))
PY
)"
if [ "$preflight_rc" -ne 0 ] && [ -s "$preflight_diag" ] \
    && [ "$(jq -r '.classification' "$preflight_diag")" = "cli-interface-preflight" ] \
    && [ "$preflight_launches_after" -eq "$preflight_launches_before" ]; then
  ok "broken CLI interface fails durably before a campaign claim"
else
  bad "broken CLI interface was charged or not durably classified"
fi
PATH="$TMP/bin:$PATH" "$FANOUT" "$PREFLIGHT_DOC" 1 "$TMP/preflight" >/dev/null 2>&1
if [ $? -eq 0 ] && [ ! -e "$preflight_diag" ]; then
  ok "successful retry clears the stale preflight marker"
else
  bad "successful retry retained a stale preflight marker"
fi

mkdir -p "$TMP/hang"
HANG_DOC="$TMP/hang-design.md"; printf '%s\n' 'a hanging design' > "$HANG_DOC"
started="$(date +%s)"
STUB_HANG=1 MAGI_FANOUT_TIMEOUT_S=1 PATH="$TMP/bin:$PATH" \
    "$FANOUT" "$HANG_DOC" 1 "$TMP/hang" >/dev/null 2>&1
hang_rc=$?; elapsed=$(( $(date +%s) - started ))
if [ "$hang_rc" -eq 1 ] && [ "$elapsed" -lt 10 ]; then
  ok "hung providers hit the bounded fan-out deadline"
else
  bad "hung fan-out did not terminate promptly (rc=$hang_rc elapsed=${elapsed}s)"
fi
PATH="$TMP/bin:$PATH" "$FANOUT" "$HANG_DOC" 1 "$TMP/hang" >/dev/null 2>&1
[ $? -eq 0 ] && ok "timeout releases the document lock and leaves a retryable failed claim" \
              || bad "fan-out could not recover after timeout"

# A requirement revision may supersede the claim after some personas have produced valid staged
# bytes. Those bytes must never be promoted to the canonical round paths.
CANCEL_OUT="$TMP/cancel"; mkdir -p "$CANCEL_OUT"
CANCEL_DOC="$TMP/cancel-design.md"; printf '%s\n' 'a revised requirement fixture' > "$CANCEL_DOC"
CANCEL_LOG="$TMP/cancel.log"
STUB_CANCEL=1 PATH="$TMP/bin:$PATH" setsid "$FANOUT" \
    "$CANCEL_DOC" 1 "$CANCEL_OUT" >"$CANCEL_LOG" 2>&1 &
cancel_adapter_pid=$!
cancel_ready=0
for _ in $(seq 1 100); do
  staged_count="$(
    find "$CANCEL_OUT" -mindepth 2 -maxdepth 2 -path '*/.claim-*/*' \
      -name 'round_1_*.json' -type f 2>/dev/null | wc -l
  )"
  if [ "$staged_count" -ge 2 ]; then cancel_ready=1; break; fi
  if ! kill -0 "$cancel_adapter_pid" 2>/dev/null; then break; fi
  sleep 0.05
done
cancel_sha="$(sha256sum "$CANCEL_DOC" | cut -d' ' -f1)"
cancel_rc=1
if [ "$cancel_ready" -eq 1 ]; then
  python3 "$HERE/../scripts/magi_campaign_guard.py" cancel-revision "$CANCEL_DOC" \
      --expected-artifact-sha "$cancel_sha" --reason "focused staged-output fixture" \
      --term-timeout-s 1 --kill-timeout-s 1 >/dev/null 2>&1
  cancel_rc=$?
fi
if [ "$cancel_ready" -ne 1 ] || [ "$cancel_rc" -ne 0 ]; then
  kill -TERM "$cancel_adapter_pid" 2>/dev/null
fi
wait "$cancel_adapter_pid" 2>/dev/null
cancel_status="$(
  python3 - "$CANCEL_DOC" <<'PY'
import hashlib, json, pathlib, sys
doc = pathlib.Path(sys.argv[1]).resolve()
doc_id = hashlib.sha256(str(doc).encode()).hexdigest()[:16]
ledger = json.loads((doc.parent / ".dual-magi" / f"CAMPAIGN.{doc_id}.json").read_text())
print(ledger["campaigns"][-1]["launches"][-1]["status"])
PY
)"
if [ "$cancel_ready" -eq 1 ] && [ "$cancel_rc" -eq 0 ] \
    && [ "$cancel_status" = "superseded-by-requirement-revision" ] \
    && ! find "$CANCEL_OUT" -maxdepth 1 -name 'round_1_*.json' -type f | grep -q . \
    && ! find "$CANCEL_OUT" -maxdepth 1 -name 'round_1_*.log' -type f | grep -q . \
    && ! find "$CANCEL_OUT" -maxdepth 1 -name '.claim-*' -type d | grep -q .
then
  ok "superseded claim cannot promote staged persona output"
else
  bad "superseded staged output escaped cleanup (ready=$cancel_ready cancel_rc=$cancel_rc status=$cancel_status)"
fi

# Optional real-CLI interface probe: codex -o must support a FIFO sink. The stub above keeps the
# regression deterministic; this arm measures the external CLI assumption when explicitly enabled.
if [ -n "${MAGI_TEST_LIVE:-}" ]; then
  LIVE_FIFO="$TMP/live.raw.fifo"; LIVE_SAFE="$TMP/live.safe.json"
  mkfifo "$LIVE_FIFO"; exec 9<>"$LIVE_FIFO"
  ( exec 9>&-; python3 "$HERE/../scripts/magi_scrub.py" < "$LIVE_FIFO" > "$LIVE_SAFE" ) & live_scrub_pid=$!
  printf '%s\n' 'Return a GO verdict, reviewer LIVE, round 1, grounding FAIL, no operations, no findings.' \
    | "$HERE/../../harness-core/bin/harness-cross-cli" --isolate-tmux -- timeout 180 codex exec --skip-git-repo-check -s read-only --ephemeral \
        -C "$HERE/../../.." --output-schema "$HERE/../schemas/finding.codex.schema.json" \
        -o "$LIVE_FIFO" - >/dev/null 2>&1
  live_rc=$?; exec 9>&-; wait "$live_scrub_pid" || live_rc=1
  if [ "$live_rc" -eq 0 ] && python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$LIVE_SAFE" 2>/dev/null; then
    ok "real codex -o writes structured output through FIFO"
  else
    bad "real codex -o FIFO interface failed"
  fi
else
  echo "  skip - set MAGI_TEST_LIVE=1 for real codex -o FIFO probe"
fi

echo "test_fanout_scrub: $pass passed, $fail failed"
exit $((fail > 0))
