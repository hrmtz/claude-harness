#!/usr/bin/env bash
# pipeline_preflight_gate — PreToolUse hook
#
# Blocks dangerous integration patterns until the operator has run a
# small-batch smoke test, sampled the data, and verified bandwidth at
# each layer. Forces the small-batch-smoke-before-bulk discipline that
# memory-only rules keep failing to enforce under cognitive load.
#
# Trigger patterns (all bash hot paths that compounded into 12-bug
# cascades during the 2026-04-30 vast.ai R2 sync incident):
#   1. Cloud instance creation (vastai/hcloud/aws-ec2/gcloud)
#   2. Multi-component data pipelines (curl|zcat|python|psql or
#      cross-host pg_dump|psql) — N≥3 chained processes through
#      heterogeneous formats
#   3. Bulk parallel shell loops (for ... do ... & ... done with N≥4)
#   4. New jsonl/binary format consumption without prior sampling
#
# Bypass: complete the pre-flight checklist + create ack file at
# ~/.local/state/pipeline-preflight/<trigger>.ack (30 min validity).
#
# This hook is intentionally STRICT. The whole point is that memory rules
# get ignored under pressure; only a hard gate forces the discipline.

set -e

# Read PreToolUse JSON envelope from stdin.
# Cross-CLI (gh #55): Claude/Codex send .tool_name="Bash"; Grok sends
# .toolName="run_terminal_command". Accept both — otherwise a Grok payload has an
# empty TOOL_NAME, fails the != "Bash" test, and the gate silently skips (fail-open).
# This gate blocks via `exit 2` (+ stderr reason), which Grok honors as a deny.
INPUT=$(cat)
TOOL_NAME=$(echo "$INPUT" | jq -r '.tool_name // .toolName // ""' 2>/dev/null || true)
case "$TOOL_NAME" in Bash|run_terminal_command) ;; *) exit 0 ;; esac

CMD=$(echo "$INPUT" | jq -r '.tool_input.command // .toolInput.command // ""' 2>/dev/null || true)
[ -z "$CMD" ] && exit 0

# Whitelist commands whose -m/--body args often quote patterns described
# in prose (commit messages, gh issue/PR bodies, gh release notes etc).
# Hooks should not trip on documentation describing the patterns.
if echo "$CMD" | grep -qE '^[[:space:]]*(git[[:space:]]|gh[[:space:]]|cd[[:space:]][^|;&]*[[:space:]]*(&&|;)[[:space:]]*(git|gh)[[:space:]])'; then
  exit 0
fi

# (#5) Quote-strip + shell-sink, for the bulk-parallel-loop trigger below. That pattern is
# only dangerous if a shell actually EXECUTES the loop. When the for...do...& text lives
# ONLY inside quotes (echo/printf/python -c prose, doc strings) and there is no shell
# interpreter sink, it is inert data — don't gate it. `echo '...loop...' | bash` keeps
# gating because the sink is present.
CMD_UNQUOTED=$(printf '%s' "$CMD" | sed -E "s/'[^']*'//g; s/\"[^\"]*\"//g")
HAS_SHELL_SINK=0
if echo "$CMD" | grep -qE '\|[[:space:]]*(bash|zsh|dash|ksh|sh)([[:space:]]|$)|(^|[^a-zA-Z_/])(bash|zsh|dash|ksh|sh)[[:space:]]+-c|(^|[^a-zA-Z_])eval[[:space:]]'; then
  HAS_SHELL_SINK=1
fi

# --- detect trigger patterns ---
trigger=""
why=""

# (1) Cloud instance creation
if echo "$CMD" | grep -qE '^[[:space:]]*(vastai create instance|hcloud server create|aws ec2 run-instances|gcloud compute instances create)'; then
  trigger="cloud-instance-create"
  why="cloud rental locks in a per-hour billing clock; 'just rent and try' compounds into hours of debug + cost. Smoke 1 small instance with target workload first."
  shuzo="rental clock 始まる前に smoke 1 unit。それで本番が読める、慌てるな。"
fi

# (2) Multi-component pipeline involving HTTP fetch + decompress + parser + DB COPY
# The exact pattern that broke 5 times during R2 sync.
if echo "$CMD" | grep -qE 'curl[[:space:]].*https?://' && \
   echo "$CMD" | grep -qE '\|[[:space:]]*(zcat|gunzip|unzstd)' && \
   echo "$CMD" | grep -qE '\|[[:space:]]*(python|python3|jq|awk)' && \
   echo "$CMD" | grep -qE '\|[[:space:]]*(psql|sudo[[:space:]]*-u[[:space:]]*postgres[[:space:]]*psql)'; then
  trigger="multi-component-pipe"
  why="pipe of curl|decompress|parser|DB COPY has 4+ failure modes (partial transfer, EOF, parser-format mismatch, COPY back-pressure). Smoke 1 unit (1 file, 1 row sample) end-to-end first."
  shuzo="pipe N 段、1 段ずつ smoke で 12 bug 防げる。1 unit で happy path 確認、それから本番。いける！"
fi

# (3) Cross-host PG dump stream — require pipe involvement (true streaming)
# 修正 (2026-05-03): SQL 内の 'pg_dump' string literal で false positive 起きてた。
# pipe を必須化することで pg_dump as command (executed) に絞り、quoted SQL は除外。
if echo "$CMD" | grep -qE '\bpg_dump\b[^|]*\|[[:space:]]*(psql|ssh)\b' || \
   echo "$CMD" | grep -qE '(^|[[:space:]&|;])ssh[[:space:]]+[^|;&]*\bpg_dump\b[^|;&]*\|' || \
   echo "$CMD" | grep -qE '\bCOPY[[:space:]]+.*\bFROM[[:space:]]+STDIN[[:space:]]+WITH[[:space:]]+\(FORMAT[[:space:]]+BINARY\)'; then
  trigger="cross-host-pg-stream"
  why="cross-host PG stream subject to network bandwidth ceiling + TCP single-stream limit. Measure source→target raw bandwidth before designing parallelism."
  shuzo="bandwidth 計測 → 設計、慎重に進めば速い。1 file dd で raw measure、それから本番だ。"
fi

# (4) Bulk parallel loop kicking N≥4 backgrounded jobs
# Match either:
#  - for X in 0 1 2 3 ... do ... &
#  - for X in $(seq ...) do ... &
if { echo "$CMD_UNQUOTED" | grep -qE 'for[[:space:]]+[a-zA-Z_]+[[:space:]]+in[[:space:]]+(0[[:space:]]+1[[:space:]]+2[[:space:]]+3|.*\$\(seq)' && \
     echo "$CMD_UNQUOTED" | grep -qE 'do.*&'; } || \
   { [ "$HAS_SHELL_SINK" -eq 1 ] && \
     echo "$CMD" | grep -qE 'for[[:space:]]+[a-zA-Z_]+[[:space:]]+in[[:space:]]+(0[[:space:]]+1[[:space:]]+2[[:space:]]+3|.*\$\(seq)' && \
     echo "$CMD" | grep -qE 'do.*&'; }; then
  trigger="bulk-parallel-loop"
  why="for-loop with N≥4 & jobs amplifies any single-unit bug N times. Run loop with N=1 first to verify the single-unit happy path."
  shuzo="N=1 で happy path 確認 → それから N 倍。1 unit のバグが N 倍に増殖する前に潰せ、いける！"
fi

# (5) Destroy / cleanup of running cloud instance — counterpart to (1)
# Symmetric guard: cleanup forgetting (= bleeding $$) AND reflex destroy
# (= losing in-flight insurance) are both reactive defaults under load.
# This trigger forces a 1-line cost-benefit ack before destroy.
if echo "$CMD" | grep -qE '^[[:space:]]*(vastai destroy instance|hcloud server delete|aws ec2 terminate-instances|gcloud compute instances delete)'; then
  trigger="cloud-instance-destroy"
  why="destroy is irreversible. State 1 line on (a) what changed since last assessment, (b) what alternatives (kill zombie procs / wait N min / pivot script) were considered, (c) why ETA after destroy is better than ETA after fix."
  shuzo="1 行 cost-benefit 言語化 → それで安全に destroy できる。判断した責任を 1 文で書け。"
fi

# (6) Orchestrator / production script kick without dual-magi review
# Per feedback_dual_magi_mandatory_for_scripts + 2026-05-22 v3 incident
# (= 4 production bugs even after 2 dual-magi rounds because review process
# itself had gaps). Force dual-magi ack before kicking long-running orch.
# Detect "production kick" patterns: nohup bash *.sh, bash *_orchestrator*.sh,
# bash *_orch*.sh, bash kickoff*.sh with start/resume/launch/kick subcommand.
if echo "$CMD" | grep -qE 'nohup[[:space:]]+bash[[:space:]]+.*_(orchestrator|orch|kickoff|launcher)[^|;&]*\.sh'; then
  trigger="dual-magi-review-required"
  why="orchestrator/production script kick detected without dual-magi review ack. 2026-05-22 v3 incident: 4 production bugs survived 2 dual-magi rounds because static review misses runtime semantics + canonical violations. Mandatory: dual-magi same-family + cross-family + 1-instance smoke before kick."
  shuzo="dual-magi 2 round + smoke で 30 min 投資 → 17h embed の bug 焼却防げる。今手を抜くな、後で焼ける。"
fi
if echo "$CMD" | grep -qE '^[[:space:]]*bash[[:space:]]+.*scripts/_v[0-9]+_prod_[^|;&]*\.sh[[:space:]]+(start|resume|kick|launch)'; then
  trigger="dual-magi-review-required"
  why="production script kick detected without dual-magi review ack."
  shuzo="dual-magi 必ず通せ。"
fi

[ -z "$trigger" ] && exit 0

# --- check ack file ---
ACK_DIR="$HOME/.local/state/pipeline-preflight"
ACK_FILE="$ACK_DIR/${trigger}.ack"
ACK_VALID_SECS=1800  # 30 min

if [ -f "$ACK_FILE" ]; then
  # GNU stat -c, else BSD/macOS stat -f: a lone GNU call made every ack look expired.
  age=$(( $(date +%s) - $(stat -c %Y "$ACK_FILE" 2>/dev/null || stat -f %m "$ACK_FILE" 2>/dev/null || echo 0) ))
  if [ "$age" -lt "$ACK_VALID_SECS" ]; then
    # ack still valid; let it through
    exit 0
  fi
fi

# --- BLOCK with instructions ---
# 修造 default (各 trigger で override 済の場合はそれ使う)
shuzo="${shuzo:-諦めるな、smoke 1 unit やれば見える。}"

cat >&2 <<EOF
🚧 pipeline-preflight-gate: $trigger

Detected pattern: $trigger
Why this matters: $why

Required pre-flight (small-batch smoke before bulk):
  1. Sample 1 unit of source data:
     - For new jsonl/binary format: head -1 | parse | print keys + types
     - For new instance: spec, bandwidth from public CDN, disk IO
  2. Measure bandwidth at each layer end-to-end with 1 unit
  3. Verify pipeline happy path 1× before parallelism
  4. List 1-3 implicit assumptions; verify each

After pre-flight, create ack file:
  mkdir -p $ACK_DIR
  echo "preflight done \$(date -u +%Y-%m-%dT%H:%M:%SZ): \$ASSUMPTIONS_VERIFIED" > $ACK_FILE

Validity: 30 min. Re-create after major changes (new offer, new file format, new host).

Bypass for emergency only: touch $ACK_FILE  (assume responsibility)

References:
  - feedback_small_batch_smoke_before_bulk_migration
  - feedback_magi_preflight_for_major_updates
  - feedback_no_repeat_mistakes
  - 2026-04-30 vast.ai R2 sync incident: 12 bugs, 6h debug, \$2.50+ sunk before discovering chunks_extracted has no paper_id

🔥 修造: $shuzo
EOF
exit 2
