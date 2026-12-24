# harness-rails

**Operational safety rails for long-running operations.** Pre-flight algorithm fitness check, in-flight anomaly detection (heartbeat + cron watcher), Discord notify, and opt-in gh issue emit. Human-in-loop only — no auto-kill, no auto-revert.

Built after a 23h sunk-cost incident: an HNSW build hit the I/O ceiling because `working_set (320 GB) > RAM (125 GB)`, but no rail caught it. The "early bleeding detection" philosophy lived only in CLAUDE.md memory, not in structural rails.

This plugin makes that detection structural.

## Components

### 1. `safety-rails-preflight` — pre-execution algorithm fitness CLI

Before kicking off a long-running build, check if it'll fit:

```bash
safety-rails-preflight hnsw --rows 165000000 --dim 1024 --ram-gb 125
# REJECT: HNSW peak mem 472 GB > 80% of RAM (100 GB), over by 4.72x
# followed by a list of alternatives (shards, quantization, IVFFlat, more RAM)
```

Exit code `2` on reject. Use in shell scripts to fail fast:

```bash
safety-rails-preflight hnsw --rows ... --ram-gb 125 || exit 2
psql -c "CREATE INDEX ... USING hnsw ..."
```

Supported algorithms: `hnsw`, `ivfflat`, `diskann`. Add more in `lib/safety_rails/preflight.py`.

### 2. `safety-rails-beat` — in-flight heartbeat helper

Long-running scripts write a heartbeat file every interval; the watcher reads it.

**Bash:**
```bash
# inside a long-running loop or before a long DDL
safety-rails-beat write \
    --project my-project \
    --job hnsw_shard_build \
    --eta-hours 4 \
    --metric tuples_done=$(psql -tAc "SELECT tuples_done FROM ...")
```

**Python:**
```python
from safety_rails import heartbeat

def sample():
    return {"tuples_done": pg_query(...)}

with heartbeat.beat("hnsw_shard_build", project="my-project",
                    eta_hours=4, sampler=sample):
    run_long_operation()
```

State location: `~/.local/run/safety-rails/<project>/<job>.json`

### 3. `safety-rails-watcher` — cron-driven anomaly scanner

Reads heartbeat files. Detects:

- **stale** — heartbeat older than 180s (default) → likely crashed/hung
- **eta overrun** — elapsed/eta_hours > 1.5x (warn) / 2.0x (alert) / 3.0x (critical)

On detect:

- Discord notify (per-project channel via `discord-bot post <project>`, or fallback `discord-notify`)
- gh issue create on alert+ only when a project-to-repo map is configured (deduped by title)

GitHub issue emit is disabled by default. Configure one of:

```bash
export HARNESS_RAILS_PROJECT_REPOS='{"my-project":"owner/repo"}'
```

or:

```json
{
  "my-project": "owner/repo"
}
```

at `~/.config/safety-rails/project_repos.json`.

**Does NOT auto-kill or auto-revert.** All repair is human-in-loop. (See "design philosophy" below.)

Cron line:

```cron
*/1 * * * * /path/to/harness-rails/bin/safety-rails-watcher >> /var/log/safety-rails-watcher.log 2>&1
```

### 4. `hooks/pipeline_preflight_gate.sh` — PreToolUse hard block

A behavioral memory rule ("smoke 1 batch before bulk") gets ignored under cognitive load. This hook makes it structural by **blocking** Claude's `Bash` tool calls that hit dangerous integration patterns until the operator has logged a pre-flight ack.

Trigger patterns (built from a 12-bug cascade incident, 2026-04-30):

| Trigger | Pattern | Why |
|---|---|---|
| `cloud-instance-create` | `vastai create instance` / `hcloud server create` / `aws ec2 run-instances` / `gcloud compute instances create` | hourly billing locks in; smoke 1 instance with target workload before fleet rent |
| `multi-component-pipe` | `curl …` + `zcat/gunzip/unzstd` + `python/jq/awk` + `psql … COPY` chained | 4-stage pipe has 4+ failure modes (partial transfer, EOF, parser-format mismatch, COPY back-pressure) |
| `cross-host-pg-stream` | `pg_dump` piped to `psql` or `ssh` / `COPY … FROM STDIN WITH (FORMAT BINARY)` | network bandwidth ceiling + TCP single-stream limit; measure raw bandwidth before parallelism |
| `bulk-parallel-loop` | `for X in 0 1 2 3 …; do … &; done` (N≥4 backgrounded) | for-loop with N≥4 amplifies any single-unit bug N times; verify N=1 happy path first |
| `cloud-instance-destroy` | `vastai destroy instance` / `hcloud server delete` / `aws ec2 terminate-instances` / `gcloud compute instances delete` | cannot be undone; write down why destroying beats fixing |
| `dual-magi-review-required` | `nohup bash …_(orchestrator\|orch\|kickoff\|launcher)….sh` / `bash …scripts/_vN_prod_….sh start` (also `resume`, `kick`, `launch`) | production scripts need a review and a one-unit smoke first |

Bypass: complete pre-flight (sample 1 row, measure bandwidth, smoke 1 unit end-to-end, list assumptions) and:

```bash
mkdir -p ~/.local/state/pipeline-preflight
echo "preflight done $(date -u +%Y-%m-%dT%H:%M:%SZ): assumptions verified" \
  > ~/.local/state/pipeline-preflight/<trigger>.ack
```

Validity: 30 minutes. Re-create after major changes (new offer, new file format, new host).

### 5. Other registered hooks

[`hooks/hooks.json`](hooks/hooks.json) is the full list.

| Hook | What it does |
|---|---|
| `phase_review_gate.sh` | Blocks `bash …/phaseN*.sh` until four review files exist in `docs/reviews/<phase>/`, or a 60-minute ack file exists |
| `ssh_fanout_canonical_check.sh` | Warns when a written `.sh` file contains a risky SSH fan-out or GPU rental pattern. Does nothing in a marketplace install ([#777](https://github.com/hrmtz/claude-harness/issues/777)) |
| `self_check_reminder.sh` | Reminds the agent to check a long background command soon after its start |
| `vastai_create_followup_check.sh` | After `vastai create instance`, adds a one-time cron entry that checks the instance (default: 30 minutes later) |
| `versioning_autorun.py` | **Codex only, off by default.** With `HARNESS_VERSIONING_AUTORUN=1`, or with the file `~/.config/harness/enable/versioning_autorun`, a push that moved `main` in a repository that already has a version tag creates the next tag and a GitHub release (skipped when only documents changed). `HARNESS_VERSIONING_AUTORUN=0` forces it off |

### 5. `hooks/phase_review_gate.sh` — phase reviews

For a command such as `bash scripts/phase6_5_load.sh`, record the reviews in
`docs/reviews/phase6_5/` before running the script. The gate checks
`01_magi_initial.md`, `02_script_bug_hunt.md`, `03_dryrun_findings.md` and
`04_magi_revised.md`. Each file may have at most two lines containing
`<!-- TODO`. A complete review needs no acknowledgement. For emergencies,
`~/.local/state/phase-review/phase6_5.ack` skips the check for 60 minutes.

### 6. `hooks/ssh_fanout_canonical_check.sh` — SSH fan-out warnings

The hook warns about risky patterns in shell script writes, edits and patches.
It looks for `harness-core/hooks/lib.sh` in a checkout, then for `lib.sh`
beside the hook. In a versioned marketplace cache it can use `jq` directly
to check `Write`, `Edit` and `apply_patch` events. The warning is advisory.

## Install

In Claude Code, after adding the marketplace (see the [root README](../../README.md#install)):

```text
/plugin install harness-rails@claude-harness
```

This registers the hooks. To call the CLIs from your shell, add their directory to `PATH`:

```bash
echo 'export PATH="$HOME/.claude/plugins/marketplaces/claude-harness/plugins/harness-rails/bin:$PATH"' >> ~/.bashrc
```

Install crontab on each host that runs long ops:

```bash
crontab -e
# add: */1 * * * * /full/path/to/safety-rails-watcher >> ~/.local/log/safety-rails.log 2>&1
```

For Discord/gh integration, ensure `discord-bot` (or `discord-notify`) and `gh` CLI are on PATH and authenticated.

## Design philosophy

### Why no auto-kill / auto-revert

In the canonical incident (44GB lost from a duplicate watcher restart kicking the same DB-rewriting subprocess twice), automated repair caused more damage than it prevented. This rail commits to the inverse policy:

> Detection automatic. Decision human.

Discord notify + gh issue happen instantly; the operator decides what to do. The framework provides:

- the timing (so you can decide quickly)
- the data (so you can decide correctly)
- the audit trail (so the next time, you remember)

### Scope: algorithm defects only

In scope:
- working set vs RAM ceiling
- algorithm choice appropriateness for data size
- complexity vs scale mismatch

Out of scope (handled by separate ops discipline):
- disk topology / mirror health / JBOD state
- network throughput / firewall
- physical infra capacity planning

### Smoke test cannot detect this

A 1% subset or 1M-row test DB will not detect memory ceiling issues — the working set is too small to spill. Use the `preflight` formula instead. Smoke tests are for correctness; preflight is for resource sizing.

## Motivation: the 23h incident

The full account is in [`docs/INCIDENT_23H_HNSW.md`](../../docs/INCIDENT_23H_HNSW.md).

Summary: 165M chunks × 1024d halfvec HNSW build started with `working_set (320 GB) > RAM (125 GB)`. The build progressed at 1/4 the projected rate, hit 23h41min elapsed at 44% progress, and was killed for a shard ×8 alternative.

The fix was algorithmic (shard the build into RAM-fitting subsets), and that decision could have been made *before* kickoff if `preflight` had existed. This plugin retrofits that rail.

## Not implemented

Per-project `jobs.yaml` settings, a check from another host that the watcher
itself is alive, grouping of repeated incidents, and ETA ranges.

## License

MIT — see [`LICENSE`](../../LICENSE).
