# Magi pre-provider accounting — requirements and implementation plan

status: planning candidate; implementation not started  
date: 2026-07-31  
component: `plugins/harness-magi-codex`  
incident source: hippocampus-hub H0a Dual-Magi campaign  

## FAMILY_ROUTING

```text
preferred:
  Claude planning/design plateau
  -> Codex implementation
  -> Claude adversarial design-intent review
  -> Codex final fixes/tests

actual planning:
  Codex requirements draft
  -> Codex MELCHIOR/BALTHASAR/CASPAR review
  -> Claude cross-family review required before plateau

planning deviation:
  preferred_phase: initial requirements authorship by Claude
  actual_phase: initial evidence capture and requirements draft by Codex
  missing_family: none
  missing_phase: none
  reason: the accounting incident occurred inside an active Codex-operated H0a
          review; Codex captured the exact ledger/control-flow evidence before
          handing the fixed revision to Claude
  classification: intentional route change, not fallback

implementation:
  Codex

implementation review:
  Claude preferred

fallback:
  Grok only after a recorded Claude quota/capacity/auth/CLI failure

degraded_until:
  no release activation until the selected cross-family reviewer passes the
  exact-revision design and implementation gates
```

Missing family, phase, concrete reason, actual fallback, and `degraded_until`
are mandatory for any deviation. Silent substitution or same-family
design-intent approval fails release acceptance.

## 1. Outcome

Magi must charge weighted model-launch budget only after the official adapter
has completed every deterministic local prerequisite and is ready to enter the
provider execution choke point.

A local failure before any reviewer process can start must:

1. fail closed;
2. retain exact-revision and frozen-Deja protections;
3. leave a bounded diagnostic receipt;
4. consume no model-launch budget;
5. never create a plateau artifact;
6. allow only the mechanically correct next transition.

Accounting boundary definition:

```text
before provider execve attempt: local preparation, zero charge
provider execve attempted: charged
provider bootstrap/turn/output failure after execve attempt: charged
```

The MVP does not require proof that a reviewer turn began. The existing narrow
#271 startup credit remains the only exception for a structurally attested
post-`execve` startup rejection.

This is accounting correctness, not a larger campaign allowance. The global
fuse remains 16 weighted launches and cannot be extended by configuration,
operator acknowledgement, a new state directory, or a new campaign record.

## 2. Grounded incident

Observed sequence:

```text
round 1 fanout artifact SHA:
  3ecc54dd731060d7ca3fcd226250a0bea3dcc9ccdd3b748671145b66c5a876be

document revised after round 1:
  51c98711f8a615a4a9ef07a421301d77844585d8871645c41f844270c7a77beb

frozen Deja target SHA:
  3ecc54dd731060d7ca3fcd226250a0bea3dcc9ccdd3b748671145b66c5a876be

xfamily claim:
  23b02707-88ae-41d2-b182-9fbc7be2e3d4

failure:
  frozen Deja context identity/render validation failed

provider process:
  not reached

ledger result:
  failed xfamily, weight 1 charged, global usage 16/16
```

The SHA mismatch is correct behavior. Same-family reviewers did not review the
revised document. Reusing their frozen historical selection as exact-revision
evidence would weaken the plateau invariant.

The accounting is wrong. In `magi_xfamily.sh`, campaign `claim` occurs before:

- claim protocol snapshot construction;
- document/prior snapshot construction;
- frozen Deja render;
- prompt construction;
- Deja consumption-receipt publication;
- provider process spawn.

The script comment names Deja consumption receipt publication as the provider
launch boundary, but budget is already charged before that boundary.

## 3. Problem statement

The current lifecycle conflates three different states:

```text
authorized to attempt
local launch bundle ready
provider process started
```

One ledger state, `running`, represents all three. Therefore a deterministic
local failure can be counted as a model launch although no model process or
reviewer turn existed.

Moving only the failing Deja call before `claim` is insufficient. Another local
failure after `claim` would recreate the same class:

- protocol snapshot failure;
- prior-copy mismatch;
- prompt write/fsync failure;
- consumption-receipt failure;
- claim-output parsing failure.

The first implementation must test whether a bounded boundary relocation solves
the incident without adding new ledger states. A two-phase accounting lifecycle
is permitted only if that spike leaves a measurable charged-before-spawn gap.

## 3.1 Decision hierarchy

### Option 0A0 — narrow boundary relocation

First, without a gateway or ledger-schema change:

1. relocate existing protocol/document/prior/Deja/prompt/receipt preparation
   before `claim`;
2. precompute the provider command and all shell values;
3. make the charged path contain only claim commit and the existing provider
   `execve` attempt;
4. inject every local failure and inspect the charged path structurally;
5. measure claim-to-`execve` latency with stubs.

Option 0A0 is capped at four person-hours and is evidence-only. It cannot ship
because the current charged path still traverses
`harness-cross-cli`, timeout, isolation/tmux setup, and wrapper startup before
the actual provider `execve`. It determines the exact residual path and gateway
forecast, then stops. Abort 0A0 when
`actual hours + forecast remaining hours > 4`; any extension requires a new ROI
and shadow-alternative authorization. The generic 1.5x rule does not apply to
this explicit hard cut.

### Option A — descriptor-safe gateway

Before `claim`, under the existing document lock:

1. build and fsync the protocol/document/prior snapshots;
2. validate and render frozen Deja context;
3. construct and fsync complete prompts;
4. stage and validate consumption receipts;
5. allocate every temporary output and precompute provider argv;
6. remove stale canonical output safely;
7. run a no-provider execution-gateway preflight.

Then:

```text
adapter -> descriptor-safe provider gateway with already-open bundle FDs
gateway validates all FDs and precomputes fixed argv
gateway publishes claim-bound consumption receipt
gateway commits claim/charge
gateway child performs no normal operation before execve(provider)
```

No normal Python/shell validation, copy, render, prompt, receipt, or path
operation may remain between `claim` and gateway `exec`.

Option A is the minimum shippable correction, funded only when the ROI gate
supports release after 0A0 evidence. It passes if fault injection proves:

- every deterministic local failure occurs before claim;
- every such failure leaves charged usage unchanged;
- the only residual charged-before-spawn window is OS failure between the
  durable claim and the already-precomputed `execve`;
- the gateway makes provider invocation without a valid current claim receipt
  unavailable to official adapters.

### Option B — two-phase admitted/provider_started lifecycle

Use the lifecycle in §§5–12 only if Option A fails one of those metrics, or if
concurrent reservation correctness cannot be preserved by the existing claim
lock.

The implementation decision is recorded before each escalation. 0A0 never
authorizes release. Passing Option A aborts Option B.

## 3.2 Commercial envelope and cut line

Before coding, scan canonical campaign ledgers and record:

```text
known/reproducible pre-provider false charges
weighted launches lost
mandatory xfamily rounds blocked by those losses
operator incident-recovery hours
marginal provider USD, or "subscription / no attributable marginal USD"
```

Minimum value gate: at least one reproducible false charge capable of blocking
a mandatory xfamily round. The grounded H0a incident already meets the
functional threshold; the scan quantifies frequency and payback.

Decision receipt uses:

```text
incident_rate = reproducible_false_charges / completed_campaigns_in_lookback
annualized_campaigns = completed_campaigns / observed_days * 365
two_quarter_incidents = incident_rate * annualized_campaigns / 2

two_quarter_benefit =
  two_quarter_incidents
  * (avoided_recovery_hours * operator_loaded_hourly_value
     + attributable_provider_spend_per_incident)

two_quarter_cost =
  forecast_implementation_hours * operator_loaded_hourly_value
  + forecast_six_month_maintenance_hours * operator_loaded_hourly_value
```

Proceed only when conservative `two_quarter_benefit >
two_quarter_cost`. The receipt records lookback bounds, source-ledger digests,
loaded-hour value owner, and confidence range. If the scan finds only H0a and
cannot support recurrence, work is capped at Option 0A0; gateway/Option B is
deferred.

One blocked mandatory xfamily round is a non-monetary correctness override for
the evidence-only 0A0 spike, with baseline `1` and target `0` reproducible
preparation false charges. It cannot authorize gateway/Option B. Those require
recurrence evidence and positive monetary two-quarter payback.

At authorization, also record the highest-value competing task, delay cost,
available operator-hours, and decision owner. Abort/defer when that task has
higher two-quarter expected value. During execution, abort when forecast
remaining accounting value falls below the recorded shadow alternative.

Budgets:

```text
Option A spike + tests + docs: <= 8 person-hours
  of which Option 0A0: <= 4 person-hours
Option A hard abort: 12 person-hours (= 1.5x)
Option B full lifecycle, only if promoted: <= 20 additional person-hours
historical attestation: separate follow-up, not MVP
```

At each checkpoint, forecast remaining deliverables and conservative hours.
Abort or rescope if actual/forecast exceeds 1.5 times its approved envelope or
payback exceeds two quarters. Option A success is a mandatory stop condition
for Option B.

## 4. Scope

### In scope

- `magi_fanout_codex.sh`;
- `magi_xfamily.sh`;
- `magi_campaign_guard.py`;
- `magi_deja_context.py` consumption staging/publication;
- one descriptor-safe provider execution gateway;
- pre-claim launch bundles;
- conditional Option B admission manifests and crash recovery;
- current-ledger backward compatibility;
- README and skill lifecycle documentation;
- deterministic tests for budget, transition, crash, and exact-SHA behavior.

### Out of scope

- increasing the 12/16 launch ceilings;
- treating revised bytes as reviewed;
- resetting a campaign through another state directory;
- refunding genuine provider turns, timeouts, or reviewer failures;
- changing G1–G9 plateau semantics;
- weakening Deja exact-SHA selection;
- automatically repairing arbitrary historical ledgers;
- the H0a historical attestation in the MVP;
- recovering the H0a plateau without enough exact-revision launch budget.

## 5. Invariants

### INV-A — exact revision remains authority

Frozen Deja context, prior synthesis, review artifact, prompt bundle, findings,
metadata, and plateau marker remain bound to their documented SHA identities.
A mismatch fails before provider start and never becomes a review result.

### INV-B — charge means provider exec attempt

Option 0A0 places `claim` immediately before the existing provider `execve`.
Option A places it inside the optional provider gateway immediately before
child `execve`. Option B, if promoted, counts entries that durably crossed
`provider_started` immediately before child release/`execve`.

No deterministic preparation prerequisite remains after charge. Failure of
the `execve` attempt itself is charged.
Option B `admitted` or `prelaunch_failed` entries have weight zero.

### INV-C — reservation prevents oversubscription

The existing claim lock prevents Option A oversubscription. Under Option B, an
admitted attempt reserves its phase weight even though it is not charged. Two
concurrent adapters cannot both pass a final remaining-slot check.

### INV-D — no adapter assertion can mint credit

The official guard owns the transition. The adapter cannot change a charged
entry back to uncharged by writing a status string or supplying arbitrary
runtime JSON.

### INV-E — genuine attempts stay charged

After Option A `claim`, or Option B `provider_started`, timeout, provider exit,
invalid output, scrub failure, schema failure, cancellation, or adapter crash
remains charged except for the existing narrowly attested startup-rejection
mechanism.

### INV-F — crash recovery is monotonic

Option B recovery moves state only forward:

```text
admitted -> prelaunch_failed
admitted -> provider_started -> success|failed|abandoned|superseded
```

It never rewrites or deletes launch history.

### INV-G — failure is not plateau

No preflight/admission diagnostic satisfies a review round, convergence gate,
or plateau gate.

### INV-H — charged path is mechanically closed

For Option 0A0, a structural test permits only the existing fixed provider
invocation after claim and rejects intervening normal operations.

If Option A is promoted, official adapters do not invoke `harness-cross-cli`,
`codex`, `claude`, or `grok` directly. They invoke one gateway that
descriptor-safely validates:

- canonical ledger transition quote and proposed claim identity;
- owner PID/start ticks and adapter identity;
- document/artifact/protocol identity;
- launch-bundle digest;
- held bundle descriptors opened with `O_NOFOLLOW`, recorded device/inode, and
  link-count/type/size bounds;
- every prompt/Deja/prior/protocol digest from those held descriptors;
- the fully precomputed fixed provider argv and environment allowlist.

The gateway embeds the required `harness-cross-cli` isolation/timeout behavior
rather than invoking that wrapper after charge:

1. create namespace/tmux/isolation supervisors before charge;
2. pre-open and validate provider executable, sealed prompt/stdin, bounded
   stdout/stderr spools, scrubber pipes, timeout controls, and claim gate pipe;
3. start scrubbers and an inner launcher inside the final isolation boundary;
4. inner launcher validates descriptor accessibility, reports claim-scoped
   `READY`, then blocks in a read already issued on the gate pipe;
5. parent requires every READY, generates the claim ID, publishes the
   claim-bound pending receipt, and commits the claim through the guard module;
6. parent releases the launcher by closing its already-open gate writer;
7. EOF returns in the child and its first new fallible syscall is
   descriptor-based provider `execve`;
8. provider bootstrap/exec failure is charged.

No path reopen, parse, digest, copy, lock acquisition, subprocess creation,
receipt publication, environment construction, timeout setup, Python
interpreter startup, tmux setup, or wrapper preflight occurs after charge.
Resolved provider device/inode and argv are recorded; descriptor-based exec
prevents path substitution.

Fanout requires three isolated inner launchers READY before one weight-3 claim,
then releases all three gate writers. Direct legacy paths fail tests and release
acceptance under Option A.

## 6. Conditional Option B lifecycle

This section is inactive when Option A passes. Option A keeps the current ledger
state model and uses a pre-claim launch bundle plus the mandatory gateway.

### 6.1 Local preflight

Under the canonical document review lock, the adapter performs:

1. argument and bounded-file validation;
2. selected-provider CLI/capability validation;
3. transition and budget quote without ledger mutation;
4. exact artifact and prior SHA calculation;
5. immutable protocol snapshot construction;
6. document and prior snapshot construction;
7. frozen Deja validation/render;
8. complete provider prompt construction;
9. staged Deja consumption receipt construction;
10. bounded admission-manifest construction and fsync.

No provider process may start during this phase.

An admitted owner emits a guard-verified heartbeat every 30 seconds containing
claim-scoped stage, completed/total counters, `last_progress_at`, and
`bytes_staged`. Prelaunch deadline is 180 seconds. Lack of progress for 120
seconds is a stalled-owner alarm.

### 6.2 Admission

The adapter calls a guard command equivalent to:

```text
admit(
  document,
  round,
  phase,
  state_dir,
  owner_identity,
  expected_artifact_sha,
  expected_protocol_sha,
  admission_manifest_path,
  admission_manifest_sha
)
```

The guard:

- revalidates transition and both launch ceilings;
- counts other live admissions as reservations;
- verifies owner PID/start-ticks/adapter kind;
- verifies the manifest is bounded, regular, inside the state directory, and
  bound to the same document/round/phase/artifact/protocol/prior;
- creates an `admitted` ledger entry with reserved weight and charged weight 0;
- returns a durable claim receipt, not stdout-only identity.

### 6.3 Provider-start commit

Immediately before spawning the provider process, the adapter calls:

```text
provider-start(claim_id, admission_manifest_sha)
```

The guard atomically:

- confirms the admitted owner is live and exact;
- rechecks document/protocol/admission identity;
- confirms no canonical result already exists;
- changes state to `provider_started`;
- makes the phase weight chargeable;
- writes and fsyncs a provider-start receipt.

Only a valid provider-start receipt authorizes the official adapter to invoke
the cross-CLI guard/provider command.

### 6.4 Completion

Existing success/failure promotion remains after `provider_started`.

A failure before `provider-start` calls:

```text
finish-prelaunch(claim_id, reason_code, diagnostic_receipt)
```

The guard verifies:

- claim is still `admitted`;
- caller matches the registered owner;
- no provider-start receipt exists;
- no registered provider descendant exists;
- diagnostic reason is from a closed enum;
- staging/canonical outputs do not claim success.

It records `prelaunch_failed`, charged weight 0, and releases the reservation.

A verified-owner cancellation command handles a live-but-stalled admission:

1. verify claim/owner identity and 120-second no-progress condition;
2. send TERM and wait at most five seconds;
3. send KILL and wait at most two seconds;
4. prove no provider descendant and no provider-start receipt;
5. record `prelaunch_failed`;
6. release the reservation.

Failure to prove any step leaves the reservation fail-closed and charged weight
unchanged.

## 7. Conditional Option B admission manifest

Schema: `magi-admission-manifest/v1`.

Required fields:

```text
schema_version
admission_id
document_path_id
artifact_sha
protocol_sha
round
phase
persona_set or reviewer_family
state_dir_id
prior_path_basename
prior_sha or null
protocol_snapshot_sha
document_snapshot_sha
deja_context_sha
deja_receipt_sha
deja_rendered_block_sha
prompt_sha list
staged_consumption_receipt_sha
adapter_script_sha
created_by_pid
created_by_start_ticks
created_at
```

Constraints:

- maximum 64 KiB;
- regular file, no symlink;
- mode 0600;
- canonical JSON with duplicate-member rejection;
- all referenced staging files bounded and inside one admission directory;
- no raw prompt, finding text, credential, environment value, or provider output
  embedded in the manifest;
- admission directory name is random/no-replace and not caller-selected;
- every file digest revalidated by `admit`.

Staging bounds:

```text
review document: existing 10 MiB maximum
prior synthesis: 10 MiB maximum
protocol snapshot: 4 MiB maximum
one prompt: 21 MiB maximum
prompt count: 3 maximum
all files in one admission directory: 32 maximum
aggregate admission directory: 96 MiB maximum
diagnostic retained after terminal prelaunch failure: 64 KiB maximum
```

One document review lock permits at most one live admission directory for that
canonical document, regardless of the 16-weight fuse. Admission requires at
least 192 MiB free space plus the measured rollback-backup size. `bytes_staged`
is checked after every write; overflow or ENOSPC fails before charge.

A host-global capacity registry at
`~/.local/state/claude-harness/magi-capacity.json`, protected by its own flock,
closes cross-document allocation races. Before bundle creation, an owner
atomically reserves 96 MiB staging plus measured backup bytes and holds the
reservation through cleanup or provider start. The registry binds document ID,
bundle ID, PID/start ticks, bytes, provider slots, and expiry; dead-owner
recovery uses the same identity proof as bundle cleanup.

Provider-slot reservation is one for xfamily and three for fanout, held through
provider completion. Initial host cap is six provider processes and may only be
tightened until production-shaped benchmarks record:

```text
p50/p95/p99 peak RSS per provider and per fanout
CPU seconds and wall time
process/FD peak
network bytes and rate-limit response
```

The measured unit is the whole process tree: adapter, gateway, isolation/tmux
supervisors, timeout process, provider/interpreter, scrubbers, serializers, and
concurrent bounded copies. Admission reserves `whole-tree p99 RSS * 1.25` per
slot plus 1 GiB untouched host memory and the measured peak FD/process count.
Multiple document IDs fail before allocation when aggregate disk, memory, FD,
process, network, or six-slot reservation exceeds a cap.

Provider I/O limits:

```text
raw structured stdout per provider: 2 MiB
raw stderr per provider: 4 MiB
sanitized canonical findings: 1 MiB
bounded diagnostic/log retained per provider: 4 MiB
stream/spool chunk: 64 KiB
```

Scrubbers must not call unbounded `read()`/`sys.stdin.read()`. They stream to
bounded no-replace spools or reserve the complete bounded allocation before
read. Overflow terminates the provider/consumer process tree deterministically
and remains charged because provider exec was attempted. Benchmarks include
maximum valid output, malformed maximum output, and overflow under six-slot
concurrency.

Successful/provider-started attempts clean admission staging after canonical
promotion. Terminal prelaunch attempts retain only the bounded manifest and
diagnostic, deleting no canonical artifacts. Startup recovery removes orphan
admission directories only after matching document/claim/owner identity.

## 7.1 Common Option 0A0/A/B launch-bundle lifecycle

All options use the same numeric staging bounds. From document-lock
acquisition, each creates a random no-replace,
mode-0700 bundle directory and a mode-0600 owner manifest containing PID/start
ticks, adapter kind, exact document identity, stage, completed/total counters,
`last_progress_at`, and `bytes_staged`.

`scripts/magi_preclaim_watchdog.py` is a protocol-bound executable started as
an independent process before the adapter acquires the document lock. It closes
all review/provider lock FDs, polls every ten seconds, and monitors:

```text
schema_version: magi-preclaim-heartbeat/v1
bundle/document ID
owner PID/start ticks/adapter kind
host boot ID
monotonic start/last-progress/deadline
stage and completed/total counters
bytes staged/reserved
watchdog PID/start ticks
```

It is per-attempt, not a persistent daemon. The adapter verifies watchdog
liveness every heartbeat interval and aborts before claim if it dies. Host
reboot leaves an orphan handled by next-invocation recovery; monotonic values
from another boot ID are never compared.

The owner atomically updates a durable JSON heartbeat every 30 seconds.
Initial spike deadline is 180 seconds. Maximum-shape xfamily/fanout benchmarks
record p50/p95/p99 bytes read/written, elapsed bundle-build/lock-hold time, peak
FDs, fsync cost, and crash-rebuild time. The released deadline is
`max(180 seconds, 3 * worst-shape p99)` and must not exceed 300 seconds;
otherwise the spike fails. No-progress alarm is
`min(120 seconds, deadline / 2)`. The watchdog may terminate only an owner
whose PID/start ticks, command line, adapter kind, document ID, and bundle
identity all match:

```text
TERM -> wait 5 seconds -> KILL -> wait 2 seconds
```

It then proves no provider descendant and no ledger claim for the proposed
claim ID. Only then may it delete that verified orphan bundle and release the
document lock. A crash at 80% staging follows the same next-invocation recovery:
delete only the verified orphan, write a bounded diagnostic, rebuild from zero.
Recovery must complete under five minutes in fault tests.

Every adapter child closes the inherited document-lock FD before any blocking
wait. The watchdog can therefore TERM/KILL a verified, killable adapter that is
stuck waiting on an uninterruptible test child; owner exit releases the lock
even if that child remains blocked. A genuinely unkillable owner remains
fail-closed—no forced unlock. Decision output is a bounded
`*.PRECLAIM_FAILED.json` plus stderr and host syslog, containing identities and
reason codes but no prompt/provider content. Watchdog exits after claim handoff,
verified cleanup, or terminal alert; no install/remove daemon lifecycle exists.

The spike pre-registers these 0A0/Option A acceptance thresholds:

```text
stub launches: >= 1000
durable claim receipt -> gateway child execve attempt:
  p99 <= 20 milliseconds
  maximum <= 100 milliseconds
post-claim filesystem/subprocess/lock/unbounded validation operations: 0
pre-provider deterministic false charges under all injected failures: 0
```

Timestamps use one monotonic clock and are stored in the test receipt. Any
threshold breach, or any normal fallible operation discovered after charge,
automatically rejects Option A and requires an explicit Option B authorization
decision.

Snapshots are hashed while written once. Authoritative held descriptors retain
their verified device/inode/size identity through launch; no second full scan
is allowed. Fanout prompt assembly reuses one immutable document/prior snapshot
and streams from held descriptors where provider interfaces permit it.

Under Option A, the gateway pre-generates a UUID claim ID. The staged Deja consumption receipt
includes that ID and is published before charge with status
`pending_claim`. The guard claim transaction records the same receipt digest
and changes its semantic authority to claimed; verifiers accept it only when
the canonical ledger contains that exact charged claim. Claim denial leaves an
unauthoritative orphan, removed by the owner-bound cleanup. No second
filesystem publication is required between claim commit and child `execve`.

## 8. Failure classification

Option 0A0/A pre-claim diagnostics and Option B uncharged pre-provider reasons:

```text
ARTIFACT_IDENTITY_MISMATCH
PRIOR_IDENTITY_MISMATCH
PROTOCOL_SNAPSHOT_FAILURE
DEJA_FROZEN_IDENTITY_MISMATCH
DEJA_RENDER_FAILURE
PROMPT_BUILD_FAILURE
CONSUMPTION_RECEIPT_STAGE_FAILURE
ADMISSION_MANIFEST_FAILURE
ADMISSION_REVALIDATION_FAILURE
```

Charged reasons after Option 0A0/A `claim` or Option B `provider_started` remain:

```text
PROVIDER_TIMEOUT
PROVIDER_EXIT
PROVIDER_OUTPUT_INVALID
SCRUB_FAILURE
SCHEMA_OR_CONVERGENCE_REJECTION
OUTPUT_PROMOTION_FAILURE
ADAPTER_OR_HOST_CRASH_AFTER_PROVIDER_START
```

Unknown classification fails closed. It cannot receive zero-weight recovery.

## 9. Conditional Option B crash semantics

### Crash while admitted

On the next adapter/autorun invocation, guard recovery checks:

- owner PID/start-ticks no longer matches;
- no provider-start receipt;
- no provider descendant registered for the claim;
- no success artifacts.

Then it records `prelaunch_failed` with
`OWNER_DIED_BEFORE_PROVIDER_START`, cleans only the claim admission directory,
and releases the reservation.

### Crash after provider-start

The attempt remains charged. Existing abandoned/failed recovery applies.

### Crash between provider-start commit and process spawn

The attempt remains charged by default. This narrow gap cannot be safely
distinguished from a spawned process that vanished before observation.

A future claim-scoped startup credit may cover it only with structural
cross-CLI evidence equivalent to the reviewed #271 mechanism. It is not part of
the minimum fix.

## 10. Historical incident follow-up

This is not part of the MVP. A separate approved follow-up may add one closed,
reviewed attestation for the H0a incident after the live boundary fix ships.

The attestation must pin:

- canonical issue identifier;
- document path ID;
- claim ID `23b02707-88ae-41d2-b182-9fbc7be2e3d4`;
- artifact SHA
  `51c98711f8a615a4a9ef07a421301d77844585d8871645c41f844270c7a77beb`;
- protocol SHA;
- exact history-prefix SHA and gross weight 16;
- round 2 / xfamily / weight 1;
- exact failed-envelope SHA;
- adapter script SHA;
- control-flow stage `deja-render-before-provider-process`;
- reviewer count 1;
- `turn_observed=false`.

The repair records a tombstone and credits exactly one weighted launch. It does
not delete the failed launch or change its terminal status.

This repair does not unblock H0a plateau. Effective usage would become 15/16,
while the revised exact artifact requires a new fanout plus cross-family cycle,
weight 4. The campaign must remain blocked unless a genuinely separate,
independently scoped task is reviewed under its own authority.

## 11. Conditional Option B backward compatibility

- Existing schema-version-1 ledgers remain readable.
- Existing `running` entries are interpreted as already
  `provider_started`/charged.
- Existing success/failure/repair semantics remain unchanged.
- New entries add explicit `accounting_state`, `reserved_weight`,
  `charged_weight`, `admission`, and `provider_start` records.
- Loader rejects partial combinations and duplicate admission IDs.
- Global usage is:

```text
sum(charged_weight)
- validated claim-scoped startup credits
- validated closed historical credits
```

- Reservation admission uses:

```text
effective charged usage
+ sum(reserved_weight for live admitted claims)
+ requested phase weight
<= ceiling
```

## 12. Security and abuse cases

Implementation must reject:

- forged prelaunch diagnostics for a charged attempt;
- deletion of provider-start receipt followed by refund;
- PID reuse without matching start ticks;
- symlink/hardlink admission-manifest substitution;
- manifest path escape from state directory;
- artifact/protocol/prior ABA mutation;
- duplicated admission ID or claim ID;
- two live reservations consuming one remaining slot;
- reuse of one zero-weight failure for multiple replacement claims;
- provider spawn without a provider-start receipt;
- legacy claim path used by an official adapter to bypass admission;
- state-directory switching to evade a live reservation;
- crash cleanup removing canonical reviewer artifacts;
- historical repair against any ledger prefix not byte-identical to its
  attestation.

Threat model remains T1 accidental skip/bug. A malicious same-UID process can
forge local files and is outside the existing Magi guarantee.

## 12.1 Release and downgrade protocol

Choose backward-reader-first delivery:

1. release generation R with readers for both current and Option B ledger
   fields, but Option B writers disabled;
2. verify every installed adapter/hook resolves to R and refuses mixed protocol
   identity;
3. back up every target campaign ledger, autorun registry, and installed plugin
   manifest under
   `~/sanada_backup_persistent/magi_accounting_<timestamp>/`, recording paths
   and SHA-256;
4. rehearse restore in a fixture and require completion under five minutes;
5. release generation R+1 that may activate new writers;
6. refuse activation if any installed entrypoint reports R-1 or an unknown
   protocol SHA.

Option A writes no new ledger state and may ship in one generation, but still
requires mixed-generation refusal because adapters and gateway must match.

Rollback after an Option B write is permitted only to generation R or newer,
because R is the first backward reader. Restoring R-1 after new-format state is
forbidden. Restore never edits a ledger in place; it restores the exact backed
up set only after all adapter/provider processes stop and locks are proven
free.

Before Slice 0A0 and before reinstall, record a read-only collision receipt:

```text
worktrees/branches and owners touching Magi
live claims and canonical review locks
active Magi/provider processes from the host namespace
installed cron/timers/hooks
free disk and memory
maintenance/change-window owner
```

A canonical activation lock at
`~/.local/state/claude-harness/magi-activation.lock` closes the
check-then-activate race. Reinstall/writer activation holds it exclusively;
adapters, autorun, hooks, and scheduled Magi jobs hold it shared from protocol
resolution through launch admission. Acquire exclusive before inventory,
revalidate while held, retain through install/protocol verification and
post-activation health checks, then release. The receipt records lock
device/inode, owner PID/start ticks, acquisition, and release timestamps.

R-1 does not honor that new lock, so activation begins with a pre-lock
quiescence phase:

1. back up hook/timer registrations, installed manifests, and every owned
   `harness-cross-cli` executable;
2. disable Stop-hook/autorun/cron/timer launch sources;
3. atomically move every manifest-owned `harness-cross-cli` executable to a
   hash-named quiescence path, leaving no executable at its canonical path;
4. stop and verify all matching Magi/provider processes;
5. acquire every discovered canonical document review lock;
6. re-inventory and only then acquire the new exclusive activation lock.

The missing executable is a fence already honored by R-1 adapters before their
campaign claim. Unknown/unowned cross-CLI paths abort quiescence. The
maintenance owner forbids manual provider launch during the window. Restore
the exact executable hashes and launch registrations only after new protocol
health checks.

Fault tests race an R-1 xfamily/fanout launch at every quiescence step. It must
either finish before process drain or fail before claim at the missing
cross-CLI preflight; it cannot overlap writer activation.

Activation thresholds, remeasured under that lock:

```text
free disk >= max(1 GiB, 2 * measured backup bytes + 192 MiB)
free memory >= 1 GiB + configured minimum runnable provider-slot reservation
swap used <= 25%
one-minute load / logical CPU count <= 0.70
active provider processes == 0
provider CLI capability checks == healthy
provider/network rate-limit status == not limited
all canonical Magi review locks == free
```

Unreadable inventory/counters or a failed threshold blocks release activation.
Overlap may be serialized for coding but cannot coexist with reinstall or
writer activation.

Read-only planning measurement on 2026-07-31 found 7.9 GiB of 16 GiB swap in
use, above the 25% activation threshold. This does not block documentation or
coding, but release activation remains blocked until a maintenance window
reduces swap usage to at most 4 GiB and every inventory/threshold is remeasured
under the activation lock. Review-time measurements are never reused as the
release receipt.

## 13. Implementation slices

### Slice 0A0 — narrow pre-claim relocation

Entry gate is the same baseline/collision receipt below.

Files:

```text
scripts/magi_xfamily.sh
scripts/magi_fanout_codex.sh
scripts/magi_deja_context.py
tests/test_claude_provider.sh
tests/test_grok_provider.sh
tests/test_fanout_scrub.sh
```

Work:

- move existing deterministic preparation before claim;
- precompute fixed provider commands and shell values;
- inject all local failures and prove usage unchanged;
- structurally enumerate every operation between claim and `execve`;
- run 1,000 production-shaped stub launches and bundle/lock benchmarks;
- forecast the remaining gateway size/cost.

Exit:

- zero pre-claim false charges;
- exact residual wrapper/setup operations and timing are measured;
- timing/bundle/lock thresholds pass;
- no release or production activation;
- if recurrence/payback fails, defer after evidence;
- if recurrence/payback passes, authorize Slice 0A.

### Slice 0A — descriptor-safe gateway spike

Authorized only after Slice 0A0 completes and the recurrence/payback gate
supports a shippable correction.

Entry gate:

- append/link a bounded read-only baseline receipt with false-charge count,
  lost weighted launches, blocked mandatory xfamily rounds, recovery hours,
  marginal USD classification, conservative payback, and source ledger digests;
- record the 8-hour target and 12-hour hard abort;
- record the activation/collision receipt;
- abort coding if the functional value gate in §3.2 is not met.

Files:

```text
scripts/magi_xfamily.sh
scripts/magi_fanout_codex.sh
scripts/magi_campaign_guard.py
scripts/magi_provider_exec.py
scripts/magi_preclaim_watchdog.py
scripts/magi_deja_context.py
scripts/magi_scrub.py
tests/test_campaign_guard.py
tests/test_claude_provider.sh
tests/test_grok_provider.sh
tests/test_fanout_scrub.sh
```

Work:

- materialize and validate all local launch inputs before `claim`;
- add a claim receipt written to a gateway-chosen no-replace bounded path so
  stdout parsing is not an identity authority;
- add the descriptor-safe gateway as the only official provider invocation;
- prestart isolation supervisors, scrubbers, bounded spools, and inner
  launchers; require claim-scoped READY before charge;
- release descriptor-based provider exec with the pre-opened gate pipe;
- add the gateway and any new receipt schema to `magi_protocol.py` closed
  protocol identity and immutable snapshots;
- move Deja consumption staging before claim and authoritative publication to
  the already validated bundle;
- inject every local failure point and measure the claim-to-exec gap;
- record ledger-derived false-charge baseline and person-hour forecast.

Exit:

- all pre-`execve` deterministic preparation failures consume zero charged
  weight;
- provider stubs remain untouched on those failures;
- direct provider/cross-CLI invocation is absent from official adapters;
- residual risk is only OS failure after durable claim and before gateway exec;
- 1,000-stub timing receipt meets p99/max thresholds;
- syscall/process-tree traces for production-shaped Claude, Codex, and Grok
  executable/interpreter chains show no post-charge setup operation;
- if all pass, stop and do not implement Slices A–D.

### Conditional Slice A — schemas and pure ledger model

Files:

```text
schemas/magi-admission-manifest.schema.json
scripts/magi_campaign_guard.py
tests/test_campaign_guard.py
```

Work:

- introduce `admitted`, `provider_started`, `prelaunch_failed`;
- separate reserved and charged usage;
- implement `admit`, `provider-start`, `finish-prelaunch`;
- implement dead-owner admitted recovery;
- preserve v1 ledger loading.

Exit:

- pure guard tests pass;
- concurrency reservation test proves no oversubscription;
- old ledger fixtures remain accepted.

### Conditional Slice B — xfamily adapter

Files:

```text
scripts/magi_xfamily.sh
scripts/magi_deja_context.py
tests/test_claude_provider.sh
tests/test_grok_provider.sh
tests/test_magi_deja_context.py
tests/test_xfamily_target_root.sh
```

Work:

- build immutable admission bundle before `admit`;
- make frozen Deja mismatch fail without ledger charge;
- stage/publish consumption receipt through admission;
- call `provider-start` immediately before selected provider invocation;
- preserve Claude/Grok provenance and exact argv rails.

Exit:

- provider stub is never invoked on every prelaunch failure injection;
- global/campaign charged usage is unchanged;
- no canonical xfamily output or plateau marker exists.

### Conditional Slice C — fanout adapter

Files:

```text
scripts/magi_fanout_codex.sh
scripts/magi_classify_failure.py
tests/test_fanout_scrub.sh
tests/test_campaign_guard.py
```

Work:

- reuse the same admission bundle/lifecycle;
- atomically start all three reviewers only after one weighted
  `provider-start`;
- keep three-reviewer independence;
- keep #271 startup credit narrow and compatible.

Exit:

- local prompt/Deja failures cost zero;
- any reviewer process start charges all three;
- partial provider startup remains charged unless existing structural startup
  credit proves zero turns for all three.

### Conditional Slice D — controller and docs

Files:

```text
scripts/magi_autorun.py
scripts/magi_design_convergence_gate.py
scripts/magi_convergence_gate.py
README.md
skills/dual-magi-review/SKILL.md
skills/ultramagi/SKILL.md
tests/test_autorun.py
tests/test_design_convergence_gate.py
tests/test_convergence_gate.py
tests/test_campaign_guard.py
```

Work:

- surface prelaunch failure as the exact corrective transition;
- distinguish “retry same artifact” from “new fanout required because artifact
  changed”;
- document that repaired accounting does not grant enough H0a budget.

Exit:

- autorun cannot loop on a zero-weight deterministic failure;
- mismatch message names frozen/current SHA and required next phase;
- any later historical fixture repair is one-time and prefix-bound.

## 14. Test matrix

Mandatory tests:

| Case | Expected |
|---|---|
| Deja SHA mismatch before xfamily | pre-claim exit, provider untouched, usage unchanged |
| prior SHA mismatch | pre-claim exit, usage unchanged |
| protocol changes before claim | claim denied, usage unchanged |
| prompt/fsync failure | pre-claim exit, usage unchanged |
| consumption staging failure | pre-claim exit, usage unchanged |
| any option crashes at 80% staging | verified orphan rebuilt under 5 min, no charge |
| any option live infinite stall | watchdog recovers lock/bundle, no charge |
| watchdog dies before claim | adapter aborts, next invocation recovers |
| adapter waits on blocked child | independent watchdog kills verified owner, child holds no lock |
| owner genuinely unkillable | fail-closed alert; no forced unlock |
| 0A0 operation between claim and fixed execve | structural test failure |
| Option A/B direct provider/cross-CLI adapter path | structural test failure |
| gateway without current claim receipt | exec denied |
| gateway validation fault at every step | fault occurs before claim, no charge |
| Claude/Codex/Grok production-shaped chains | syscall tree proves READY-before-claim and exec-after-release |
| 1,000 stub launches | p99 <= 20 ms, max <= 100 ms, zero post-claim normal I/O |
| two contenders for final slot | one claim succeeds, second budget denied |
| multiple documents reserve 96 MiB/slots | host-global cap prevents oversubscription |
| six-slot maximum/malformed output | whole-tree RSS/FD bounds hold |
| stdout/stderr overflow | provider tree terminated deterministically, attempt charged |
| R-1 launch races activation | finishes before drain or fails pre-claim at cross-CLI fence |
| Option B owner stalls while admitted | bounded cancel releases reservation, no charge |
| Option B owner dies while admitted | recovery releases reservation, no charge |
| Option B owner dies after provider-start | charged abandoned/failed |
| provider exits before valid output | charged |
| provider timeout | charged |
| success promotion | exact existing G1–G9 behavior |
| state directory changes | canonical document ledger still prevents reset |
| old v1 ledger | loads with identical effective usage |
| Option B malformed accounting fields | ledger rejected |
| later historical attestation mismatch | repair denied |

Fault injection points:

```text
after protocol snapshot fsync
after Deja render
after prompt fsync
after consumption-receipt staging
after pending claim-bound receipt fsync
before claim
after claim ledger fsync
before child execve
```

Conditional Option B adds:

```text
after admission-manifest fsync
after admitted ledger fsync
before provider-start
after provider-start ledger fsync
before fork/exec
after fork before PID receipt
```

## 15. Verification commands

Targeted:

```bash
python3 plugins/harness-magi-codex/tests/test_campaign_guard.py
python3 plugins/harness-magi-codex/tests/test_magi_deja_context.py
bash plugins/harness-magi-codex/tests/test_claude_provider.sh
bash plugins/harness-magi-codex/tests/test_grok_provider.sh
bash plugins/harness-magi-codex/tests/test_fanout_scrub.sh
bash plugins/harness-magi-codex/tests/test_xfamily_target_root.sh
```

Then run the repository's complete `harness-magi-codex` test list documented in
its README. No test may invoke a paid provider; provider CLIs are deterministic
stubs.

## 16. Delivery order and rollback

Delivery order:

1. Slice 0A0 narrow relocation;
2. evaluate recurrence/payback; defer release if it fails;
3. if payback passes, authorize Slice 0A gateway;
4. if 0A passes, stop feature expansion;
5. only if 0A fails, authorize conditional Slices A–D;
6. full test suite;
7. Claude adversarial implementation review;
8. Codex final fixes/tests;
9. plugin version bump and cachebuster reinstall through the project workflow.

Rollback:

- before release: revert the feature branch;
- after release: follow §12.1 backward-reader protocol;
- never roll back only adapters or only guard because lifecycle protocols must
  match;
- existing new-format ledger entries must remain readable by the rollback
  generation or rollback is forbidden.

Options 0A0/A add no ledger format; 0A0 remains the preferred
rollback-safe result.

## 17. Acceptance

Complete only when:

- all pre-`execve` deterministic preparation failures consume zero charged
  weight;
- 0A0 is evidence-only; no release claims it as the production fix;
- a released fix includes Slice 0A gateway or a separately reviewed stronger
  mechanism;
- all claimed Option 0A0/A/provider-started Option B attempts remain charged under
  failure;
- exact-revision, Deja, prior, protocol, and G1–G9 invariants remain unchanged;
- concurrency cannot oversubscribe either ceiling;
- Option B crash recovery, if built, is monotonic and bounded;
- v1 ledgers retain identical effective usage;
- the selected charged path is structural: 0A0 has no normal operation between
  claim and fixed provider `execve`; 0A/B require the gateway and current
  claim/provider-start identity;
- H0a historical repair is absent from the MVP;
- docs explicitly state that accounting repair is not fuse extension;
- full plugin tests and adversarial implementation review pass.
