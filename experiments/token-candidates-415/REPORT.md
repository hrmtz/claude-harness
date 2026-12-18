# What MEMORY.md and blocked Stops cost (#415)

**Shorten the PRS-LLM-dev index first. Keep both Stop gates.** The index
had only 147 UTF-16 units left. Across 138 observed starts, a 25,000-byte
index budget would have saved about 170,352 input tokens. On the Stop side,
test earlier inbox pulls where workers repeatedly answer an unread-mail
alert with text alone. All 179 such replies came from two sessions. A
global ten-minute cooldown would also suppress 58 prompts that led to
inbox pulls.

## What actually loads

[Claude Code documents](https://code.claude.com/docs/en/memory#how-it-works)
a 200-line or 25KB startup limit and a separate reminder when writing a
large index. The installed 2.1.353 binary contains the write-side reminder.
[An offline probe](probe.py) tested the **read** path by inspecting the
request before inference. With `claude -p --model claude-opus-5-5`, the last
line survived at **25,000 UTF-16 code units** and **200 lines**. At 25,001
units or 201 lines the CLI dropped the last line and appended a warning
to the model's input. The warning can preview the first omitted line.
We checked the body separately from the warning.

ASCII, Japanese and supplementary characters all crossed at the same
unit count. A 74,964-byte Japanese sample fit. A supplementary character
used two units. CR in CRLF counted toward the limit. Outer whitespace was
trimmed. This test establishes what the model receives. It does not
establish whether the terminal shows the user a warning.

### Cost of one start with auto memory enabled

Of 62 indexes under `~/.claude/projects/*/memory/MEMORY.md` at 2026-12-18
23:43 UTC, the three named below exceeded 25,000 bytes (also 25 KiB).
All three fit in full. A fourth, smaller index lost 24 lines.

| Index | UTF-8 bytes | UTF-16 units | Lines loaded / total | File tokens | Loaded tokens | Saved at 25,000 B | Saved at 10,000 B |
|---|---:|---:|---:|---:|---:|---:|---:|
| PRS-LLM-dev | 31,435 | 24,853 | 145 / 145 | 8,937 | 9,115 | 1,857 | 6,177 |
| hippocampus-mcp | 28,387 | 20,333 | 163 / 163 | 8,702 | 8,865 | 1,100 | 5,755 |
| zetith-site | 27,038 | 18,070 | 124 / 124 | 8,301 | 8,438 | 666 | 5,391 |
| Other index over 200 lines | 16,126 | 10,322 | 200 / 224 | 5,075 | 4,747 | 0 | 1,438 |

File tokens count the original bytes decoded as UTF-8. Loaded tokens count
the retained body with the CLI's `> ` per line and LF separators, excluding
the path, fixed framing and warning. Both use local `o200k_base` estimates.
Claude's tokenizer can differ. The budgets retain complete leading lines to
approximate the size of a curated index. Moving detail to topic files and
keeping short links would change the exact totals.

| Index | Plain input USD | 5-minute write USD | 1-hour write USD | Cache hit USD |
|---|---:|---:|---:|---:|
| PRS-LLM-dev | 0.036460 | 0.045575 | 0.072920 | 0.001823 |
| hippocampus-mcp | 0.035460 | 0.044325 | 0.070920 | 0.001773 |
| zetith-site | 0.033752 | 0.042190 | 0.067504 | 0.001688 |
| Other index over 200 lines | 0.018988 | 0.023735 | 0.037976 | 0.000949 |

These are alternative prices for the same loaded tokens. We use
[Opus 5.5 standard API weights](https://platform.claude.com/docs/en/about-claude/pricing)
throughout, in USD per million tokens. Plain input costs 4, writes cost 5
or 8, reads cost 0.20 and output costs 20. Stop requests span multiple
models. All USD figures are comparisons at these fixed weights. Subscription
usage and actual charges cannot be inferred.

### Seven-day replay of start sizes

For each session, we matched the index path in the initial `instructions`
attachment before its first paid response, including shared worktree
indexes. We counted each recorded body at its historical size. All 138
first requests had **both** cache reads and writes. Usage does not say
which part of the index was cached. Later hits, reloads after compaction
and the cost of opening topic files are outside this estimate.

| Index | Starts | Over 25,000 B | Median loaded | Total loaded | Saved at 25,000 B | Saved at 10,000 B |
|---|---:|---:|---:|---:|---:|---:|
| PRS-LLM-dev | 117 | 107 | 8,840 | 986,517 | 155,395 | 643,082 |
| hippocampus-mcp | 8 | 8 | 8,810 | 70,480 | 8,512 | 45,600 |
| zetith-site | 13 | 13 | 8,235 | 107,481 | 6,445 | 67,870 |
| Total | 138 | 128 | | 1,164,478 | 170,352 | 756,552 |

## Stop blocks and the extra requests

From 2026-12-11 23:25 UTC inclusive to 2026-12-18 23:25 UTC exclusive,
266 top-level session files recorded 26,388 distinct paid responses.
There were 45,640 hook calls in 5,705 unique Stop summaries. **581 Stops
were blocked (10.18%)**. The [mailbox gate](../../plugins/harness-formation/hooks/mailbox_unread_stop_gate.sh)
blocked 487 times and the [Japanese reply gate](../../plugins/harness-core/hooks/japanese_reply_gate.py)
97 times. They overlapped three times. All other hooks combined blocked
zero times.

A [Stop block](https://code.claude.com/docs/en/hooks#stop-decision-control)
requests another response. Every blocked Stop had one within 30 seconds,
with no intervening queued input. The first response is the clearest
measure of the immediate cost. Each table counts a joint block once.
Input excludes cache writes and reads. All recorded writes had a 1-hour TTL.

| First response | Requests | Input | Write | Read | Output | Mean reads per block | USD equiv. |
|---|---:|---:|---:|---:|---:|---:|---:|
| Mailbox only | 484 | 968 | 572,000 | 179,252,389 | 64,562 | 370,356 | 41.72 |
| Japanese only | 94 | 188 | 163,158 | 28,721,384 | 77,802 | 305,547 | 8.61 |
| Both | 3 | 6 | 4,267 | 933,065 | 288 | 311,022 | 0.23 |
| Total | 581 | 1,162 | 739,425 | 208,906,838 | 142,652 | 359,564 | 50.55 |

| Through the next Stop, including first | Requests | Per block | Input | Write | Read | Output | USD equiv. |
|---|---:|---:|---:|---:|---:|---:|---:|
| Mailbox only | 1,096 | 2.26 | 2,200 | 1,092,121 | 400,455,961 | 346,875 | 95.77 |
| Japanese only | 94 | 1.00 | 188 | 163,158 | 28,721,384 | 77,802 | 8.61 |
| Both | 7 | 2.33 | 14 | 6,255 | 2,205,136 | 2,553 | 0.54 |
| Total | 1,197 | 2.06 | 2,402 | 1,261,534 | 431,382,481 | 427,230 | 104.92 |

The first requests account for 2.69% of 7,758,588,357 cache reads in the
window and 2.04% of USD 2,473.63 at the fixed weights. Including subsequent
work raises those shares to 5.56% and 4.24%, respectively. The longer
intervals include useful work and 275 queued items across 199 intervals,
nine with human input. Removing a block could shift that work to another
turn. Neither total is a forecast of net savings.

### What changed after a block

For each mailbox block we checked tool calls through the next Stop.
The first matching category wins.

| Observed action | Blocks | Share | First-response reads |
|---|---:|---:|---:|
| Direct `formation inbox` call with a matching non-error tool result | 206 | 42.3% | 77,924,713 |
| Mailbox log referenced by Bash or Monitor without a confirmed pull | 100 | 20.5% | 33,081,055 |
| Text reply only, no tool | 179 | 36.8% | 68,192,911 |
| Other tool use | 2 | 0.4% | 986,775 |

All three joint blocks led to pulls. The [inbox implementation](../../plugins/harness-formation/bin/formation#L2805-L2977)
advances the cursor on a normal pull. Log inspection and `--count`,
`--follow` and `--history` do not. A matching tool result is evidence of an
attempt, with no proof of a specific cursor advance or reply. Wrappers can
escape the direct-command check. The 179 text-only cases are a proxy for
dismissal. The gate allows an explanation when no action is needed, so the
logs cannot establish intent.

For Japanese, the repository's `ja_ratio` check found 97/97 preceding
answers below threshold and 97/97 final answers at or above it with at
least eight counted letters. Zero remained below threshold. This checks
language only. It cannot establish that a rewrite retained the meaning.

## Changes worth testing

1. **Keep short links in the indexes.** Start with PRS-LLM-dev and put
   essential constraints first, inside both limits. A 25,000-byte target across
   the three indexes saves an estimated 14.6% of their startup text,
   worth USD 0.034 if fully read from cache or USD 1.36 if fully written
   for an hour. A 10,000-byte target raises this to 65.0%, with more
   potential follow-up reads. Reorganize the 224-line index for visibility.
   Removing only the hidden lines saves zero loaded body tokens.
2. **Pull pending mail during existing work.** In 175 of the 179 text-only
   cases, the [unread advisor](../../plugins/harness-formation/hooks/mailbox_unread_advisor.sh)
   had already fired since the previous Stop. Check routing in the affected
   sessions and use a consuming pull during an existing tool step when
   advised. Keep the Stop check for late arrivals. An earlier advisory
   might concern different mail. If half these retries disappear without
   adding calls, the corresponding saving is about 33.2M reads and
   USD 8.09 over seven days. A separate polling turn can erase that gain.
3. **Request Japanese in the original task's output instructions.**
   Keep the language check. Preventing half the 94 solo rewrites would
   avoid 47 requests, about 14.4M reads and USD 4.30 at observed means.
   A joint block still needs the mailbox response.
4. **Avoid a blanket ten-minute mailbox cooldown.** Replaying each session
   with its first block retained and a timer from the last retained block
   would skip 244 solo blocks (92,588,387 immediate reads, USD 22.18).
   Those include 58 of the 206 observed pulls, risking missed mail. The
   replay holds arrivals and subsequent behavior fixed.

These are separate scenarios. The two half-reduction examples illustrate
scale. The observed data cannot predict a prevention rate.

## Reproduce

Run from the repository root on Linux with the native CLI, Bubblewrap,
Python 3.12, uv and locally cached `tiktoken` 0.14.0 and `o200k_base` data.

```bash
cd experiments/token-candidates-415
claude --version
python3 -B probe.py
for mode in selftest report; do
  uv run --offline --no-project --with tiktoken==0.14.0 \
    bwrap --unshare-net --ro-bind / / --dev /dev --proc /proc \
    --setenv TIKTOKEN_CACHE_DIR /tmp/data-gym-cache --chdir "$PWD" \
    -- python -B audit.py "$mode"
done
```

The probe mounts only synthetic read-only indexes in a disposable home.
A loopback recorder in an isolated network namespace rejects the requests
before inference. [The audit](audit.py) streams `~/.claude/projects/*/*.jsonl`
one file at a time. Modification time skips older files. Record timestamps
define the fixed window. Nested subagent logs and synthetic responses are
excluded. Live indexes and retained transcripts can change between runs.

Stop attachments of type `hook_blocking_error` matched the Stop summaries
by `toolUseID`. One repeated summary was removed. Commands identified
212 blocks and hook-specific reason markers identified the other 372.
There were no unmatched blocks or incomplete intervals. We counted one
response per `(message.id, requestId)` with per-counter maxima, using the
[earlier experiment's validation and weights](../lean-415/measure.py).
No transcript text, session identifiers or index contents are exported. No live
index, hook or settings were changed.
