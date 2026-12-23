#!/usr/bin/env bash
# self_check_reminder.sh — PostToolUse Bash hook
# Bash を run_in_background=true で kick した時、 self-check を schedule する
# よう reminder を additionalContext に注入。
#
# Trigger: tool_input.run_in_background == true AND command が long-running 兆候
# (nohup / vastai / embed / export / build / rclone / psql COPY 等)
#
# Skip: command 自体が self-check (= sleep N; check pattern) なら no-op
#
# Why: feedback_self_check_inflight_workers + feedback_early_bug_check の 5 min
# early-check rule を behavioral でなく structural 層に刻む (= 新機能化)。
# Memory に書いただけだと session 跨ぎで drift する (2026-05-21 regression 確認)。

set -euo pipefail

payload=$(head -c 65536 || true)
is_bg=$(echo "$payload" | jq -r '.tool_input.run_in_background // .tool_input.runInBackground // .toolInput.run_in_background // .toolInput.runInBackground // false' 2>/dev/null || echo "false")
cmd=$(echo "$payload" | jq -r '.tool_input.command // .toolInput.command // ""' 2>/dev/null || echo "")

# Not a background Bash → exit silent
[[ "$is_bg" == "true" ]] || exit 0
[[ -n "$cmd" ]] || exit 0

# This very command IS a self-check (sleep N; then poll, or sleep N\n... newline-sep)
# Match: starts with `sleep [0-9]+` followed by space/semicolon/newline (= self-check pattern)
# Newline-separated multi-cmd is the common Bash heredoc style for orch self-check
cmd_head=$(head -c 200 <<<"$cmd")
if grep -qE '^sleep [0-9]+($| |;|&&)|self.check|self_check' <<<"$cmd_head"; then
  exit 0
fi

# Long-running signature (= 5+ min walltime tendency)
LONG_RE='nohup|setsid|vastai|FlagEmbedding|model\.encode|--device cuda|psql.*COPY|rclone (copy|sync)|docker (build|push|pull)|gh workflow|terraform apply|pg_dump|pg_restore|pg_basebackup|CREATE INDEX|REINDEX|VACUUM FULL|ANALYZE.*paper_chunks|ssh.*bash.*\.sh|scp .* -P|build-r2|ingest|embed|export'

if ! grep -qE "$LONG_RE" <<<"$cmd"; then
  exit 0
fi

# Suggest follow-up self-check window. 5 min default for embed/export, longer for index/REINDEX.
window=5
if grep -qiE 'CREATE INDEX|REINDEX|VACUUM FULL|pg_dump|pg_basebackup' <<<"$cmd"; then
  window=10
fi

msg="⏱ long-running bg Bash kicked (匹配 long-running pattern). user の ack を待つな、 ${window} min 後 self-check を schedule して self-report しろ: \`Bash run_in_background: true, command: sleep $((window*60)); <status query here>\`。 task notification 来たら結果を user に proactive report。 Per feedback_self_check_inflight_workers + feedback_early_bug_check。"

# Conservative >=30 minute tendency. Shorter/unknown jobs keep the monitoring reminder only;
# a fabricated precise ETA is worse than an honest lower bound.
RECON_RE='FlagEmbedding|model\.encode|--device cuda|psql.*COPY|rclone (copy|sync)|pg_dump|pg_restore|pg_basebackup|CREATE INDEX|REINDEX|VACUUM FULL|ANALYZE.*paper_chunks|build-r2'
# Job-name heuristic accepts common path/module shapes (ingest_papers.py, prs_ingest,
# run_export.sh) without confusing the shell builtin `export NAME=value` for an export job.
RECON_JOB_RE="(^|[[:space:]\"'])([^[:space:]\"']*[/_.-])?(ingest|embed|export)[[:alnum:]_.-]*\.(py|sh|mjs|js)([[:space:]\"']|\$)|(^|[[:space:]\"'])[^[:space:]\"']+[/_.-](ingest|embed|export)[[:alnum:]_.-]*([[:space:]\"']|\$)"
if grep -qiE "$RECON_RE" <<<"$cmd" || grep -qiE "$RECON_JOB_RE" <<<"$cmd"; then
  msg+=$'\n\n🏁 推定待ち時間 >=30分。この間に次工程を下見しろ:\n  - 次に触るコードの実際の分岐 / 固定値 / テストの lockstep\n  - doc が参照しているオブジェクトが今も存在するか\n  - 「名前が用途を表しているはず」という前提 (role名 / index名 / env名)\n見つけた乖離はその場で直さず、次工程の変更範囲として記録しろ。'
fi

jq -n --arg msg "$msg" '{
  hookSpecificOutput: {
    hookEventName: "PostToolUse",
    additionalContext: $msg
  }
}'
