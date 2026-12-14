#!/usr/bin/env python3
"""Offline contract tests for the optional per-finding verifier."""

import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import jev_verdict as jev
import calibrate_jev as calibration


KEY = "synthetic-test-value"
FINDING = {
    "claim": "The queue drops a fourth job.",
    "evidence": "At capacity a new job is dropped.",
    "target": "Capacity is three jobs. At capacity a new job is dropped.",
}


class VerdictTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"TYPESAFE_API_KEY": KEY}, clear=True))
        self.https = self.enterContext(patch.object(jev, "HTTPSConnection"))
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.answer("yes", 0.98, 0.01, 0.01)

    def answer(self, choice, yes, no, unknown, model=jev.MODEL):
        self.response.read.return_value = json.dumps({
            "model": model,
            "answers": {"supported": {
                "type": "choice", "choice": choice,
                "probabilities": {"yes": yes, "no": no, "unknown": unknown},
            }},
        }).encode()

    def invoke(self, finding=FINDING, *, approved=True):
        data = finding if isinstance(finding, bytes) else json.dumps(finding).encode()
        argv = ["jev-verdict"] + (["--public-excerpts"] if approved else [])
        with (
            patch.object(sys, "argv", argv),
            patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data))),
            patch.object(sys, "stdout", io.StringIO()) as out,
            patch.object(sys, "stderr", io.StringIO()) as err,
        ):
            jev.main()
        self.assertEqual(err.getvalue(), "")
        self.assertNotIn(KEY, out.getvalue())
        result = json.loads(out.getvalue())
        self.assertEqual(set(result), {"verdict", "p_yes", "threshold", "model"})
        self.assertEqual(result["model"], "jev-1.14.0")
        self.assertEqual(result["threshold"], jev.THRESHOLD)
        return result["verdict"], result["p_yes"]

    def test_request_sends_only_one_finding_and_one_choice_question(self):
        self.assertEqual(self.invoke(), ("SUPPORTED", 0.98))
        self.https.assert_called_once_with("api.typesafe.ai", timeout=10)
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/v1/systemone"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + KEY)
        self.assertNotIn(KEY.encode(), kwargs["body"])
        body = json.loads(kwargs["body"])
        self.assertEqual(body["state"], FINDING)
        self.assertEqual(body["model"], jev.MODEL)
        self.assertEqual(list(body["questions"]), ["supported"])
        question = body["questions"]["supported"]
        self.assertEqual(question["type"], "choice")
        self.assertEqual(set(question["criteria"]), {"yes", "no", "unknown"})
        self.conn.close.assert_called_once()

    def test_verdict_obeys_abstention_and_threshold(self):
        self.answer("no", 0.12, 0.80, 0.08)
        self.assertEqual(self.invoke(), ("UNSUPPORTED", 0.12))
        self.answer("unknown", 0.12, 0.08, 0.80)
        self.assertEqual(self.invoke(), ("UNKNOWN", 0.12))
        self.assertEqual(jev.classify("yes", 0.55, 0.55), "SUPPORTED")
        self.assertEqual(jev.classify("yes", 0.54, 0.55), "UNSUPPORTED")

    def test_long_target_uses_only_unique_quote_and_neighboring_lines(self):
        quote = "Capacity is three jobs."
        target = "\n".join(["not for upload"] * 300 + ["1", "2", quote, "3", "4", "far"])
        self.assertEqual(self.invoke(dict(FINDING, target=target, quote=quote))[0], "SUPPORTED")
        state = json.loads(self.conn.request.call_args.kwargs["body"])["state"]
        self.assertEqual(state, dict(FINDING, target="1\n2\n" + quote + "\n3\n4"))
        self.assertEqual(self.invoke(dict(FINDING, target=target, evidence=quote))[0], "SUPPORTED")
        self.assertEqual(json.loads(self.conn.request.call_args.kwargs["body"])["state"]["target"],
                         state["target"])
        self.conn.request.reset_mock()
        for bad in ({"target": target}, {"target": target, "quote": "not for upload"},
                    {"quote": ""}, {"quote": "absent"}, {"target": "x" * 5000, "quote": "x"}):
            with self.subTest(bad=list(bad)):
                self.assertEqual(self.invoke(dict(FINDING, **bad)), ("UNKNOWN", None))
        self.conn.request.assert_not_called()

    def test_no_consent_or_missing_key_never_connects(self):
        self.assertEqual(self.invoke(approved=False), ("UNKNOWN", None))
        del os.environ["TYPESAFE_API_KEY"]
        self.assertEqual(self.invoke(), ("UNKNOWN", None))
        self.https.assert_not_called()

    def test_sensitive_or_invalid_input_never_connects(self):
        for field in FINDING:
            for value in (KEY, "ghp_" + "x" * 30, '{"password": "hidden"}',
                          "test@example.invalid", "patient chart", "患者番号", "«REDACTED»",
                          "+1 202 555 0123", "patient_id: somebody", "氏名：テスト"):
                with self.subTest(field=field, value=value):
                    self.assertEqual(self.invoke(dict(FINDING, **{field: value})), ("UNKNOWN", None))
        for invalid in ([], {}, b"not JSON", b'{"claim":0,"claim":1}', b"\xff",
                        b" " * 150000 + json.dumps(FINDING).encode(),
                        dict(FINDING, target=" "), dict(FINDING, claim=9),
                        dict(FINDING, evidence="a" * 801), dict(FINDING, claim="a" * 601),
                        dict(FINDING, reviewer="unrequested")):
            self.assertEqual(self.invoke(invalid), ("UNKNOWN", None))
        self.https.assert_not_called()

    def test_cropping_must_not_hide_a_private_key_boundary(self):
        target = "\n".join(["-----BEGIN PRIVATE KEY-----", "a", "b", "c", "d", "e", "f",
                            "-----END PRIVATE KEY-----"])
        self.assertEqual(self.invoke(dict(FINDING, target=target, quote="d")), ("UNKNOWN", None))
        self.https.assert_not_called()

    def test_oversized_neighbor_does_not_hide_a_short_citation(self):
        target = "long " * 400 + "\nfirst\ncited\nlast"
        self.assertEqual(self.invoke(dict(FINDING, target=target, quote="cited"))[0], "SUPPORTED")
        state = json.loads(self.conn.request.call_args.kwargs["body"])["state"]
        self.assertEqual(state["target"], "first\ncited\nlast")

    def test_http_errors_redirects_and_timeouts_never_echo_details_or_retry(self):
        self.response.read.return_value = KEY.encode()
        for status in (401, 307, 429, 500):
            self.response.status = status
            self.assertEqual(self.invoke(), ("UNKNOWN", None))
        self.response.read.assert_not_called()
        for error in (TimeoutError(KEY), OSError(KEY)):
            self.conn.request.side_effect = error
            self.assertEqual(self.invoke(), ("UNKNOWN", None))
        self.assertEqual(self.conn.request.call_count, 6)
        self.assertEqual(self.conn.close.call_count, 6)

    def test_malformed_or_mismatched_response_cannot_support_a_finding(self):
        valid = self.response.read.return_value
        for raw in (KEY.encode(), b"{}", b"[]", b"null", valid + b" " * 16384,
                    valid.replace(b'"choice":', b'"choice": "no", "choice":')):
            self.response.read.return_value = raw
            self.assertEqual(self.invoke(), ("UNKNOWN", None))
        for args in (("bad", 1, 0, 0), ("no", 1, 0, 0), ("yes", True, 0, 0),
                     ("yes", 1.1, -0.1, 0), ("yes", float("nan"), 0, 0),
                     ("yes", 0.8, 0.8, 0.8), ("yes", 1, 0, 0, KEY)):
            self.answer(*args)
            self.assertEqual(self.invoke(), ("UNKNOWN", None))


class IntegrationTest(unittest.TestCase):
    @unittest.skipUnless(hasattr(jev.signal, "SIGALRM"), "requires SIGALRM")
    def test_deadline_disarmed_before_emitting_timeout_result(self):
        events = []
        with (
            patch.dict(os.environ, {"TYPESAFE_API_KEY": KEY}, clear=True),
            patch.object(sys, "argv", ["jev-verdict", "--public-excerpts"]),
            patch.object(sys, "stdin") as stdin,
            patch.object(jev.signal, "signal"),
            patch.object(jev.signal, "alarm", side_effect=events.append),
            patch("builtins.print", side_effect=events.append),
        ):
            stdin.buffer.read.side_effect = TimeoutError(KEY)
            runpy.run_path(str(SCRIPTS / "jev_verdict.py"), run_name="__main__")
        self.assertEqual(events[:2], [jev.TIMEOUT_S, 0])
        self.assertEqual(len(events), 3)
        self.assertEqual(json.loads(events[2])["verdict"], "UNKNOWN")

    def test_keyless_cli_returns_a_single_advisory_without_writing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, "-B", SCRIPTS / "jev_verdict.py", "--public-excerpts"],
                input=json.dumps(FINDING), cwd=tmp, env={}, capture_output=True, text=True,
                timeout=5, check=True,
            )
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {
            "verdict": "UNKNOWN", "p_yes": None, "threshold": jev.THRESHOLD, "model": jev.MODEL,
        })

    def test_jev_is_ineligible_for_a_cross_family_round_or_plateau(self):
        # Both checks exit 64. A valid reviewer reaches the missing-document check.
        for reviewer in ("jev-verdict", "claude", "grok"):
            for script, args in (
                ("magi_xfamily.sh", ["--reviewer", reviewer, "doc", "1", "-", "out"]),
                ("magi_plateau_gate.sh", ["doc", "out", "--reviewer-family", reviewer]),
            ):
                with self.subTest(script=script, reviewer=reviewer), tempfile.TemporaryDirectory() as tmp:
                    result = subprocess.run(
                        ["/bin/bash", SCRIPTS / script, *args], cwd=tmp, timeout=5,
                        capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(result.returncode, 64)
                    self.assertEqual("usage:" in result.stderr, reviewer == "jev-verdict")
                    if reviewer != "jev-verdict":
                        self.assertIn("doc not found: doc", result.stderr)
                    self.assertEqual(list(Path(tmp).iterdir()), [])


class CalibrationTest(unittest.TestCase):
    def test_no_threshold_for_an_entirely_unknown_class(self):
        with self.assertRaises(ValueError):
            calibration.select_threshold([(True, "yes", 0.95), (False, "unknown", 0.12)])

    def test_calibration_selects_only_on_fit_and_counts_abstentions_separately(self):
        self.assertTrue(set(calibration.FIT).isdisjoint(calibration.HOLDOUT))
        fit = [("yes", 0.9), ("yes", 0.7)] * len(calibration.FIT)
        holdout = [("unknown", 0.2), ("yes", 0.8)] * len(calibration.HOLDOUT)
        with (
            patch.object(sys, "argv", ["calibrate_jev.py", "--live"]),
            patch.object(jev, "score", side_effect=fit + holdout) as score,
            patch.object(sys, "stdout", io.StringIO()) as out,
        ):
            calibration.main()
        result = json.loads(out.getvalue())
        self.assertEqual(result["threshold"], 0.701)
        self.assertEqual(result["calls"], score.call_count)
        self.assertLessEqual(score.call_count, 200)
        self.assertEqual(result["fit"]["missed"], 0)
        self.assertEqual(result["holdout"]["missed"], len(calibration.HOLDOUT))
        self.assertEqual(result["holdout"]["unknown_positive"], len(calibration.HOLDOUT))
        self.assertEqual(result["holdout"]["false_rejects"], 0)
        for call in score.call_args_list:
            self.assertEqual(jev.excerpts(call.args[0], KEY), call.args[0])

    def test_incomplete_or_over_budget_run_cannot_produce_a_threshold(self):
        with (
            patch.object(sys, "argv", ["calibrate_jev.py", "--live"]),
            patch.object(jev, "score", return_value=None) as score,
            patch.object(sys, "stdout", io.StringIO()) as out,
        ):
            with patch.object(calibration, "FIT", calibration.FIT * 100), self.assertRaises(SystemExit):
                calibration.main()
            score.assert_not_called()
            with self.assertRaises(SystemExit):
                calibration.main()
            score.assert_called_once()
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
