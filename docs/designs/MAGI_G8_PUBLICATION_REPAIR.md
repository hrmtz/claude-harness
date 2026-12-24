# Cross-family publication validation repair

> **Status:** implemented (`magi_validate_findings.py`, `magi_synthesize.py`).

Shinfutsu PR53 at `348924558534d9dde410772c4abf2f714bec4519` exposed the gap on
artifact `b989d65e2fb307642175ac386022ec1f312ea7ad7b7bb3bc2b6603bc2bb69df7`.
Both Claude and Grok use `magi_xfamily.sh`. The adapter already checked staged files
before publication, but it could record success for output that failed G8 or synthesis
later. That success prevented a bounded technical retry.

## Reference contract on dev

Since `f6535e0`, a carried or duplicate disposition identifies a finding in the
immediately preceding validated synthesis. Its `source_ref` must be
`<prior synthesis filename>#<prior finding_id>`. For example, if the prior synthesis
contains finding `SYN-2` and the current reviewer names its duplicate `XF-2`, use
`round_1_codex_synthesis.json#SYN-2`. The prior synthesis's own dispositions point
one generation further back. The current `synthesis_finding_id` can differ from
the prior ID. The prompt supplies the original filename and the prior findings array.

`magi_validate_findings.carried_prior_blockers` implements this rule for both the
staged and durable pair verifier and the G8 gate. The verifier rejects invalid
references before either file is promoted. It also shares the synthesis reviewer's
four case-insensitive names per provider and the per-envelope finding ID uniqueness
check. Invalid output incurs a charged failure and leaves no canonical pair.
Two failed attempts exhaust the existing retry allowance.

A valid REVISE or HIGH review is still a successful launch. G8 alone applies the
returned prior blocking severities when deciding whether the round can reach plateau.
A duplicate rated MED by the current reviewer cannot clear an unresolved prior HIGH.

## Reproduction on dev at `645165e`

The rebuilt offline fixture uses different IDs for source, synthesis and current
findings. It checks both a reference copied from the original reviewer and a current
ID attached to the correct prior filename. The same matrix checks unsupported reviewer
names, duplicate finding IDs, retry recovery and exhaustion for both providers.
On dev, ten subcases exited zero, published both files and recorded success for
invalid output. Valid references and product REVISE cases passed on dev.

The same fixture passed all 18 subcases after the repair. Its SHA256 is
`720a8014f6a08d1e0c9917b482af321fce1dac37ec092841f12e2f36124b2c30`.
The invalid cases now exit 2 with a failure record. The first attempt and the
single retry each consume one launch. A third invocation exits 64 before launch.
An independent prompt check verifies that the adapter supplies the original
filename even when the caller uses a relative path from a different repository.

## Historical evidence on `f0800cd`

The offline adapter test is `plugins/harness-magi-codex/tests/test_xfamily_publication.py`.
Its `--plugin` argument selects the runtime, preserving identical fixtures and assertions.
Base and candidate both pass valid carried pairs and valid product REVISE/HIGH cases.
The initial retry-exhaustion assertion expected budget-denial exit 4; both runtimes actually
return transition-denial exit 64. This was a test expectation error, not a runtime defect.
Initial logs are retained. The final test corrects that assertion without changing the guard.

Focused checks passed: Claude provider 19, Grok provider 13, G8 gate 41, synthesis,
campaign guard 57 plus 111 subtests, docs/design-convergence 25 plus 2 subtests.
An AST comparison confirms the extracted G8 function is unchanged except for explicit
`doc`/`__file__` binding. No new dependencies or retry/accounting machinery were introduced.
`magi_protocol.py write-external` was run after staging runtime inputs; its external-input
snapshot is unchanged because none of those external inputs changed.

Evidence directory: `/home/hrmtz/sanada_backup_persistent/g8-repair_20260911_110923/`.
Initial regression SHA256: `6d74a609bcd967226ac40b50643c0932a239b1df9577ae5c97ad90b9a73e5849`.
Initial identical-test results: base exit 1 with eight failures (83.485 s); candidate exit 0,
all four tests / sixteen subcases passed (95.578 s). Every base failure is the claimed
symptom: invalid output returned exit 0, recorded success, and published canonical files.
The valid-pair, product REVISE and transport/retry-ceiling cases also pass on base.
Logs: `publication-base-final.log` and `publication-candidate-final.log` in the evidence
directory; the final fixture and initial failed expectation attempts are retained there.
Independent review and CI results are recorded with the PR.
No plateau or historical campaign recovery is inferred from these local checks.

## Historical recovery limits

This prospective repair does not change old successful claims to failed, refund launches,
reset cycles, alter provider output, or authorize recovery of the blocked Shinfutsu campaign.
The old campaign, archive, installed plugin and pinned runtime remain read-only. Historical
admission must be evaluated separately under its preserved history; no recovery run here.


## Historical review correction GNAT-R1-001

The first cause account omitted another identity check: synthesis rejects duplicate
finding_id values within one source, but shared validation accepts the same payload.
The reviewer supplied this counterexample; a local two-entry payload with identical IDs
and different titles confirmed acceptance by shared validation before this correction.
The old fixture used unique finding IDs, so its otherwise correct before/after evidence
could not detect this condition. This is the same publication-validation gap, not a new
budget, gate, or product-severity rule.

Move the existing length-versus-set uniqueness check into shared `validate`; synthesis
already calls that function. This also keeps same-family and prior-envelope validation
consistent with the existing downstream requirement. Add the duplicate-ID fixture to the
same before/after adapter matrix. Preserve the first round and all charged review history.

Final test SHA256: `6b7542bee764a22f121a7567cd63193bdee2b5e3839fa0b6bdf4f2a7c907a95f`.
The same final fixture produces base RED (exit 1, ten target failures, 87.654 s) and
candidate GREEN (exit 0, four tests / eighteen subcases, 105.986 s). The duplicate-ID
cases use empty dispositions to isolate identity uniqueness from carried-reference checks.
Both provider cases verify charged failure, canonical absence and the unchanged two-attempt
ceiling. Logs: `publication-base-final-v2.log`, `publication-candidate-final-v2.log`; exact
fixture: `test_xfamily_publication.final-v2.py`. Earlier evidence remains preserved.

## Family routing and delivery

Codex performed the original repair and offline regression. Three independent Codex
reviewers examined `aa46cb0`. Their MED duplicate-ID finding prompted the correction
above. The original [PR #313](https://github.com/hrmtz/claude-harness/pull/313)
records the subsequent Claude review of that revision. Review and CI for the rebuilt
range are tracked separately on the same PR. These checks do not authorize installation,
distribution or historical campaign recovery.
