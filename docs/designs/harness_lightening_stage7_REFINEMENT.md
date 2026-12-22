# Stage 7 premise memo

Slice: `docs/designs/harness_lightening_plan.md`, stage 7 (sections 7.1–7.15).
Base: `49460e2` (dev). Each premise carries the command that was run and an
excerpt. Reviewers re-run the command to verify.

| id | Premise | Receipt |
|---|---|---|
| P1 | A Bash call matches 10 PreToolUse and 9 PostToolUse hooks; sanada has timeout 12 | `python3 -c` listing of the four `hooks.json` (event, matcher, timeout, command); `PreToolUse Bash 12 … sanada_autobackup.sh` (`harness-core/hooks/hooks.json`) |
| P2 | Every manifest command carries a `test … && grep -Fqx … \|\| exec bash <copy>; exec harness-hook …` prefix | same listing, full command of `bash_command_guard.sh` |
| P3 | The dispatcher forks `readlink`, `cd`/`pwd`, two `dirname`, then `exec`s the script | `plugins/harness-core/bin/harness-hook:38–41, 61–65` |
| P4 | A killed hook lets the tool run (fail-open on timeout) | `bash_command_guard.sh:13–17` comment (#386) |
| P5 | agy fails open on exit 2; needs a JSON deny | `lib.sh:293–300`, `docs/agy_hooks.md` "Coverage" |
| P6 | Grok honours a stdout deny regardless of exit code | `lib.sh:285–288` |
| P7 | Codex runs hook commands with `$SHELL -lc` | `scripts/lib/chassis_stamp.py` docstring |
| P8 | Kimi and Grok installers write `bash <plugins_dir>/<path>` per selected hook, stamped by chassis | `scripts/lib/render_kimi_hooks.py:119–121`; `install-grok-hooks.sh:108–113` |
| P9 | `fabricated_user_turn_guard.py` is registered fail-open (`2>/dev/null \|\| exit 0`) | full command, `harness-core/hooks/hooks.json` PreToolUse `*` |
| P10 | Four hooks key a session without ID as `ppid-$PPID` | `grep -n 'session="ppid' plugins/*/hooks/*.sh` → `fat_output_advisor.sh:24`, `negative_claim_advisor.sh:173`, `mailbox_unread_advisor.sh:21`, `mailbox_unread_stop_gate.sh:45` |
| P11 | `identity_owner.sh` walks the parent chain | `identity_owner.sh:120–126` |
| P12 | Match-side lookaround/backreferences in the hot-path code | `grep -n -E '\(\?[=!]\|\(\?<[=!]\|\\[1-9]'` → `bash_command_guard.sh:723, 774`, `credential_scrub.py:130`; other hits are `sed` replacement-side `\1` |
| P13 | `vastai_create_followup_check.sh` feeds failures back with exit 2 | `harness-rails/hooks/vastai_create_followup_check.sh:52–55` |
| P14 | Sync copies hook files flat into `~/.claude/hooks/` and rewrites `${CLAUDE_PLUGIN_ROOT}/hooks/` to it | `scripts/sync_hooks_to_live.py:135–137, 320–333` |
| P15 | Neither Go nor Rust is installed on yoichi | `which go cargo rustc` → nothing |
| P16 | `python3 -I -S` start on yoichi is about 30 ms | `/usr/bin/time -p python3 -I -S -c 'import socket,json,os,struct'` ×6 → 0.02–0.03 s |

Unverified on purpose (stated in 7.15): Go/Rust start and memory on the
hosts, agy copying an untracked binary, systemd user session on chichibu
(WSL2), the per-hook split of the 566 process IDs.
