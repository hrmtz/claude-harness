#!/usr/bin/env python3
"""Check Formation subcommands, spawn options and native compaction settings.

This is the deterministic half of the anti-doc-drift design (docs/designs/
ANTI_DOC_DRIFT.md) — it checks a PUBLIC CONTRACT (the CLI dispatch table), not
thin docs. It exists because the 2026-07-08 audit found SKILL.md had drifted from
the bin (a flag default, a placement default). A verb the code dispatches but no
doc names is a contradiction a machine can catch.

Discipline (from the dual-magi review that produced this):
- Parse the dispatch as `<verb>) cmd_<normalized_verb>`, so a mismatched
  `spawn) cmd_wrong` is not silently accepted. Hyphens normalize to underscores.
- If the dispatch cannot be parsed at all (a bin refactor to another shape), RAISE
  — that is checker-blindness, and must NOT be reported as doc-drift.
- "Documented" = the verb appears in SKILL.md as `formation <verb>` (word-boundary)
  or as a backticked/space-bounded token, so a doc *style* change doesn't false-fail.

Run: python3 plugins/harness-formation/tests/test_docs_match_dispatch.py
Exit 0 = all dispatched verbs documented · 1 = drift · raises = checker cannot see
the dispatch (fix the parser, do not treat as drift).
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(HERE, "..", "bin", "formation")
SKILL = os.path.join(HERE, "..", "skills", "formation", "SKILL.md")


def dispatched_verbs(bin_text: str) -> set[str]:
    """Verbs from the dispatch table, validating their normalized handler."""
    pairs = re.findall(
        r"^\s*([a-z][a-z0-9_-]*)\)\s+cmd_([a-z][a-z0-9_]*)\b",
        bin_text,
        re.M,
    )
    mismatched = [(verb, handler) for verb, handler in pairs
                  if handler != verb.replace("-", "_")]
    if mismatched:
        raise RuntimeError(f"dispatch verb/handler mismatch: {mismatched}")
    return {verb for verb, _ in pairs}


def is_documented(verb: str, skill_text: str) -> bool:
    # imperative usage `formation <verb>`, or the verb as a standalone/backticked token
    if re.search(rf"\bformation {re.escape(verb)}\b", skill_text):
        return True
    if re.search(rf"`{re.escape(verb)}`", skill_text):
        return True
    return False


def main() -> int:
    with open(BIN, encoding="utf-8") as fh:
        bin_text = fh.read()
    with open(SKILL, encoding="utf-8") as fh:
        skill_text = fh.read()

    verbs = dispatched_verbs(bin_text)
    if not verbs:
        # Checker-blindness, not doc-drift: the dispatch shape changed. Fail loudly
        # so someone fixes the parser rather than silently passing or false-flagging.
        raise RuntimeError(
            "no `<verb>) cmd_<normalized_verb>` dispatch found in bin/formation — the parser "
            "can no longer see the dispatch table. Fix this test's regex; do NOT "
            "treat this as documentation drift."
        )

    # Early execs bypass the case statement to avoid initializing local state.
    verbs.update(re.findall(r'^\s*exec "\$SCRIPT_DIR/formation-([a-z0-9_-]+)" "\$@"$',
                            bin_text, re.M))
    undocumented = sorted(v for v in verbs if not is_documented(v, skill_text))
    if undocumented:
        print(f"DRIFT: bin/formation dispatches {sorted(verbs)}; "
              f"SKILL.md does not document {undocumented}")
        return 1
    spawn = bin_text.split("\ncmd_spawn() {", 1)[1].split("\n}", 1)[0]
    options = set(re.findall(r"^\s*(--[a-z0-9-]+)[|)]", spawn, re.M))
    if not options:
        raise RuntimeError("no spawn options found in cmd_spawn — check the parser")
    settings = set(re.findall(r"\b(\w+_(?:COMPACT|compact)_\w+)=", spawn))
    defaults = set(re.findall(r"\bcompact_window=(\d+)\b", spawn))
    if len(settings) < 4 or len(defaults) != 2:
        raise RuntimeError("cannot find native compaction settings and defaults in cmd_spawn")
    help_text = bin_text.split("cat <<'USAGE'", 1)[1].split("\nUSAGE", 1)[0]
    for name, doc in (("formation help", help_text), ("SKILL.md", skill_text)):
        missing = sorted((options | settings | defaults) - set(re.findall(r"--[a-z0-9-]+|\w+", doc)))
        if missing:
            print(f"DRIFT: {name} does not document spawn options or settings {missing}")
            return 1
    print(f"OK: all {len(verbs)} dispatched verbs documented in SKILL.md "
          f"({', '.join(sorted(verbs))}), {len(options)} spawn options in help and SKILL.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
