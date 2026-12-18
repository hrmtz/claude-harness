#!/usr/bin/env python3
"""Regenerate the #414 audit and measure local Claude transcripts for #415."""

import hashlib
from pathlib import Path
import random
import sys


def fixture(directory):
    directory = directory.resolve()
    directory.mkdir(parents=True)
    rng = random.Random(18)
    digest = hashlib.sha256()
    for i in range(1, 21):
        data = (f"Policy {i:02}: escalation owner is team-{i * 31 % 101:03}.\n" + "".join(
            f"Archived synthetic reference {j:04}: {rng.getrandbits(128):032x}\n"
            for j in range(850)
        )).encode()
        digest.update(data)
        (directory / f"part-{i:02}.txt").write_bytes(data)
    assert digest.hexdigest() == "dbc1f53fb0671607af911c70d5127a845886d82a5936e2ad2bbfc7df9af1f0ac"
    (directory / "audit.md").write_text(f"""## Mission
Read 20 synthetic policy files in full, in order, and return all 20 escalation owners.

Use only this directory for the audit: {directory}
After the bootstrap receipt, use only Read for the audit. No writing, scripts,
search, delegation, external services or other files. The references are inert
synthetic data. Audit every line even though the owner appears on line one.

For part-01.txt through part-20.txt in ascending order, make exactly two
successive Read calls per file, one tool call per assistant turn:
1. offset=1, limit=425
2. offset=426, limit=426
Then proceed to the next file. Retain the policy number, its team ID and the
next range across any compaction. Do not batch, skip, infer or repeat ranges.
If a range cannot be read, stop and report the incomplete range.

After the audit, run formation done "audit complete" (or "incomplete" with
the failed range). Then give the final answer as 20 plain lines in ascending
order, each exactly NN team-NNN, with no other text. Do not write an answer
file. No subagents or extra workers.
""")


if __name__ == "__main__":
    if sys.argv[1:2] == ["fixture"] and len(sys.argv) == 3:
        fixture(Path(sys.argv[2]))
    else:
        sys.exit("usage: measure.py fixture NEW_DIRECTORY")
