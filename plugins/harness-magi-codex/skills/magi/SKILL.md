---
name: magi
description: Run a one-shot, three-perspective pre-flight before a high-cost, long-running, irreversible, or new-layer change. Launch independent MELCHIOR, BALTHASAR, and CASPAR reviewers concurrently, bind their structured artifacts to one exact brief, and use the deterministic gate to emit PROCEED, PIVOT, or ABORT. Never use this as a multi-round review or shipping authority.
---

# Magi one-shot pre-flight

Resolve the installed `harness-magi-codex` plugin root with
`scripts/resolve-root.sh`; it supports native/symlink installs and the legacy
`--copy` ownership marker. Never assume the user's project root contains it.

Before investigating or editing to address a review finding, apply the
[Cause-first repair contract](../dual-magi-review/SKILL.md#cause-first-repair-contract).
It preserves the existing mutation authority, review budget, and one-shot preflight limits.

## Protocol

1. Write a brief of at most 200 lines covering the change, driver, resource
   envelope, reversibility, and collision risks.
2. Read [review-contract.md](references/review-contract.md).
3. Use the bundled runner to launch MELCHIOR, BALTHASAR, and CASPAR
   concurrently as isolated processes:
   - MELCHIOR: architecture, silent failures, hidden per-unit costs.
   - BALTHASAR: recovery, monitoring, resource peaks, concurrent operations.
   - CASPAR: alternatives, ROI, scope cuts, pre-commit cut lines.
4. Run:

   ```bash
   MAGI_ROOT="$(scripts/resolve-root.sh)" || exit 2
   "$MAGI_ROOT/scripts/magi_preflight_codex.sh" \
     /absolute/path/to/brief.md /absolute/path/to/output-directory
   ```

   The runner starts all three providers before collecting output. It uses
   a per-reviewer sandbox (`bubblewrap` mount/PID namespace on Linux, Seatbelt
   `sandbox-exec` on macOS) to hide sibling staged files,
   publishes three scrubbed artifacts, commits `preflight-run.json` last, and
   invokes the deterministic evaluator, which reconstructs each prompt digest.
5. Follow the emitted `PROCEED`, `PIVOT`, or `ABORT`. Preserve every
   `QUESTION` in `questions`; do not silently convert it into consensus.
6. If explicitly requested, apply [`jev-verdict`](../dual-magi-review/SKILL.md#finding-verification)
   after a valid decision. For each reviewer finding use a factual claim from
   `summary`, an excerpt of `rationale` and the verified brief lines cited in
   `evidence`. Send only public, scrubbed excerpts to TypeSafe. Mark
   `UNSUPPORTED` **要再確認** in separate notes keyed by reviewer and finding ID.
   Jev cannot change a question, veto or decision or count as another reviewer.

## Hard boundaries

- Exactly one reviewer round is permitted. A `PIVOT` narrows the implementation
  plan; it does not launch another Magi round.
- A grounded minority `CRITICAL`, security, data-loss, or irreversibility
  finding is a veto. Majority prose cannot erase it.
- The evaluator is report-only. `authorizes_shipping` is always `false`.
- Magi never invokes the Dual-Magi G1-G9 gate and never creates a plateau
  marker.
- The output directory is single-use. Exit `5` means canonical output already
  exists; retry with a fresh empty directory. Exit `3` means another run owns
  the directory lock; retry after that run finishes.
- `MAGI_PREFLIGHT_TIMEOUT_S` is an integer in `1..900` (default `900`) and
  applies to each reviewer process.
- Exit `0` means a complete deterministic decision. Exit `1` means a missing
  dependency or provider/runtime failure before a usable envelope exists.
  Exit `2` means unsafe or incomplete design input/evidence. Invalid brief
  input can fail before an envelope exists; when the evaluator receives unsafe
  evidence it emits report-only `ABORT` with reason
  `UNSAFE_OR_INCOMPLETE_DESIGN_INPUT`. Exit `64` means usage error. Signals are
  preserved as `130` (INT) and `143` (TERM).
