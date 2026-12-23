"""Regression tests for active writers and portable leak handling (#349)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest


HOOKS = Path(__file__).resolve().parents[1] / "hooks"
VALUE = "aZ_8" * 6
YAML = "SERVICE_" + 'SECRET: "' + VALUE + '"'


class ValueScrubTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "hooks"
        self.home.mkdir()
        (self.home.parent / "lib").symlink_to(HOOKS.parent / "lib")
        self.log = self.home / "session.jsonl"
        self.hook = self.home / "credential_value_scrub.sh"
        for name in ("lib.sh", "credential_patterns.sh"):
            shutil.copyfile(HOOKS / name, self.home / name)
        for script in HOOKS.glob("credential_value_scrub.*"):
            shutil.copyfile(script, self.home / script.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        # Reproduce a host without the setsid executable. No network tools.
        for tool in "bash cat date dirname grep head jq mkdir python3 sed sort tr awk".split():
            (self.bin / tool).symlink_to(shutil.which(tool))

    def invoke(self, text):
        payload = {"transcript_path": str(self.log), "session_id": "fixture",
                   "tool_input": {"command": "curl"}, "tool_response": {"stdout": text}}
        result = subprocess.run(
            ["bash", self.hook], input=json.dumps(payload), capture_output=True,
            env={"PATH": str(self.bin), "HOME": str(self.home)}, text=True,
            check=True, timeout=10,
        )
        self.assertNotIn(VALUE, result.stdout + result.stderr)
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]

    def append_during_filter(self, data, repeat=False):
        (self.home / "append").write_bytes(data)
        sed = self.bin / "sed"
        sed.rename(self.bin / "real-sed")
        sed.write_text("""#!/bin/sh
# Exercise the macOS sed script line limit on GNU sed too.
if [ "$1" = -E ]; then
    printf '%s\\n' "$2" | LC_ALL=C awk 'length > 2048 { exit 1 }' || exit 1
fi
real-sed "$@" || exit 1
if [ "$1" = -E ] && [ -s "$HOME/append" ]; then
    cat "$HOME/append" >> "$HOME/session.jsonl"
    """ + ("" if repeat else ': > "$HOME/append"') + """
fi
""")
        sed.chmod(0o700)

    def test_many_provider_rules_fit_bsd_sed_lines(self):
        # Together these rules exceed 2048 bytes if joined with semicolons.
        self.append_during_filter(b"")

        def output(userinfo, key):
            schemes = "postgresql postgres mysql mongodb mongodb+srv redis amqp libsql".split()
            dsns = [scheme + sep + userinfo + "@db.invalid"
                    for scheme in schemes for sep in ("://", "::")]
            return "\n".join(dsns + [key])

        label = "PRIVATE KEY-----"
        pem = "-----BEGIN " + label + "\n" + "aB2" * 24 + "\n-----END " + label
        text = output("fixture:" + VALUE, pem)
        self.log.write_text(json.dumps({"out": text}) + "\n")
        self.assertIn("sanitized", self.invoke(text))
        self.assertEqual(json.loads(self.log.read_text()),
                         {"out": output("<REDACTED>:<REDACTED>", "<REDACTED>")})

    def test_open_writer_keeps_appending_to_the_visible_transcript(self):
        # Append after the filter has consumed its input, then again via an old fd.
        self.append_during_filter(b'{"during":true}\n')
        self.log.write_bytes(json.dumps({"output": YAML}).encode() + b"\n")
        before = self.log.stat()
        with self.log.open("ab", buffering=0) as writer:
            context = self.invoke(YAML)
            writer.write(b'{"next":true}\n')
        self.assertIn("sanitized", context)
        records = [json.loads(line) for line in self.log.read_bytes().splitlines()]
        self.assertEqual(records, [{"output": YAML.replace(VALUE, "<REDACTED>")},
                                   {"during": True}, {"next": True}])
        self.assertEqual(self.log.stat().st_ino, before.st_ino)
        tail = b'{"during":true}\n{"next":true}\n'
        self.assertEqual(self.log.read_bytes()[before.st_size:], tail)
        self.assertEqual(list(self.home.glob("session*")), [self.log])

    def test_rechecks_appended_values_and_the_previous_partial_record(self):
        first = json.dumps({"first": YAML}).encode() + b"\n"
        second = json.dumps({"split": YAML}).encode() + b"\n"
        cut = second.index(VALUE.encode()) + 16
        self.log.write_bytes(first + second[:cut])
        self.append_during_filter(second[cut:] + json.dumps({"new": YAML}).encode() + b"\n")
        self.assertIn("sanitized", self.invoke(YAML))
        records = [json.loads(line) for line in self.log.read_bytes().splitlines()]
        self.assertEqual(records, [{field: YAML.replace(VALUE, "<REDACTED>")}
                                   for field in ("first", "split", "new")])

    def test_continuous_growth_cannot_report_a_clean_tail(self):
        row = json.dumps({"out": YAML}).encode() + b"\n"
        self.log.write_bytes(row)
        self.append_during_filter(row, repeat=True)
        self.assertIn("FAILED", self.invoke(YAML))
        self.assertGreater(self.log.stat().st_size, len(row))

    def test_short_match_cannot_overwrite_the_next_row(self):
        short = "amqp" + "://u:" + "p@db.invalid"
        first = json.dumps({"out": short}).encode() + b"\r\n"
        last = b'{"other":"untouched"}'
        self.log.write_bytes(first + last)
        self.assertIn("sanitized", self.invoke(short))
        result = self.log.read_bytes()
        self.assertEqual(result[len(first) - 2:], b"\r\n" + last)
        self.assertEqual(json.loads(result[:len(first)]), {"out": "<REDACTED>db.invalid"})

    def test_pending_escape_at_eof_survives_an_append(self):
        record = json.dumps({"out": YAML, "tail": "a\nb"}).encode()
        split = record.index(b"\\n") + 1
        self.log.write_bytes(record[:split])
        with self.log.open("ab") as writer:
            self.assertIn("sanitized", self.invoke(YAML))
            writer.write(record[split:] + b"\n")
        self.assertEqual(json.loads(self.log.read_bytes()),
                         {"out": YAML.replace(VALUE, "<REDACTED>"), "tail": "a\nb"})

    def test_references_in_earlier_rows_survive_an_assignment_scrub(self):
        # Each row needs its own reference check, even when the tool output has none.
        references = (
            "key: " + "ab19" * 10, "token_count: " + "9" * 22, "input_tokens: " + "9" * 18,
            "token_type: bearer_access_refresh", "secretName: my-app-tls-certificate",
            "key_name: release-2026-12-22", "ADVISORY_LOCK_KEY=1234567890123456789",
            "token = settings.service_access_token", "token = load_service_config(value)",
            "tool --private-key=/home/service/server.pem", "tool --auth-token-file=/home/service/config.json",
            "secrets:\n  a_long_settings_field: public",
        )
        earlier = "".join(json.dumps({"out": text}) + "\n" for text in references)
        self.log.write_text(earlier + json.dumps({"out": YAML}) + "\n")
        self.assertIn("sanitized", self.invoke(YAML))
        result = self.log.read_text()
        self.assertTrue(result.startswith(earlier))
        self.assertNotIn(VALUE, result)

    def test_followup_and_rotation_run_without_setsid(self):
        for script in ("credential_leak_followup.sh", "autorotate_leaked_cred.sh"):
            (self.home / script).write_text("""
exec python3 -c '
import json, os, sys
result = [os.getsid(0), os.environ["LEAK_SESSION_ID"], os.getenv("LEAK_ROLE"),
          os.getenv("LEAK_TRUST"), os.getenv("LEAK_SOURCE"), "HOOK_INPUT" in os.environ]
with open(sys.argv[1] + ".tmp", "w") as f:
    json.dump(result, f)
os.rename(sys.argv[1] + ".tmp", sys.argv[1] + ".done")
' "$0"
""")
        dsn = "postgresql" + "://fixture_role:" + VALUE + "@db.invalid/example"
        self.log.write_text(json.dumps({"output": dsn}) + "\n")
        self.invoke(dsn)
        deadline = time.monotonic() + 4
        while len(list(self.home.glob("*.done"))) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(list(self.home.glob("*.done"))), 2)
        for result in self.home.glob("*.done"):
            session, sid, role, trust, source, raw = json.loads(result.read_text())
            self.assertNotEqual(session, os.getsid(0))
            self.assertEqual(sid, "fixture")
            self.assertFalse(raw)
            if result.name.startswith("autorotate"):
                self.assertEqual((role, trust), ("fixture_role", "untrusted"))
            else:
                self.assertEqual(source, "value_scrub")

    def test_failed_filter_preserves_the_transcript_and_warns(self):
        sed = self.bin / "sed"
        sed.unlink()
        sed.write_text("#!/bin/sh\nexit 7\n")
        sed.chmod(0o700)
        original = json.dumps({"output": YAML}) + "\n"
        self.log.write_text(original)
        context = self.invoke(YAML)
        self.assertIn("FAILED", context)
        self.assertNotIn("safe to continue", context)
        self.assertEqual(self.log.read_text(), original)

    def test_no_confirmed_match_does_not_report_success(self):
        self.log.write_text('{"other":true}\n')
        context = self.invoke(YAML)
        self.assertIn("FAILED", context)
        self.assertNotIn("safe to continue", context)


if __name__ == "__main__":
    unittest.main()
