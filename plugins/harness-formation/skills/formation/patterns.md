# formation — patterns, long-run discipline and worker memory

Read with [SKILL.md](SKILL.md).

## Leases between workers (#288)

To follow a request between workers, such as a temporary claim on some files,
give it an ID that is never reused. Start each message's first line with
`LEASE <id>`, `ACK <id>` or `RELEASE <id>`, sent with `formation msg`. Then
decide from the mailbox rows for that exact ID, sender and recipient:

<!-- lease-state:begin (run by tests/test_lease_state_runbook.sh) -->
```bash
# lease_state <id> <requester> <writer>...  ->  RELEASED | ACKED | ACK_WAIT | UNKNOWN
lease_state() {
  local log="${FORMATION_MAILBOX:-${FORMATION_HOME:-$HOME/.formation}/mailbox/log.jsonl}"
  local id="$1" requester="$2" state; shift 2
  state="$(jq -Rnr --arg id "$id" --arg req "$requester" '
    $ARGS.positional as $writers
    | [inputs | fromjson? | objects | select(.body | type == "string")
       | . + {w: (.body | split("\n")[0] | split(" "))} | select(.w[1] == $id)] as $rows
    | def sent($word): [$rows[] | select(.w[0] == $word and .from == $req) | .to];
      [$rows[] | select(.w[0] == "ACK" and .to == $req) | .from] as $acks
    | if ($writers | length) == 0 or ($writers - sent("LEASE")) != [] then "UNKNOWN"
      elif ($writers - sent("RELEASE")) == [] then "RELEASED"
      elif ($writers - $acks) == [] then "ACKED"
      else "ACK_WAIT" end
  ' "$log" --args "$@" 2>/dev/null)" || state=UNKNOWN
  echo "$state"
}
```
<!-- lease-state:end -->

Send `LEASE` and `RELEASE` to every writer. `UNKNOWN` means the monitor cannot
read the mailbox or does not find a request row for each writer (retention trims
old rows). Report `UNKNOWN` as is, never as `ACK_WAIT`.
An ACKED claim only lets its holder edit those files. It is not a review
verdict (`formation verdict`) and not permission to merge or publish.

## Patterns

Reusable workflows discovered through actual multi-worker runs. Reach for one
of these before designing a coordination protocol from scratch.

### Race-pivot
- **When**: parent has a default approach; sub-worker explores an experimental
  variant in parallel, with explicit promotion criteria.
- **Setup**: parent runs `single` baseline; worker runs `exp` variant in
  isolation (separate collection / DB / output dir to avoid contamination).
- **Pivot rule**: declare a numeric threshold in the briefing. If exp metric ≥
  X sustained over Y minutes → promote exp to canonical; if exp metric < lower
  threshold → kill exp and let single complete.
- **Promotion mechanics**: Qdrant snapshot rename, DB swap, DNS cutover —
  pre-write the cutover commands in the briefing so promotion is mechanical.
- **Why**: lets the parent commit to a safe path while the worker explores;
  no rollback regret because exp was always isolated.

### Synthetic-then-real progressive validation
- **When**: target dataset is large (tens of GB+) and pull cost is high.
- **Setup**: smoke-test on synthetic data first (1–2M points, ~10 min). The
  vector content can be irrelevant when the downstream treats it as opaque
  (e.g., Qdrant insert speed); only the payload schema needs to be
  representative.
- **Promotion**: once the smoke baseline is trusted, pull real shards.
- **Why**: a host-throttled R2 pull of a 45 GB shard can burn 3 h before any
  feedback. Smoke-first surfaces throttling, disk shortfall, or schema
  mismatches in minutes, not hours.

### Touch-not contract
- **When**: parent has live production state that the worker must read but
  not mutate.
- **Briefing example**: "Read-only on collection `prs_chunks` and CPU instance
  #X. No PUT, no DELETE, no schema change. Use a separate collection
  `prs_chunks_exp` for any writes."
- **Why**: experimental worker config (PQ disabled, segment_number=16, etc.)
  silently leaks into parent state if the boundary isn't named in writing.
  Cite this contract in the briefing's Decision boundary section.

## Long-run discipline (R1–R4)

Workers that run **multi-hour or multi-day** (vast.ai GPU rentals, 100M+
chunk processing, multi-shard upserts) must obey four protocol rules. These
exist because rented hosts die without warning (hardware failure, network
partition, proxy outage); idle local workers don't have the same exposure but
should still respect R3.

### R1 — Cadenced R2 checkpoint push
Long-run upsert / generate / transform writes intermediate state to R2 at a
fixed cadence (e.g., per 20M points per daemon, or per 100 GB of output).
Local snapshot is deleted post-push to relieve disk pressure.
Path convention: `r2:<bucket>/checkpoints/<phase>/<worker>_<units>_<ts>.<ext>`

### R2 — Disk pre-flight (output × 1.5)
Before the contract: `required_disk_gb = expected_output_bytes / 1e9 * 1.5`.
The default `--disk 150` for vast.ai contracts is **forbidden** for shard
processing — it has lost $55+ to 88 % completion crashes. Always compute.

### R3 — Stall alarm (15 min progress = 0 → alert)
Worker spawns `stall_watchdog.sh` alongside the main task. 15 min with no
progress → mailbox alert to parent. False positives are cheap; silent stalls
are not.

### R4 — Host-death threshold (30 min unrecoverable → destroy)
Sustained ping packet loss for 30 min plus one failed `vastai reboot
instance` = host death confirmed. The vast.ai dashboard's `cur_state=running`
has been observed to lie in this scenario; do not trust it. After the 30 min
mark, further wait is sunk cost — destroy the contract and re-spawn elsewhere.

### Applicability
- 16+ daemon long-run, vast.ai $5+ rental, 1 h+ wall time → all four rules apply.
- Local idle worker < 1 h → R3 only (a cron / `ScheduleWakeup` is acceptable
  in lieu of `stall_watchdog.sh`).

## Nesting: trunks and branches

In a registered Codex worker, distinct nonempty `CODEX_SESSION_ID` and
`CODEX_THREAD_ID` cause identity-dependent commands to exit 8 (#298).
Neither value supplies a route. Other CLIs and shells missing a marker still
rely on pane and registry checks, which cannot distinguish a child sharing
the same pane. Include the return-only rule in every child prompt.

A worker that needs parallelism has two ways to get it, and they are NOT
interchangeable:

- **Subagent (Agent/Task tool)** — the worker's *internal* fan-out. Runs
  inside the worker's own process, **no new pane**. The human sees only the
  worker, not its children. This is the default for a worker's child tasks.
- **`formation spawn` (new pane)** — a *peer* the human wants to observe and
  steer directly. Every spawn adds a pane to the orchestrator's tmux.

The failure mode is **pane explosion**: a worker that `formation spawn`s its
own children buries the human orchestrator under panes they can't track, and
the whole point of formation — live observability of a *small set of trunks* —
is lost. So:

- **Trunk → formation pane.** The few peers the human wants to watch / redirect.
- **Branch → subagent.** A trunk's own fan-out (parallel readers, per-item
  transforms, bounded builds). Invisible to the human, managed by the trunk,
  returns a result.

Decision rule a worker applies before spawning a child: *"does the human need
to watch or steer THIS child directly?"* — yes → `formation spawn` (rare);
no → subagent (the common case). Put this rule in worker briefings so the
convention holds from the first turn (e.g. "child tasks go to subagents;
`formation spawn` only for children the human must watch directly").

### Memory namespace (detailed)

Workers write to `~/.claude/projects/<project>/memory/formation/<self_id>/`
only. Parent's `feedback_*.md` / `project_*.md` / `reference_*.md` at the
memory root are off-limits.

Canonical worker memory filenames (examples observed in real runs):

- `briefing_received.md` — the worker's own first-read interpretation of the
  briefing; useful for diffing later against drift.
- `<name>_strategy.md` — strategy notes for a named pivot (e.g.,
  `race_pivot_strategy.md`).
- `spec_evolution_<period>.md` — running log of instance spec / rate
  iteration during a long task.
- `<topic>_habit.md` — discipline rules the worker writes for itself
  (e.g., `mailbox_poll_habit.md`).
- `gotcha_<short_name>.md` — cautionary notes about traps the worker hit.

Worker memory is **session-scoped**: a future spawn under the same id does
not inherit it (and should not assume it). Generic learnings worth keeping
must be reported to the parent via `formation done`; the parent decides
whether to promote them into root-level `feedback_*` / `reference_*`. The
worker never promotes on its own.
