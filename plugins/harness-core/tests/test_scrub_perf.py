#!/usr/bin/env python3
"""
Regression tests for credential_scrub.py scan_output: the bounded, no-fail-open
scanner (#39). scan_output now (a) returns (hits, scan_complete), (b) scans large
outputs and long runs instead of hard-skipping them, and (c) stays fast via the
candidate-run prefilter + a global HMAC budget (MAX_SCAN_WINDOWS). scan_output is a
pure function, so these run with a hand-built by_length map — no salt/manifest state
on disk required.

Run: python3 plugins/harness-core/tests/test_scrub_perf.py
"""
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))
import credential_scrub as cs  # noqa: E402

SALT = bytes(32)
ALGO = "sha256-hmac"
SECRET = b"Sb9XqTokenValue001Z"


def manifest_for(secret, key="TEST_KEY"):
    return {len(secret): {cs.compute_hmac(secret, SALT, ALGO): [key]}}


class ScrubPerformance(unittest.TestCase):
    def scan(self, data, secret=SECRET, key="TEST_KEY"):
        hits, complete = cs.scan_output(data, manifest_for(secret, key), SALT, ALGO)
        self.assertTrue(any(value == secret for value, _ in hits), "known credential missed")
        return complete

    def test_standalone_secret(self):
        self.assertTrue(self.scan(b"psql failed for " + SECRET + b" here"))

    def test_sliding_window(self):
        self.scan(b"AAAA" + SECRET + b"BBBB")

    def test_large_standalone_secret(self):
        secret = b"K" * 3000
        self.scan(b"-----BEGIN-----\n" + secret + b"\n-----END-----", secret, "BIG_KEY")

    def test_giant_run_time_bound(self):
        data = b"a" * 300_000
        manifest = manifest_for(SECRET)
        start = time.perf_counter()
        hits, complete = cs.scan_output(data, manifest, SALT, ALGO)
        self.assertLess(time.perf_counter() - start, 2.0)
        self.assertFalse(hits)
        self.assertTrue(complete)

    def test_secret_inside_giant_run(self):
        self.assertTrue(self.scan(b"a" * 200_000 + SECRET + b"b" * 100_000))

    def test_secret_beyond_old_byte_limit(self):
        self.assertTrue(self.scan(b'{"log":"' + b"x" * 600_000 + b'","key":"' + SECRET + b'"}'))

    def test_many_lengths_exhaust_window_budget(self):
        many = {n: {cs.compute_hmac(b"z" * n, SALT, ALGO): [f"K{n}"]} for n in range(12, 60)}
        with mock.patch.object(cs, "MAX_SCAN_WINDOWS", 5000):
            _, complete = cs.scan_output(b"q" * 200_000, many, SALT, ALGO)
        self.assertIs(complete, False)

    def test_max_length_secret_straddles_tail_boundary(self):
        # Only the end of a maximum-length match lies inside the fallback tail.
        size = cs.MAX_CANDIDATE_RUN
        secret = b"K" * size
        length = 300_000
        start = length - size - (size - 1) + 10
        self.assertTrue(0 < start < length - size)
        data = b"a" * start + secret + b"a" * (length - start - size)
        self.assertEqual(len(data), length)
        with mock.patch.object(cs, "MAX_SCAN_WINDOWS", 100_000):
            self.assertIs(self.scan(data, secret, "BND_KEY"), False)

    def assert_deadline(self, data, manifest):
        with mock.patch.object(cs, "MAX_SCAN_SECONDS", -1.0):
            start = time.perf_counter()
            _, complete = cs.scan_output(data, manifest, SALT, ALGO)
            self.assertLess(time.perf_counter() - start, 1.0)
        self.assertIs(complete, False)

    def test_expired_deadline(self):
        self.assert_deadline(b"q" * 200_000, manifest_for(SECRET))

    def test_partial_scan_requires_manual_review(self):
        with mock.patch.dict(os.environ, {"HARNESS_CREDENTIAL_LEAK_ISSUES": "0"}), \
                mock.patch.object(cs, "LOCAL_ISSUE_REPO_FILE", Path(__file__) / "absent"):
            complete = cs.resume_context(2, scan_complete=True)
            partial = cs.resume_context(2, scan_complete=False)
        self.assertIn("No manual transcript cleanup is needed", complete)
        self.assertIn("rotate the affected credential if this was a real exposure", complete)
        self.assertNotIn("No manual steps needed", partial)
        self.assertIn("INCOMPLETE", partial)
        self.assertIn("Manual review", partial)

    def test_repeated_hits_still_honor_deadline(self):
        secret = b"RepEatEdSecret01"
        self.assert_deadline(secret * 130_000, manifest_for(secret, "REP_KEY"))


if __name__ == "__main__":
    unittest.main()
