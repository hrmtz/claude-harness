# Jev finding verification

[Adapter input and handling](../plugins/harness-magi/skills/dual-magi-review/adapters/jev-verdict.md)
apply to preflight, design and implementation review and to individual claims
in a blinded design comparison. Jev adds an optional advisory check. The
existing reviewers and mechanical gates keep their decision authority.

## Calibration on 2026-12-14

The [calibration script](../plugins/harness-magi-codex/tests/calibrate_jev.py)
contains synthetic English and Japanese examples. Each pair shares a target and
evidence. One claim describes the target correctly. The other invents a line,
reverses a condition or swaps a subject, consequence or causal link.

The initial question conflated requirements with observed behavior and flagged
13 of 24 correct controls. We clarified that the target describes actual
behavior and the evidence can describe intent. All pairs seen during prompt
development went into the fitting set. We froze the revised question and used
15 new pairs for evaluation only. Development used 102 calls and the final
calibration and evaluation used 78 calls, for a total of 180.

The threshold for `jev-1.14.0` was **0.500**. On the fitting set, search
0.500 through 1.000 in steps of 0.001, minimizing misses plus false rejections,
then misses, then the threshold. A miss means a false claim received
`SUPPORTED`. A false rejection means a correct claim received `UNSUPPORTED`.
Count `UNKNOWN` separately for each class. Transport or parsing failures
invalidate the run.

| Set | Misses / incorrect | False rejections / correct | Unknown on incorrect / correct |
|---|---:|---:|---:|
| Fitting | 0/24 | 1/24 | 0 / 0 |
| Held out | 0/15 | 0/15 | 0 / 0 |

The single false rejection was fitting pair 21. An event aged exactly seven
days met a purge rule of “seven days or older”. Jev chose `no` with `p_yes`
0.47. This small synthetic sample cannot establish accuracy on real findings.
Always recheck disputed boundaries and causal links against the source.

## Reproduce

From the checkout root, run the offline tests without an API key.

```bash
python3 plugins/harness-magi-codex/tests/test_jev_verdict.py
```

For a paid run, provide `TYPESAFE_API_KEY` through the process environment.
The command sends only the fixed controls, currently 78 calls without retries.
It prints the model, threshold, counts and exceptions as JSON. Capture it in
a new file and review the result before changing the pinned threshold. Never
tune on live review findings or on the held-out scores.

```bash
python3 plugins/harness-magi-codex/tests/calibrate_jev.py --live
```
