# Direct PreToolUse registrations and the size gate (#691)

On a mac host at `adbf59e75445268186f9b4b5d14cf977d3f4a7e6`, **10 of 75 large-input trials reached the configured timeout**. The 25 small controls all finished. No command called the private HOME's dispatcher (0/100). Each sample ran a rendered command once. No model was called.

| CLI | 1 KiB control | 64 KiB | 1 MiB | 8 MiB | On a host timeout |
| --- | --- | --- | --- | --- | --- |
| [Kimi](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/hooks.html) | 9/9 | 9/9 | 7/9 | 7/9 | The hook fails open. |
| [Grok](https://docs.grok.com/build/features/hooks) | 5/5 | 5/5 | 4/5 | 4/5 | The hook fails open. |
| [agy](https://antigravity.google/docs/hooks/#timeouts-and-failure-behavior) | 11/11 | 11/11 | 8/11 | 10/11 | Ordinary user hooks fail open. Enterprise-required hooks have a different policy. |
| **Completed within the limit** | **25/25** | **25/25** | **19/25** | **21/25** | |

The six timeouts at 1 MiB involved the rotation guard on all three CLIs, the zsh check on Kimi and agy, and the codec guard on agy. The rotation guard on all three CLIs and the zsh check on Kimi also timed out at 8 MiB.

A timeout removes this hook's decision. The host's normal permissions and other guards still apply. Host timeout behavior comes from the linked documentation. The measurements below end at the hook process.

## Registration inventory and results

[results.jsonl](results.jsonl) gives the **complete rendered command**, matcher, timeout, padding field and four samples for each row. `<checkout>` replaces only the absolute checkout prefix. Kimi and Grok run `export HARNESS_CHASSIS=<cli>; bash <checkout>/plugins/<guard>`. Their checkout paths are absolute. agy runs in the installed plugin directory.

- Kimi has eight registrations for scripts in the dispatcher's list and the separate `TowerExec` guard. The two file-read matchers run the same script. Grok has five registrations for scripts in that list.
- With `ANTIGRAVITY_CONVERSATION_ID` set, agy runs `exec bash "./hooks/<script>"` or `exec python3 "./hooks/<script>"` directly. The fabricated-turn fallback runs Python with its existing error handling. The native Bash registration runs `exec bash ./hooks/agy_bash_guard_entry.sh` independently of the marker (#709). Its internal watchdog can return a deny before the host deadline.
- The scope is the [#651 list](../../plugins/harness-core/bin/harness-hook-gated) plus those two dedicated entries. The backup hook and two non-denying advisors are exempt. Only PreToolUse registrations count here.

Times are milliseconds, one sample per cell. Each timeout in seconds comes from that registration. An unmarked number means exit 0 with no output. **D** means a JSON deny with exit 0. **E2** means exit 2. **T** means the process group was stopped at the deadline. Completion includes denials.

| ID | CLI | Plugin | Guard | Limit (s) | 1 KiB | 64 KiB | 1 MiB | 8 MiB |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | kimi | core | `bash_command_guard.sh` |  | 243.3 | 390.6 | 1894.8 E2 | 114.0 E2 |
| 2 | kimi | core | `branch_policy_guard.sh` |  | 23.6 | 27.2 | 74.3 | 618.5 |
| 3 | kimi | core | `pg_rotation_propagation_guard.sh` |  | 36.8 | 1926.0 | T | T |
| 4 | kimi | rails | `pipeline_preflight_gate.sh` |  | 44.4 | 48.8 | 191.3 | 1397.9 |
| 5 | kimi | rails | `phase_review_gate.sh` |  | 27.5 | 31.4 | 92.7 | 618.7 |
| 6 | kimi | core | `credential_file_read_guard.sh` (Grep) |  | 62.4 | 71.6 | 126.4 | 99.1 E2 |
| 7 | kimi | core | `credential_file_read_guard.sh` (MCP) |  | 37.6 | 42.8 | 100.4 | 80.4 E2 |
| 8 | kimi | core | `check_zsh_reserved_vars.sh` |  | 31.9 | 509.9 | T | T |
| 9 | kimi | kimi | `tower_exec_guard.sh` |  | 9.5 D | 10.2 D | 13.4 D | 40.6 D |
| 10 | grok | core | `bash_command_guard.sh` |  | 222.8 | 395.1 | 1838.8 E2 | 87.7 E2 |
| 11 | grok | core | `branch_policy_guard.sh` |  | 25.1 | 25.3 | 71.4 | 643.6 |
| 12 | grok | core | `pg_rotation_propagation_guard.sh` |  | 38.1 | 1831.1 | T | T |
| 13 | grok | rails | `pipeline_preflight_gate.sh` |  | 40.4 | 46.4 | 216.5 | 1376.9 |
| 14 | grok | rails | `phase_review_gate.sh` |  | 26.0 | 30.3 | 95.2 | 626.4 |
| 15 | agy | core | `fabricated_user_turn_guard.py` |  | 33.5 | 33.5 | 41.0 | 67.4 |
| 16 | agy | core | `agy_bash_guard_entry.sh` |  | 284.1 | 485.4 | 1913.4 D | 115.0 D |
| 17 | agy | core | `subaruedit_hex_codec_guard.py` |  | 22.0 | 75.5 | T | 39.7 D |
| 18 | agy | core | `branch_policy_guard.sh` |  | 24.6 | 28.3 | 80.2 | 524.4 |
| 19 | agy | core | `pg_rotation_propagation_guard.sh` |  | 34.5 | 1996.3 | T | T |
| 20 | agy | core | `credential_file_read_guard.sh` |  | 66.4 | 95.9 | 167.4 | 51.6 D |
| 21 | agy | core | `check_zsh_reserved_vars.sh` |  | 27.1 | 524.0 | T | 52.5 D |
| 22 | agy | core | `check_psycopg_placeholders.sh` |  | 25.3 | 28.6 | 85.4 | 47.8 D |
| 23 | agy | rails | `pipeline_preflight_gate.sh` |  | 39.2 | 51.2 | 192.3 | 1458.3 |
| 24 | agy | rails | `phase_review_gate.sh` |  | 29.9 | 29.2 | 94.5 | 670.8 |
| 25 | agy | rails | `ssh_fanout_canonical_check.sh` |  | 29.5 | 32.9 | 21.2 | 25.5 |

The 8 MiB result includes ten explicit refusals. In particular, agy's codec and zsh checks timed out at 1 MiB but returned denials at 8 MiB. Both paths have separate 4 MiB checks. The larger sample does not establish a speedup.

## Method and limits

1. Use a private HOME, TMPDIR and tmux socket, with history disabled. Render Kimi through `render_kimi_hooks.entries` and `render_block` and re-read the TOML. Run only the Python renderer embedded in `install-grok-hooks.sh` for Grok. Use local copies of core and rails with agy 1.6.2 in the scratch HOME. Verify the native core manifest byte-for-byte and use the converted rails manifest. No live installation is involved.
2. Put a marked dispatcher fixture in that HOME that records any invocation. Set the Grok event and session variables for Grok and the conversation marker for agy. Use a synthetic workspace containing a sample text file and an empty guard state. Run the actual strings with `/bin/sh -c` and a fresh process group per call. The hook receives only synthetic JSON on stdin. No command inside the JSON is executed.
3. Use compact ASCII JSON and pad one string with `x` to the exact **whole stdin** size. The argument byte count in each sample is the compact JSON size of `tool_input`, `toolInput` or `toolCall.args`. Use a harmless echo argument for shell guards, a comment for writes, a search term for Grep, a description alongside a short path for the synthetic MCP read, and a comment for TowerExec. The MCP case measures envelope size only. The fabricated-turn guard is unarmed. Matcher selection and whether a real model can produce each size are outside this test.
4. Run controls first, then the three sizes in ascending order, serially in table order. Measure from process launch through stdin delivery and output collection with a monotonic clock. Stop and reap a timed-out process group. The JSON records elapsed time including timeout cleanup. Load1 before and after each trial ranged from 3.52 to 4.33. The 1 KiB controls produced 24 silent completions and the expected TowerExec denial.

## Proposed scope for a separate change

- **Kimi and Grok** — For PreToolUse targets on the gated list, have `scripts/lib/cross_cli_externals.py` emit the checkout's absolute `plugins/harness-core/bin/harness-hook <plugin> hooks/<script>` command with shell quoting. Keep the renderer's existing chassis stamp, other events, backup and external TowerExec denial. TowerExec always denies and does not parse input. The dispatcher does not accept the harness-kimi plugin. Keep exact old command identities during Kimi migration, including the two read matchers, and keep the duplicate check keyed by the actual target. After approval, rerun `install-kimi-hooks.sh` and `install-grok-hooks.sh` and verify the resulting registrations. A renderer-only change leaves Codex's manifest alone.
- **Host decisions** — In an untimed check of the existing Python gate with a 129 KiB argument, Kimi returned deny, Grok returned ask, and agy returned deny for a shell call. The gate deferred all three agy search, write and edit inputs because their arguments stay under `toolCall.args`. Routing alone cannot cover them. For a deny-only Grok policy, explicitly request a top-level deny in the size decision for that path. The current ask can prompt in interactive Grok (#693). Keep the guard's own decision unchanged below the limit.
- **agy** — Use the installed copy. Keep the native Bash entry and its watchdog as the downstream target. Put the size check before the direct guards with an agy-specific entry that measures the entire argument object, maps file tool names to the 128 KiB class, replays accepted stdin unchanged and returns top-level deny JSON with exit 0 on oversize or measurement failure. A plain jump to the checkout dispatcher would lose installed-copy isolation and its error form can be ignored by agy. For rails, a native manifest like core's avoids editing the shared fallback. Verify both manifests against conversion and reinstall both agy plugins, then start a fresh conversation and check drift.
- **Registration boundary** — If the shared `hooks/hooks.json` fallback is changed instead, review and re-approve the changed Codex definitions in `/hooks` (#528). Retain #742's `|| [ "$?" -ne 2 ] || exit 2` for dispatcher refusals, keep the dispatcher discoverable in the last shell segment, and teach Claude sync to retire only exact prior commands. Update the strict command check in `scripts/measure_hook_cost.py` if the shape changes. Test a second sync and personal near-matches. Native agy registrations avoid that shared rewrite. Check Codex trust after any plugin content update. Any change to shared dispatcher behavior or the Bash verdict path needs separate coordination.

No guard, installer or registration is changed by this measurement.

## Kimi and Grok verification after the renderer change

Using a private HOME, I compared Kimi TOML and Grok JSON from the baseline above
with the new output of the same renderers at the same checkout path. I ran the
actual command strings via `/bin/sh -c` with synthetic stdin and the configured
timeout. These are functional checks. The timing table above records the baseline.

| Check | Kimi | Grok |
| --- | ---: | ---: |
| Same exit code, stdout and stderr on input within the limit | 32/32 | 20/20 |
| Explicit deny at limit + 1 byte, 1 MiB and 8 MiB | 24/24 | 15/15 |
| Explicit deny on malformed input over 64 KiB | 8/8 | 5/5 |
| Unchanged registrations outside the gate, including Kimi TowerExec | 7/7 | 5/5 |

Each of the 13 gated registrations had four byte comparisons. They used a
1 KiB request, a second small request including guard refusal cases, compact
arguments exactly at the limit, and small arguments with 160 KiB of unrelated
envelope data. Three comparisons had nonempty output, including one exit 2.
The over-limit sizes refer to compact UTF-8 tool arguments. The Write case
used 128 KiB as its limit and all other cases used 64 KiB. All 52 refusals
returned status 0, empty stderr and a #651 reason. Kimi received a nested
`permissionDecision` and Grok a top-level `decision`.

The Kimi merge removed 30/30 old unmarked entries placed on both sides of
the marker block, preserved the personal entry, passed the full-file drift
check and produced identical bytes on a second merge. The installer tests
also cover a previous checkout root and both file-read matchers. No live
configurations were changed. Existing users need to rerun the applicable
installer and start a new session. The agy paths remain as measured above.
