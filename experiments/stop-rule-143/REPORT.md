# When does another magi round stop paying? (#143 + #184, phase 1)

Measurement only. No gate, skill or plugin changes. All numbers come from
`tables.md`, which `stop_signals.py` generates from the recorded campaigns
(2026-12-17). Reproduce:

```bash
python3 stop_signals.py selftest
python3 stop_signals.py extract --out /tmp/campaigns.json      # ~40 s, read-only over ~/projects
python3 stop_signals.py analyze /tmp/campaigns.json \
    --rule 'ratio>=1.0@2' --rule 'new_ch>=4@3' --rule 'nondecay3@2' > tables.md
```

## Answer in one paragraph

The one signal that separates campaigns that converged from campaigns that ran to
the hard stop is the **new CRITICAL/HIGH arrival rate failing to fall**. It can
be read from the second cycle, but it is only reliable from the **fourth full
cycle** (fan-out plus cross-family round), with AUC 0.87–0.88 there against
0.71 at cycle 2. The **seam share** proposed in #184 does not separate them in
the recorded artifacts (AUC 0.44–0.53 at every cycle). Doc growth could not be
measured, because the reviewed revisions were almost never committed. The best
rule found is
`ratio>=1.0`: stop (or branch to slice review) when the last two cycles produced
at least as many new C/H as the first two. In this data it is precise but
narrow. It caught 3 of the 6 hard-stop campaigns it could evaluate, wrongly
stopped 1 of 7 converged ones, saved 34 weighted launches, and cut 7. The cost
is **12 CRITICALs** that reviewers found after the stop point, all of them in
campaigns that never converged (10 in one campaign). It missed **no** CRITICAL in
a campaign that went on to converge. The sample is small (13 campaigns can
evaluate it), so this should ship as a report-only signal, not as an automatic stop.

## Population

| | count |
|---|---:|
| state dirs with `round_N*.json` after dedupe (content digest, `*-wt-*` / `_formation_wt` skipped) | 433 |
| content-duplicate dirs dropped (clones such as `hippocampus-mcp-register`/`-recall`) | 148 |
| sibling `-rN` dirs merged into one campaign (for example, diary-reflection-import-corrections, `-r2`..`-r5`, one revision per dir) | 9 campaigns |
| **labeled** campaigns: ≥2 rounds, ≥80% of findings carry `dup_flag`, outcome known | **37** |
| of which HARD_STOP / PLATEAU (marker or declared) / PLATEAU_INFERRED | 15 / 17 / 5 |
| unlabeled ABANDONED campaigns with ≥2 rounds (stopped below budget without a plateau marker) | 159 (142 covered) |

How outcomes are assigned (`classify`): a `PLATEAU*` marker matching the
campaign's `artifact_id`/sha, or a JSON `plateau: true` / CONFIRM, gives
**PLATEAU**. If the last round is a cross-family round with all-GO/APPROVE verdicts
and zero C/H, the outcome is **PLATEAU_INFERRED**. Artifact round ≥8, or ≥12
weighted launches without a plateau, gives **HARD_STOP**. A campaign with no
activity for >14 days is **ABANDONED**, and anything else is UNKNOWN. Each
sweep is also run with PLATEAU_INFERRED dropped (the "strict" table), and the
recommendation holds there (precision 1.00, recall 0.50).

A "new" finding has a `dup_flag` that starts with
new/unique/not-dup/regression/false. Free-text flags such as
`"not-dup (residue of F32-001's fix…)"` are normalized by prefix.
`readiness-gap` and `scope-expansion` are non-blocking by schema and are not
counted as new. 20 reviewer self-failure entries ("Unable to perform schema
grounding" filed as CRITICAL) are excluded from the findings.

## Positive control: reproducing July

| | July memory (1,084 artifacts) | this run, July subset (min mtime ≤ 2026-07-27), ≥3 rounds |
|---|---|---|
| median round of the last new C/H | R6 | **R6** |
| campaigns that reached R8 / still producing new C/H at R8 | 10 / 5 | **11 / 5** |
| tail | R23, R37 | R23, R37 |

**Reproduced.** The headline numbers match when "multi-round" means ≥3 rounds.
With ≥2 rounds the median drops to R5, because short campaigns are added. The
body of the distribution differs (July had R4:5; here R4:1, R5:6). Three causes
account for this: dedupe here is by content digest, not by path; `-rN` siblings
are merged into one campaign; and free-text `dup_flag`s are normalized. July's
exact campaign boundaries were not recorded, so the residual cannot be
attributed more precisely.

## Signals per round, and what separates

All signals are measured per **cycle**: a fan-out round plus the cross-family
round after it. Raw artifact rounds alternate between 3 launches and 1, so
trend rules read that sawtooth as non-decay. The raw-round sweep is in
`tables.md` for comparison and is worse for every trend rule.

Separation (campaigns still running after cycle k; AUC = P(signal of a
hard-stop campaign > signal of a converged one), 0.5 = none):

| signal | k=2 | k=3 | k=4 |
|---|---|---|---|
| new C/H in cycle k | 0.71 (HS median 5 vs 2) | 0.75 (4 vs 2) | **0.87** (4.5 vs 0) |
| last-2 / first-2 new C/H ratio | — | — | **0.88** (0.80 vs 0.38) |
| slope over last 3 cycles | — | 0.61 | 0.70 |
| schema seam share (`relation_to_prior` / `dup_flag=regression`) | 0.50 | 0.45 | 0.44 |
| seam share incl. prose phrases | 0.51 | 0.45 | 0.44 |
| doc growth | n=5 | n=3 | n=1 (not evaluable) |

n at k=4 is only 6 hard-stop vs 7 converged campaigns. At k=2 it is 15 vs 14.

### Seam share: measured, and it does not separate

The data does not support the prior finding's hypothesis that late HIGHs are
seams from the previous revision.

- **Schema tags exist.** 2,926 of the 3,157 new C/H findings carry a usable
  tag (`relation_to_prior`, or the `dup_flag` enum, where `new` means "not a
  regression"). Reviewers tagged only a small minority as seams. Converged and
  hard-stop campaigns tag them at the same rate.
- **The motivating campaigns are split.** diary-reflection-import tags every
  late finding `new-root` (5, 5, 5, 5, 4 new C/H per cycle, seam share 0.00),
  consistent with hrmtz's #143 comment that its findings were genuinely new. The
  deja-review observation in the handout ("three of round 7's four HIGHs were
  propagation seams") comes from `round_claude_7_codex_xfamily.md`, a
  markdown prose record. Its JSON round 7 carries one HIGH, tagged
  `regression`. 29 state dirs hold such `round_*.md` records, which this parser
  does not read.
- **The seam cannot be derived from the diff.** Only 80 of the 639 rounds that
  record an `artifact_sha` can be matched to a committed revision. Reviewed
  revisions are mostly never committed: DEJA_REVIEW.md has 8 reviewed shas and
  1 in git. No finding has both its revision and the previous one recovered, so
  derivation reliability is **n=0, unknown**. The derivation code
  (`derive_seam`) is in the script and selftested, but it has no data to run on.
- Prose seam phrases ("residue of", "introduced by the previous fix", …) match
  only 14 findings and agree with the schema tag on 7.

**What reviewers and the gate should start emitting** (input for phase 2,
not done here):
1. Store the reviewed revision itself: a `snapshot_<sha>.md` in the state dir,
   or commit it before review. Without it, neither growth nor diff-based seams
   can be measured.
2. Record `doc_lines` per round in the round JSON or the CAMPAIGN ledger.
3. Make `relation_to_prior` mandatory, with a `prior_finding_ref` when it is
   `fix-induced-regression`, so that a seam claim points at the fix that caused it.
4. Write cross-family rounds run outside the JSON path (`round_claude_*.md`)
   as schema JSON.

### Doc size and growth

Exact sizes are available for 80 rounds, plus 45 approximations taken from the
commit timeline. Only 5 labeled campaigns have ≥2 sizes, so `growth>=1.5`
could not be evaluated (`not evaluable` 32–36 of 37). The +115% growth of
DIARY_REFLECTION_IMPORT quoted in #143 cannot be recovered from the artifacts
(none of its 5 reviewed revisions is committed).

## Candidate rules (cycle units, labeled n=37, HARD_STOP=15)

The rule is decided after cycle i and never after the campaign's terminal
cycle. **saved** counts launches after the stop in hard-stop campaigns.
**cut** counts launches after a wrong stop in a converged campaign (a cost,
not a saving). **missed C** counts new CRITICALs reviewers found after the stop
point.

| rule | k_min | TP | FP | FN | TN | not eval. | precision | recall | saved | cut | missed C (HS) | missed C (conv) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `nondecay3` (#143 comment, K=3) | 2 | 2 | 3 | 8 | 8 | 16 | 0.40 | 0.20 | 39 | 53 | 15 | 4 |
| `slope3>=0` | 2 | 4 | 5 | 6 | 6 | 16 | 0.44 | 0.40 | 49 | 72 | 19 | 13 |
| `new_ch>=3` | 2 | 13 | 6 | 2 | 8 | 8 | 0.68 | 0.87 | 120 | 123 | 44 | 17 |
| `new_ch>=3` | 4 | 5 | 2 | 1 | 5 | 24 | 0.71 | 0.83 | 45 | 73 | 20 | 6 |
| `ratio>=0.5` | 2 | 5 | 3 | 1 | 4 | 24 | 0.62 | 0.83 | 45 | 85 | 20 | 6 |
| **`ratio>=1.0`** | 2 | **3** | **1** | 3 | 6 | 24 | **0.75** | 0.50 | **34** | **7** | 12 | **0** |
| `seam_tag>=0.5` | 2 | 1 | 2 | 14 | 12 | 8 | 0.33 | 0.07 | 4 | 8 | 3 | 1 |
| `growth>=1.5` | 2 | 0 | 0 | 2 | 3 | 32 | — | 0.00 | 0 | 0 | 0 | 0 |

Full sweep at k_min 2–4, the raw-round sweep, and the strict sensitivity
table are in `tables.md`.

- **`nondecay3` as proposed on #143 does poorly** (precision 0.40, recall 0.20).
  It needs three consecutive non-decreasing cycles, and real arrival counts are
  noisy enough to break that run (deja-code-phase2: 8 2 4 5 11 3 6 …).
- **Level rules** (`new_ch>=3`, `still_ch_2`, `win2>=3`) have high recall but
  also stop converging campaigns, because many converged campaigns still
  produce ≥3 C/H per cycle early on. company-shared-hippocampus is the expensive
  case: it plateaued at cycle 39, and a stop at cycle 3–4 would have missed real
  CRITICALs found later (F29-001 cosine vs inner-product index, F32-001
  `current_user` inside SECURITY DEFINER, F35-001 round-34 grant drift).
- **`ratio>=1.0`** fires only when arrival has not fallen at all over the
  campaign. It caught deja-code-phase2 (at cycle 5 of 12), diary-reflection-import
  (cycle 4 of 5) and zetith-vps-forensics issue1b (cycle 4 of 5). Its one false
  positive is `codex_magi_claude_final` (PLATEAU_INFERRED, 0 1 0 0 1 0 … — a
  near-zero campaign where a single finding makes the ratio ≥1). It needs ≥5
  cycles to be evaluable, so it is silent on 24 of 37 campaigns.

### Missed late CRITICALs for the recommended rule (`ratio>=1.0`, k_min=2)

- **hippocampus-mcp `.dual-magi-deja-code-phase2`** (HARD_STOP, stop at cycle 5/12, 10 later CRITICALs).
  Examples: R15 MEL-R15-002 "global mutation sequence can be reused after a
  torn append"; R17 MEL-R17-001 "epoch flip is not serialized with ticket
  admission"; R21 MEL-R21-001 "epoch flip and source detach are not one
  boundary"; R23 MEL-R23-001 "pre-reservation timeouts recreate the
  population-selection bias". Four of the ten are doc-vs-repo drift
  ("still describes the implemented classifier as single-document", "inventory
  has drifted from repository reality").
- **hippocampus-mcp diary-reflection-import-corrections** (HARD_STOP, cycle 4/5, 1): R5 CAS-R1-001 "the commercial preflight and family gate are retroactive".
- **zetith-vps-forensics issue1b** (HARD_STOP, cycle 4/5, 1): R6 CASPAR-1 "A0 does not test the commercial risk it claims to de-risk".
- converged campaigns: **0**.

All 12 were found in the 3 campaigns labeled HARD_STOP, none of which reached plateau. Under #184
they are the findings that a slice-scoped review would have to recover.

## Controls

| rule | flat 5×8 | flat + rising seam | decay 8,5,3,2,1,0… | shuffled HS / converged fire rate | unshuffled HS / converged |
|---|---|---|---|---|---|
| `nondecay3` | stops cycle 3 | cycle 3 | never | 0.44 / 0.49 | 0.20 / 0.27 |
| `ratio>=1.0` | stops cycle 4 | cycle 4 | never | 0.55 / 0.70 | 0.50 / 0.14 |
| `new_ch>=3` | stops cycle 2 | cycle 2 | **cycle 2** | 0.91 / 0.67 | 0.87 / 0.43 |
| `seam_tag>=0.5` | never | cycle 4 | never | 0.06 / 0.13 | 0.07 / 0.14 |

- **Negative control holds for the trend rules.** A synthetic flat-arrival
  campaign is never classified as converging: `nondecay3`, `ratio`,
  `slope3` and the level rules all stop it. The decaying campaign is never
  stopped by a trend rule. Level rules do stop it, because it is still
  producing at cycle 2. That is their structural cost, and it is visible above.
- **Shuffling the cycle order** of converged campaigns raises `ratio>=1.0`'s
  fire rate from 0.14 to 0.70. The rule depends on the order of arrival, not
  just the total. The seam rules fire only on the synthetic rising-seam
  campaign, so they can detect seams. The real data does not contain the
  signal.

## Recommendation (no rule ships in this phase)

Emit `STOP_NON_DECAYING_ARRIVAL` as a **report-only branch recommendation**
(#184: split into slice-scoped review). It should not be a hard stop.

- Condition: after cycle ≥4, sum(new C/H, last 2 cycles) ≥ sum(new C/H,
  first 2 cycles), where a cycle is fan-out plus cross-family.
- Measured trade-off: precision 0.75 (1.00 strict), recall 0.50; 34 weighted
  launches saved, 7 cut; 12 later CRITICALs in non-converging campaigns are left
  to slice review; 0 lost in converging campaigns.
- Keep the existing round/launch fuse. This rule is silent on campaigns shorter
  than 5 cycles, and on those the fuse is the only stop.
- Do not use seam share or doc size as stop inputs until the four emission
  changes above exist. Then re-run this script. `derive_seam` and the
  growth rule are already wired in.

## Limits

- Small labeled set (37; 13 for the recommended rule). The precision and recall
  above are point estimates with wide intervals.
- 142 covered multi-round campaigns are ABANDONED (stopped below budget without
  a plateau marker). Some of these are older campaigns that converged before the
  plateau gate existed. They are excluded from the labeled set, not assigned to
  a class.
- 820 findings (8.4%) lack `dup_flag`, and 52 campaigns fail the 80% coverage
  bar. Those campaigns are excluded from labeled evaluation and listed in the
  Outcomes table.
- July-subset membership uses file mtime (the minimum across clones), not git
  history.
