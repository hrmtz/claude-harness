# jev-verdict

Use Jev as an optional second opinion on a single finding during synthesis.
The orchestrator owns this step. It requires explicit permission to share public
excerpts with TypeSafe and a separate API budget. Allow at most one request per
eligible finding. Skip unapproved or over-budget items as `UNKNOWN`.

## Prepare the input locally

Read the cited revision. Keep the reviewer, revision, source artifact digest and
finding ID local. Prepare one UTF-8 JSON object on stdin (128 KiB maximum).

- `claim` is one concrete assertion from the finding, up to 600 characters.
- `evidence` is a relevant observation or reference requirement, up to 800
  characters. Preserve the distinction between intended and observed behavior.
- `target` is the passage or code under review, up to 1,600 characters after selection.
- `quote` optionally locates an exact, unique citation in `target` (up to 800
  characters). For targets over 1,600 characters or 12 newlines, selection is
  mandatory and defaults to searching for `evidence` verbatim. The adapter keeps
  the matching lines with up to two lines on either side. An absent or ambiguous
  match or an oversized result yields `UNKNOWN` without a request.

Never submit a whole document, reviewer JSON, command history, private code,
credentials, personal information or unpublished patient data. Check every
field before using `--public-excerpts`. The existing `magi_scrub.py` and extra
pattern checks veto a request on a match. They cannot establish that free text
is safe to disclose. If unsure, keep the finding local.

## Invoke once per finding

Resolve `MAGI_ROOT` to the trusted `harness-magi-codex` companion plugin directory
(`plugins/harness-magi-codex` in a harness checkout). Supply `TYPESAFE_API_KEY`
only in the adapter process environment. Example using a synthetic review item

```bash
python3 "$MAGI_ROOT/scripts/jev_verdict.py" --public-excerpts <<'JSON'
{"claim":"Line 7 publishes before validation.","evidence":"Publish only after validation.","target":"7: publish()\n8: validate()"}
JSON
```

The adapter sends only `claim`, `evidence` and the selected `target` as state
with one fixed choice question and the pinned model to
[TypeSafe System One](https://api.typesafe.ai/redoc) via HTTPS POST
`https://api.typesafe.ai/v1/systemone`. It uses a 10-second socket timeout
and a 10-second overall CLI deadline on systems with `SIGALRM`. It never
follows redirects or retries. The synchronous stdout JSON has four fields

```json
{"verdict":"SUPPORTED","p_yes":0.91,"threshold":0.5,"model":"jev-1.14.0"}
```

The example score is illustrative. Keep all findings. Attach the four fields to
the matching synthesis note, outside reviewer and gate artifacts.

- `SUPPORTED` requires choice `yes` and `p_yes >= threshold`. Still check the source.
- `UNSUPPORTED` covers `no` and below-threshold `yes`. Mark **要再確認** and
  give the original finding and citation to the synthesizer for independent review.
- `UNKNOWN` means abstention. A model abstention retains `p_yes`. Missing consent,
  invalid input, a missing key, timeout, HTTP failure or unusable reply yields
  `p_yes: null`. Treat an unavailable adapter likewise. Continue normal review.

No result changes severity, counts, a veto, a disposition or a decision. Jev
cannot replace a prose-capable cross-family reviewer, count as a round or
establish plateau. Never pass it as `--external` or `--reviewer`.
