# When does another magi round stop paying? (#143 + #184, phase 1)

Measurement only. No gate, skill or plugin changes. All numbers come from
`tables.md`, which `stop_signals.py` generates from the recorded campaigns
(2026-12-17). Reproduce:

```bash
python3 stop_signals.py selftest
python3 stop_signals.py extract --out /tmp/campaigns.json      # ~40 s, read-only over ~/projects
python3 stop_signals.py analyze /tmp/campaigns.json \
    --rule 'new_ch>=3@2' --rule 'ratio>=1.0@2' --rule 'nondecay3@2' > tables.md
```

Revision 2 follows kimi-143's BLOCK on PR #393:

- A plateau marker now counts only if it covers the campaign's last reviewed
  revision. Seven campaigns kept reviewing after a marker. Two of them move to
  HARD_STOP: PRS-LLM-dev 389 and ISSUE_108 slice1-design.
- Rule selection is now validated on held-out campaigns.
- 1,172 copies of the same finding within one round (for example
  `round_N_xfamily.json` + `round_N_codex.json`) are now counted once.

Together these changed the answer.

## Answer in one paragraph

No signal in the recorded artifacts separates converging campaigns from
non-converging ones well. The best is the plain **count of new CRITICAL/HIGH in a
full cycle** (fan-out round plus the cross-family round after it). It is usable
from **cycle 2**, with AUC 0.69 there and 0.66–0.73 at every later cycle, so
waiting longer buys little. The **seam share** proposed in #184 does not separate
them (AUC 0.42–0.50). **Doc growth** cannot be measured, because the reviewed
revisions were almost never committed. The rule that held up on held-out
campaigns is **`new_ch>=3@2`**: flag the campaign when any cycle from the
second on produces ≥3 new C/H. Leave-one-out picked it in 31 of 36 folds and
scored precision 0.58, recall 0.82. Its cost is large: it fires on 5 of the 19
converged campaigns, and those would have gone on to find **11 CRITICALs**.
It should ship only as a report-only "consider slicing (#184)" advisory, never as
a stop. The conservative alternative `ratio>=1.0` loses no CRITICAL in a
converging campaign, but it only fires on campaigns with ≥5 cycles. Its in-sample
recall is 0.18 across the labeled set, and held-out selection never chose it.

## Population

| | count |
|---|---:|
| state dirs with `round_N*.json` after dedupe (content digest, `*-wt-*` / `_formation_wt` skipped) | 433 |
| content-duplicate dirs dropped (clones such as `hippocampus-mcp-register`/`-recall`) | 148 |
| sibling `-rN` dirs merged into one campaign (for example, diary-reflection-import-corrections, `-r2`..`-r5`, one revision per dir) | 9 campaigns |
| campaigns with a stale plateau marker/declaration (labeled by what followed it) | 7 |
| **labeled**: ≥2 rounds, ≥80% of findings carry `dup_flag`, outcome known | **36** |
| of which HARD_STOP / PLATEAU (current marker or declaration) / PLATEAU_INFERRED | 17 / 14 / 5 |
| unlabeled ABANDONED with ≥2 rounds (stopped below budget, no current marker) | 160 (142 covered) |

How outcomes are assigned (`classify`). A `PLATEAU*` marker or a JSON plateau
declaration counts only if it covers the last reviewed revision. With a sha in
the marker name, it must match the last round's `artifact_sha`. Without one,
the marker's mtime must be at or after the last round's. A current marker gives
**PLATEAU**. If the last round is a cross-family round with all-GO/APPROVE
verdicts and zero C/H, the outcome is **PLATEAU_INFERRED**. Artifact round ≥8,
or ≥12 weighted launches, gives **HARD_STOP**. A campaign with no activity for
>14 days is ABANDONED, and anything else is UNKNOWN.

A "new" finding has a `dup_flag` that starts with
new/unique/not-dup/regression/false. Free-text flags such as
`"not-dup (residue of F32-001's fix…)"` are normalized by prefix.
`readiness-gap` and `scope-expansion` are non-blocking by schema and are not
counted. 20 reviewer self-failure entries ("Unable to perform schema grounding"
filed as CRITICAL) are excluded.

## Positive control: reproducing July

| | July memory (1,084 artifacts) | this run, July subset (min mtime ≤ 2026-07-27), ≥3 rounds |
|---|---|---|
| median round of the last new C/H | R6 | **R6** |
| reached R8 / still producing new C/H at R8 | 10 / 5 | **11 / 5** |
| tail | R23, R37 | R23, R37 |

**Reproduced.** The headline numbers match when "multi-round" means ≥3 rounds.
With ≥2 rounds the median drops to R5, because short campaigns are added. The
body of the distribution differs (July R4:5, here R4:1, R5:6). Three causes
account for this: dedupe is by content digest rather than path, `-rN` siblings
are merged, and free-text flags are normalized. July's campaign boundaries were
not recorded, so the residual cannot be attributed further.

## Signals per cycle, and what separates

Signals are measured per **cycle**: a fan-out round plus the cross-family
round after it. Raw artifact rounds alternate between 3 launches and 1, so a
trend rule reads that sawtooth as non-decay. The raw-round sweep is in
`tables.md`.

Separation among campaigns still running after cycle k. AUC = P(signal of a
hard-stop campaign > signal of a converged one); 0.5 = none.

| signal | k=2 | k=3 | k=4 | k=5 |
|---|---|---|---|---|
| new C/H in cycle k (HS median vs converged median) | **0.69** (5 vs 2) | 0.68 (4 vs 2) | 0.73 (4 vs 1) | 0.72 |
| last-2 / first-2 new C/H ratio | — | — | 0.67 | 0.44 |
| slope over last 3 cycles | — | 0.53 | 0.61 | 0.67 |
| schema seam share (`relation_to_prior` / `dup_flag`) | 0.44 | 0.42 | 0.44 | 0.50 |
| doc growth | n=4 | n=2 | not evaluable | — |

n at k=2 is 17 hard-stop vs 11 converged campaigns. At k=4 it is 7 vs 5.

### Seam share: measured, and it does not separate

- **Schema tags exist.** 2,442 of the 2,660 new C/H findings carry a usable
  tag: `relation_to_prior`, or the `dup_flag` enum, where `new` means "not a
  regression". Reviewers mark very few findings as seams, and hard-stop and
  converged campaigns mark them at the same rate.
- **The motivating campaigns are split.** diary-reflection-import tags every
  late finding `new-root` (5 5 5 5 4 new C/H per cycle, seam share 0.00),
  consistent with hrmtz's #143 comment that its findings were genuinely new. The
  deja-review statement in the handout ("three of round 7's four HIGHs were
  propagation seams") comes from `round_claude_7_codex_xfamily.md`, a
  markdown prose record. JSON round 7 has one HIGH, tagged `regression`. 29
  state dirs hold `round_*.md` records, which this parser does not read.
- **The seam cannot be derived from the diff.** Only 80 of the 639 rounds that
  record an `artifact_sha` can be matched to a committed revision. For
  example, DEJA_REVIEW.md has 8 reviewed shas and 1 commit. No finding has both
  its revision and the previous one, so derivation reliability is **n=0,
  unknown**. `derive_seam` is selftested, but it has no data to run on.
- Prose seam phrases ("residue of", "introduced by the previous fix", …) match
  only 12 findings.

**What reviewers and the gate should start emitting** (phase-2 input):
1. Store the reviewed revision itself: a `snapshot_<sha>.md` in the state dir,
   or commit it before review.
2. Record `doc_lines` per round in the round JSON or the CAMPAIGN ledger.
3. Make `relation_to_prior` mandatory, with a `prior_finding_ref` when it is
   `fix-induced-regression`.
4. Write cross-family rounds that run outside the JSON path (`round_claude_*.md`)
   as schema JSON.

### Doc size and growth

Exact sizes exist for 80 rounds, plus 45 approximations from the commit
timeline. Only 4 labeled campaigns have ≥2 sizes, so `growth>=1.5` is not
evaluable (32–36 of 36). The +115% growth of DIARY_REFLECTION_IMPORT quoted in
#143 cannot be recovered from the artifacts: none of its 5 reviewed revisions
is committed.

## Candidate rules (cycle units, labeled n=36, HARD_STOP=17)

The rule is decided after cycle i and never after the terminal cycle.
**saved** counts launches after the stop in hard-stop campaigns. **cut**
counts launches after a wrong stop in a converged campaign (a cost). **missed
C** counts new CRITICALs reviewers found after the stop point.
"Not eval." campaigns are left out of precision and recall here.

| rule | k_min | TP | FP | FN | TN | not eval. | precision | recall | saved | cut | missed C (HS) | missed C (conv) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `nondecay3` (#143 comment, K=3) | 2 | 3 | 2 | 8 | 7 | 16 | 0.60 | 0.27 | 45 | 63 | 16 | 3 |
| `slope3>=0` | 2 | 6 | 4 | 5 | 5 | 16 | 0.60 | 0.55 | 58 | 87 | 21 | 7 |
| **`new_ch>=3`** | 2 | 14 | 5 | 3 | 6 | 8 | 0.74 | 0.82 | 131 | 112 | 46 | **11** |
| `new_ch>=3` | 4 | 6 | 1 | 1 | 4 | 24 | 0.86 | 0.86 | 51 | 67 | 21 | 5 |
| `ratio>=0.5` | 2 | 5 | 3 | 2 | 2 | 24 | 0.62 | 0.71 | 45 | 85 | 20 | 6 |
| `ratio>=1.0` | 2 | 3 | 1 | 4 | 4 | 24 | 0.75 | 0.43 | 34 | 7 | 12 | **0** |
| `seam_tag>=0.5` | 2 | 1 | 2 | 16 | 9 | 8 | 0.33 | 0.06 | 4 | 8 | 3 | 1 |
| `growth>=1.5` | 2 | 0 | 0 | 2 | 2 | 32 | — | 0.00 | 0 | 0 | 0 | 0 |

### Held-out validation

The selection step picks the best F1 over every rule × k_min ∈ {2,3,4}
cycles. A rule that cannot be computed for a campaign counts as "converges",
so a narrow rule's silence is a miss, not an exclusion.

| validation | rule selected | test precision | test recall |
|---|---|---:|---:|
| leave-one-out, n=36 | `new_ch>=3@2` ×31, `win2>=3@2` ×5 | 0.58 | 0.82 |
| time split, earlier half → later half (test n=18, 11 HS) | `new_ch>=3@2` | 0.90 | 0.82 |
| time split, later half → earlier half (test n=18, 6 HS) | `still_ch_2@2` | 0.45 | 0.83 |

Held-out precision drops from the in-sample 0.74 to 0.58, and the two time
directions disagree (0.90 vs 0.45). Recall is stable at about 0.82: whatever
gets selected, most hard-stop campaigns produce ≥3 new C/H in some later cycle.
Under the same convention, `ratio>=1.0@2` scores precision 0.75, recall 0.18
in-sample. Its 0.43 above excludes the 24 campaigns it cannot evaluate.

### What the recommended rule would have cost (`new_ch>=3@2`)

The 11 CRITICALs in converging campaigns, which a hard stop would have lost:
- **hippocampus-mcp company-shared-hippocampus** (PLATEAU at cycle 39, flagged at cycle 2; 6), including
  R28 F29-001 (cosine operator against an inner-product index), R32 F32-001
  (`current_user` inside SECURITY DEFINER returns the definer) and R35 F35-001
  (drift in the round-34 grant fix).
- **shinfutsu PRE_VISIT_INTAKE_LINK** (PLATEAU; 3): R5 r5-adversarial-1..3.
- **hippocampus-mcp rhythm** (PLATEAU; 1): R6 CASPAR-R6-01.
- **hippocampus-mcp local-embed-low-memory** (PLATEAU_INFERRED; 1): R8 xf-r8-001, the
  "init generates the token" doc/code drift that July recorded as a 4th-cross-family find.

The 46 CRITICALs in hard-stop campaigns would be left to slice review. The
largest groups are deja-code-phase2 (15), deja-review-slice0-implementation (5)
and diary-reflection-import superseded (5). The full list by campaign is in
`tables.md`.

## Controls

| rule | flat 5×8 | flat + rising seam | decay 8,5,3,2,1,0… | shuffled HS / converged | unshuffled HS / converged |
|---|---|---|---|---|---|
| `new_ch>=3` | stops cycle 2 | cycle 2 | **cycle 2** | 0.89 / 0.68 | 0.82 / 0.42 |
| `nondecay3` | stops cycle 3 | cycle 3 | never | 0.46 / 0.53 | 0.27 / 0.20 |
| `ratio>=1.0` | stops cycle 4 | cycle 4 | never | 0.56 / 0.75 | 0.43 / 0.17 |
| `seam_tag>=0.5` | never | cycle 4 | never | 0.08 / 0.15 | 0.06 / 0.17 |

- **Negative control holds.** A synthetic flat-arrival campaign is never
  classified as converging: every arrival rule stops it. The trend rules never
  stop the decaying campaign. The level rule `new_ch>=3` does stop it at cycle
  2, because it is still producing ≥3 there. That is the structural reason
  for the 5 false positives above.
- **Shuffling the cycle order** leaves `new_ch>=3`'s hard-stop fire rate almost
  unchanged (0.82 → 0.89). The rule reads level, not order. `ratio>=1.0`
  depends on order: its converged fire rate rises from 0.17 to 0.75 when
  shuffled. The seam rules detect the synthetic rising-seam campaign, so the
  detector works. The real data lacks the signal.

## Recommendation (no rule ships in this phase)

1. Emit **`ADVISE_SLICE_NON_DECAYING_ARRIVAL`**, report-only, when any cycle ≥2
   produces ≥3 new CRITICAL/HIGH (`new_ch>=3@2`). Held-out: precision 0.58,
   recall 0.82. In-sample trade-off: 131 launches saved in hard-stop campaigns,
   but it fires on 5 of 19 converging campaigns (112 launches, 11 CRITICALs at
   risk). This is a prompt to the operator to consider #184's slice branch, not a
   stop. Keep the existing round/launch fuse as the only automatic stop.
2. If an automatic action is wanted later, use **`ratio>=1.0` after cycle 4**:
   0 CRITICALs lost in converging campaigns, but it is silent on campaigns with
   <5 cycles (24 of 36).
3. Do not use seam share or doc size until the four emission changes above
   exist. Then re-run this script; `derive_seam` and the growth rule are
   already wired in.

## Limits

- Small labeled set (36). Held-out precision varies from 0.45 to 0.90 with the
  split direction, so treat every number above as wide.
- 142 covered multi-round campaigns are ABANDONED (no current plateau marker,
  below budget). Some are older campaigns that converged before the plateau
  gate existed. They are excluded, not assigned to a class.
- 795 of 8,538 findings (9.3%) lack `dup_flag`, and 53 campaigns fail the 80% coverage
  bar. They are excluded from labeled evaluation.
- July-subset membership and marker freshness without a sha use file mtime, not
  git history.
