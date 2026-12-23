#!/usr/bin/env python3
"""gh #14: credential_value_scrub must catch the JWT / Supabase sb-...-auth-token
value class that the `cut -f` JSON-cookie-export leak exposed (format-assumption
fall-through). JWT structure (two base64url 'eyJ' segments + sig) is unmistakable,
so a real token is scrubbed but an allowlisted example is left intact.
Run: python3 plugins/harness-core/tests/test_value_scrub_jwt.py"""
import unittest

if __package__:
    from .value_scrub_fixture import ValueScrubFixture
else:
    from value_scrub_fixture import ValueScrubFixture

# Synthetic fake tokens — never real. Each JWT segment >= 10 [A-Za-z0-9_=-] chars.
REAL_JWT = "eyJ" + "A" * 20 + ".eyJ" + "B" * 20 + "." + "C" * 20   # -> <REDACTED_JWT>
SB_COOKIE = "sb-abcdefgh12-auth-token"                            # -> sb-<REDACTED>-auth-token
# allowlisted: JWT-shaped but contains the 'example' placeholder token
EXAMPLE_JWT = "eyJexample" + "A" * 12 + ".eyJ" + "B" * 12 + "." + "C" * 12


class JWTScrub(ValueScrubFixture):
    def test_jwt(self):
        out = self.scrub_line(f"cookie value: {REAL_JWT}")
        self.assertNotIn(REAL_JWT, out)
        self.assertIn("<REDACTED_JWT>", out)

    def test_cookie_name(self):
        self.assertNotIn(SB_COOKIE, self.scrub_line(f'"name":"{SB_COOKIE}"'))

    def test_placeholder_beside_jwt(self):
        self.assertNotIn(REAL_JWT, self.scrub_line(f"{EXAMPLE_JWT} and also {REAL_JWT}"))

    def test_placeholder_alone(self):
        self.assertEqual(self.scrub_line(EXAMPLE_JWT), EXAMPLE_JWT + "\n")


if __name__ == "__main__":
    unittest.main()
