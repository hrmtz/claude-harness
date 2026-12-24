#!/usr/bin/env python3
"""Fail when a current document names something the repository does not have.

Checks relative links, repository paths in backticks, and `formation` verbs and
spawn flags. Dated records and design documents are skipped: they describe the
day they were written. The reverse direction (a verb no document names) is in
plugins/harness-formation/tests/test_docs_match_dispatch.py.

Run: python3 scripts/tests/test_docs_references.py
"""
import re
import subprocess
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
RECORDS = re.compile(
    r"(^|/)(designs?|handouts|reports|redteam|magi|evidence|releases)/.*\.md$"
    r"|^experiments/|(^|/)INCIDENT_|_PROPOSAL\.md$|_DESIGN\.md$|harness-formation/docs/spec\.md$"
    r"|harness-grok/SKILL\.md$|^prototypes/|/examples/"
)
LINK = re.compile(r"\]\(([^)\s]+)\)")
PATH = re.compile(r"`((?:docs|scripts|templates|prototypes|plugins/harness-[a-z-]+)/[\w./-]+\.\w+)`")
VERB = re.compile(r"(?:`|^\s*|\$ )formation[ \t]+(?:--operator[ \t]+)?([a-z][a-z-]+)", re.M)
SPAWN = re.compile(r"formation spawn\b((?:\\\n|[^\n`#])*)")
FLAG = re.compile(r"(?<!\S)\[?(--[a-z][a-z-]+)")
# Named because it is gone.
RETIRED = {"plugins/harness-magi-codex/install-codex-skills.sh"}


def prose(text):
    return re.sub(r"^```.*?^```", "", text, flags=re.S | re.M)


def broken_references(name, text, exists):
    """Links resolve from the document, backticked paths also from the root."""
    here = Path(name).parent
    for target in LINK.findall(prose(text)):
        path = unquote(target.split("#")[0])
        if path and not re.match(r"[a-z]+:", target) and not exists(here / path):
            yield f"{name}: link {target}"
    for path in PATH.findall(prose(text)):
        # A plugin document may name a path relative to its plugin.
        bases = [Path(), here, *here.parents]
        if path not in RETIRED and not any(exists(base / path) for base in bases):
            yield f"{name}: path {path}"


def formation_contract(code):
    verbs = set(re.findall(r"^\s*([a-z][a-z0-9-]*)\)\s+cmd_", code, re.M))
    verbs |= set(re.findall(r'exec "\$SCRIPT_DIR/formation-([a-z0-9-]+)"', code))
    spawn = code.split("\ncmd_spawn() {", 1)[1].split("\n}", 1)[0]
    flags = set(re.findall(r"(?:^\s*|\|)(--[a-z0-9-]+)(?=[|)])", spawn, re.M))
    if len(verbs) < 10 or len(flags) < 5:
        raise RuntimeError("cannot read verbs or spawn flags from bin/formation: fix this parser")
    return verbs | {"help"}, flags


def unknown_commands(name, text, verbs, flags):
    for verb in VERB.findall(text):
        if verb not in verbs:
            yield f"{name}: formation {verb}"
    for arguments in SPAWN.findall(text):
        for flag in FLAG.findall(arguments):
            if flag not in flags:
                yield f"{name}: formation spawn {flag}"


class DocsReferences(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        names = subprocess.check_output(["git", "-C", str(ROOT), "ls-files", "*.md"], text=True).split("\n")
        cls.docs = {n: (ROOT / n).read_text(encoding="utf-8") for n in names if n and not RECORDS.search(n)}
        cls.verbs, cls.flags = formation_contract(
            (ROOT / "plugins/harness-formation/bin/formation").read_text(encoding="utf-8"))

    def test_links_and_paths_exist(self):
        self.assertIn("README.md", self.docs)
        found = [b for n, t in self.docs.items() for b in broken_references(n, t, lambda p: (ROOT / p).exists())]
        self.assertEqual(found, [])

    def test_formation_commands_exist(self):
        found = [b for n, t in self.docs.items() for b in unknown_commands(n, t, self.verbs, self.flags)]
        self.assertEqual(found, [])

    def test_the_checks_find_planted_errors(self):
        text = "[a](gone.md) `scripts/gone.py` `formation stop x`\nformation spawn --briefing x.md y\n"
        self.assertEqual(len(list(broken_references("docs/x.md", text, lambda p: False))), 2)
        self.assertEqual(list(unknown_commands("d", text, self.verbs, self.flags)),
                         ["d: formation stop", "d: formation spawn --briefing"])
        good = "[a](https://x.y) [b](#c) `formation spawn --cli codex b.md w`"
        self.assertEqual(list(broken_references("d.md", good, lambda p: False)), [])
        self.assertEqual(list(unknown_commands("d", good, self.verbs, self.flags)), [])


if __name__ == "__main__":
    unittest.main()
