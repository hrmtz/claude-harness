#!/usr/bin/env python3
"""gh #50: credential_value_scrub must catch Cloudflare API tokens."""
import unittest

if __package__:
    from .value_scrub_fixture import ValueScrubFixture
else:
    from value_scrub_fixture import ValueScrubFixture


TOKEN = "cfat_" + "A1b2" * 6
PLACEHOLDER = "cfat_example" + "A1b2" * 4


class CloudflareScrub(ValueScrubFixture):
    def test_api_token(self):
        output = self.scrub_line(f"Cloudflare API token: {TOKEN}")
        self.assertNotIn(TOKEN, output)
        self.assertIn("cfat_<REDACTED>", output)

    def test_placeholder_alone(self):
        self.assertEqual(self.scrub_line(PLACEHOLDER), PLACEHOLDER + "\n")


if __name__ == "__main__":
    unittest.main()
