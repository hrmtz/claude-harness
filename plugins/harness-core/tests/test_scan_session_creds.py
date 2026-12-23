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

    def invoke(self, *args, status=1):
        self.calls.write_text("")
        result = subprocess.run(
            [sys.executable, SCANNER, "--root", self.root, "--state", self.state, *args],
            capture_output=True, text=True, timeout=10, env=self.env,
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

    def test_ambiguous_pem_inputs_remain_hits(self):
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        end = header.replace("BEGIN", "END")
        fragment = base64.b64encode(bytes([67, 239, 252])).decode()
        spaced = base64.b64encode(b"ABCDEF").decode().lower()
        samples = [
            "Key body: " + fragment + "\n" + end,
            spaced[:4] + " " + spaced[4:] + "\n" + end,
            "foo(abc)", "This is a header in a document.",
            "[REDACTED]", end.replace("END", "END RSA"), end + "extra",
        ]
        for case, text in enumerate([header, header + "\n \n"] +
                                    [header + "\n" + s for s in samples]):
            with self.subTest(case=case):
                self.file.write_text(text)
                out, _, _ = self.invoke("--quiet")
                self.assertIn("line=1 private_key", out)

    def test_pem_material_survives_raw_and_escaped_line_breaks_and_truncation(self):
        material = base64.b64encode(bytes(range(48))).decode()
        self.values.append(material)
        for kind in ("", "RSA ", "OPENSSH ", "EC ", "PGP "):
            header = "-----BE" + "GIN " + kind + "PRIVATE " + "KEY-----"
            end = header.replace("BEGIN", "END")
            complete = header + "\n" + material + "\n" + end
            cases = [
                complete, json.dumps(complete), json.dumps(json.dumps(complete)),
                header + "\n\n  \n" + material, header + r"\r\n\r\n" + material,
                header + r"\n" + material[:6], header + "\n" + material[:3],
                header + material[:10], header + "\nThis looks like prose.\n" + material,
                header + "\n]\n" + material, header + r"\n[REDACTED]\n" + material,
                header + "\nThis is prose.\nFIELD  <name>  -> [REDACTED: 20 chars]\n" + material[:4],
                header + "\n'" + material[:8] + "'",
                header + '\n"' + material[:8] + '"',
                '"' + header + '"\n\n"' + material[:8] + '"',
                header + "\n?!",
            ]
            for i, text in enumerate(cases):
                with self.subTest(kind=kind, case=i):
                    self.file.write_text(text)
                    out, _, _ = self.invoke("--quiet")
                    self.assertIn("line=1 private_key", out)
                    self.assertEqual(out.count("private_key"), 1)
                    if i != len(cases) - 1:
                        self.assertNotRegex(out, rf"\blen={len(header)}\b")

    def test_pem_filter_preserves_other_hits_and_multiple_headers(self):
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        payload = ["QUJD" * 5, "REVG" * 5]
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
        self.file.write_text(header + "\n" + "QUJD" * 8)
        os.utime(self.file, (1, 1))
        args = ("--days", "1", "--gh-repo", "team/incidents")
        out, _, calls = self.invoke(*args)
        self.assertIn("private_key", out)
        self.assertIn("CALL gh", calls)
        self.assertNotIn(old, self.state.read_text())
        self.assertNotIn("CALL gh", self.invoke(*args)[2])

    def test_unreadable_pem_continuation_stays_visible(self):
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        self.file.write_text(header + "\n" + (" " * 8_000_001))
        out, err, _ = self.invoke()
        self.assertIn("line=1 private_key", out)
        self.assertIn("scan incomplete", err)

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

    def test_no_ack_applies_in_a_file_read_only_in_part(self):
        second = self.root / "two.jsonl"
        self.write(second, 1)
        self.ack.write_text("".join(d + "\n" for d in self.digests(self.invoke()[0])))
        args = ("--ack-file", str(self.ack), "--gh-repo", "team/incidents")
        self.assertIn("Acknowledged hits suppressed: 2", self.invoke(*args, status=0)[0])
        with self.file.open("a") as f:
            f.write(" " * 8_000_001 + "\n")
        out, err, calls = self.invoke(*args)
        # The fully read file keeps its ack; the cut file reports, including with --all-hits.
        self.assertIn("Acknowledged hits suppressed: 1", out)
        self.assertIn(self.shas[0], out)
        self.assertNotIn(self.shas[1], out)
        self.assertEqual(calls.count("CALL gh"), 1)
        self.assertIn("oversized line=1", err)
        self.assertIn(self.shas[0], self.invoke("--all-hits", "--ack-file", str(self.ack))[0])

    def test_acks_made_on_cut_pem_records_never_hide_them(self):
        # Reviewer repros of rounds 1-3; the base commit reports each one.
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        footer = header.replace("BEGIN", "END")
        body = "QUJD" * 8 + "\n" + footer + "\n"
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
                # Every text here holds an oversized line, so its file is read only in part.
                for text in (acked, later)[len(acked) < 8_000_000:]:
                    self.file.write_text(text)
                    out, err, calls = self.invoke(*args)
                    self.assertIn("Acknowledged hits suppressed: 0", out)
                    self.assertEqual(out.count("private_key"), 1)
                    self.assertIn("scan incomplete", err)

    def test_full_scan_ack_never_covers_a_body_appended_after_a_short_separator(self):
        header = "-----BE" + "GIN PRIVATE " + "KEY-----"
        footer = header.replace("BEGIN", "END")
        body = "QUJD" * 8 + "\n" + footer + "\n"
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
            [header + "\n", "QUJD" * 8 + "\n", " " * 8_000_001 + "\n"],
        )

        class Failing(io.StringIO):
            def __init__(self, lines):
                super().__init__()
                self.lines = iter(lines)

            def __next__(self):
                line = next(self.lines, None)
                if line is None:
                    raise OSError(errno.EIO, "synthetic read failure")
                return line

        real_open = open
        for n, lines in enumerate(cases, 1):
            self.file.write_text("".join(lines))
            digests = self.digests(self.invoke(status=None)[0])
            self.ack.write_text("".join(d + "\n" for d in digests))
            for mode in (("--ack-file", str(self.ack)), ("--all-hits",)):
                with self.subTest(case=f"{n}/{len(cases)}", mode=mode[0]):
                    fake = lambda path, *a, **k: (Failing(lines) if str(path) == str(self.file)
                                                  else real_open(path, *a, **k))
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
        block = header + "\n\n" + "QUJD" * 8 + "\n" + "REVG" * 8 + "\n" + header.replace("BEGIN", "END")
        self.file.write_text(block)
        digest, = self.digests(self.invoke()[0])
        self.ack.write_text(digest + "\n")
        args = ("--ack-file", str(self.ack))
        self.invoke(*args, status=0)
        for changed in (block.replace("REVG", "QUJD"), block.replace("\n\n", "\n")):
            self.file.write_text(changed)
            self.assertNotIn(digest, self.invoke(*args)[0])


if __name__ == "__main__":
    unittest.main()
