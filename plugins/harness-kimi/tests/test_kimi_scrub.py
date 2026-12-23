#!/usr/bin/env python3
"""Verify kimi_session_scrub redacts known credential values from Kimi wire.jsonl."""

import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent

# Ensure harness-core hooks and the local scrubber are importable.
CORE_HOOKS = HERE.parents[1] / "harness-core" / "hooks"
sys.path.insert(0, str(CORE_HOOKS))
sys.path.insert(0, str(HERE.parent))

import credential_scrub as cs  # noqa: E402
import kimi_session_scrub as ks  # noqa: E402

SMB_HEADER = b"lsof: WARNING: can't stat() smbfs file system /Volumes/stale share\n"
INCOMPLETE = b"      Output information may be incomplete.\n"
ASSUMED_DEVICE = b'      assuming "dev=1a00b" from mount table\n'
SMB_WARNING = SMB_HEADER + INCOMPLETE
FUSE_WARNING = (b"lsof: WARNING: can't stat() fuse.sshfs file system /Volumes/offline\n"
                + INCOMPLETE + ASSUMED_DEVICE)


class TestKimiScrub(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="kimi_scrub_test_"))
        cls.salt_file = cls.tmp / "salt.bin"
        cls.hook_log = cls.tmp / "hooks.log"
        cls.salt = os.urandom(32)
        cls.salt_file.write_bytes(cls.salt)

        # Patch credential_scrub to use temp paths.
        cs.SALT_FILE = cls.salt_file
        cs.HOOK_LOG = cls.hook_log

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        root = self.tmp / self._testMethodName
        self.manifest_dir = root / "manifest"
        self.manifest_dir.mkdir(parents=True)
        cs.MANIFEST_DIR = self.manifest_dir
        cs.STATE_DIR = root / "credential_scrub"
        ks.KIMI_SESSIONS = root / "sessions"
        ks.KILL_SWITCH = root / "disabled"
        ks.STATE_FILE = root / "guard" / "scrub.state"

    def _make_manifest(self, secret: bytes, key_name: str = "TEST_API_KEY") -> Path:
        h = hmac.new(self.salt, secret, hashlib.sha256).hexdigest()
        doc = {
            "format_version": 1,
            "algorithm": "sha256-hmac",
            "entries": [
                {"key": key_name, "byte_length": len(secret), "hmac": h}
            ],
        }
        path = self.manifest_dir / "test.scrub.json"
        path.write_text(json.dumps(doc))
        return path

    def _make_wire(self, secret: str) -> Path:
        # Uses the REAL Kimi wire.jsonl schema (context.append_loop_event with
        # nested .event of type tool.call / tool.result, plus turn.prompt).
        # The old test used tool_call/tool_response/user records that never
        # existed in real wire.jsonl, so it passed against a broken scrubber
        # (code-review #52).
        path = self.tmp / "wire.jsonl"
        records = [
            {"type": "turn.prompt", "input": "run this"},
            {
                "type": "context.append_loop_event",
                "event": {
                    "type": "tool.call",
                    "name": "Bash",
                    "args": {"command": f"echo '{secret}'"},
                },
            },
            {
                "type": "context.append_loop_event",
                "event": {
                    "type": "tool.result",
                    "result": {"output": secret, "isError": False},
                },
            },
        ]
        with path.open("w", encoding="utf-8") as f:
            for rec in records:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        # Backdate mtime so the QUIESCENCE race-guard treats the file as idle
        # (a freshly-written file looks like an active session and is skipped).
        old = time.time() - (ks.QUIESCENCE_SECONDS + 60)
        os.utime(path, (old, old))
        return path

    def _session(self, text, name="session_a"):
        path = ks.KIMI_SESSIONS / "wd" / name / "agents" / "main" / "wire.jsonl"
        path.parent.mkdir(parents=True)
        return self._make_wire(text).rename(path)

    def _prompt(self, text):
        wire = self._session("placeholder")
        wire.write_text(json.dumps({"type": "turn.prompt", "input": text}) + "\n")
        os.utime(wire, (1, 1))
        return wire

    def test_idle_open_writer_stays_linked_and_retries_after_close(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        before = wire.stat()
        appended = b'{"type":"turn.prompt","input":"after"}\n'
        with wire.open("ab", buffering=0) as writer:
            ks.main()
            writer.write(appended)
            self.assertTrue(os.path.samestat(before, wire.stat()))
            self.assertTrue(wire.read_bytes().endswith(appended))
            self.assertTrue(literal in wire.read_text())
        os.utime(wire, ns=(before.st_atime_ns, before.st_mtime_ns))
        ks.main()
        self.assertTrue(os.path.samestat(before, wire.stat()))
        self.assertFalse(literal in wire.read_text())
        self.assertTrue(wire.read_bytes().endswith(appended))
        self.assertEqual(len([json.loads(row) for row in wire.read_bytes().splitlines()]), 4)

    def test_only_complete_clean_scans_are_cached(self):
        literal = os.urandom(20).hex()
        self._make_manifest(os.urandom(20).hex().encode())
        wire = self._session(literal)
        with mock.patch.object(cs, "scan_output", return_value=([], False)) as scan:
            ks.main()
            ks.main()
            self.assertEqual(scan.call_count, 2)
        with mock.patch.object(cs, "scan_output", wraps=cs.scan_output) as scan:
            ks.main()
            ks.main()
            self.assertEqual(scan.call_count, 1)
            self._make_manifest(literal.encode())
            ks.main()
            self.assertEqual(scan.call_count, 2)
            self.assertFalse(literal in wire.read_text())
            self.assertFalse(literal in ks.STATE_FILE.read_text())

    def test_change_with_same_mtime_and_size_invalidates_cache(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session("x" * len(literal))
        ks.main()
        before = wire.stat()
        wire.write_text(wire.read_text().replace("x" * len(literal), literal))
        os.utime(wire, ns=(before.st_atime_ns, before.st_mtime_ns))
        ks.main()
        self.assertFalse(literal in wire.read_text())

    def test_same_stamp_rewrite_invalidates_clean_proof(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._prompt("x" * len(literal))
        with mock.patch.object(ks, "_stamp", return_value=ks._stamp(wire.stat())), \
             mock.patch.object(cs, "scan_output", wraps=cs.scan_output) as scan:
            ks.main()
            ks.main()
            self.assertEqual(scan.call_count, 1)
            wire.write_text(wire.read_text().replace("x" * len(literal), literal))
            os.utime(wire, (1, 1))
            ks.main()
            self.assertEqual(scan.call_count, 2)
        self.assertFalse(literal in wire.read_text())

    def test_same_stamp_rewrite_restarts_partial_scan(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._prompt("x" * 128)
        with mock.patch.object(ks, "_stamp", return_value=ks._stamp(wire.stat())), \
             mock.patch.object(cs, "MAX_SCAN_WINDOWS", 32):
            ks.main()
            self.assertIn(b":32:", ks.STATE_FILE.read_bytes())
            wire.write_text(wire.read_text().replace("x" * len(literal), literal, 1))
            os.utime(wire, (1, 1))
            ks.main()
        self.assertFalse(literal in wire.read_text())

    def test_clean_progress_is_visible_before_an_interruption(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        self._session("ordinary", "a")
        second = self._session(literal, "b")
        scrub = ks.scrub_file
        checkpoint = []

        def interrupt(path, rules, *args):
            if path == second:
                checkpoint.append(ks.STATE_FILE.stat().st_size)
                raise KeyboardInterrupt
            return scrub(path, rules, *args)

        with mock.patch.object(ks, "scrub_file", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                ks.main()
        self.assertGreater(checkpoint[0], 0)
        with mock.patch.object(ks, "scrub_file", wraps=scrub) as retry:
            ks.main()
            self.assertEqual([call.args[0] for call in retry.call_args_list], [second])
        self.assertFalse(literal in second.read_text())

    def test_time_slice_advances_past_incomplete_wires_and_rechecks_hits(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        # Approximate the observed median, p80 and p95 sizes. Each text occurs twice.
        first = self._session("x" * 120_000, "a")
        second = self._session("word " * 44_000 + literal, "b")
        third = self._session("word " * 100_000, "c")
        with mock.patch.object(cs, "MAX_SCAN_WINDOWS", 128), \
             mock.patch.object(ks, "RUN_BUDGET_SECONDS", 0, create=True), \
             mock.patch.object(ks, "scrub_file", wraps=ks.scrub_file) as scan:
            for expected in (first, second, third, first, second, first):
                scan.reset_mock()
                ks.main()
                self.assertEqual([call.args[0] for call in scan.call_args_list], [expected])
        self.assertFalse(literal in second.read_text())
        self.assertFalse(literal in ks.STATE_FILE.read_text())

    def test_unchanged_open_hit_is_not_cached(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        with wire.open("ab"):
            ks.main()
            self.assertTrue(literal in wire.read_text())
        ks.main()
        self.assertFalse(literal in wire.read_text())

    def test_long_busy_wire_reports_once_per_period_until_redacted(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        os.utime(wire, (1, 1))  # An old wire can still be a new deferral.
        original = wire.read_bytes()
        log = cs.STATE_DIR / "incidents.log"
        session = hashlib.sha256(os.fsencode(wire)).hexdigest()[:32]
        marker = cs.STATE_DIR / "kimi_warnings" / f"kimi-busy-{session}"
        with wire.open("ab") as writer:
            child = subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"],
                                     stdin=subprocess.PIPE, stdout=writer)
        with child:
            ks.main()
            self.assertFalse(log.exists())
            self.assertTrue(marker.is_file())
            start = marker.stat().st_mtime
            with mock.patch.object(ks.time, "time", return_value=start + 6 * 3600 - 1) as clock:
                ks.main()
                self.assertFalse(log.exists())
                clock.return_value += 2
                ks.main()
                ks.main()
            self.assertEqual(len(log.read_text().splitlines()), 1)
            os.utime(marker, (1, 1))
            ks.main()
            ks.main()
            self.assertTrue(wire.read_bytes() == original)
        rows = log.read_text().splitlines()
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertRegex(row, rf"^\[[0-9_:-]+\] source=kimi_scrub detail=wire_busy "
                                  rf"replacements=unconfirmed session={session} transcript_sanitized=unconfirmed$")
        ks.main()
        self.assertFalse(literal in wire.read_text())
        self.assertFalse(marker.exists())

    def test_busy_markers_expiring_together_survive_pruning_until_retry(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        self._session(literal, "a")
        self._session(literal, "b")
        self._session("ordinary", "clean")
        directory = cs.STATE_DIR / "kimi_warnings"
        with mock.patch.object(ks, "_redact_idle", side_effect=BlockingIOError):
            ks.main()
            markers = list(directory.glob("kimi-busy-*"))
            self.assertEqual(len(markers), 2)
            stale = directory / ("kimi-busy-" + "0" * 32)
            stale.touch()
            os.utime(stale, (1, 1))
            due = time.time() - ks.NOTICE_PERIOD_SECONDS - 1
            for marker in markers:
                os.utime(marker, (due, due))
            ks.main()
            ks.main()
        self.assertFalse(stale.exists())
        self.assertEqual((cs.STATE_DIR / "incidents.log").read_text().count("detail=wire_busy"), 2)
        self._make_manifest(os.urandom(20).hex().encode())
        ks.main()
        self.assertEqual(list(directory.iterdir()), [])

    def test_continuous_appends_do_not_restart_the_busy_clock(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        log = cs.STATE_DIR / "incidents.log"
        os.utime(wire, None)
        with mock.patch.object(ks, "_redact_idle") as redact:
            ks.main()
            markers = list((cs.STATE_DIR / "kimi_warnings").glob("kimi-busy-*"))
            self.assertEqual(len(markers), 1)
            marker = markers[0]
            self.assertFalse(log.exists())
            start = marker.stat().st_mtime
            for elapsed in (3600, ks.BUSY_GRACE_SECONDS + 1, ks.BUSY_GRACE_SECONDS + 60):
                now = start + elapsed
                with wire.open("ab") as writer:
                    writer.write(b'{"type":"turn.prompt","input":"append"}\n')
                os.utime(wire, (now, now))
                with mock.patch.object(ks.time, "time", return_value=now):
                    ks.main()
                if elapsed < ks.BUSY_GRACE_SECONDS:
                    self.assertFalse(log.exists())
                    self.assertEqual(marker.stat().st_mtime, start)
                else:
                    self.assertEqual(log.read_text().count("detail=wire_busy"), 1)
            redact.assert_not_called()
        self.assertTrue(literal in wire.read_text())
        os.utime(wire, (1, 1))
        ks.main()
        self.assertFalse(literal in wire.read_text())
        self.assertFalse(marker.exists())

    def test_over_budget_wires_rotate_then_stop_consuming_scan_time(self):
        self._make_manifest(os.urandom(20).hex().encode())
        # Each wire needs 178 windows, more than one entire file budget.
        wires = [self._session("x" * 128, str(i)) for i in range(12)]
        with mock.patch.object(cs, "MAX_SCAN_WINDOWS", 128), \
             mock.patch.object(ks, "RUN_BUDGET_SECONDS", 0), \
             mock.patch.object(ks, "scrub_file", wraps=ks.scrub_file) as scans:
            for _ in wires:
                ks.main()
            self.assertCountEqual([call.args[0] for call in scans.call_args_list], wires)
            for _ in range(5 * len(wires)):
                ks.main()
            scans.reset_mock()
            ks.main()
            scans.assert_not_called()
        self.assertEqual(len(ks.STATE_FILE.read_bytes().splitlines()), len(wires))

    def test_middle_hit_survives_scan_boundaries_and_an_open_writer(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        text = "x" * 380 + literal + "y" * 380
        wire = self._prompt(text)
        before = wire.stat()
        with mock.patch.object(cs, "MAX_SCAN_WINDOWS", 256):
            with wire.open("ab"):
                for _ in range(10):
                    ks.main()
                self.assertTrue(literal in wire.read_text())
            for _ in range(16):
                ks.main()
            self.assertTrue(os.path.samestat(before, wire.stat()))
            self.assertTrue(json.loads(wire.read_text())["input"] == text.replace(literal, "<REDACTED>"))
            with mock.patch.object(ks, "scrub_file") as scans:
                ks.main()
                scans.assert_not_called()

    def test_progress_across_lengths_even_when_one_run_exceeds_many_budgets(self):
        literal = os.urandom(32).hex()
        self._make_manifest(literal.encode())
        lengths, salt, algorithm = ks.scan_rules()
        for size in (12, 20, 32, 40, 128):
            lengths[size] = {cs.compute_hmac(os.urandom(size), salt, algorithm): ["FIXTURE"]}
        wire = self._prompt("x" * 384 + literal + "y" * 352)
        with mock.patch.object(ks, "scan_rules", return_value=(lengths, salt, algorithm)), \
             mock.patch.object(cs, "MAX_SCAN_WINDOWS", 256):
            for _ in range(50):
                ks.main()
            self.assertFalse(literal in wire.read_text())
            with mock.patch.object(ks, "scrub_file") as scans:
                ks.main()
                scans.assert_not_called()

    def test_deadline_retries_the_window_that_was_charged_but_not_hashed(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        first_unchecked = (cs.MAX_SCAN_WINDOWS % 8192 or 8192) - 1
        wire = self._prompt("x" * first_unchecked + literal + "y" * 128)
        with mock.patch.object(cs, "MAX_SCAN_SECONDS", -1):
            ks.main()
            self.assertTrue(literal in wire.read_text())
            ks.main()
            self.assertFalse(literal in wire.read_text())

    def test_best_effort_head_and_tail_do_not_count_as_a_verified_prefix(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._prompt("x" * 5500 + literal + "y" * 6500)
        with mock.patch.object(cs, "MAX_SCAN_WINDOWS", 8400):
            ks.main()
            self.assertTrue(literal in wire.read_text())
            ks.main()
            self.assertFalse(literal in wire.read_text())

    def test_changed_cursor_or_manifest_cannot_skip_unchecked_windows(self):
        literal = os.urandom(20).hex()
        self._make_manifest(os.urandom(20).hex().encode())
        wire = self._session(literal + "x" * 600)
        with mock.patch.object(cs, "MAX_SCAN_WINDOWS", 256):
            ks.main()
            checkpoint = ks.STATE_FILE.read_bytes()
            self.assertRegex(checkpoint, rb"^\+[0-9a-f]{64}:256:[0-9a-f]{64}\n$")
            ks.STATE_FILE.write_bytes(checkpoint.replace(b":256:", b":512:"))
            ks.main()
            self.assertEqual(ks.STATE_FILE.read_bytes(), checkpoint)
            self._make_manifest(literal.encode())
            ks.main()
            self.assertFalse(literal in wire.read_text())

    def test_broken_json_does_not_starve_deferred_wires_or_rehash_forever(self):
        self._make_manifest(os.urandom(20).hex().encode())
        broken = self._session("x" * 200, "a")
        with broken.open("ab") as stream:
            stream.write(b'{"unfinished":')
        rest = [self._session("y" * 64, f"b{i}") for i in range(9)]
        with mock.patch.object(ks, "RUN_BUDGET_SECONDS", 0), \
             mock.patch.object(ks, "scrub_file", wraps=ks.scrub_file) as scans:
            for _ in range(1 + len(rest)):
                ks.main()
            self.assertEqual([call.args[0] for call in scans.call_args_list], [broken] + rest)
            scans.reset_mock()
            with mock.patch.object(cs, "compute_hmac", wraps=cs.compute_hmac) as hashes:
                ks.main()
                self.assertEqual([call.args[0] for call in scans.call_args_list], [broken])
                hashes.assert_not_called()
            self.assertIn("incomplete=1 skipped=9 deferred=0", self.hook_log.read_text().splitlines()[-1])

    def test_kill_switch_does_not_scan_or_change_state(self):
        self._session("ordinary message")
        ks.KILL_SWITCH.touch()
        with mock.patch.object(ks, "scrub_file") as scrub:
            ks.main()
            scrub.assert_not_called()
        self.assertFalse(ks.STATE_FILE.exists())
        self.assertFalse((cs.STATE_DIR / "incidents.log").exists())

    def test_unavailable_registry_reports_once_per_period(self):
        literal = os.urandom(20).hex()
        self._session(literal)
        log = cs.STATE_DIR / "incidents.log"
        marker = cs.STATE_DIR / "kimi_warnings" / "kimi-registry"
        with mock.patch.object(cs, "load_salt", return_value=None):
            for _ in range(3):
                ks.main()
        self.assertEqual(len(log.read_text().splitlines()), 1)
        os.utime(marker, (1, 1))
        for _ in range(3):
            ks.main()  # No manifests.
        self.assertEqual(len(log.read_text().splitlines()), 2)
        os.utime(marker, (1, 1))
        with mock.patch.object(cs, "load_manifests", side_effect=ValueError(literal)):
            ks.main()
            ks.main()
        rows = log.read_text().splitlines()
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertRegex(row, r"^\[[0-9_:-]+\] source=kimi_scrub detail=registry_unavailable scan=skipped$")
        self.assertFalse(ks.STATE_FILE.exists())

    def test_valid_registry_does_not_report_an_incident(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        ks.main()
        ks.main()
        self.assertFalse(literal in wire.read_text())
        self.assertFalse((cs.STATE_DIR / "incidents.log").exists())

    def test_registry_recovery_rearms_notice_within_period(self):
        self._session("ordinary")
        log = cs.STATE_DIR / "incidents.log"
        ks.main()
        self.assertEqual(len(log.read_text().splitlines()), 1)
        manifest = self._make_manifest(os.urandom(20).hex().encode())
        ks.main()
        self.assertEqual(len(log.read_text().splitlines()), 1)
        manifest.rename(self.manifest_dir / "disabled")
        ks.main()
        ks.main()
        self.assertEqual(log.read_text().count("detail=registry_unavailable scan=skipped"), 2)

    def test_redaction_preserves_raw_numbers_keys_and_row_boundaries(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        digits = ",".join(["1e5"] * 25)
        escaped = "".join("\\u%04x" % ord(c) for c in literal)
        row = ('{"type":"turn.prompt","input":"' + literal + '","' + literal +
               '":"' + escaped + '","numbers":[' + digits + ']}').encode()
        raw = row + b"\r\n" + row
        wire.write_bytes(raw)
        os.utime(wire, (1, 1))
        self.assertEqual(ks.scrub_file(wire), (4, True))
        data = wire.read_bytes()
        self.assertEqual(len(raw), len(data))
        self.assertEqual(data.count(digits.encode()), 2)
        self.assertEqual(data[len(row):len(row)+2], b"\r\n")
        for line in data.splitlines():
            obj = json.loads(line)
            self.assertEqual(obj[literal], cs.GENERIC_REDACT_MARKER)
            self.assertEqual(obj["input"], cs.GENERIC_REDACT_MARKER)

    def test_preserves_utf8_and_escaped_surrogates_in_matched_values(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        for escaped in ("\\udc80", "\\ud800"):
            row = ('{"input":["星' + escaped + ' ' + literal + '","' + literal + '"]}\n').encode()
            wire.write_bytes(row)
            os.utime(wire, (1, 1))
            self.assertEqual(ks.scrub_file(wire), (2, True))
            expected = json.loads(row.decode().replace(literal, cs.GENERIC_REDACT_MARKER))
            self.assertEqual(json.loads(wire.read_text()), expected)
            self.assertEqual(wire.stat().st_size, len(row))

    def test_short_writes_finish_the_string_before_moving_on(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        size = wire.stat().st_size
        write = os.pwrite
        with mock.patch.object(os, "pwrite", side_effect=lambda fd, buf, pos: write(fd, buf[:7], pos)):
            self.assertEqual(ks.scrub_file(wire), (2, True))
        self.assertEqual(wire.stat().st_size, size)
        self.assertFalse(literal in wire.read_text())
        self.assertEqual(len([json.loads(row) for row in wire.read_bytes().splitlines()]), 3)

    def test_append_during_scan_defers_all_edits(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        original = wire.read_bytes()
        appended = b'{"type":"turn.prompt","input":"append"}\n'
        scan = cs.scan_output

        def append_after_read(*args):
            with wire.open("ab") as stream:
                stream.write(appended)
            os.utime(wire, (1, 1))
            return scan(*args)

        with mock.patch.object(cs, "scan_output", side_effect=append_after_read):
            self.assertEqual(ks.scrub_file(wire), (0, False))
        self.assertTrue(wire.read_bytes() == original + appended)
        self.assertEqual(ks.scrub_file(wire), (2, True))
        self.assertTrue(wire.read_bytes().endswith(appended))

    def test_macos_probes_and_redacts_even_with_lease_constants(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)

        def idle(*args, **kwargs):
            fd = lock.call_args.args[0]
            self.assertTrue(os.path.samestat(os.fstat(fd), wire.stat()))
            return SimpleNamespace(returncode=1, stdout=b"", stderr=SMB_WARNING + FUSE_WARNING)

        with mock.patch.object(ks.sys, "platform", "darwin"), \
             mock.patch.object(ks.fcntl, "F_SETLEASE", 1, create=True), \
             mock.patch.object(ks.fcntl, "fcntl", side_effect=PermissionError) as lease, \
             mock.patch.object(ks.fcntl, "flock", wraps=ks.fcntl.flock) as lock, \
             mock.patch.object(ks.subprocess, "run", side_effect=idle) as probe:
            self.assertEqual(ks.scrub_file(wire), (2, True))
        lease.assert_not_called()
        probe.assert_called_once_with(["/usr/sbin/lsof", "-nP", "-t", "-p", f"^{os.getpid()}", "--", str(wire)],
                                      capture_output=True, timeout=5)
        lock.assert_called_once_with(mock.ANY, ks.fcntl.LOCK_EX | ks.fcntl.LOCK_NB)
        self.assertFalse(literal in wire.read_text())
        self.assertEqual(wire.read_text().count(cs.GENERIC_REDACT_MARKER), 2)

    def test_lsof_accepts_one_two_and_three_line_mount_warnings(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        with mock.patch.object(ks.sys, "platform", "darwin"), \
             mock.patch.object(ks.subprocess, "run") as probe:
            for i, err in enumerate((SMB_HEADER, SMB_WARNING, FUSE_WARNING), 1):
                with self.subTest(lines=i):
                    wire = self._session(literal, f"mount-{i}")
                    probe.return_value = SimpleNamespace(returncode=1, stdout=b"", stderr=err)
                    self.assertEqual(ks.scrub_file(wire), (2, True))
                    self.assertFalse(literal in wire.read_text())
                    self.assertFalse((cs.STATE_DIR / "incidents.log").exists())

    def test_lsof_errors_alone_or_mixed_with_mount_warnings_are_unknown(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        log = cs.STATE_DIR / "incidents.log"
        denied = b"proc_pidinfo: Operation not permitted\n"
        cases = [
            (1, b"", denied),
            (1, b"", SMB_WARNING + denied),
            (1, b"", denied + FUSE_WARNING),
            (1, b"", INCOMPLETE),
            (1, b"", ASSUMED_DEVICE),
            (1, b"", SMB_HEADER + ASSUMED_DEVICE),
            (1, b"", SMB_HEADER + INCOMPLETE[1:]),
            (1, b"", SMB_WARNING + INCOMPLETE),
            (1, b"", FUSE_WARNING + ASSUMED_DEVICE),
            (1, b"", FUSE_WARNING.replace(b"1a00b", b"1g00b")),
            (1, b"", FUSE_WARNING.rstrip(b"\n") + b" unexpected\n"),
            (1, b"", b"lsof: WARNING: can't stat() smbfs mount\n"),
            (0, b"123\n", denied),
        ]
        with mock.patch.object(ks.sys, "platform", "darwin"), \
             mock.patch.object(ks.subprocess, "run") as probe, \
             mock.patch.object(os, "pwrite", wraps=os.pwrite) as write:
            for i, (rc, out, err) in enumerate(cases, 1):
                wire = self._session(literal, f"diagnostic-{i}")
                probe.return_value = SimpleNamespace(returncode=rc, stdout=out, stderr=err)
                for _ in range(2):
                    self.assertEqual(ks.scrub_file(wire), (0, False))
                self.assertEqual(log.read_text().count("detail=redact_error"), i)
            write.assert_not_called()
        self.assertNotIn("proc_pidinfo", log.read_text())

    def test_macos_checks_for_changes_before_and_after_the_probe(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        before = wire.stat()
        os.utime(wire, (1, 1))

        def append_during_probe(path, fd):
            with path.open("ab") as writer:
                writer.write(b'{"type":"turn.prompt","input":"after"}\n')

        with mock.patch.object(ks.sys, "platform", "darwin"), \
             mock.patch.object(ks, "_check_wire_owner", side_effect=append_during_probe) as probe, \
             mock.patch.object(os, "pwrite") as write:
            with self.assertRaises(BlockingIOError):
                ks._redact_idle(wire, before, [literal.encode()])
            probe.assert_not_called()
            self.assertEqual(ks.scrub_file(wire), (0, False))
        probe.assert_called_once()
        write.assert_not_called()
        self.assertTrue(literal in wire.read_text())

    def test_linux_acquires_and_checks_write_lease(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        with mock.patch.object(ks.sys, "platform", "linux"), \
             mock.patch.multiple(ks.fcntl, F_SETLEASE=1, F_GETLEASE=2, create=True), \
             mock.patch.object(ks.fcntl, "fcntl", return_value=ks.fcntl.F_WRLCK) as lease, \
             mock.patch.object(ks.subprocess, "run") as probe:
            self.assertEqual(ks.scrub_file(wire), (2, True))
            self.assertEqual(lease.call_args_list, [
                mock.call(mock.ANY, ks.fcntl.F_SETLEASE, ks.fcntl.F_WRLCK),
                mock.call(mock.ANY, ks.fcntl.F_GETLEASE),
                mock.call(mock.ANY, ks.fcntl.F_GETLEASE),
            ])
        probe.assert_not_called()
        self.assertFalse(literal in wire.read_text())

    def test_failed_linux_lease_never_writes_and_reports_once_per_wire(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        log = cs.STATE_DIR / "incidents.log"
        with mock.patch.object(ks.sys, "platform", "linux"), \
             mock.patch.object(ks.fcntl, "F_SETLEASE", 1, create=True), \
             mock.patch.object(ks.fcntl, "fcntl", side_effect=PermissionError(literal)) as lease, \
             mock.patch.object(ks.os, "pwrite") as write, \
             mock.patch.object(ks.subprocess, "run") as probe:
            for _ in range(3):
                ks.main()
            self.assertEqual(lease.call_count, 3)
            self.assertTrue(literal in wire.read_text())
            self.assertEqual(len(log.read_text().splitlines()), 1)
            self._session(literal, "session_b")
            ks.main()
        write.assert_not_called()
        probe.assert_not_called()
        rows = log.read_text().splitlines()
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertIn("source=kimi_scrub detail=redact_error", row)
            self.assertIn("transcript_sanitized=unconfirmed", row)
            self.assertNotIn(literal, row)
            self.assertNotIn(str(ks.KIMI_SESSIONS), row)
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_failed_incident_append_retries_without_following_symlink(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        cs.STATE_DIR.mkdir()
        log = cs.STATE_DIR / "incidents.log"
        target = cs.STATE_DIR / "unrelated"
        target.touch()
        log.symlink_to(target)
        with mock.patch.object(ks, "_redact_idle", side_effect=OSError):
            self.assertEqual(ks.scrub_file(wire), (0, False))
            self.assertEqual(target.stat().st_size, 0)
            log.unlink()
            self.assertEqual(ks.scrub_file(wire), (0, False))
        self.assertEqual(len(log.read_text().splitlines()), 1)

    def test_wire_markers_expire_and_clear_on_recovery(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        first = self._session(literal)
        second = self._session(literal, "session_b")
        directory = cs.STATE_DIR / "kimi_warnings"
        with mock.patch.object(ks, "_redact_idle", side_effect=OSError):
            self.assertEqual(ks.scrub_file(first), (0, False))
            stale, = directory.glob("kimi-redact-*")
            unrelated = directory / "kimi-redact-unrelated"
            unrelated.touch()
            for path in (stale, unrelated):
                os.utime(path, (1, 1))
            self.assertEqual(ks.scrub_file(second), (0, False))
            self.assertFalse(stale.exists())
            self.assertTrue(unrelated.exists())
        self.assertEqual(ks.scrub_file(second), (2, True))
        self.assertEqual(list(directory.iterdir()), [unrelated])
        second.write_bytes(first.read_bytes())
        os.utime(second, (1, 1))
        with mock.patch.object(ks, "_redact_idle", side_effect=OSError):
            self.assertEqual(ks.scrub_file(second), (0, False))
        self.assertEqual(len((cs.STATE_DIR / "incidents.log").read_text().splitlines()), 3)

    def test_nonlease_probe_defers_busy_or_unknown_writer(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        portable = SimpleNamespace(flock=ks.fcntl.flock, LOCK_EX=ks.fcntl.LOCK_EX, LOCK_NB=ks.fcntl.LOCK_NB)

        with mock.patch.object(ks, "fcntl", portable), mock.patch.object(ks.subprocess, "run") as probe:
            log = cs.STATE_DIR / "incidents.log"
            with mock.patch.object(os, "pwrite", side_effect=AssertionError) as write:
                probe.return_value = SimpleNamespace(returncode=1, stdout=b"", stderr=b"")
                with wire.open("ab"):
                    self.assertEqual(ks.scrub_file(wire), (0, False))
                for rc, out in [(0, b"123\n"), (0, b"123\n456\n"), (1, b"123\n")]:
                    probe.return_value = SimpleNamespace(returncode=rc, stdout=out, stderr=FUSE_WARNING)
                    self.assertEqual(ks.scrub_file(wire), (0, False))
                self.assertFalse(log.exists())
                unknown = [(2, b""), (2, b"123\n"), (0, b""), (0, b"?"), (1, b" "), (0, b"123\n?\n")]
                for i, (rc, out) in enumerate(unknown, 1):
                    with self.subTest(rc=rc, out=out):
                        target = wire if i == 1 else self._session(literal, f"unknown-{i}")
                        probe.return_value = SimpleNamespace(returncode=rc, stdout=out, stderr=FUSE_WARNING)
                        for _ in range(2):
                            self.assertEqual(ks.scrub_file(target), (0, False))
                        self.assertEqual(log.read_text().count("detail=redact_error"), i)
                write.assert_not_called()
            probe.return_value = SimpleNamespace(returncode=1, stdout=b"", stderr=b"")
            self.assertEqual(ks.scrub_file(wire), (2, True))

    def test_scan_lock_salt_rotation_and_incomplete_json(self):
        self._make_manifest(os.urandom(20).hex().encode())
        wire = self._session("ordinary message")
        ks.STATE_FILE.parent.mkdir()
        with ks.STATE_FILE.open("wb") as lock:
            ks.fcntl.flock(lock, ks.fcntl.LOCK_EX)
            with mock.patch.object(ks, "scrub_file") as scrub:
                ks.main()
                scrub.assert_not_called()
        with mock.patch.object(cs, "scan_output", wraps=cs.scan_output) as scan:
            ks.main()
            ks.main()
            self.assertEqual(scan.call_count, 1)
            with mock.patch.object(cs, "load_salt", return_value=os.urandom(32)):
                ks.main()
                self.assertEqual(scan.call_count, 2)
            with wire.open("ab") as f:
                f.write(b'{"unfinished":')
            ks.main()
            ks.main()
            self.assertEqual(scan.call_count, 4)

    def test_state_symlink_preserves_target_and_scans_without_cache(self):
        literal = os.urandom(20).hex()
        self._make_manifest(literal.encode())
        wire = self._session(literal)
        target = self.tmp / "unrelated"
        target.write_text("unchanged")
        ks.STATE_FILE.parent.mkdir()
        ks.STATE_FILE.symlink_to(target)
        ks.main()
        self.assertFalse(literal in wire.read_text())
        self.assertEqual(target.read_text(), "unchanged")

    def test_redacts_secret_in_wire_jsonl(self):
        secret = "sk-test-REDACTME_0123456789abcdef"
        self._make_manifest(secret.encode("utf-8"))
        wire = self._make_wire(secret)

        replaced, _ = ks.scrub_file(wire)

        self.assertGreater(replaced, 0)
        new_text = wire.read_text(encoding="utf-8")
        self.assertNotIn(secret, new_text)
        self.assertIn(cs.GENERIC_REDACT_MARKER, new_text)

    def test_no_false_positive_when_manifest_empty(self):
        wire = self._make_wire("sk-test-NOT_IN_MANIFEST_0123456789abcdef")
        replaced, _ = ks.scrub_file(wire)
        self.assertEqual(replaced, 0)

    def test_extract_corpus_matches_real_schema(self):
        # Guards against the schema-drift regression: the credential must appear
        # in the extracted corpus for real record types.
        secret = "sk-test-SCHEMA_0123456789abcdef"
        wire = self._make_wire(secret)
        corpus = ks.extract_corpus(wire).decode("utf-8", errors="surrogateescape")
        self.assertIn(secret, corpus)

    def test_active_file_is_not_redacted(self):
        # Race guard: a file written just now (active session) must be skipped,
        # not rewritten under the live writer.
        secret = "sk-test-ACTIVE_0123456789abcdef"
        self._make_manifest(secret.encode("utf-8"))
        wire = self._make_wire(secret)
        os.utime(wire, None)  # bump mtime to now → looks active
        replaced, _ = ks.scrub_file(wire)
        self.assertEqual(replaced, 0)
        self.assertIn(secret, wire.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
