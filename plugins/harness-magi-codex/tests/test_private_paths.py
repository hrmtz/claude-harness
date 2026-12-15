"""Public fixtures and scoped campaign authorities must not disclose private paths."""

import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch


PLUGINS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PLUGINS / "harness-magi-codex/scripts"))
import magi_campaign_guard as guard
import magi_design_convergence_gate as design


class PrivatePathsTest(unittest.TestCase):
    def test_public_inputs_omit_absolute_home_paths(self):
        for name in (
            "harness-core/tests/fp_corpus/corpus.jsonl",
            "harness-magi-codex/scripts/magi_campaign_guard.py",
            "harness-magi-codex/scripts/magi_design_convergence_gate.py",
            "harness-magi-codex/tests/test_campaign_guard.py",
            "harness-magi/skills/dual-magi-review/examples/harness_red_team_perspectives.md",
            "harness-magi/workflows/harness_red_team.js",
        ):
            with self.subTest(name=name):
                # Never put the matching line into a public CI log.
                self.assertFalse(re.search(rb"/(?:home|Users)/[^/\s]+/", (PLUGINS / name).read_bytes()))

    def test_authorities_use_full_path_digests_and_retain_ledger_ids(self):
        current = guard.SCOPED_GLOBAL_CEILING_OVERRIDES
        history = guard.HISTORICAL_SCOPED_GLOBAL_CEILING_AUTHORITIES
        self.assertTrue(history.keys() <= current.keys())
        for key, entry in current.items():
            self.assertTrue(bool(re.fullmatch("[0-9a-f]{64}", key)))
            for authority in (entry, *history.get(key, ())):
                self.assertEqual(authority["doc_id"], key[:16])

    def test_scope_does_not_transfer_to_a_copy_or_a_short_id_match(self):
        doc = Path("/fixture/one/design.md")
        digest = hashlib.sha256(os.fsencode(doc)).hexdigest()
        self.assertEqual(guard.doc_id(doc), digest[:16])
        same_prefix = digest[:16] + ("0" * 48)
        with patch.dict(guard.SCOPED_GLOBAL_CEILING_OVERRIDES, {same_prefix: {}}):
            self.assertEqual(guard.global_ceiling_policy(doc), (guard.GLOBAL_MAX_MODEL_LAUNCHES, None))
        with patch.dict(guard.SCOPED_GLOBAL_CEILING_OVERRIDES, {digest: {}}):
            with self.assertRaises(guard.StateError):
                guard.global_ceiling_policy(doc)
            self.assertIsNone(guard.global_ceiling_policy(Path("/fixture/two/design.md"))[1])

    def test_closed_cycle_still_requires_the_pinned_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp).resolve() / "design.md"
            usage = guard.FINAL_CYCLE_CLOSED_USAGE
            key = hashlib.sha256(os.fsencode(doc)).hexdigest()
            with patch.object(guard, "SCOPED_FINAL_CYCLE_DOC_SHA256", key):
                receipt = doc.parent / guard.FINAL_CYCLE_CLOSED_RECEIPT
                self.assertTrue(receipt.is_relative_to(doc.parent))
                self.assertFalse(guard.final_cycle_is_closed(doc, usage - 1))
                self.assertFalse(guard.final_cycle_is_closed(doc.parent / "other.md", usage))
                with self.assertRaises(guard.StateError):
                    guard.final_cycle_is_closed(doc, usage)
                receipt.parent.mkdir()
                receipt.write_bytes(b"fixture")
                with patch.object(guard, "FINAL_CYCLE_CLOSED_RECEIPT_SHA256", guard.sha256_file(receipt)):
                    self.assertTrue(guard.final_cycle_is_closed(doc, usage))
                    receipt.write_bytes(b"changed")
                    with self.assertRaises(guard.StateError):
                        guard.final_cycle_is_closed(doc, usage)

    def test_design_authority_checks_the_exact_document_and_file_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp).resolve() / "design.md"
            doc.write_text("design")
            key = hashlib.sha256(os.fsencode(doc)).hexdigest()
            authority = doc.parent / design.SCOPED_FINAL_CYCLE_AUTHORITY
            self.assertTrue(authority.is_relative_to(doc.parent))
            authority.parent.mkdir()
            data = {
                "authority_kind": "exact-document-final-logical-cycle",
                "canonical_document_id": guard.SCOPED_FINAL_CYCLE_DOC_SHA256[:16],
                "canonical_document_path": str(doc),
                "effective_max_logical_cycles": 3,
                "global_weighted_launch_ceiling": 36,
                "prior_usage": 28,
            }
            with patch.object(guard, "SCOPED_FINAL_CYCLE_DOC_SHA256", key):
                observed = {}
                authority.write_text(json.dumps(data))
                with self.assertRaisesRegex(design.UnsafeInput, "digest mismatch"):
                    design.scoped_max_logical_cycles(doc, observed)
                sha = guard.sha256_file(authority)
                with patch.object(design, "SCOPED_FINAL_CYCLE_AUTHORITY_SHA256", sha):
                    self.assertEqual(design.scoped_max_logical_cycles(doc, observed), 3)
                    self.assertEqual(observed, {authority: sha})
                    self.assertEqual(design.scoped_max_logical_cycles(doc.parent / "other.md", {}),
                                     design.kernel.MAX_LOGICAL_CYCLES)
                data["canonical_document_path"] = str(doc.parent / "other.md")
                authority.write_text(json.dumps(data))
                with patch.object(design, "SCOPED_FINAL_CYCLE_AUTHORITY_SHA256", guard.sha256_file(authority)):
                    with self.assertRaisesRegex(design.UnsafeInput, "canonical_document_path"):
                        design.scoped_max_logical_cycles(doc, {})

    def test_checkpoint_evidence_is_relative_to_the_exact_document(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp).resolve() / "design.md"
            doc.write_text("checkpoint")
            receipt = doc.parent / design.E2A_CHECKPOINT_AUTHORITY
            self.assertTrue(receipt.is_relative_to(doc.parent))
            receipt.parent.mkdir()
            receipt.write_text("{}")
            observed = {}
            key = hashlib.sha256(os.fsencode(doc)).hexdigest()
            with patch.object(guard, "E2A_CHECKPOINT_DOC_SHA256", key):
                alternate = doc.parent / "copy" / doc.name
                self.assertEqual(design.scoped_max_logical_cycles(alternate, observed),
                                 design.kernel.MAX_LOGICAL_CYCLES)
                self.assertEqual(observed, {})
                with self.assertRaisesRegex(design.UnsafeInput, "digest mismatch"):
                    design.scoped_max_logical_cycles(doc, observed)
                self.assertEqual(observed, {receipt: guard.sha256_file(receipt)})


if __name__ == "__main__":
    unittest.main()
