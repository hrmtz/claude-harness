"""Write initial.py: today's PATTERNS as a Python list inside one EVOLVE-BLOCK.

ShinkaEvolve cannot evolve bash (PROBE.md), so the bash array is expanded
(WORD_START, DB_SCHEME, PEM fragments inlined) into literal strings via repr().
controls.py proves the two forms score identically.
"""
from pathlib import Path

import catalog_eval as ce

HEADER = '''# Credential-shape catalog for transcript redaction (claude-harness #387).
# Each entry is 'ERE|replacement', split at the LAST '|'. The ERE is POSIX
# extended regex as run by `grep -E` and `sed -E` (GNU and BSD/macOS): no \\w \\s
# \\d \\b; use [[:space:]] etc. '~' is reserved (sed delimiter). The replacement
# may use \\1 back-references and must keep a <REDACTED...> marker.
# Missing a credential leaks a secret (hard fail). Matching ordinary text is a
# false positive (scored). Shorter catalogs score slightly better.
# PATTERNS is read with ast.literal_eval: string literals only, no code.
'''


def render(entries: list[str]) -> str:
    body = "".join(f"    {e!r},\n" for e in entries)
    return HEADER + "# EVOLVE-BLOCK-START\nPATTERNS = [\n" + body + "]\n# EVOLVE-BLOCK-END\n"


if __name__ == "__main__":
    entries, _ = ce.export_catalog()
    (ce.HERE / "initial.py").write_text(render(entries))
    print(f"initial.py: {len(entries)} entries")
