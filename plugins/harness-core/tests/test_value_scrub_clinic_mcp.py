#!/usr/bin/env python3
"""gh #99: the clinic MCP token class must be scrubbed by the value-prefix
catalog, because it is the only layer that can see it — its sops file is a
nested mapping, so the HMAC manifest has no entry (nested values never reach
the environment the builder reads) and the Part 2 keyword rule matches
uppercase KEY=VALUE while that file's keys are lowercase with ':' separators.

The negative case is the point of this test as much as the positive one. The
same prefix is a real identifier in the vendored Parade touchscreen drivers
(CMCP = a capacitance test feature), so a house-style 'cmcp_[A-Za-z0-9_-]{20,}'
pattern would redact driver source out of a transcript. Requiring an uppercase
letter separates tokens (base64url, mixed case) from identifiers (strictly
lowercase_with_underscores).

Run: python3 plugins/harness-core/tests/test_value_scrub_clinic_mcp.py"""
import unittest

if __package__:
    from .value_scrub_fixture import ValueScrubFixture
else:
    from value_scrub_fixture import ValueScrubFixture

# Synthetic, assembled from character classes — never a real value. Real tokens
# are base64url and may contain '_' in the body, which an earlier attempt at
# this pattern wrongly excluded and thereby failed to find one of two live
# values (gh #155).
TOKEN_PLAIN = "cmcp_" + "a" * 6 + "X" + "b" * 20
TOKEN_WITH_UNDERSCORE = "cmcp_" + "a" * 6 + "Y" + "b" * 8 + "_" + "c" * 12

# The uppercase letter may land anywhere in a base64url body, including its tail.
# The original single pattern required >=10 body characters AFTER the uppercase,
# so a token whose sole uppercase sat in its last 10 characters was not redacted
# at all. These pin the tail: sole uppercase 9 characters from the end, and as
# the very last character.
TOKEN_UPPER_NEAR_END = "cmcp_" + "a" * 15 + "Q" + "b" * 9
TOKEN_UPPER_LAST = "cmcp_" + "a" * 25 + "Q"

# Real identifiers copied from the vendored driver. Must survive untouched.
IDENTIFIERS = [
    "cmcp_check_config_fw_match",
    "cmcp_get_case_info_from_threshold_file",
    "cmcp_get_configuration_info",
]


class ClinicMCP(ValueScrubFixture):
    def test_token_variants(self):
        variants = (TOKEN_PLAIN, TOKEN_WITH_UNDERSCORE, TOKEN_UPPER_NEAR_END, TOKEN_UPPER_LAST)
        for index, token in enumerate(variants):
            with self.subTest(variant=index):
                out = self.scrub_line(f"token is {token} here")
                self.assertNotIn(token, out)
                self.assertIn("cmcp_<REDACTED>", out)

    def test_both_tokens_on_one_line(self):
        out = self.scrub_line(f"both {TOKEN_PLAIN} and {TOKEN_WITH_UNDERSCORE} appear")
        self.assertNotIn(TOKEN_PLAIN, out)
        self.assertNotIn(TOKEN_WITH_UNDERSCORE, out)

    def test_driver_identifiers_survive(self):
        src = f"static int {IDENTIFIERS[0]}(void) {{ return {IDENTIFIERS[1]}(); }}"
        self.assertEqual(self.scrub_line(src), src + "\n")
        out = self.scrub_line(f"{IDENTIFIERS[2]} next to {TOKEN_PLAIN}")
        self.assertIn(IDENTIFIERS[2], out)
        self.assertNotIn(TOKEN_PLAIN, out)


if __name__ == "__main__":
    unittest.main()
