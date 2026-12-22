#!/bin/bash
# UserPromptSubmit hook: scan user prompt for admission keywords,
# inject terse retreat-counter reminder.
#
# Design: HOOK_OUTPUT_DESIGN.md (silent on success, terse on failure,
# polarity retreat-counter, top-1 match only).
#
# 2026-05-01 audit:
# - Removed assistant-turn scan (was self-amplifying loop source)
# - Top-1 match only (was stacking 3-5 reminders, compounding context contamination)
# - Each reminder: action only, polarity-flipped close, no admonishment markers

source "$(dirname "$0")/lib.sh"

# Payload-sized variables must never be exported: an exported prompt over the
# 128 KiB per-string env limit makes every child fail with E2BIG (#418). lib
# helpers read the shell variable and pipe it to children on stdin.
set +a
export -n HOOK_INPUT 2>/dev/null || true
HOOK_INPUT=$(cat)

PROMPT_LOWER=$(parse_prompt | tr '[:upper:]' '[:lower:]')

[ -z "$PROMPT_LOWER" ] && exit 0

# ----------------------------------------
# Pattern catalog (regex → terse reminder)
# ----------------------------------------
# Format: action lines + retreat-counter closing line.
# All prose stays generation-context-safe (no "blocked", "violation",
# "denied", emoji warnings, ALL-CAPS, or memory-file references).
# Parallel indexed arrays, not `declare -A`: macOS ships bash 3.2, which has no
# associative arrays and rejected the whole catalog. Declaration order is the
# match priority. Two moves from dev 3922470's bash 5.2 hash order: the leak
# rule is first, and 書こう/作ろう sits after メモ, behavioral, and 復元.
# Every other pair keeps that hash order.
# BSD grep caps a bound at 255, so a longer gap is written as two adjacent bounds.
PATTERNS=()
REMINDERS=()
add_reminder() { PATTERNS+=("$1"); REMINDERS+=("$2"); }

# A credential leak outranks every other rule: its rotate reminder must not be
# lost to a generic match ("leak reported in incident 123").
add_reminder '(リーク|leak|流出|クレデンシャル.*漏|credential.*leak|password.*expos|api.*key.*出)' \
    '値が漏れていれば scrubber が自動 sanitize 済。残対応は rotate 検討のみ（手動 sed 不要）。
早期発見できた、立て直せる。'

add_reminder '(todo|あとで|メモ|忘れ.*ない|忘れる|思い出.*書)' \
    'gh issue create で外出し、頭から下ろす。
スッキリした方が次の手が出る。'

add_reminder '(連発|systematic.*failure|[0-9]+ 回目|incidents? [0-9]+|事故 [0-9]+|repeat.*[0-9]|[0-9]+ 連発)' \
    'Hook / wrapper を即実装 (≤ 30 min)、N+1 回目を待たない.
100 回叩く前に構造で先回り。'

add_reminder '(ちょうど書い|書いた直後|書いたばっか|書いた瞬間.*違反|memory 化した.*瞬間)' \
    'Hook / wrapper 化で structural rail に上げる.
Memory 暗記より構造で押さえる方が確実。'

add_reminder '(GO で[?？]|どれで行く[?？]|どうする[?？]|どっち[?？])(.{0,150}.{0,150}A.{0,200}B.{0,200}C|.{0,200}.{0,200}\([1-9]\))' \
    '1 つ推奨で出す方が user 楽.
「A 推奨、理由 X、A で進めていい?」が optimal。'

add_reminder '(放置|やってない|抜けて|忘れて|怠.*[っさ]た|やり残し|手付かず)' \
    '即 catch up + 報告で先回り.
User 指摘待つよりこっちが速い、それで信頼が積み上がる。'

add_reminder '(behavioral remember|memory.*書い.*限界|memory 化.*抜け|behavioral.*失敗)' \
    'Structural rail へ昇格 (hook / wrapper / pre-commit / CI guardrail).
3 回失敗したら次は構造で潰す、それで上達する。'

add_reminder '(壊れ|broken|失敗.*再現|reproduce.*fail|復元.*でき)' \
    'Persistent backup path: ~/sanada_backup_persistent/<task>_<YYYYMMDD_HHMMSS>/.
こんなこともあろうかと言える状態にしとけ、それで十分。'

add_reminder '(新.*script|scripts/.*新規|書こう|作ろう|create.*script)' \
    '既存検索先: catalog grep / scripts/ grep / git log / memory grep.
既存 idiom (命名 / CLI / log) 継承で書き始める方が早い。'

add_reminder '((issue|memory|todo|タスク).*(化|登録|追加).*(しとく|する).*[?？]|書いとく.*[?？]|入れとく.*[?？])' \
    'Autonomy-scope task は黙ってやって事後報告で OK.
Just do it、ask 不要。'

add_reminder '(沈黙|silent|broadcast.*忘|連絡.*ない.*\d+h)' \
    'Mailbox tail + 4-item broadcast (進捗 / 想定外 / 依存 / handoff).
tail -3 ~/.formation/mailbox/log.jsonl で起点確認、自分の最終発信から 2h 超なら post.
声出した方が場が動く。'

# Match top-1 only (no stacking — multiple reminders compound context contamination).
REMINDER_OUT=""

i=0
while [ "$i" -lt "${#PATTERNS[@]}" ]; do
    pattern="${PATTERNS[$i]}"
    if echo "$PROMPT_LOWER" | grep -qE "$pattern"; then
        REMINDER_OUT="${REMINDERS[$i]}"
        prefix=$(echo "$pattern" | head -c 50)
        hook_log "admission_reminder" "matched pattern: ${prefix}..."
        break
    fi
    i=$((i + 1))
done

[ -z "$REMINDER_OUT" ] && exit 0

emit_context "UserPromptSubmit" "$REMINDER_OUT"
