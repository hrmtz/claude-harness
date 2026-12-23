#!/usr/bin/env python3
"""gh #13: credential_value_scrub allowlist must not be poisoned — a REAL secret
co-occurring with a placeholder must still be scrubbed from the jsonl.
Run: python3 plugins/harness-core/tests/test_value_scrub_poisoning.py"""
import unittest

if __package__:
    from .value_scrub_fixture import ValueScrubFixture
else:
    from value_scrub_fixture import ValueScrubFixture

# real secret built so it is never a literal in this file's "secret" sense beyond test data
REAL = "ghp_" + "a" * 36                      # matches ghp_[a-zA-Z0-9]{30,}, not allowlisted
PLACEHOLDER = "ghp_" + "changeme" * 4 + "xx"  # matches pattern AND allowlist ('changeme')
REAL_KW = "MY_SECRET_KEY=" + "Z" * 24         # keyword=value, real
PH_KW = "DEMO_SECRET_KEY=changeme_placeholder_value"  # keyword=value, placeholder


class AllowlistPoisoning(ValueScrubFixture):
    def test_placeholder_before_provider_token(self):
        self.assertNotIn(REAL, self.scrub_line(f"{PLACEHOLDER} and also {REAL}"))

    def test_placeholder_before_assignment(self):
        out = self.scrub_line(f"{PH_KW} then {REAL_KW}")
        self.assertNotIn(REAL_KW.split("=")[1], out)

    def test_placeholder_alone(self):
        self.assertEqual(self.scrub_line(PLACEHOLDER), PLACEHOLDER + "\n")


if __name__ == "__main__":
    unittest.main()
