# Stage 7 review rounds

Design: `docs/designs/harness_lightening_plan.md`, stage 7. Process: ultramagi
design gate (three same-family reviewers and one cross-family reviewer per
round). Reviewer files: `docs/designs/.dual-magi/harness_lightening_plan/`.
Premise memo: `harness_lightening_stage7_REFINEMENT.md`.

Budget: 12 weighted launches per campaign. Used after round 1: 4.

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
