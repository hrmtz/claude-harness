"""The shared catalog and transcript scrubber must agree on quoted values (#351)."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


HOOKS = Path(__file__).resolve().parents[1] / "hooks"
KEY = "SERVICE_" + "SECRET"
VALUE = "Az7_" * 5
NESTED = json.dumps({"outer": [{KEY: VALUE}]})
CASES = {
    "bare": f"{KEY}={VALUE}",
    "double": f'{KEY}="{VALUE}"',
    "single": f"{KEY}='{VALUE}'",
    "spaced": f'export {KEY} = "{VALUE}"',
    "yaml": f'{KEY}: "{VALUE}"',
    "tabbed": f'{KEY}:\t"{VALUE}"',
    "json": json.dumps({KEY: VALUE}),
    "compact": json.dumps({KEY: VALUE}, separators=(",", ":")),
    "nested": NESTED,
    "embedded": json.dumps({"output": NESTED}),
}


class CredentialAssignments(unittest.TestCase):
    def test_catalog_detection_and_label_redaction(self):
        catalog = subprocess.check_output(
            ["bash", "-c", 'source "$1"; credential_shape_patterns',
             "test", HOOKS / "credential_patterns.sh"], text=True,
        )
        assignments = [re.compile(p) for p in catalog.splitlines() if "SECRET" in p]
        for name, text in {**CASES, "ordinary": json.dumps({"color": VALUE}),
                           "short": f'{KEY}="{VALUE[:15]}"'}.items():
            with self.subTest(name=name):
                self.assertEqual(any(p.search(text) for p in assignments), name in CASES)
                result = subprocess.run(
                    ["bash", "-c", '''
                        source "$1"
                        IFS= read -r line
                        credential_redact_text "$line"
                        printf '%s' "$line" | grep -qE -f <(credential_shape_patterns)
                    ''', "test", HOOKS / "credential_patterns.sh"],
                    input=text + "\n", capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 0 if name in CASES else 1)
                expected = text.replace(VALUE, "<REDACTED>") if name in CASES else text
                self.assertEqual(result.stdout, expected)

    def test_scrubs_jsonl_without_changing_surrounding_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "hooks"
            home.mkdir()
            (home.parent / "lib").symlink_to(HOOKS.parent / "lib")
            # Leave out the live reporting and rotation helpers.
            for script in ("lib.sh", "credential_patterns.sh", "credential_value_scrub.sh",
                           "credential_value_scrub.py"):
                shutil.copyfile(HOOKS / script, home / script)
            transcript = home / "sample.jsonl"
            text = "\n".join(CASES.values()) + "\n" + json.dumps({"color": VALUE})
            transcript.write_text(json.dumps({"output": text}) + "\n")
            result = subprocess.run(
                ["bash", home / "credential_value_scrub.sh"],
                input=json.dumps({"transcript_path": str(transcript), "tool_output": text}),
                env={"HOME": tmp, "PATH": os.environ["PATH"]}, text=True,
                capture_output=True, check=True,
            )
            self.assertNotIn(VALUE, result.stdout + result.stderr)
            self.assertEqual(json.loads(transcript.read_text())["output"],
                             text.replace(VALUE, "<REDACTED>", len(CASES)))


if __name__ == "__main__":
    unittest.main()
