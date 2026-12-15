#!/usr/bin/env python3
"""Unit coverage for content-free fan-out failure classifications."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from magi_classify_failure import classify  # noqa: E402
from magi_scrub import REDACTED, scrub_text_with_count  # noqa: E402
from magi_validate_findings import artifact_id  # noqa: E402


class FailureClassificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.doc = self.base / "design.md"
        self.doc.write_text("design\n")
        self.output = self.base / "safe.json"
        self.log = self.base / "safe.log"
        self.log.write_text("scrubbed log\n")
        self.meta = self.base / "scrub-meta.json"
        self.schema = ROOT / "schemas" / "finding.schema.json"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write_meta(self, *, parsed: bool, input_bytes: int = 10) -> None:
        self.meta.write_text(
            json.dumps(
                {
                    "input_bytes": input_bytes,
                    "output_bytes": self.output.stat().st_size if self.output.exists() else 0,
                    "parsed_json": parsed,
                    "redactions": 0,
                }
            )
        )

    def valid_payload(self) -> dict[str, object]:
        return {
            "reviewer": "MELCHIOR",
            "round": 1,
            "artifact_id": artifact_id(self.doc),
            "artifact_sha": hashlib.sha256(self.doc.read_bytes()).hexdigest(),
            "verdict": "GO",
            "schema_grounding_verdict": "PASS",
            "verify_commands_executed": ["rg invariant design.md"],
            "source_artifacts": [],
            "dispositions": [],
            "findings": [],
        }

    def result(self, *, provider_exit: int = 0, scrub_exit: int = 0) -> dict[str, object]:
        return classify(
            output=self.output,
            log=self.log,
            scrub_meta=self.meta,
            provider_exit=provider_exit,
            scrub_exit=scrub_exit,
            status_valid=True,
            schema_path=self.schema,
            doc=self.doc,
            reviewer="MELCHIOR",
            round_number=1,
            expected_artifact_id=artifact_id(self.doc),
            expected_artifact_sha=hashlib.sha256(self.doc.read_bytes()).hexdigest(),
        )

    def test_provider_exit_precedes_payload_checks(self) -> None:
        self.write_meta(parsed=False)
        self.assertEqual(self.result(provider_exit=70)["classification"], "provider-exit")

    def test_provider_schema_startup_rejection_requires_zero_output_and_signature(self) -> None:
        self.output.write_text("")
        self.log.write_text(
            "invalid_json_schema: In context=('properties', 'findings', 'items'), "
            "'allOf' is not permitted.\n"
        )
        self.write_meta(parsed=False, input_bytes=0)
        self.assertEqual(
            self.result(provider_exit=1)["classification"],
            "provider-schema-startup-rejection",
        )

        self.output.write_text("{}")
        self.write_meta(parsed=False, input_bytes=2)
        self.assertEqual(self.result(provider_exit=1)["classification"], "provider-exit")

    def test_arbitrary_provider_failure_is_not_startup_recoverable(self) -> None:
        self.output.write_text("")
        self.log.write_text("connection reset before response\n")
        self.write_meta(parsed=False, input_bytes=0)
        self.assertEqual(self.result(provider_exit=1)["classification"], "provider-exit")

    def test_codex_jsonl_schema_errors_are_diagnostic_only(self) -> None:
        self.output.write_text("")
        self.write_meta(parsed=False, input_bytes=0)
        message = json.dumps({"error": {
            "code": "invalid_json_schema", "message": "private provider detail"
        }})
        for event in (
            {"type": "error", "message": message},
            {"type": "turn.failed", "error": {"message": message}},
            {"type": "error", "message": "invalid_json_schema: private provider detail"},
            {"type": "turn.failed", "error": {"code": "invalid_json_schema"}},
        ):
            with self.subTest(event=event):
                self.log.write_text(json.dumps(event) + "\n")
                result = self.result(provider_exit=1)
                self.assertEqual(result["classification"], "provider-invalid-json-schema")
                self.assertNotIn("private provider detail", json.dumps(result))
                self.assertEqual(self.result(provider_exit=124)["classification"], "provider-timeout")

    def test_schema_text_in_other_messages_is_not_a_provider_error_code(self) -> None:
        self.output.write_text("")
        self.write_meta(parsed=False, input_bytes=0)
        for event in (
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "invalid_json_schema"},
            },
            {"type": "error", "message": "document mentions invalid_json_schema"},
            {"type": "error", "code": "other", "message": "invalid_json_schema"},
            {"type": "error", "message": '{"error":{"code":"other","message":"invalid_json_schema"}}'},
            {"type": "turn.failed", "error": "invalid_json_schema"},
            {"type": "error", "message": "{"},
        ):
            with self.subTest(event=event):
                self.log.write_text(json.dumps(event) + "\n")
                self.assertEqual(self.result(provider_exit=1)["classification"], "provider-exit")

    def test_oversize_log_cannot_classify_or_authorize_recovery(self) -> None:
        self.output.write_text("")
        self.write_meta(parsed=False, input_bytes=0)
        event = '{"type":"error","code":"invalid_json_schema"}\n'
        self.log.write_text(event.ljust(65536))
        self.assertEqual(self.result(provider_exit=1)["classification"], "provider-invalid-json-schema")
        self.log.write_text(event.ljust(65537))
        result = self.result(provider_exit=1)
        self.assertEqual(result["classification"], "provider-exit")
        self.assertIs(result["turn_observed"], True)

    def test_model_jsonl_event_blocks_startup_recovery(self) -> None:
        self.output.write_text("")
        self.log.write_text(
            '{"type":"item.completed","item":{"type":"agent_message",'
            '"text":"invalid_json_schema: allOf is not permitted"}}\n'
            "invalid_json_schema: 'allOf' is not permitted\n"
        )
        self.write_meta(parsed=False, input_bytes=0)
        result = self.result(provider_exit=1)
        self.assertEqual(result["classification"], "provider-exit")
        self.assertIs(result["turn_observed"], True)

    def test_observed_codex_rollout_shapes_block_startup_recovery(self) -> None:
        events = (
            {"type": "turn.started"},
            {"type": "event_msg", "payload": {"type": "agent_message"}},
            {
                "type": "response_item",
                "payload": {"type": "message", "role": "assistant"},
            },
            {"type": "response_item", "payload": {"type": "custom_tool_call"}},
            {"id": "0", "msg": {"type": "agent_message", "message": "review"}},
            {"type": "future.provider.item", "payload": {}},
        )
        self.output.write_text("")
        self.write_meta(parsed=False, input_bytes=0)
        for event in events:
            with self.subTest(event=event):
                self.log.write_text(
                    json.dumps(event)
                    + "\ninvalid_json_schema: 'allOf' is not permitted\n"
                )
                result = self.result(provider_exit=1)
                self.assertEqual(result["classification"], "provider-exit")
                self.assertIs(result["turn_observed"], True)

    def test_known_benign_jsonl_does_not_imply_a_provider_turn(self) -> None:
        self.output.write_text("")
        self.log.write_text(
            '{"type":"thread.started","thread_id":"fixture"}\n'
            '{"type":"error","message":"invalid_json_schema"}\n'
            "invalid_json_schema: 'allOf' is not permitted\n"
        )
        self.write_meta(parsed=False, input_bytes=0)
        result = self.result(provider_exit=1)
        self.assertEqual(
            result["classification"], "provider-schema-startup-rejection"
        )
        self.assertIs(result["turn_observed"], False)

    def test_empty_output(self) -> None:
        self.output.write_text("")
        self.write_meta(parsed=False, input_bytes=0)
        self.assertEqual(self.result()["classification"], "empty-output")

    def test_raw_json_parse_rejection(self) -> None:
        self.output.write_text("not-json")
        self.write_meta(parsed=False)
        self.assertEqual(self.result()["classification"], "json-parse-rejection")

    def test_post_scrub_corruption(self) -> None:
        self.output.write_text("not-json")
        self.write_meta(parsed=True)
        self.assertEqual(self.result()["classification"], "post-scrub-corruption")

    def test_schema_and_identity_rejections_are_distinct(self) -> None:
        self.output.write_text("{}")
        self.write_meta(parsed=True)
        self.assertEqual(self.result()["classification"], "json-schema-rejection")

        payload = self.valid_payload()
        payload["artifact_sha"] = "0" * 64
        self.output.write_text(json.dumps(payload))
        self.write_meta(parsed=True)
        result = self.result()
        self.assertEqual(result["classification"], "artifact-identity-rejection")
        self.assertEqual(result["identity_field"], "artifact_sha")

    def test_valid_payload_classifies_ok(self) -> None:
        self.output.write_text(json.dumps(self.valid_payload()))
        self.write_meta(parsed=True)
        self.assertEqual(self.result()["classification"], "ok")

    def test_grounding_failure_diagnostic_is_bounded_and_scrubbed(self) -> None:
        payload = self.valid_payload()
        payload["verify_commands_executed"] = []
        self.output.write_text(json.dumps(payload))
        self.write_meta(parsed=True)
        validator_error = self.base / "validator.err"
        validator_error.write_text(
            "schema_grounding_verdict=PASS requires commands; password="
            + "fixture-value"
        )
        result = classify(
            output=self.output,
            log=self.log,
            scrub_meta=self.meta,
            provider_exit=0,
            scrub_exit=0,
            status_valid=True,
            schema_path=self.schema,
            doc=self.doc,
            reviewer="MELCHIOR",
            round_number=1,
            expected_artifact_id=artifact_id(self.doc),
            expected_artifact_sha=hashlib.sha256(self.doc.read_bytes()).hexdigest(),
            validator_error=validator_error,
        )
        self.assertEqual(result["classification"], "convergence-rule-rejection")
        self.assertIn("REDACTED", result["diagnostic"])
        self.assertNotIn("fixture-value", result["diagnostic"])

    def test_doc_mutation_is_distinct_from_claim_bound_identity(self) -> None:
        payload = self.valid_payload()
        self.output.write_text(json.dumps(payload))
        self.write_meta(parsed=True)
        self.doc.write_text("mutated after claim\n")
        result = classify(
            output=self.output,
            log=self.log,
            scrub_meta=self.meta,
            provider_exit=0,
            scrub_exit=0,
            status_valid=True,
            schema_path=self.schema,
            doc=self.doc,
            reviewer="MELCHIOR",
            round_number=1,
            expected_artifact_id=payload["artifact_id"],
            expected_artifact_sha=payload["artifact_sha"],
        )
        self.assertEqual(result["classification"], "live-doc-drift")

    def test_missing_status_is_distinct_from_scrubber_failure(self) -> None:
        self.write_meta(parsed=False)
        result = classify(
            output=self.output,
            log=self.log,
            scrub_meta=self.meta,
            provider_exit=1,
            scrub_exit=1,
            status_valid=False,
            schema_path=self.schema,
            doc=self.doc,
            reviewer="MELCHIOR",
            round_number=1,
            expected_artifact_id=artifact_id(self.doc),
            expected_artifact_sha=hashlib.sha256(self.doc.read_bytes()).hexdigest(),
        )
        self.assertEqual(result["classification"], "status-missing-or-invalid")

    def test_password_only_dsn_and_quoted_assignment_are_scrubbed(self) -> None:
        dsn = "redis://" + ":" + "fixture-value" + "@host"
        assignment = "pass" + "word=" + '"' + "fixture-value" + '"'
        truncated = "to" + "ken=" + '"' + "truncated-fixture"
        escaped = "se" + "cret=" + "\\" + '"' + "escaped-fixture" + "\\" + '"'
        internal = (
            "api_" + "key=" + '"' + "prefix" + "\\" + '"' + "internal-fixture" + '"'
        )
        with_suffix = (
            "pass" + "word=" + '"' + "suffix-fixture" + '"' + " then restart"
        )
        scrubbed, count = scrub_text_with_count(
            f"{dsn} {assignment}\n{truncated}\n{escaped}\n{internal}\n{with_suffix}"
        )
        self.assertEqual(count, 6)
        self.assertNotIn("fixture-value", scrubbed)
        self.assertNotIn("truncated-fixture", scrubbed)
        self.assertNotIn("escaped-fixture", scrubbed)
        self.assertNotIn("internal-fixture", scrubbed)
        self.assertNotIn("suffix-fixture", scrubbed)
        self.assertIn(" then restart", scrubbed)
        self.assertEqual(scrubbed.count(REDACTED), 6)


if __name__ == "__main__":
    unittest.main()
