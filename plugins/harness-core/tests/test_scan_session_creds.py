"""Exercise the periodic scanner with generated inputs and offline notification stubs."""

import base64
import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


SCANNER = Path(__file__).resolve().parents[1] / "bin/scan_session_creds.py"


def load_scanner():
    spec = importlib.util.spec_from_file_location("scanner_under_test", SCANNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BackstopTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "sessions"
        self.root.mkdir()
        self.file = self.root / "one.jsonl"
        self.state = self.home / "state/seen.txt"
        self.ack = self.home / "reviewed.txt"
        self.calls = self.home / "calls"
        self.env = {"HOME": str(self.home), "PATH": str(self.home)}
        for binary in ("gh", "discord-bot"):
            path = self.home / binary
            path.write_text("""#!/bin/sh
printf '%s\\n' "CALL ${0##*/}" "$@" >> "$HOME/calls"
if [ "${0##*/}" = gh ]; then exit "${GH_STATUS:-0}"; fi
""")
            path.chmod(0o700)
        self.values = ["AK" + "IA" + c * 16 for c in "JK"]
        self.shas = [hashlib.sha256(v.encode()).hexdigest()[:8] for v in self.values]
        self.write(self.file, 0)

    def write(self, path, *indices):
        path.write_text(json.dumps([self.values[i] for i in indices]) + "\n")

    def invoke(self, *args, status=1, timeout=30):
        self.calls.write_text("")
        result = subprocess.run(
            [sys.executable, SCANNER, "--root", self.root, "--state", self.state, *args],
            capture_output=True, text=True, timeout=timeout, env=self.env,
        )
        calls = self.calls.read_text()
        state = self.state.read_text() if self.state.exists() else ""
        for value in self.values:
            self.assertFalse(value in result.stdout + result.stderr + calls + state)
        if status is not None:
            self.assertEqual(result.returncode, status, result.stderr)
        return result.stdout, result.stderr, calls

    def test_quiet_never_hides_a_persistent_hit_or_missing_destination(self):
        for _ in range(2):
            out, err, calls = self.invoke("--quiet")
            self.assertIn(self.shas[0], out)
            self.assertIn("WARNING", err)
            self.assertEqual(calls, "")
        self.write(self.file)
        self.assertEqual(self.invoke("--quiet", status=0), ("", "", ""))

    def test_recheck_aged_files_until_clean_then_report_recurrence(self):
        args = ("--days", "1", "--gh-repo", "owner/private", "--discord-channel", "triage")
        _, _, calls = self.invoke(*args)
        self.assertIn("CALL gh\nissue\ncreate\n", calls)
        self.assertIn("CALL discord-bot\npost\ntriage\n", calls)
        old = self.root / "unrelated.jsonl"
        self.write(old, 1)
        for path in (old, self.file):
            os.utime(path, (1, 1))
        out, _, calls = self.invoke(*args)
        self.assertIn(self.shas[0], out)
        self.assertNotIn(self.shas[1], out)
        self.assertNotIn("CALL gh", calls)
        self.assertIn(self.shas[0], calls)
        self.write(self.file)
        os.utime(self.file, (1, 1))
        self.assertIn("clean", self.invoke(*args, status=0)[0])
        self.assertNotIn(self.shas[0], self.state.read_text())
        self.write(self.file, 0)
        self.assertIn("CALL gh", self.invoke(*args)[2])

    def test_legacy_cache_resurfaces_a_hit_outside_the_window(self):
        self.state.parent.mkdir()
        self.state.write_text(self.shas[0] + "\n")
        os.utime(self.file, (1, 1))
        for _ in range(2):
            out, _, calls = self.invoke("--days", "1", "--gh-repo", "owner/private")
            self.assertIn(self.shas[0], out)
            self.assertNotIn("CALL gh", calls)

    def test_only_successful_issue_delivery_deduplicates_new_hits(self):
        self.env.update(SESSION_CRED_SCAN_GH_REPO="owner/private",
                        SESSION_CRED_SCAN_DISCORD_CHANNEL="triage", GH_STATUS="1")
        self.assertIn("WARNING", self.invoke()[1])
        self.env["GH_STATUS"] = "0"
        _, _, calls = self.invoke()
        self.assertIn("CALL gh", calls)
        self.assertIn("CALL discord-bot", calls)
        self.write(self.file, 0, 1)
        _, _, calls = self.invoke("--no-discord")
        self.assertNotIn("CALL discord-bot", calls)
        self.assertNotIn(self.shas[0], calls)
        self.assertIn(self.shas[1], calls)
        self.assertEqual(self.invoke("--no-gh", "--no-discord")[2], "")

    def test_seed_suppresses_only_the_baseline_and_all_hits_is_read_only(self):
        args = ("--gh-repo", "owner/private")
        self.assertEqual(self.invoke(*args, "--seed", status=0)[2], "")
        saved = self.state.read_bytes()
        out, _, calls = self.invoke(*args)
        self.assertIn(self.shas[0], out)
        self.assertEqual(calls, "")
        self.write(self.file, 1)
        self.assertIn("CALL gh", self.invoke(*args, "--all-hits")[2])
        self.assertEqual(saved, self.state.read_bytes())

    def test_scan_failure_does_not_retire_findings(self):
        self.invoke("--gh-repo", "owner/private")
        saved = self.state.read_bytes()
        self.root.rename(self.home / "unmounted")
        out, err, _ = self.invoke(status=2)
        self.assertNotIn("clean", out)
        self.assertIn("WARNING", err)
        self.assertEqual(saved, self.state.read_bytes())

    def test_partial_scan_preserves_old_and_new_findings(self):
        args = ("--days", "1", "--gh-repo", "owner/private")
        self.invoke(*args)
        self.file.unlink()
        self.file.symlink_to(self.home / "missing")
        second = self.root / "two.jsonl"
        self.write(second, 1)
        out, err, calls = self.invoke(*args)
        self.assertIn("WARNING", err)
        self.assertIn(self.shas[1], out)
        self.assertIn("CALL gh", calls)
        self.assertIn(self.shas[0], self.state.read_text())
        os.utime(second, (1, 1))
        self.file.unlink()
        out, _, calls = self.invoke(*args)
        self.assertIn(self.shas[1], out)
        self.assertNotIn("CALL gh", calls)

    def test_seed_never_sends_and_failed_scans_never_look_clean(self):
        (self.root / "broken.jsonl").symlink_to(self.home / "missing")
        _, err, calls = self.invoke("--seed", "--gh-repo", "owner/private", status=2)
        self.assertIn("WARNING", err)
        self.assertEqual(calls, "")
        self.assertFalse(self.state.exists())

    def test_flags_override_environment_and_selftest_requires_an_explicit_issue(self):
        self.env.update(SESSION_CRED_SCAN_GH_REPO="org/default",
                        SESSION_CRED_SCAN_DISCORD_CHANNEL="default")
        args = ("--gh-repo", "team/incidents", "--discord-channel", "review")
        self.assertEqual(self.invoke(*args, "--selftest", status=2)[2], "")
        _, _, calls = self.invoke(*args, "--selftest", "--gh-issue", "42", status=0)
        self.assertIn("comment\n42\n--repo\nteam/incidents", calls)
        self.assertIn("post\nreview", calls)
        self.assertNotIn("default", calls)
        self.assertFalse(self.state.exists())

    def test_filename_and_state_never_expose_values(self):
        self.file.rename(self.root / (self.values[1] + ".jsonl"))
        self.invoke("--gh-repo", "team/incidents", "--discord-channel", "review")
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)

    def test_only_the_delivered_batch_is_marked_reported(self):
        self.values = ["AK" + "IA" + f"{i:016}" for i in range(101)]
        self.write(self.file, *range(len(self.values)))
        for count in (100, 1, 0):
            out, _, calls = self.invoke("--gh-repo", "team/incidents")
            self.assertEqual(out.count("sha256="), len(self.values))
            self.assertEqual(calls.count("sha256="), count)
            self.assertEqual(calls.count("CALL gh"), int(count > 0))

    def test_pem_mentions_and_empty_blocks_are_not_exposures(self):
        for kind in ("", "RSA ", "OPENSSH ", "EC ", "PGP "):
            header = "-----BE" + "GIN " + kind + "PRIVATE " + "KEY-----"
            end = header.replace("BEGIN", "END")
            mentions = [
                header, header + "\n" + end, header + r"\n" + end,
                header + "\n\t\n" + end,
                "The line `" + header + "` is a header only.",
                'marker = "' + header + '"',
                "label (" + header + ")",
                'grep "^' + header + '$" input',
            ]
            self.file.write_text("".join(json.dumps({"message": m}) + "\n" for m in mentions))
            with self.subTest(kind=kind):
                self.assertEqual(self.invoke("--quiet", status=0), ("", "", ""))
        self.file.write_text(json.dumps(header) + "\n" + json.dumps(header) + '\n{"ok":1}\n')
        self.assertEqual(self.invoke("--quiet", status=0), ("", "", ""))

    def test_pem_without_a_body_line_is_not_a_hit(self):
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        end = header.replace("BEGIN", "END")
        fragment = base64.b64encode(bytes([67, 239, 252])).decode()
        spaced = base64.b64encode(b"ABCDEF").decode().lower()
        samples = [
            "Key body: " + fragment + "\n" + end,
            spaced[:4] + " " + spaced[4:] + "\n" + end,
            "foo(abc)", "This is a header in a document.",
            "[REDACTED]", end.replace("END", "END RSA"), end + "extra",
            # #498 / #712: scanner sources and tests with marker text and short test values.
            'body = "QUJD" * 8\n' + "QUJD" * 8, "grep -n PRIVATE scan_session_creds.py\n" + "ab12" * 9,
        ]
        for case, text in enumerate([header, header + "\n \n"] +
                                    [header + "\n" + s for s in samples]):
            with self.subTest(case=case):
                self.file.write_text(text)
                self.assertEqual(self.invoke("--quiet", status=0), ("", "", ""))

    def test_pem_material_survives_raw_and_escaped_line_breaks_and_truncation(self):
        material = base64.b64encode(bytes(range(48))).decode()
        self.values.append(material)
        for kind in ("", "RSA ", "OPENSSH ", "EC ", "PGP "):
            header = "-----BE" + "GIN " + kind + "PRIVATE " + "KEY-----"
            end = header.replace("BEGIN", "END")
            complete = header + "\n" + material + "\n" + end
            hits = [
                complete, json.dumps(complete), json.dumps(json.dumps(complete)),
                header + "\n\n  \n" + material, header + r"\r\n\r\n" + material,
                header + "\nThis looks like prose.\n" + material,
                header + "\n]\n" + material, header + r"\n[REDACTED]\n" + material,
                header + "\n'" + material + "'",
                '"' + header + '"\n\n"' + material + '"',
                json.dumps("```\n" + header + "\n" + material + "\n```"),
                json.dumps('"' + header + '"\n\n"' + material + '"'),
                # Line prefixes from Read, cat -n, grep -n and diff, and a flattened block.
                "     1\u2192" + header + "\n     2\u2192" + material,
                "     1\t" + header + "\n     2\t" + material,
                "1:" + header + "\n2:" + material, "+" + header + "\n+" + material,
                header + " " + material + " " + end,
            ]
            misses = [
                header + r"\n" + material[:6], header + "\n" + material[:3],
                header + material[:10], header + "\n" + material[:39],
                header + "\nThis is prose.\nFIELD  <name>  -> [REDACTED: 20 chars]\n" + material[:4],
                header + "\n'" + material[:8] + "'",
                '"' + header + '"\n\n"' + material[:8] + '"',
                header + "\n?!",
                header + "\n" + material[:39] + "\n" + end,
            ]
            for i, text in enumerate(hits):
                with self.subTest(kind=kind, hit=i):
                    self.file.write_text(text)
                    out, _, _ = self.invoke("--quiet")
                    self.assertIn("line=1 private_key", out)
                    self.assertEqual(out.count("private_key"), 1)
                    self.assertNotRegex(out, rf"\blen={len(header)}\b")
            for i, text in enumerate(misses):
                with self.subTest(kind=kind, miss=i):
                    self.file.write_text(text)
                    self.assertEqual(self.invoke("--quiet", status=0), ("", "", ""))

    def test_pem_filter_preserves_other_hits_and_multiple_headers(self):
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        payload = ["QUJD" * 10, "REVG" * 10]
        self.values.extend(payload)
        self.file.write_text(json.dumps([header, self.values[0]]) + "\n" +
                             json.dumps([header + "\n" + body for body in payload]) + "\n")
        out, _, calls = self.invoke("--gh-repo", "team/incidents")
        self.assertIn(self.shas[0], out)
        self.assertEqual(out.count("line=2 private_key"), 2)
        self.assertEqual(calls.count("private_key"), 2)

    def test_legacy_pem_digest_finds_aged_material_without_suppressing_delivery(self):
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        old = hashlib.sha256(header.encode()).hexdigest()[:8]
        self.state.parent.mkdir()
        self.state.write_text(old + "\n")
        self.file.write_text(header + "\n" + "QUJD" * 10)
        os.utime(self.file, (1, 1))
        args = ("--days", "1", "--gh-repo", "team/incidents")
        out, _, calls = self.invoke(*args)
        self.assertIn("private_key", out)
        self.assertIn("CALL gh", calls)
        self.assertNotIn(old, self.state.read_text())
        self.assertNotIn("CALL gh", self.invoke(*args)[2])

    def test_open_marker_in_an_over_limit_line_fails_closed(self):
        # Only 512 characters after a marker are read in a windowed line.
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        for text in ("x" + header + " " * 8_000_001 + "\n",
                     header + "\n" + " " * 8_000_001 + "QUJD" * 10 + "\n"):
            with self.subTest(size=len(text)):
                self.file.write_text(text)
                out, err, _ = self.invoke("--quiet")
                self.assertIn("line=1 private_key", out)
        # Two such files keep distinct fingerprints, so neither hides the other.
        self.file.write_text("x" + header + " " * 8_000_001 + "\n")
        (self.root / "two.jsonl").write_text("y" + header + " " * 8_000_001 + "\n")
        out, _, _ = self.invoke("--quiet")
        shas = re.findall(r"private_key sha256=([0-9a-f]{8})", out)
        self.assertEqual(len(set(shas)), 2)
        # The fingerprint follows the content, not the path.
        (self.root / "two.jsonl").rename(self.root / "moved.jsonl")
        moved = re.findall(r"private_key sha256=([0-9a-f]{8})", self.invoke("--quiet")[0])
        self.assertEqual(sorted(moved), sorted(shas))

    def test_long_blank_pem_continuation_stays_visible(self):
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        self.file.write_text(header + "\n" + "QUJD" * 10 + "\n" + (" " * 8_000_001))
        out, err, _ = self.invoke()
        self.assertIn("line=1 private_key", out)
        self.assertNotIn("scan incomplete", err)
        self.assertNotIn("oversized", err)

    def digests(self, out):
        matches = re.findall(r"\back=([0-9a-f]{64})\b", out)
        self.assertEqual(len(matches), out.count("file="))
        return matches

    def test_ack_requires_explicit_opt_in_and_counts_even_when_quiet(self):
        digest, = self.digests(self.invoke()[0])
        self.ack.write_text(digest + "\n")
        self.assertIn(digest, self.invoke()[0])
        self.env["SESSION_CRED_SCAN_ACK_FILE"] = str(self.ack)
        self.env["SESSION_CRED_SCAN_GH_REPO"] = "team/incidents"
        self.env["SESSION_CRED_SCAN_DISCORD_CHANNEL"] = "review"
        out, err, calls = self.invoke("--quiet", status=0)
        self.assertEqual(out.strip(), "Acknowledged hits suppressed: 1")
        self.assertEqual((err, calls), ("", ""))
        out, _, calls = self.invoke("--all-hits")
        self.assertIn("Acknowledged hits suppressed: 0", out)
        self.assertIn(digest, out)
        self.assertIn("CALL gh", calls)
        self.assertEqual(self.ack.read_text(), digest + "\n")
        os.utime(self.file, (1, 1))
        self.ack.write_text("")
        self.assertIn(digest, self.invoke("--days", "1")[0])

    def test_ack_is_bound_to_file_line_position_and_whole_record(self):
        self.write(self.file, 0, 0)
        one, two = self.digests(self.invoke()[0])
        self.assertNotEqual(one, two)
        self.ack.write_text(one + "\n")
        args = ("--ack-file", str(self.ack))
        out, _, _ = self.invoke(*args)
        self.assertEqual(self.digests(out), [two])
        self.assertIn("Acknowledged hits suppressed: 1", out)
        original = self.file.read_text()
        self.ack.write_text(one + "\n" + two + "\n")
        self.file.write_text(original + original)
        other = self.root / "copy.jsonl"
        other.write_text(original)
        out, _, _ = self.invoke(*args)
        self.assertIn("Acknowledged hits suppressed: 2", out)
        self.assertEqual(len(set(self.digests(out))), 4)
        other.unlink()
        self.file.write_text(original.rstrip() + " \n")
        out, _, _ = self.invoke(*args)
        self.assertIn("Acknowledged hits suppressed: 0", out)
        self.assertNotIn(one, out)
        self.write(self.file, 0, 1)
        self.assertIn(self.shas[1], self.invoke(*args)[0])

    def test_bad_ack_file_never_suppresses_even_the_valid_rows(self):
        digest, = self.digests(self.invoke()[0])
        self.env["SESSION_CRED_SCAN_ACK_FILE"] = str(self.ack)
        self.ack.write_text(digest + "\n")
        broken = self.home / "bad-ack"
        for invalid in (None, digest + "\n" + self.shas[0] + "\n", "not a digest\n"):
            if invalid is not None:
                broken.write_text(invalid)
            out, err, _ = self.invoke("--ack-file", str(broken), "--gh-repo", "team/incidents")
            self.assertIn(digest, out)
            self.assertIn("WARNING", err)
            self.assertIn("Acknowledged hits suppressed: 0", out)

    def test_ack_is_read_only_and_separate_from_the_scanner_cache(self):
        digest, = self.digests(self.invoke()[0])
        self.ack.write_text(digest + "\n")
        alias = self.home / "alias"
        alias.symlink_to(self.ack)
        self.assertIn(digest, self.invoke("--ack-file", str(alias))[0])
        saved = self.state.read_bytes()
        self.invoke("--ack-file", str(self.state), status=2)
        self.assertEqual(saved, self.state.read_bytes())
        self.assertEqual(self.ack.read_text(), digest + "\n")

    def test_ack_still_applies_when_another_file_cannot_be_read(self):
        digest, = self.digests(self.invoke()[0])
        self.ack.write_text(digest + "\n")
        (self.root / "busy.jsonl").symlink_to(self.home / "vanished")
        args = ("--ack-file", str(self.ack), "--gh-repo", "team/incidents")
        out, err, calls = self.invoke(*args, status=2)
        self.assertEqual(out.strip(), "Acknowledged hits suppressed: 1")
        self.assertEqual(calls, "")
        self.assertIn("scan incomplete (1 errors: FileNotFoundError=1)", err)
        self.assertNotIn(str(self.home), err)
        # Negative control: without the ack the same partial scan reports and files.
        self.ack.write_text("")
        out, err, calls = self.invoke(*args)
        self.assertEqual(self.digests(out), [digest])
        self.assertIn("Acknowledged hits suppressed: 0", out)
        self.assertIn("CALL gh", calls)

    def test_readable_long_line_does_not_void_acks(self):
        second = self.root / "two.jsonl"
        self.write(second, 1)
        self.ack.write_text("".join(d + "\n" for d in self.digests(self.invoke()[0])))
        args = ("--ack-file", str(self.ack), "--gh-repo", "team/incidents")
        self.assertIn("Acknowledged hits suppressed: 2", self.invoke(*args, status=0)[0])
        with self.file.open("a") as f:
            f.write(" " * 8_000_001 + "\n")
        out, err, calls = self.invoke(*args, status=0)
        # A line that was actually read stays covered by its acknowledgement.
        self.assertIn("Acknowledged hits suppressed: 2", out)
        self.assertNotIn(self.shas[0], out)
        self.assertNotIn(self.shas[1], out)
        self.assertEqual(calls, "")
        self.assertNotIn("scan incomplete", err)
        self.assertNotIn("oversized", err)

    def test_acks_made_on_cut_pem_records_never_hide_them(self):
        # A complete read of the same bytes stays acknowledged. Appending a body must not.
        header = "-----BE" + "GIN PRIVATE " + "KEY-----\n" + "QUJD" * 10
        footer = "-----END PRIVATE " + "KEY-----"
        body = "REVG" * 10 + "\n" + footer + "\n"
        cases = (
            (header + "\n", header + "\n" + " " * 8_000_001),
            (header + "\n" + " " * 8_000_001 + "\n", header + "\n" + " " * 8_000_001 + "\n" + body),
            (header + "\n" + "\t" * 8_000_001 + "\r\n", header + "\n" + "\t" * 8_000_001 + "\r\n" + body),
            (header + "\n" + " " * 8_000_001 + "\n" + footer + "extra\n",
             header + "\n" + " " * 8_000_001 + "\n" + footer + "extra\n" + body),
        )
        args = ("--ack-file", str(self.ack), "--gh-repo", "team/incidents")
        for n, (acked, later) in enumerate(cases, 1):
            with self.subTest(case=f"{n}/{len(cases)}"):
                self.state.unlink(missing_ok=True)
                self.file.write_text(acked)
                self.ack.write_text("".join(d + "\n" for d in self.digests(self.invoke(status=None)[0])))
                # The same bytes are a complete scan now, so the ack holds.
                out, err, calls = self.invoke(*args, status=0)
                self.assertIn("Acknowledged hits suppressed: 1", out)
                self.assertNotIn("private_key", out)
                self.assertNotIn("scan incomplete", err)
                self.assertEqual(calls, "")
                # Appending a body changes the record. The old ack must not hide it.
                self.file.write_text(later)
                out, err, calls = self.invoke(*args)
                self.assertIn("Acknowledged hits suppressed: 0", out)
                self.assertEqual(out.count("private_key"), 1)
                self.assertNotIn("scan incomplete", err)
                self.assertIn("CALL gh", calls)

    def test_full_scan_ack_never_covers_a_body_appended_after_a_short_separator(self):
        header = "-----BE" + "GIN PRIVATE " + "KEY-----\n" + "QUJD" * 10
        footer = "-----END PRIVATE " + "KEY-----"
        body = "REVG" * 10 + "\n" + footer + "\n"
        cases = (" \t \r\n", "\n", "\n" + footer + "extra\n")
        args = ("--ack-file", str(self.ack), "--gh-repo", "team/incidents")
        for n, separator in enumerate(cases, 1):
            with self.subTest(case=f"{n}/{len(cases)}"):
                self.state.unlink(missing_ok=True)
                self.file.write_text(header + "\n" + separator)
                digest, = self.digests(self.invoke()[0])
                self.ack.write_text(digest + "\n")
                # Positive control: the exact record stays acknowledged.
                self.assertIn("Acknowledged hits suppressed: 1", self.invoke(*args, status=0)[0])
                self.file.write_text(header + "\n" + separator + body)
                out, _, calls = self.invoke(*args)
                self.assertIn("Acknowledged hits suppressed: 0", out)
                self.assertEqual(calls.count("CALL gh"), 1)

    def test_read_error_mid_file_keeps_hits_found_before_it(self):
        spec = importlib.util.spec_from_file_location("scanner_under_test", SCANNER)
        scanner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scanner)
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        cases = (
            [json.dumps([self.values[0]]) + "\n"],
            [header + "\n", "QUJD" * 10 + "\n", " " * 8_000_001 + "\n"],
        )

        class Failing:
            """Return every byte, then raise. The scan has the whole file and still errors."""

            def __init__(self, data):
                self.data = data
                self.pos = 0

            def read(self, n):
                if self.pos >= len(self.data):
                    raise OSError(errno.EIO, "synthetic read failure")
                chunk = self.data[self.pos:self.pos + n]
                self.pos += len(chunk)
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        real_open = open
        for n, lines in enumerate(cases, 1):
            data = "".join(lines)
            self.file.write_text(data)
            digests = self.digests(self.invoke(status=None)[0])
            self.ack.write_text("".join(d + "\n" for d in digests))
            for mode in (("--ack-file", str(self.ack)), ("--all-hits",)):
                with self.subTest(case=f"{n}/{len(cases)}", mode=mode[0]):
                    fake = lambda path, *a, data=data, **k: (
                        Failing(data) if str(path) == str(self.file) else real_open(path, *a, **k))
                    argv = ["scan", "--root", str(self.root), "--state", str(self.state),
                            "--no-gh", "--no-discord", *mode]
                    out, err = io.StringIO(), io.StringIO()
                    with mock.patch.object(scanner, "open", fake, create=True), \
                            mock.patch.object(sys, "argv", argv), \
                            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        status = scanner.main()
                    self.assertEqual(status, 1)
                    self.assertEqual(self.digests(out.getvalue()), digests)
                    self.assertIn("OSError=1", err.getvalue())
                    for value in self.values:
                        self.assertNotIn(value, out.getvalue() + err.getvalue())

    def test_partial_scan_with_acks_keeps_issue_deduplication(self):
        args = ("--ack-file", str(self.ack), "--gh-repo", "team/incidents")
        self.assertIn("CALL gh", self.invoke(*args)[2])
        second = self.root / "two.jsonl"
        self.write(second, 1)
        out, _, calls = self.invoke(*args)
        self.assertEqual(len(self.digests(out)), 2)
        acked, = (self.digests(row)[0] for row in out.splitlines() if self.shas[1] in row)
        self.ack.write_text(acked + "\n")
        # The first file's issue is already filed; it vanishes while another hit is acknowledged.
        original = self.file.read_text()
        self.file.unlink()
        self.file.symlink_to(self.home / "vanished")
        out, err, calls = self.invoke(*args, status=2)
        self.assertIn("Acknowledged hits suppressed: 1", out)
        self.assertIn("FileNotFoundError=1", err)
        self.assertIn(self.shas[0], self.state.read_text())
        self.file.unlink()
        self.file.write_text(original)
        out, _, calls = self.invoke(*args)
        self.assertIn(self.shas[0], out)
        self.assertNotIn("CALL gh", calls)

    def test_ack_cannot_hide_new_material_in_a_pem_continuation(self):
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        block = header + "\n\n" + "QUJD" * 10 + "\n" + "REVG" * 10 + "\n" + header.replace("BEGIN", "END")
        self.file.write_text(block)
        digest, = self.digests(self.invoke()[0])
        self.ack.write_text(digest + "\n")
        args = ("--ack-file", str(self.ack))
        self.invoke(*args, status=0)
        for changed in (block.replace("REVG", "QUJD"), block.replace("\n\n", "\n")):
            self.file.write_text(changed)
            self.assertNotIn(digest, self.invoke(*args)[0])

    def test_window_overlap_exceeds_fixed_patterns(self):
        scanner = load_scanner()
        fixed = (
            len("-----BEGIN OPENSSH PRIVATE KEY-----"),
            len("AIza") + 35,
            len("AKIA") + 16,
        )
        self.assertEqual(scanner.WINDOW_OVERLAP, max(fixed) + 1)
        self.assertGreater(scanner.WINDOW_OVERLAP, scanner.BENIGN_LEFT)
        jwt = " eyJ" + "a" * 80 + ".eyJ" + "b" * 80 + "." + "c" * 80
        matched = re.compile(scanner.PATS["jwt"]).search(jwt)
        self.assertEqual(matched.end() - matched.start(), len(jwt.strip()))

    def test_each_pattern_hits_a_short_line(self):
        samples = [
            "sk-" + "ant-api03-" + "a" * 80,
            "sk-" + "b" * 40,
            "sk_" + "live_" + "c" * 24,
            "aws_secret_access_key=" + "d" * 40,
            "ghp_" + "e" * 36,
            "AIza" + "f" * 35,
            "xoxb-" + "1" * 10 + "-" + "a" * 20,
            "eyJ" + "g" * 20 + ".eyJ" + "h" * 30 + "." + "i" * 20,
        ]
        self.values.extend(samples)
        self.file.write_text("".join(json.dumps(sample) + "\n" for sample in samples))
        out, _, _ = self.invoke()
        for name in ("anthropic_key", "openai_key", "stripe_live", "aws_secret",
                     "gh_token", "google_api", "slack_token", "jwt"):
            self.assertIn(f" {name} ", out)
        # sk-ant-api03-... is also an openai-shaped token. Both must be reported.
        self.assertGreaterEqual(out.count(" openai_key "), 2)
        self.assertEqual(out.count(" anthropic_key "), 1)

    def test_long_jwt_payload_on_a_short_line_still_hits(self):
        payload = "eyJ" + "a" * 20 + ".eyJ" + "b" * 9000 + "." + "c" * 20
        self.values.append(payload)
        self.assertLess(len(payload), 8_000_000)
        self.file.write_text(" " + payload + "\n")
        out, err, _ = self.invoke()
        self.assertEqual(out.count(" jwt "), 1)
        self.assertNotIn("oversized", err)
        self.assertNotIn("scan incomplete", err)

    def test_hit_inside_a_nine_megabyte_line_and_on_the_window_edge(self):
        scanner = load_scanner()
        jwt = "eyJ" + "g" * 20 + ".eyJ" + "h" * 30 + "." + "i" * 20
        self.values.append(jwt)
        start = scanner.WINDOW_CHARS - (len(jwt) - 8)
        self.assertGreater(start + len(jwt), scanner.WINDOW_CHARS)
        self.assertGreater(scanner.WINDOW_CHARS - start, scanner.BENIGN_LEFT)
        buf = bytearray(b" " * 9_000_000)
        buf[start:start + len(jwt)] = jwt.encode()
        key = self.values[0].encode()
        buf[1_000_000:1_000_000 + len(key)] = key
        self.file.write_bytes(buf + b"\n")
        out, err, _ = self.invoke(timeout=60)
        self.assertIn(f" {self.shas[0]} ", out.replace("sha256=", ""))
        self.assertEqual(out.count(" aws_akia "), 1)
        self.assertEqual(out.count(" jwt "), 1)
        self.assertNotIn("scan incomplete", err)
        self.assertNotIn("oversized", err)

    def test_pem_block_across_the_window_and_read_edges(self):
        scanner = load_scanner()
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        body = "QUJD" * 10
        self.values.append(body)
        block = header + "\\n" + body + "\\n" + header.replace("BEGIN", "END")
        spots = (scanner.WINDOW_CHARS - 10, scanner.READ_CHUNK * 8 - 20)
        buf = bytearray(b" " * (spots[1] + len(block) + 50))
        for at in spots:
            buf[at:at + len(block)] = block.encode()
        self.file.write_bytes(buf + b"\n")
        out, err, _ = self.invoke(timeout=60)
        self.assertEqual(out.count(" private_key "), 2)
        self.assertNotIn("scan incomplete", err)

    def test_acked_hit_in_a_long_line_stays_acked(self):
        scanner = load_scanner()
        key = self.values[0]
        text = (" " * 100) + key + (" " * (scanner.MAX_BYTES + 50)) + "\n"
        self.file.write_text(text)
        out, _, _ = self.invoke(timeout=60)
        digest, = self.digests(out)
        file_id = hashlib.sha256(os.fsencode(os.path.abspath(self.file))).hexdigest()[:16]
        line_hash = hashlib.sha256(text.encode()).digest()
        self.assertEqual(digest, scanner.ack_digest(file_id, 1, 100, "aws_akia", line_hash))
        self.ack.write_text(digest + "\n")
        args = ("--ack-file", str(self.ack))
        out, err, _ = self.invoke(*args, status=0, timeout=60)
        self.assertIn("Acknowledged hits suppressed: 1", out)
        self.assertNotIn(self.shas[0], out)
        self.assertNotIn("scan incomplete", err)
        shifted = (" " * 101) + key + (" " * (scanner.MAX_BYTES + 50)) + "\n"
        self.file.write_text(shifted)
        self.assertNotIn(digest, self.invoke(*args, timeout=60)[0])

    def test_unreadable_long_line_stays_an_error(self):
        scanner = load_scanner()
        prefix = json.dumps([self.values[0]]) + "\n"
        secret = self.values[1]
        long_line = ("x" * 100) + secret + ("y" * (scanner.MAX_BYTES + scanner.READ_CHUNK))
        data = prefix + long_line
        fail_after = len(prefix) + scanner.MAX_BYTES + 100
        self.assertGreater(fail_after, len(prefix) + 100 + len(secret))
        self.assertLess(fail_after, len(data))
        other_key = "AK" + "IA" + "M" * 16
        self.values.append(other_key)
        other_sha = hashlib.sha256(other_key.encode()).hexdigest()[:8]
        second = self.root / "two.jsonl"
        second.write_text(json.dumps([other_key]) + "\n")
        self.file.write_text(prefix)
        acks = self.digests(self.invoke()[0])
        self.ack.write_text("".join(item + "\n" for item in acks))
        self.state.unlink(missing_ok=True)

        class Failing:
            def __init__(self, payload, stop):
                self.payload = payload
                self.stop = stop
                self.pos = 0

            def read(self, n):
                if self.pos >= self.stop:
                    raise OSError(errno.EIO, "synthetic read failure")
                n = min(n, self.stop - self.pos)
                chunk = self.payload[self.pos:self.pos + n]
                self.pos += len(chunk)
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        real_open = open

        def fake(path, *args, **kwargs):
            if str(path) == str(self.file):
                return Failing(data, fail_after)
            return real_open(path, *args, **kwargs)

        argv = ["scan", "--root", str(self.root), "--state", str(self.state),
                "--ack-file", str(self.ack), "--no-gh", "--no-discord"]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(scanner, "open", fake, create=True), \
                mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            status = scanner.main()
        text = out.getvalue()
        self.assertEqual(status, 1, err.getvalue())
        self.assertIn("OSError=1", err.getvalue())
        self.assertIn(self.shas[0], text)
        self.assertNotIn(self.shas[1], text)
        self.assertNotIn(other_sha, text)
        self.assertIn("Acknowledged hits suppressed: 1", text)
        for value in self.values:
            self.assertNotIn(value, text + err.getvalue())

    def test_two_roots(self):
        other = self.home / "more-sessions"
        other.mkdir()
        second = other / "two.jsonl"
        self.write(second, 1)
        out, _, _ = self.invoke("--root", str(other))
        self.assertIn(self.shas[0], out)
        self.assertIn(self.shas[1], out)
        self.assertEqual(out.count(" sha256="), 2)

    def test_omitted_root_defaults_to_claude_projects(self):
        scanner = load_scanner()
        seen = []

        def collect(root, files, visited, errors):
            seen.append(root)

        argv = ["scan", "--all-hits", "--quiet", "--no-gh", "--no-discord",
                "--state", str(self.state)]
        with mock.patch.object(scanner, "_collect_root", collect), \
                mock.patch.dict(os.environ, {"HOME": str(self.home)}), \
                mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            status = scanner.main()
        self.assertEqual(status, 0)
        self.assertEqual(seen, [str(self.home / ".claude" / "projects")])

    def test_prefilter_keeps_the_same_hits(self):
        scanner = load_scanner()
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        samples = [
            "nothing to see here\n",
            " " + self.values[0] + "\n",
            header + "\n" + "QUJD" * 10 + "\n",
            "z" * 30 + "\n",
        ]
        path = self.root / "filtered.jsonl"
        path.write_text("".join(samples))
        file_id = "fedcba9876543210"

        def collect():
            return [(h.line, h.pattern, h.sha, h.size, h.ack) for h in scanner.scan_file(path, file_id, [])]

        scanner.PREFILTER_ENABLED = True
        on = collect()
        scanner.PREFILTER_ENABLED = False
        off = collect()
        self.assertEqual(on, off)
        self.assertTrue(any(item[1] == "aws_akia" for item in on))
        self.assertTrue(any(item[1] == "private_key" for item in on))


if __name__ == "__main__":
    unittest.main()
