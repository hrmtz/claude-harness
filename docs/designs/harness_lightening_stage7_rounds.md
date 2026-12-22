# Stage 7 review rounds

Design: `docs/designs/harness_lightening_plan.md`, stage 7. Process: ultramagi
design gate (three same-family reviewers and one cross-family reviewer per
round). Reviewer files: `docs/designs/.dual-magi/harness_lightening_plan/`.
Premise memo: `harness_lightening_stage7_REFINEMENT.md`.

Budget: 12 weighted launches per campaign, plus one approved requirement-revision round (global cap 16). Used after round 4: 16 (exhausted).

## Round 1 — revision 1 (`023e106`)

| Reviewer | Family | Verdict | CRITICAL | HIGH | MED | LOW/nit |
|---|---|---|---|---|---|---|
| failclosed | Claude (Opus) | GO-WITH-REVISE | 1 | 3 | 8 | 2 |
| equivalence | Claude (Opus) | GO-WITH-REVISE (grounding FAIL: doc drift) | 0 | 5 | 5 | 2 |
| feasibility | Claude (Opus) | GO-WITH-REVISE | 1 | 4 | 5 | 1 |
| codex | OpenAI (codex exec) | **REJECT** | 15 | 11 | 2 | 0 |

Not plateau: REJECT and new CRITICAL findings. The lead paused round 2 for
an owner read of the codex result (request `req-471f8cd3`).

### Root causes and the revision-2 change for each

The 47 CRITICAL/HIGH findings collapse to ten causes. Each row lists the
findings it answers (`x1-*` codex, `r1-*` Claude).

| # | Cause in revision 1 | Findings | Change in revision 2 |
|---|---|---|---|
| 1 | Exit status carried the binary's deny; a Go crash also exits 2; partial output reached the CLI; the failure branch was chosen at generation time though `hooks.json` is shared | x1-1, r1-failclosed-1, r1-equivalence-3, r1-feasibility-4 | 7.4: the shell captures the whole answer and prints it only with the completion line; every other outcome takes a failure tail that tests the chassis at run time (JSON on agy and Grok); the binary's deny is JSON + exit 0; stderr goes to a log |
| 2 | Timeouts: no answer to a CLI kill, `onFailure: block` dropped, 1 s margin, deadline after the stdin read, mixed timeouts in one entry | x1-2, x1-11, r1-failclosed-2 | entry key includes timeout and `onFailure`; Claude deny-capable entries carry `onFailure: block`; 2 s margin; deadline armed before stdin; residual per CLI recorded (7.6, G8) |
| 3 | Scrubbers combined into one failure domain; their deferred work, `overwriteResult` and importers ignored | x1-3, x1-4, x1-5, x1-7, r1-failclosed-3 | both scrubbers keep their own registrations; out of this stage (7.1) |
| 4 | `fabricated_user_turn_guard` answers `ask`, spans three events, is imported, is fail-open | x1-6, r1-equivalence-1, r1-equivalence-2 | stays on its own registrations; merge still defines deny > ask > context |
| 5 | Deleting ported scripts breaks old wiring, out-of-scope events and direct callers | x1-8, r1-feasibility-1 | stubs at every ported path; gate G1 admits a check only when every caller and importer is served; T3 |
| 6 | Unported checks run by the worker: PPID, relative paths, success misread | x1-13, x1-17, x1-18 | a check joins an entry only after it is ported (7.1 rule 2) |
| 7 | Installers, drift checks and tests parse script names; matcher text in the shell; manifest/binary skew | x1-9, x1-12, x1-25, x1-26, r1-feasibility-2, r1-feasibility-3, r1-failclosed-4 | stable entry IDs, unknown or retired ID is an error; one generator for every CLI and checker; G2 |
| 8 | agy path, distribution, deploy order | x1-10, r1-feasibility-5 | binary in the plugin `bin/` for agy; agy stays per-hook until G7; GitHub release + `dist.sha256`; deploy writes no entry without a verified binary (G9) |
| 9 | Equivalence claims too narrow: pattern list incomplete, engine semantics, branch push paths, corpora that do not compare | x1-14, x1-15, x1-27, r1-equivalence-5 | dialect rules (7.9), generated inventory G3, differential runner G4 with named inputs incl. raw scan and branch paths |
| 10 | Option B: identity by ancestry, retry side effects, post-handshake death, lock handoff, restart ownership, socket checks | x1-16, x1-19, x1-20, x1-21, x1-22, x1-24, r1-equivalence-4 | runners run pure checks only; act and ancestry checks run in the client; no lock handoff; one restart owner with shared history and latch; socket file checks; suspect marking; timing bound 7 s |

MED findings x1-23 (recovery time) and x1-28 (PID arithmetic) were fixed in
the same edits: the bound is stated, and the baseline is 588 with the live
prefix with the target left to stage 0's split. The other MED/LOW findings
of the Claude reviewers go to the deferred ledger unless the revision
already covers them.

Scope note: revision 2 narrows the stage. Sanada, both scrubbers and the
fabricated user turn guard stay registered on their own, and checks move
one at a time after their port. The saving per Bash call is therefore
smaller than revision 1 claimed, and is no longer stated as a number before
stage 0 measures the per-hook split.

## Revision 3 — Phase 1 scope (lead ruling of 2026-12-23, `req-471f8cd3`)

The lead relayed cinder-wren's GO for round 2 with a narrower scope:
Phase 1 changes only Claude Code and Codex, ports only the text-only deny
rules of `bash_command_guard.sh`, runs as option A, and keeps today's
scripts protecting everything else. Revision 3 adds section 7.0, the Phase 1
forms of G1, G2, G4 and G7, gate G10, and tests T19–T22.

### Triage of every round-1 CRITICAL and HIGH

"Solved" means solved in Phase 1 and how. "Out" names the later phase (7.13
table) and the script that keeps protecting until then.

| Finding | Point | Phase 1 |
|---|---|---|
| C1 x1-1 | agy exit 2 and partial stdout lose the JSON deny | Out (phase 5, agy). Phase 1 agy runs today's full guard through the entry line's first line; G7 checks it; today's `lib.sh` `emit_deny` keeps answering JSON on agy |
| C2 x1-2 | supervisor hang has no independent deny path | Solved: the entry line on Claude carries `onFailure: block`; supervisor deadline 2 s before the CLI's; the script half fails closed on its own. Codex residual (killed hook runs the tool) is recorded by G8, the same exposure the guard has today |
| C3 x1-3 | scrubbers left unrun on supervisor failure | Out of the stage: both scrubbers keep their own registrations (7.1); T19 and T21 prove they are unchanged and still act |
| C4 x1-4 | deferred scrub and failure notice dropped | Out of the stage: same as C3 |
| C5 x1-5 | agy `overwriteResult` lives in both scrubbers | Out of the stage: same as C3 |
| C6 x1-6 | merge drops `fabricated_user_turn_guard`'s `ask` | Out of the stage: the guard keeps its registrations (7.1); T19, T21 |
| C7 x1-7 | Kimi's periodic scrub imports a scrubber | Out of the stage: no scrubber file changes; T19 checks the installed scripts are byte-identical |
| C8 x1-8 | out-of-scope events and direct callers reference deleted scripts | Solved: Phase 1 deletes and stubs nothing; `bash_command_guard.sh` stays the full script; `--classify-path` callers are untouched |
| C9 x1-9 | Kimi and Grok installers cannot parse entries | Out (phase 4). Phase 1 leaves the overlay and installers byte-identical (G2 Phase 1 form, T19); today's full guard keeps running there |
| C10 x1-10 | agy runs a path the entry does not match | Out (phase 5). Phase 1 agy runs today's guard once (7.0, G7) |
| C11 x1-11 | `onFailure` and differing timeouts undefined when combined | Solved: one check, one entry; both registrations keep today's timeout; the entry adds `onFailure: block` on Claude; nothing is combined across keys |
| C12 x1-13 | unported script failure read as success | Solved: the binary starts no script (7.1 rule 2); the unported part runs in its own registration with its own fail-closed paths |
| C13 x1-14 | `branch_policy_guard` push paths not covered | Out (phase 3). `branch_policy_guard.sh` keeps its registration unchanged; T21 denies a commit and a push to `main` after the deploy |
| C14 x1-15 | Python scanner count and non-portable regex inventory wrong | Out (phase 2). The four scanners stay in the script's `--ported-by` mode; the lookaround hits (`bash_command_guard.sh:723, 774`) are inside them; G3 covers only the text-only rules |
| C15 x1-16 | identity proof by process ancestry cannot reach a resident | Out: option B is not built in Phase 1, and the guard reads no identity. If option B is ever built, ancestry checks run client-side (7.7) |
| x1-12 HIGH | wiring checkers reject or miss the new form | Solved for the one entry: G2 Phase 1 form; the checkers learn `core.pre.bash.guard` in the same pull request |
| x1-17 HIGH | PPID and session state change for unported hooks | Solved: no unported hook runs under the binary; the script half is exec'ed as today |
| x1-18 HIGH | unported script placement and dispatcher use contradict | Solved: the script half keeps today's dispatcher prefix and path |
| x1-19 HIGH | runner death after handshake skips slot 2 and A | Out (option B only, 7.7 already answers it) |
| x1-20 HIGH | retry duplicates goroutine side effects | Out (option B only); the guard has no side effect but logging |
| x1-21 HIGH | flock handoff | Out (option B only; 7.7 has no handoff) |
| x1-22 HIGH | restart ownership race | Out (option B only; 7.7 one restart owner) |
| x1-24 HIGH | socket mode and symlink checks | Out (option B only; 7.7, T17) |
| x1-25 HIGH | entry and binary versions drift during update or rollback | Solved: deploy writes no entry without a verified binary (G9); an unknown ID or a failed binary denies; rollback restores the full script |
| x1-26 HIGH | non-Bash matcher text reaches the shell | Solved: Phase 1 has one Bash entry with a fixed ID token |
| x1-27 HIGH | running the corpora does not prove equivalence | Solved: G4 Phase 1 form compares the full script against the union of entry and `--ported-by` script on decision, reason and output; G10 keeps the copies in step |
| r1-failclosed-1 CRITICAL | entry line passes exit 2; Go crash fails open on agy | Solved: answer captured and printed only with the completion line; failure tail denies; agy never reaches the binary in Phase 1 |
| r1-failclosed-2 HIGH | CLI kill, `onFailure`, margin | Solved: as C2 |
| r1-failclosed-3 HIGH | scrubbers skipped on binary failure | Out of the stage: as C3 |
| r1-failclosed-4 HIGH | manifest/binary skew runs zero checks | Solved: as x1-25 |
| r1-equivalence-1 HIGH | `ask` dropped | Out of the stage: as C6 |
| r1-equivalence-2 HIGH | PostToolUseFailure checks ported and deleted | Solved: Phase 1 ports nothing on PostToolUseFailure and deletes nothing |
| r1-equivalence-3 HIGH | rc 2 passthrough on agy | Solved: as r1-failclosed-1 |
| r1-equivalence-4 HIGH | ancestry identity in a resident | Out: as C15 |
| r1-equivalence-5 HIGH | pattern list incomplete, engine semantics | Solved for Phase 1: 7.9 dialect rules and G3 on the text-only rules; scanner patterns move in phase 2 |
| r1-feasibility-1 CRITICAL | deleting ported scripts breaks old sessions | Solved: nothing deleted; old sessions run the full script (T19, T20) |
| r1-feasibility-2 HIGH | Kimi/Grok installers and overlay test | Out (phase 4): as C9 |
| r1-feasibility-3 HIGH | sync/drift identity collapses entries | Solved for the one entry: G2 compares entry IDs |
| r1-feasibility-4 HIGH | shared `hooks.json` cannot carry a per-CLI deny | Solved: the failure tail tests the chassis at run time; the agy branch is the first line |
| r1-feasibility-5 HIGH | distribution and deploy order | Solved: 7.10 release assets and `dist.sha256`; G9; Phase 1 deploys only the two `~/` copies |

Codex is asked in round 2 to judge whether this triage is correct.

## Round 2 — revision 3 (`1a7a13d`), diff-scoped

| Reviewer | Family | Verdict | CRITICAL | HIGH | MED | LOW/nit |
|---|---|---|---|---|---|---|
| failclosed | Claude (Opus) | GO-WITH-REVISE | 0 | 2 | 7 | 2 |
| equivalence | Claude (Opus) | **REJECT** (grounding FAIL) | 1 | 3 | 3 | 0 |
| feasibility | Claude (Opus) | GO-WITH-REVISE | 2 | 2 | 4 | 2 |
| codex | OpenAI (codex exec) | **REJECT** | 7 | 7 | 2 | 1 |

Codex triage judgement on the revision-3 table: 21 lines correct, 19 wrong
(`round_2_codex.json`, `triage_judgement`).

Not plateau. Budget used after round 2: 8 of 12.

### Causes of the round-2 CRITICAL/HIGH findings

| # | Cause | Findings |
|---|---|---|
| 1 | The agy branch tests only `ANTIGRAVITY_CONVERSATION_ID`; `lib.sh` `is_agy_hook` also detects agy from the payload. Without the variable the entry exits 2 (agy fails open) and `--ported-by` skips the text-only rules | x2-4, r2-equivalence-1, r2-feasibility-2, r2-failclosed-1 |
| 2 | Two registrations from two sources of different age: the script comes from the live checkout through the dispatcher, the binary from a deploy; Codex reads `hooks.json` from the checkout. A rule can be skipped by one and absent in the other, or one registration can run alone | x2-1, x2-6, r2-feasibility-1, r2-feasibility-3, r2-failclosed-2 |
| 3 | No deny path independent of the supervisor on Codex; a completion line after invalid or empty JSON is taken as success | x2-2, x2-3 |
| 4 | The text-only boundary is not clean in the real script: `META_ALLOW` is set in the ported block and read by the symlink rule; the oracle depends on the host (grep dialect, perl or sed scrub, per-line match); the union comparison hides a one-sided miss; G10 misses `lib.sh` and catalog changes | x2-10, x2-11, x2-12, r2-equivalence-2, r2-equivalence-3, r2-equivalence-4 |
| 5 | T19–T21 demand protections on all five CLIs that today's registrations do not give (Grok carries only the value scrubber; Kimi and Grok overlays lack the fabricated guard); T20's test set names programs that are not the guard; a blanket deny on binary failure hides other protections not running | x2-13, x2-14, x2-15 |
| 6 | Later phases: removing the `--ported-by` registration in phase 2 breaks Kimi and Grok lookups before phase 4; Grok runs Claude-compatible settings and so executes the new pair; the drift checker cannot tell two registrations of one script apart | x2-5, x2-7, x2-9 |
| 7 | Phase 1 adds a registration per Bash call (shell, supervisor, worker) and removes only the `grep` pipelines of the text-only rules; the "enough" rule of 7.2 may never pass, and 7.2 and 7.13 prescribe different outcomes | r2-feasibility-4 |

Side finding, outside the design: today's guard allows a dotenv direct read
when the command has a second line before or after it. Reproduced by lt-rd,
filed as #487.

Causes 2, 4, 6 and 7 come from splitting one guard into two registrations,
which the Phase 1 scope (only the text-only rules) forces. Escalated to the
lead before revision 4 (decision below).

## Revision 4 — 7a shadow, 7b switch (decision of 2026-12-23, `req-78926ac6`)

cinder-wren withdrew the Phase 1 split and decided: 7a ports the whole
guard, its four Python scanners included, and runs it only as a shadow
with no live change; 7b switches Claude and Codex to one registration after
zero mismatches over at least 2,000 real chichibu calls. T19–T21 of
revision 3 moved to #489.

| Round-2 cause | Change in revision 4 |
|---|---|
| 1 agy detected from the environment only | the binary detects agy from environment and payload as `is_agy_hook` does (7a); the entry line's failure tail also tests the payload prefilter and answers with `COMBINED_DENY_JSON`, which G12 must prove is a deny on all four CLIs that can meet it |
| 2 script and binary of different age, two registrations | no split, no skip flag; one registration in 7b; a missing binary runs today's full guard on the same input (7.4), so a checkout ahead of its binary keeps protection |
| 3 no deny independent of the supervisor on Codex | the entry line owns the deadline with `read -t`, kills the binary and denies 2 s before the CLI's timeout (7.4, G12); completion line carries the byte length, checked by the shell |
| 4 text-only boundary, host-dependent oracle, union hiding misses, G10 triggers | no boundary (whole guard); G4 on a GNU-grep and a BSD/ugrep host; G10 triggers on the guard, `lib.sh`, `credential_patterns.sh`, `credential_file_read_guard.sh` and the library package |
| 5 T19–T21 demanded protections some CLIs never had | moved to #489; T19 (7a: G11 and zero mismatches) and T20 (7b failure cases) replace them |
| 6 later-phase lookups, Grok via Claude settings, drift checker | no second registration to remove later; Grok meeting the 7b entry answers in Grok's shape (G12); one entry ID per registration |
| 7 Phase 1 might save nothing | 7b replaces the whole guard chain (up to four `python3` starts included); 7b does not start if the 7.2 "enough" rule fails |

## Round 3 — revision 4 (`434e0ba`), diff-scoped

| Reviewer | Family | Verdict | 7a changes nothing live? | CRITICAL | HIGH | MED | LOW/nit |
|---|---|---|---|---|---|---|---|
| failclosed | Claude (Opus) | GO-WITH-REVISE (grounding FAIL) | NOT-CONFIRMED | 1 | 2 | 5 | 3 |
| equivalence | Claude (Opus) | GO-WITH-REVISE | NOT-CONFIRMED | 1 | 3 | 3 | 2 |
| feasibility | Claude (Opus) | **REJECT** (grounding FAIL) | NOT-CONFIRMED | 2 | 3 | 4 | 2 |
| codex | OpenAI (codex exec) | **REJECT** | NOT-CONFIRMED | 5 | 8 | 2 | 1 |

Codex on the revision-4 cause table: causes 1, 5, 7 answered; 2, 3, 4, 6
not answered. Not plateau. Budget used after round 3: 12 of 12; the
altitude checkpoint applies.

### Causes of the round-3 CRITICAL/HIGH findings

| # | Cause | Findings |
|---|---|---|
| A | 7a is not live-free as written: `lib.sh` writes `hooks.log` under `$HOME` with no override, so replaying today's guard appends to the live log; a scratch `HOME` changes `~` decisions; the replay loads chichibu while live guards run with a 3 s watchdog; `shadow.jsonl` itself lives under live state | x3-1, x3-2, r3-failclosed-3, r3-equivalence-1, r3-feasibility-4, r3-feasibility-11 |
| B | The shadow's inputs: Codex sessions do not record the hook input; no contract for rebuilding the hook input from a transcript; 2,000 mostly-allow calls do not exercise deny and scanner paths; the "host difference" carve-out could ship a looser decision | x3-3, r3-equivalence-2, r3-equivalence-3, r3-equivalence-4 |
| C | The entry script's mechanics: two `read -t` calls give two deadlines (measured 5.4 s and 5.5 s against a 5 s timeout); bash 3.2 timeout status and the PID line; a matching length accepts an empty or invalid body; unbounded stdin read and here-string | x3-4, x3-5, x3-6, x3-7, r3-failclosed-2, r3-feasibility-3 |
| D | The entry's path: `${CLAUDE_PLUGIN_ROOT}` is expanded away in live Claude settings and is a versioned cache folder on Codex that can disappear under a running session; the entry drops the cache-safe dispatcher, so a missing file gives exit 127 and the tool runs | x3-8, r3-failclosed-1, r3-feasibility-1, r3-feasibility-2 |
| E | 7b changes `harness-core/hooks/hooks.json`, which Kimi and Grok renderers read and agy converts, so 7b does change their wiring; `COMBINED_DENY_JSON` is undefined; old executable binaries and Codex re-approval are not detected | x3-9, x3-10, x3-11, x3-12 |
| F | G10 does not watch `guard_heredocs.py`, which every scanner imports | x3-13 |

Causes C, D and E concern 7b only. 7a's problems are A and B.

## Revision 5 — slice 7a only (decision of 2026-12-23, `req-a555705a`)

cinder-wren approved option 1: PR #480 narrows to 7a; 7b becomes its own
slice whose entry mechanics are settled by an executable prototype (G12)
first. One more round is approved as a requirement revision, within the
global cap of 16 launches (round 4 uses 13–16).

| Round-3 cause | Change in revision 5 |
|---|---|
| A 7a not live-free | `HARNESS_HOOK_LOG_DIR` in `lib.sh`, unset = today, `HOME` unchanged, own PR with codex review and G13; runner under `nice -n 19`, `ionice -c 3`, at most 5 calls/s, stops at load > 20 or when a live-guard probe exceeds 1 s; record moved to `~/.local/state/harness-check-shadow/` and stripped of session and tool-use IDs; every run traced for writes (G11) |
| B shadow inputs | input rebuild contract per CLI with its own test, Codex calls marked rebuilt; "2,000 calls" replaced by at least 20 exercising inputs per deny rule and scanner path, filled from G4 corpora, `fp_corpus` and real-shape synthetic inputs; a host difference is filed, never accepted as looser |
| C, D, E 7b entry mechanics | out of this slice; listed in 7.4 for the 7b slice and gated by the G12 prototype |
| F `guard_heredocs.py` | ported with the scanners; G10 watches it |

## Round 4 — revision 5 (`3400a84`), diff-scoped, last approved round

| Reviewer | Family | Verdict | 7a changes nothing live? | CRITICAL | HIGH | MED | LOW/nit |
|---|---|---|---|---|---|---|---|
| failclosed | Claude (Opus) | GO-WITH-REVISE | NOT-CONFIRMED | 0 | 2 | 3 | 1 |
| equivalence | Claude (Opus) | GO-WITH-REVISE | CONFIRMED | 0 | 5 | 4 | 2 |
| feasibility | Claude (Opus) | GO-WITH-REVISE (grounding FAIL) | NOT-CONFIRMED | 1 | 7 | 2 | 2 |
| codex | OpenAI (codex exec) | **REJECT** | NOT-CONFIRMED | 2 | 5 | 5 | 0 |

Codex judged all seven round-2 causes answered by revisions 4 and 5. The
lead's condition (all four confirm 7a changes nothing live) is not met, so
7a does not start. Budget: 16 of 16 (global cap) used; no further round.

### Causes of the round-4 CRITICAL/HIGH findings

| # | Cause | Findings |
|---|---|---|
| P | Writes the design missed: `lib.sh` still runs `mkdir -p` on `~/.claude/state` at source time; `/bin/bash` 3.2 spools here-strings and heredocs to temp files in `$TMPDIR` holding the command text (tested on yoichi); `/dev/null` opens; the deployed `lib.sh` change contradicts G11's "installed scripts byte-identical"; a host whose live `lib.sh` predates the variable still writes the live log | x4-1, x4-2, x4-3, r4-failclosed-1, r4-feasibility-1, r4-feasibility-8 |
| Q | The write trace exposes what it watches: `strace -f` records argv, so replayed commands reach the trace file; `fs_usage` needs root, does not follow a process tree and drops events | x4-4, r4-failclosed-2, r4-feasibility-2, r4-feasibility-3 |
| R | The input rebuild: Claude transcript fields and hook-envelope fields mixed; repeat copies without `cwd`, subagent files, Claude stripping a `cd <cwd> &&` prefix (yoichi: 621, 333 and 479 of 2,323 Bash records); Codex sessions hold no denied calls, so Codex data is allow-only | x4-6, r4-equivalence-1, r4-equivalence-2 |
| S | The exit gate's evidence: counts come from the binary under test; token substitution cannot reach file-dependent and fail-closed paths without fixtures G11 forbids; exemptions and near-misses are never tested | x4-7, x4-8, r4-equivalence-3, r4-equivalence-4, r4-equivalence-5, r4-feasibility-6 |
| T | Measurement: the 1 s probe limit lies inside today's normal guard time (386–1,027 ms); deadline denies under `nice 19` and the trace show as mismatches; the Go/Rust choice in 7.2/7.3 is circular | r4-feasibility-4, r4-feasibility-5, r4-feasibility-7 |

Assessment: causes P, Q and T come from running the replay on a live host
as the live user; R and S are enumerable detail. Under the altitude rule
these are settled by an executable runner prototype on a non-live account
or host, not by another prose revision.
