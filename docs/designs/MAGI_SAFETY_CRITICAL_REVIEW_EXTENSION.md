# MAGI safety-critical review mode

Status: DRAFT — implementation prohibited until exact-revision dual-magi plateau

Date: 2026-08-16

Owner: Codex orchestration; operator-authorized for FA20 ECU brick-risk review

## 1. Decision

Add a target-specific safety-critical review mode for one exhausted dual-magi document.

Normal documents keep both existing limits:

- campaign ceiling: 12 weighted launches;
- target-global ceiling: 16 weighted launches.

The admitted FA20 document is different. Model-spend exhaustion must not become the reason a
possibly vehicle-bricking design stops receiving independent review. Once the closed safety mode
is activated, budget remains measured and reported but no longer admits or denies reviewers.

Every artifact revision in safety mode follows this exact sequence:

1. Codex fanout: MELCHIOR, BALTHASAR, CASPAR.
2. Claude cross-family review.
3. Grok cross-family review.

If findings require changes, the document must change before another sequence begins. The loop
continues until the exact current revision reaches the normal mechanical plateau gate or the
convergence kernel returns a non-budget terminal state such as repeated unresolved roots,
redesign, scope split, corrupted evidence, or cleanup failure.

The mode has no launch-count shortcut to GO. More reviews never authorize implementation by
quantity. Only a clean exact-revision plateau does.

### FAMILY_ROUTING

```text
preferred: Claude planning/design plateau -> Codex implementation -> Claude design-intent review -> Codex final fixes
actual design route: Codex drafted from grounded repository evidence -> Codex three-perspective fanout -> Claude review -> Grok independent terminal review
actual implementation route: Codex implementation -> Codex bug-hunt fanout -> Claude design-intent review -> Grok independent terminal review -> Codex final fixes
missing: none
degraded_until: both Claude and Grok have reviewed the same exact revision and the mechanical gate passes
```

Grok is terminal because the operator explicitly requires two independent external families and
Claude is the preferred planning family. Putting Grok last tests the combined Codex+Claude result
for shared blind spots. The gate still verifies Claude; Grok cannot replace it. If either provider
is unavailable after bounded retry, the current revision blocks and no fallback family is silently
substituted.

## 2. Why this is not a budget bypass

The ordinary fixed fuse behaved correctly. It stopped an autonomous loop at 16 weighted launches
and surfaced unresolved HIGH findings. The operator then made a new safety requirement: the
subject can brick a FA20 Denso ECU, and both Claude and Grok must review corrected revisions even
after cost exhaustion.

The change therefore creates a different admission policy for one closed risk case. It does not:

- raise the default ceiling;
- accept an environment-variable override;
- reset or delete launch history;
- make a fresh state directory look like a fresh target;
- convert failures to credits;
- repeat unchanged artifacts until a model happens to say GO;
- permit implementation before plateau;
- permit vehicle communication or flashing.

Safety mode replaces the cost fuse with stricter semantic fuses: exact revision changes,
deterministic provider order, cross-family agreement, convergence, evidence validity, and a
fail-closed terminal state.

## 3. Grounded target

The implementation contains one reviewed closed attestation with these facts:

- Risk code: `VEHICLE_ECU_BRICK_RISK`.
- Target document id: `367f2e268185c932`.
- Canonical path:
  `/home/hrmtz/projects/nakamura-fdr-fa20-flasher-plan/docs/designs/FA20-SELF-FLASHER/01-evidence-capability-correction.md`.
- Exhausted ledger SHA-256 before activation:
  `2f448bb5a112e84beb5ba6d1c3e5e1755566f11b140670569689cec72c94de21`.
- Last reviewed artifact SHA-256:
  `7491db24de45c43149a649fc141ed5a46a3acf8b36b1d4e5973909903ecad450`.
- Last review protocol SHA-256:
  `54575192c98bcc7fa711f663e59d0647f15a236f198ced9fc2425c1b7a7cccc4`.
- Verified used weight after historical credit: 16.
- Operator identity: `hrmtz`.

The attestation is part of the protocol hash. Supporting another target requires a separate
reviewed protocol change. Runtime files, prompts, environment variables, free-form paths, and
network data cannot add a target.

## 4. Scope

### 4.1 In scope

- `magi_campaign_guard.py` ledger schema and admission state.
- Explicit `activate-safety-review` command.
- Provider identity propagation from `magi_xfamily.sh`.
- Per-revision fanout → Claude → Grok transition enforcement.
- Safety-mode convergence reporting.
- Plateau verification of both cross-family rounds.
- Autorun continuation for the closed sequence.
- Tests, mutation witnesses, skill text, plugin packaging, and reinstall.

### 4.2 Out of scope

- A generic operator override.
- A generic “high risk” checkbox.
- Any other document or project.
- Changing normal campaign/global ceilings.
- Unbounded retries of failed provider processes.
- Model substitution after a claim starts.
- Direct DB, credential, or secret-bearing review evidence.
- J2534 open, CAN transmit, diagnostic session, security access, erase, write, flash, or upload.
- Treating review evidence as a vehicle flash receipt.

## 5. Threat model

The harness protects against accidental skip, stale revision reuse, provider-label mismatch,
concurrent orchestration, and review-loop budget mistakes by cooperating processes. It does not
resist an adversarial process running as the same OS user and rewriting protocol, ledger, or
provider transcript bytes. Safety mode does not claim forgery resistance.

It must fail closed against:

- activation on another document or copied path;
- a changed pre-activation ledger;
- activation before ordinary usage reaches exactly 16;
- a second activation;
- normal documents consuming safety-mode admission;
- an unchanged artifact being reviewed again;
- skipping Codex fanout, Claude, or Grok;
- swapping Claude and Grok order;
- relabelling one provider as the other;
- stale synthesis or findings from another artifact;
- editing the document or protocol during a phase;
- a failed phase followed by unlimited retry;
- a final Grok artifact hiding unresolved fanout or Claude findings;
- a plateau marker created without the full current-revision sequence;
- unknown ledger fields, duplicate ids, invalid enum values, or impossible derived status.

## 6. Invariants

### I1 — normal fuse unchanged

`GLOBAL_MAX_MODEL_LAUNCHES` remains 16. `MAGI_MAX_AUTONOMOUS_MODEL_LAUNCHES` may still only tighten
the ordinary campaign ceiling. No safety-mode environment variable exists.

### I2 — one closed target

Only the exact document id, canonical path, pre-activation ledger SHA, source artifact, source
protocol, usage, risk code, and operator listed in §3 may activate.

### I3 — append-only history

Existing campaigns, launches, recovery records, failures, replacements, and weights remain
represented exactly. Activation appends state. It does not credit or reclassify prior activity.

### I4 — every revision exact

Each safety review cycle records one lowercase 64-hex artifact SHA. All five provider turns,
syntheses, meta records, transcripts, and gate inputs for that cycle match the same SHA.

### I5 — fixed provider sequence per revision

Each corrected revision receives exactly:

```text
round 1 fanout: MELCHIOR + BALTHASAR + CASPAR
round 2 xfamily: claude
round 3 xfamily: grok
```

No provider count determines correctness. The sequence is an evidence requirement.

This sequence is intentionally not expressed by ordinary `next_transition` or
`validate_transition`, whose alternating state machine cannot represent consecutive xfamily
positions. Safety-mode claims route through a separate `safety_next_transition` and
`validate_safety_transition`. The functions emit and verify the round-2 Claude and round-3 Grok
artifact names independently. Ordinary claims continue using the existing engine.

### I6 — no unchanged reroll

After Grok returns findings or any phase completes unsuccessfully, another round-1 fanout is
admitted only after document bytes change and all prior claim cleanup is terminal.

### I7 — bounded retry, not bounded review depth

The existing maximum of two attempts for one failed phase remains. A third attempt is denied.
Successful phases cannot be repeated. Review depth across changed revisions is not cut by spend.

The success path contains three claims and five provider turns. The worst retry path contains six
claims and ten provider turns: fanout attempts contain three turns each; Claude and Grok attempts
contain one each. Every failed and successful claim id remains linked to the revision.

### I8 — semantic convergence fuse

The design convergence kernel still terminates on repeated HIGH roots, non-decreasing blocker
mass, scope split, redesign, cleanup failure, corrupted state, or another non-budget terminal
condition. Safety mode only removes `DESIGN_NEXT_*_UNAFFORDABLE` as a terminal reason.

### I9 — both external families required

Claude success does not replace Grok. Grok success does not erase Claude. Plateau requires both
for the current exact revision.

### I10 — no shipping authority from mode activation

Activation and provider completion cannot set `authorizes_shipping`, write a plateau marker, create
a vehicle run receipt, or permit diagnostic transmission.

## 7. Closed activation attestation

The protocol contains exactly one immutable record:

```json
{
  "mode_id": "fa20-self-flasher-brick-risk-2026-08-16",
  "risk_code": "VEHICLE_ECU_BRICK_RISK",
  "doc_id": "367f2e268185c932",
  "canonical_doc_path": "/home/hrmtz/projects/nakamura-fdr-fa20-flasher-plan/docs/designs/FA20-SELF-FLASHER/01-evidence-capability-correction.md",
  "source_ledger_sha256": "2f448bb5a112e84beb5ba6d1c3e5e1755566f11b140670569689cec72c94de21",
  "source_artifact_sha256": "7491db24de45c43149a649fc141ed5a46a3acf8b36b1d4e5973909903ecad450",
  "source_protocol_sha256": "54575192c98bcc7fa711f663e59d0647f15a236f198ced9fc2425c1b7a7cccc4",
  "source_used_weight": 16,
  "operator": "hrmtz",
  "revision_sequence": [
    {"round": 1, "phase": "fanout", "weight": 3, "reviewer_family": null},
    {"round": 2, "phase": "xfamily", "weight": 1, "reviewer_family": "claude"},
    {"round": 3, "phase": "xfamily", "weight": 1, "reviewer_family": "grok"}
  ]
}
```

The mode id identifies a durable safety policy, not one extra review. It remains active across
corrected artifact revisions until plateau or a non-budget terminal state.

## 8. Activation command

Add:

```text
magi_campaign_guard.py activate-safety-review DOC \
  --mode-id fa20-self-flasher-brick-risk-2026-08-16 \
  --risk-code VEHICLE_ECU_BRICK_RISK \
  --expected-ledger-sha256 2f448bb5...de21 \
  --operator hrmtz
```

The command acquires both existing lock domains in the same order as the adapters: first the review
lock `.review.<doc-id>.lock`, then the campaign lock `.campaign.<doc-id>.lock`. It holds both through
all validation, atomic replacement, file fsync, and directory fsync; releases campaign first, then
review. A reversed order is forbidden.

Under those locks it:

1. Resolves the canonical document and rejects aliases.
2. Strictly loads the existing version-1 ledger.
3. Compares the complete file SHA before mutation.
4. Selects exactly one compiled attestation by mode id and doc id.
5. Compares path, risk code, source ledger, artifact, protocol, usage, and operator.
6. Requires all existing claims terminal.
7. Requires no existing safety mode.
8. Appends a canonical mode record using atomic file replacement and directory fsync.

Activation starts no provider and grants no phase by itself. The next claim must still satisfy the
artifact-change and transition rules.

## 9. Ledger schema version 2

Successful activation converts the ledger to exact version 2:

```json
{
  "schema_version": 2,
  "doc_id": "367f2e268185c932",
  "doc_path": "canonical absolute path",
  "campaigns": [],
  "safety_review": {}
}
```

Version 1 remains readable. Normal claims never silently migrate it.

`safety_review` has exact fields:

```json
{
  "mode_id": "fa20-self-flasher-brick-risk-2026-08-16",
  "risk_code": "VEHICLE_ECU_BRICK_RISK",
  "operator": "hrmtz",
  "activated_at": "RFC3339 UTC",
  "source_ledger_sha256": "64 lowercase hex",
  "source_artifact_sha256": "64 lowercase hex",
  "source_protocol_sha256": "64 lowercase hex",
  "activation_protocol_sha256": "64 lowercase hex",
  "attestation": {},
  "attestation_sha256": "64 lowercase hex",
  "status": "active|plateau|blocked",
  "status_reason": "stable reason code",
  "heartbeat_at": "RFC3339 UTC",
  "last_progress": {},
  "revisions": []
}
```

Each revision record has exact fields:

```json
{
  "artifact_sha256": "64 lowercase hex",
  "opened_at": "RFC3339 UTC",
  "claim_ids": [],
  "status": "running|reviewed|blocked",
  "status_reason": "stable reason code"
}
```

`claim_ids` contains at most six ids: two attempts for each of fanout, Claude, and Grok. The success
path has three. Each id resolves to one launch in the same ledger. Provider outputs remain in the
state directory, not duplicated into the ledger.

Mode and revision status are derived and checked on every load. Unknown fields, inconsistent
status, duplicate artifacts, duplicate claim ids, or claims outside the mode are corruption.

## 10. Admission algorithm

Normal admission runs first and is unchanged.

When normal admission denies only for campaign/global affordability, safety admission may run.
It requires:

- valid schema version 2 and active mode;
- exact compiled attestation;
- current protocol equals activation protocol;
- every nonterminal claim belongs to the current requested phase;
- current artifact either opens a new revision or equals the running revision;
- a new revision artifact differs from every prior safety revision;
- request equals the next position in the fixed sequence;
- reviewer family matches the position;
- attempt is within existing retry rules;
- prior position succeeded;
- convergence state is not non-budget terminal.

Safety admission records gross spend but ignores the two affordability booleans. It routes through
`validate_safety_transition`, not the ordinary alternating transition engine. No generic function
receives a raised ceiling.

Printed accounting remains honest:

```text
ordinary global model launches 16/16; safety-review gross launches 9; revision step 2/3
```

It must never print `25/25` or another fictitious raised ordinary ceiling.

## 11. Claim schema and adapter identity

Safety-mode launch records add exact fields:

```json
{
  "safety_mode_id": "fa20-self-flasher-brick-risk-2026-08-16",
  "safety_revision_sha256": "64 lowercase hex",
  "reviewer_family": "claude|grok|null"
}
```

Normal launch records reject these fields.

`magi_xfamily.sh` passes `--reviewer-family "$REVIEWER"` to the claim command. The guard accepts
only `claude` or `grok`, and only for xfamily. Fanout rejects a non-null family.

Claim-time family is one binding layer. Existing post-run checks still bind reviewer output,
adapter meta, actual provider, requested model, transcript, protocol snapshot, and artifact SHA.

## 12. Transition state machine

For one artifact:

```text
new revision
  -> fanout running
  -> fanout success
  -> Claude running
  -> Claude success
  -> Grok running
  -> Grok success
  -> reviewed
```

Provider or adapter failure may use the existing second attempt for that same position. A second
failure marks the revision blocked. Successful positions cannot repeat.

Second failure is one atomic ledger transition under both locks:

```text
revision.status = blocked
revision.status_reason = SAFETY_PHASE_RETRY_EXHAUSTED
safety_review.status = blocked
safety_review.status_reason = SAFETY_PHASE_RETRY_EXHAUSTED
```

`safety_review.status=active` with a blocked revision is invalid state. Autorun stops and plateau
gate denies for second failure at any of the three positions.

After `reviewed`:

- clean gate → mode `plateau`;
- fixable findings + convergence `CONTINUE` → document must change, then open next revision;
- repeated roots/redesign/scope split/corruption/cleanup failure → mode `blocked`.

There is no transition from `plateau` or `blocked` back to active within this protocol.

A protocol change after activation deterministically sets
`SAFETY_PROTOCOL_DRIFT_REATTESTATION_REQUIRED` and blocks admission. Mid-campaign protocol migration
is deliberately unsupported in this first implementation. Required protocol fixes receive a new
closed attestation through a separately reviewed protocol change that preserves the v2 ledger;
they do not rewrite activation SHA or resume automatically.

## 13. Synthesis chain

Each revision uses exact provenance:

1. fanout outputs → `round_1_magi_synthesis.json`;
2. Claude consumes round-1 synthesis;
3. Claude output → `round_2_xfamily_synthesis.json`;
4. Grok consumes round-2 synthesis;
5. final synthesis carries every finding disposition from all sources.

File names are closed: Claude uses `round_2_xfamily{,.meta}.json` and
`round_2_xfamily_synthesis.json`; Grok uses `round_3_xfamily{,.meta}.json` and
`round_3_xfamily_synthesis.json`. Provider-specific source/meta checks prevent overwriting or
aliasing one family as the other.

The deterministic synthesizer must discover exact expected sources. Handwritten synthesis,
missing-source acceptance, and cross-revision source reuse remain forbidden.

## 14. Convergence

Safety mode changes only affordability handling. All semantic convergence rules remain.

The evaluator returns:

- `CONTINUE` with the next fixed phase when current evidence permits it;
- `PLATEAU_CANDIDATE` only after a clean complete sequence;
- `REDESIGN`, `SCOPE_SPLIT`, or `BLOCKED` for existing non-budget terminal reasons;
- never `DESIGN_NEXT_FANOUT_UNAFFORDABLE` or `DESIGN_NEXT_XFAMILY_UNAFFORDABLE` for the admitted
  safety target.

Repeated review without artifact change is denied before provider launch. A loop cannot buy a
different verdict by resubmitting identical bytes.

## 15. Plateau gate

For safety mode, normal G1–G9 remain mandatory and the gate additionally verifies:

- active compiled attestation and exact activation record;
- current revision SHA equals current document SHA;
- fanout claim success and all three reviewer artifacts exact;
- fanout synthesis exact;
- Claude claim, output, meta, selected-model transcript, and synthesis exact;
- Grok claim, output, meta, selected-model transcript, and synthesis exact;
- provider order exact;
- no unresolved CRITICAL/HIGH from any source;
- no later campaign or claim after Grok;
- convergence decision `PLATEAU_CANDIDATE`;
- gate reviewer family is Grok.

The gate atomically records mode status `plateau` only when it creates the existing exact-revision
marker. Activation and review completion cannot write the marker.

## 16. Autorun behavior

Autorun never activates safety mode. After activation it may drive the fixed sequence and revised
artifacts. It stops only on plateau, non-budget terminal state, explicit cancellation cleanup, or
two turns with no durable progress.

User acknowledgement is not required between admitted phases. Requirements changes still require
`cancel-revision` before document mutation while a claim is live.

While active, the supervisor atomically persists a heartbeat every 60 seconds containing mode id,
artifact SHA, phase, attempt, live claim id, and last durable progress time. No heartbeat or durable
progress for 120 seconds emits an operator-visible alert; exceeding the phase's 900-second deadline
terminates the owned process tree and follows normal failed-attempt accounting.

Add `resume-safety-review`. Under both locks it inspects the live claim identity, process group,
artifacts, synthesis, and derived revision state. It continues only the one legal unfinished
position and never reruns a successful position. Malformed heartbeat, live unknown descendants, or
ambiguous output blocks instead of guessing.

## 17. Tests — activation

Positive control constructs the exact exhausted target fixture, activates mode, and proves:

- schema v1 → v2 only at activation;
- campaigns and launch semantics unchanged;
- attestation copied and hashed;
- no provider started;
- ledger and containing directory durable.

Negative controls reject before write:

- wrong id/path/ledger hash/artifact/protocol/usage;
- wrong mode/risk/operator;
- live claim;
- second activation;
- malformed or uppercase SHA;
- unknown top-level or nested field;
- symlink/alias substitution;
- ordinary non-exhausted target.

Concurrency controls include: adapter paused before campaign claim, adapter paused while campaign
lock is held, simultaneous activation, and a reversed-order deadlock probe. Exactly one operation
may proceed; no path waits indefinitely or acquires campaign before review.

## 18. Tests — revisions and transitions

For one revision, prove fanout → Claude → Grok succeeds. At every position reject:

- wrong phase or round;
- wrong/missing/duplicate provider;
- same-family provider as cross-family;
- skipped prior phase;
- successful-phase retry;
- third failed attempt;
- replacement credit outside current startup rules;
- artifact/protocol drift;
- unknown claim field;
- another campaign interleaving.

Then change the artifact and prove a second complete sequence is admitted despite ordinary usage
above 16. Reuse the old artifact and prove rejection.

An all-retry fixture fails the first fanout, Claude, and Grok attempts, then succeeds on the second.
It records six claim ids and ten provider turns. A third attempt at any position rejects.

## 19. Tests — convergence and gate

Prove safety mode ignores only affordability. Inject repeated HIGH root, non-decreasing blocker
mass, scope split, redesign, corrupt state, and cleanup failure; each remains terminal.

Gate negatives remove or alter each fanout, Claude, and Grok artifact; each synthesis; each meta;
provider label; model id; transcript; artifact SHA; protocol SHA; finding disposition; and grounding
field. Every mutation rejects marker creation.

An explicit test proves Claude clean + Grok missing cannot plateau. Another proves Grok clean cannot
hide a Claude HIGH carried through synthesis.

A protocol-drift test changes one protocol byte after activation and asserts the distinct
`SAFETY_PROTOCOL_DRIFT_REATTESTATION_REQUIRED` block; it must not roll over or mutate prior records.

## 20. Failure and retry cuts

For all three positions inject:

- process failure before provider turn;
- provider timeout after turn starts;
- adapter crash;
- output parse failure;
- schema failure;
- transcript mismatch;
- successful output with failed durable finish;
- cancellation during a live claim.

The existing startup-credit mechanism remains closed to its specified no-turn condition. Other
failures consume gross spend and use at most the existing second attempt.

## 21. Mutation requirements

Mutation targets include:

- closed attestation selection;
- source ledger equality;
- exact path and doc id;
- activation cardinality;
- mode/revision status derivation;
- unique artifact enforcement;
- sequence index;
- phase/round/provider comparisons;
- retry ceiling;
- claim-to-revision linkage;
- affordability bypass restricted to active safety mode;
- convergence non-budget terminals;
- gate requirement for both Claude and Grok;
- unchanged ordinary ceiling.

Mutation deadline: 900 seconds. Exact test command uses `timeout --signal=TERM --kill-after=5s
900s pytest -x ...`. Any semantic survivor blocks implementation.

## 22. Resource bounds

- Safety mode records per ledger: exactly 0 or 1.
- Claims per artifact revision: success 3, maximum 6.
- Provider turns per artifact revision: success 5, maximum 10.
- Attempts per sequence position: at most 2.
- Provider phase timeout: existing maximum 900 seconds.
- Authorization runtime: under 2 seconds on local filesystem.
- Added ledger bytes per revision: under 16 KiB.
- Network access during activation/ledger validation: none.
- Review spend: measured and durable, but not an admission limit for this mode.
- State directory cumulative bytes: at most 4 GiB for this safety mode.
- Minimum free space before claim and publication: 20 GiB.
- Single document/prompt input: existing 10 MiB ceiling.
- Single reviewer output plus log: existing bounded adapter ceilings.
- Transcript and state high-water bytes are recorded after every phase.

Crossing storage or free-space limits blocks before the next provider launch with
`SAFETY_RESOURCE_FUSE_EXHAUSTED`. Cleanup may remove only nonce-bound incomplete staging files;
canonical review artifacts and ledger history remain immutable evidence.

## 23. Implementation isolation

Implementation occurs only in clean worktree:

`/home/hrmtz/projects/claude-harness-magi-safety-extension`.

The operator watches active worktrees and owns collision prevention. No invalid cross-shell flock
contract is introduced. Before staging, the workflow compares the owned worktree HEAD, index hash,
and changed-path set. Unrelated main-worktree dirt is evidence only, not a success condition.

An executable kickoff command verifies the dedicated worktree is on the expected branch and HEAD,
owned paths have no pre-existing edits, both lock files resolve under the same git-common-dir, free
space exceeds 20 GiB, and no live safety claim exists. Any failure aborts before editing or model
launch. The operator's visual monitoring is coordination context, not the sole machine gate.

## 24. ROI and cut line

The benefit is avoiding an under-reviewed self-flasher design that can immobilize the vehicle and
require bench recovery or ECU replacement. The operator explicitly values additional Claude and
Grok review above model spend for this risk class.

Estimated implementation: 6–10 engineering hours, at most 12 owned source/test/doc paths, and under
500 net code lines before generated fixtures. Strongest alternative: keep the FA20 flasher blocked,
continue using vendor tooling, and perform only read-only protocol capture/offline simulation.

Cut line: if implementation exceeds 12 owned paths, 500 net code lines, or 10 engineering hours;
requires weakening ordinary ceiling behavior; or cannot preserve existing ledger history, stop the
implementation and select the alternative. Review depth itself is not cut by model spend, but a
semantic convergence terminal still blocks vehicle work. Existing work is sunk cost and does not
justify crossing the cut.

## 25. Rollback

Before editing protocol files, copy exact originals to
`~/sanada_backup_persistent/magi_safety_review_mode_<timestamp>/`.

Before plugin installation, back up installed cache and marketplace metadata. If activation has
not occurred, rollback restores the previous package with no target-ledger change.

After activation, rollback must not delete or rewrite ledger history. Restoring older code may make
the v2 ledger unreadable and therefore fail closed. Recovery reinstalls code that validates the
existing v2 ledger; it never converts the ledger back to v1.

## 26. Review and release boundaries

Implementation begins only after this exact design receives dual-magi plateau.

Plugin installation and FA20 safety-mode activation require:

- all targeted and full tests green;
- mutation requirements green;
- adversarial implementation bug-hunt;
- Claude implementation-intent review;
- Codex final fixes and executable verification;
- no unresolved CRITICAL/HIGH;
- clean `git diff --check` and protocol snapshot check;
- committed and pushed source;
- source/cache byte comparison after reinstall.

## 27. Acceptance

Accepted only when:

1. Normal documents remain capped at 12/16.
2. Only the compiled FA20 target can activate safety mode.
3. Existing history remains append-only and fully charged.
4. Safety admission is evidence/convergence bounded, not spend bounded.
5. Every changed revision receives Codex fanout, Claude, and Grok in order.
6. Unchanged revision reroll is impossible.
7. Retry remains bounded.
8. Both external families are required for plateau.
9. Non-budget convergence terminals remain fail-closed.
10. No mode record or review count authorizes implementation or flashing.

## 28. Next boundary

After implementation review and plugin reinstall, activate safety mode on the unchanged exhausted
ledger. Then correct the FA20 design findings and run exact-revision Codex → Claude → Grok cycles
until plateau or a semantic terminal state.

After design plateau, only reversible implementation, offline simulation, replay, and observer
work may continue. Stop before J2534 open, CAN transmit, diagnostic session, security access,
erase, write, or flash.
