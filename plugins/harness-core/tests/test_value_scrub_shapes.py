"""Exercise the shipped PostToolUse hook against only private synthetic transcripts."""
import json
import os
import re
import sys
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from unittest.mock import patch
import unittest

HOOKS = Path(__file__).resolve().parents[1] / "hooks"


class ShapeHookTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.hooks = self.home / "hooks"
        self.hooks.mkdir()
        # Fixture deliberately excludes external incident/rotation scripts.
        for name in ("credential_value_scrub.sh", "credential_value_scrub.py",
                     "credential_scrub.py", "credential_shapes.py", "lib.sh"):
            shutil.copyfile(HOOKS / name, self.hooks / name)
        self.path = self.home / "session.jsonl"

    def run_hook(self, event):
        event["transcript_path"] = str(self.path)
        proc = subprocess.run(
            ["bash", self.hooks / "credential_value_scrub.sh"],
            input=json.dumps(event), text=True, capture_output=True, timeout=12,
            env={**os.environ, "HOME": str(self.home)},
        )
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(proc.stderr)
        return proc.stdout

    def test_shapes_manifest_free_decoded_output_and_open_appender(self):
        atom = "aB2" * 10
        cases = {
            "env": ("export Remote_TOKEN = ", atom + "example-S"),
            "hex": ("key: ", "a19b" * 12),
            "slack": ("", "xoxb-" + atom + "-more"),
            "tailscale": ("", "tskey-auth-" + atom),
            "huggingface": ("", "hf_" + atom),
            "github-finegrained": ("", "github_pat_" + atom * 2),
            "github-refresh": ("", "ghr_" + atom * 2),
            "age": ("", "AGE-SECRET-KEY-1" + "92A" * 18),
            "stripe": ("", "sk_live_" + atom),
            "discord": ("", "M" + "A" * 23 + "." + "B" * 6 + "." + "c" * 32),
            "telegram": ("", "12345678:" + "AA" + "b2" * 16 + "a"),
            "line-secret": ("LINE_CHANNEL_SECRET=", "b17c" * 8),
            "line-access": ("CHANNEL_ACCESS_TOKEN=", atom + "/+="),
        }
        controls = 'DEMO_TOKEN=your_api_key_here ALT_TOKEN=xxxx ANY_TOKEN=[REDACTED:env-secret-assign]'
        text = "\n".join(prefix + value for prefix, value in cases.values()) + "\n" + controls
        self.path.write_text(json.dumps({"text": text}) + "\n")
        # A producer can keep this descriptor open across a hook invocation.
        inode = self.path.stat().st_ino
        with self.path.open("a") as producer:
            message = self.run_hook({"tool_name": "Read", "tool_response": {"content": [{"text": text}]}})
            producer.write(json.dumps({"tail": "after scan"}) + "\n")
        self.assertTrue("sanitized" in message)
        self.assertEqual(self.path.stat().st_ino, inode)
        first, tail = (json.loads(line) for line in self.path.read_text().splitlines())
        self.assertEqual(tail.get("tail"), "after scan")
        self.assertTrue(controls in first["text"])
        historical = {"stripe": "sk_live_", "tailscale": "tskey-"}
        for record, (kind, (prefix, value)) in zip(first["text"].splitlines(), cases.items()):
            self.assertTrue(record == prefix + historical.get(kind, "") + "<REDACTED>", kind)
            self.assertFalse(value in first["text"] or value in message, kind)

    def test_structured_value_with_escaped_quotes(self):
        key = "CLIENT_SECRET"
        value = "Abc" * 9 + '"quote'
        self.path.write_text(json.dumps({key: value}) + "\n")
        self.run_hook({"toolOutput": {key: value}})
        record = json.loads(self.path.read_text())
        self.assertTrue(key in record and '"quote' not in record[key] and "Abc" not in record[key])

    def test_open_partial_record_never_reports_full_cleanup(self):
        value = "Abc" * 9
        assignment = "SERVICE_TOKEN=" + value
        partial = '{"text":"' + assignment
        self.path.write_text(json.dumps({"text": assignment}) + "\n" + partial)
        result = self.run_hook({"tool_response": {"stdout": assignment}})
        self.assertTrue("incomplete" in result and "safe to continue" not in result)
        self.assertFalse(value in result)
        rows = self.path.read_text().splitlines()
        self.assertFalse(value in rows[0])
        self.assertTrue(rows[1] == partial)

    def test_overlapping_literals_and_append_during_write(self):
        sys.path.insert(0, str(HOOKS))
        self.addCleanup(sys.path.remove, str(HOOKS))
        from credential_scrub import redact_jsonl
        text = "0123456789" * 4 + "last"
        self.path.write_text(json.dumps({"value": text}) + "\n")
        write = os.pwrite
        tail = json.dumps({"next": "kept"}) + "\n"

        def append_then_patch(fd, data, offset):
            with self.path.open("a") as producer:
                producer.write(tail)
            return write(fd, data, offset)

        with patch.object(os, "pwrite", side_effect=append_then_patch):
            self.assertEqual(redact_jsonl(self.path, [text[:30].encode(), text[20:].encode()]), 1)
        first, second = map(json.loads, self.path.read_text().splitlines())
        self.assertTrue(first["value"] == "<REDACTED>")
        self.assertEqual(second, {"next": "kept"})

    def test_non_shell_source_cannot_treat_command_metadata_as_trusted(self):
        capture = self.home / "trust"
        (self.hooks / "autorotate_leaked_cred.sh").write_text(
            'printf "%s" "$LEAK_TRUST" > "$HOME/trust"\n'
        )
        for tool, expected in (("Read", "untrusted"), ("Bash", "trusted")):
            capture.unlink(missing_ok=True)
            url = "postgres" + "://fixture_user:" + "aB2" * 10 + "@localhost"
            self.path.write_text(json.dumps({"text": url}) + "\n")
            self.run_hook({"tool_name": tool, "tool_input": {"command": "pg_dump db"},
                           "tool_response": {"stdout": url}})
            for _ in range(100):
                if capture.exists() and capture.stat().st_size:
                    break
                time.sleep(0.02)
            self.assertEqual(capture.read_text(), expected)

    def test_grep_binds_both_claude_result_copies_without_touching_other_records(self):
        key = "SERVICE_TOKEN"
        word = "ExampleAssistant" + "7" * 5
        text = f"{key}={word}\nordinary prose {word}"
        expected = f"{key}=<REDACTED>\nordinary prose {word}"
        unrelated = {"type": "assistant", "message": {"role": "assistant", "content": text}}
        wrong = {"type": "tool_result", "tool_use_id": "other", "content": text}
        result = {"type": "tool_result", "tool_use_id": "active", "content": [{"type": "text", "text": text}]}
        combined = {"type": "user", "message": {"role": "user", "content": [wrong, result]},
                    "toolUseResult": {"stdout": text}}
        self.path.write_text(json.dumps(unrelated) + "\n" + json.dumps(combined) + "\n")
        status = self.run_hook({"tool_name": "Grep", "tool_use_id": "active",
                                "tool_response": {"stdout": text}})
        prior, after = map(json.loads, self.path.read_text().splitlines())
        self.assertTrue("could not be located" in status and "safe to continue" not in status)
        self.assertTrue(prior == unrelated)
        self.assertTrue(after["message"]["content"][0] == wrong)
        self.assertTrue(after["message"]["content"][1]["content"][0]["text"] == expected)
        self.assertTrue(after["toolUseResult"]["stdout"] == expected)
        self.assertEqual(after["message"]["role"], "user")

    def test_cli_secret_options_through_bash_and_mcp_results(self):
        options = ("--password", "--token", "--api-key")
        for tool in ("Bash", "mcp__local__run"):
            for sep in ("=", " "):
                tokens = [option + sep + ("aQ" + str(i)) * 9 for i, option in enumerate(options)]
                stdout = "tool " + " ".join(tokens)
                wanted = "tool " + " ".join(option + sep + "<REDACTED>" for option in options)
                block = {"type": "tool_result", "tool_use_id": "current", "content": stdout + "\n"}
                record = {"type": "user", "message": {"role": "user", "content": [block]},
                          "toolUseResult": {"stdout": stdout}}
                self.path.write_text(json.dumps(record) + "\n")
                status = self.run_hook({"tool_name": tool, "tool_use_id": "current",
                                        "tool_response": {"stdout": stdout + "\n"}})
                after = json.loads(self.path.read_text())
                with self.subTest(tool=tool, separator=sep):
                    self.assertTrue(after["message"]["content"][0]["content"] == wanted + "\n")
                    self.assertTrue(after["toolUseResult"]["stdout"] == wanted)
                    self.assertTrue("safe to continue" in status)

    def test_claude_secondary_copy_bound_by_unique_result_id(self):
        value = "aQ2" * 10
        assignment = "API_TOKEN=" + value
        primary = {"type": "tool_result", "tool_use_id": "current", "content": assignment + "\n"}
        for other_id in (None, "another"):
            blocks = [primary]
            if other_id:
                blocks.append({"type": "tool_result", "tool_use_id": other_id, "content": "unchanged"})
            record = {"type": "user", "message": {"role": "user", "content": blocks},
                      "toolUseResult": {"stdout": "stored text: " + assignment}}
            self.path.write_text(json.dumps(record) + "\n")
            status = self.run_hook({"tool_name": "Grep", "tool_use_id": "current",
                                    "tool_response": {"stdout": assignment + "\n"}})
            after = json.loads(self.path.read_text())
            self.assertTrue(value not in after["message"]["content"][0]["content"])
            if other_id:
                self.assertTrue(after["toolUseResult"] == record["toolUseResult"])
                self.assertTrue("could not be located" in status and "safe to continue" not in status)
            else:
                self.assertTrue(after["toolUseResult"]["stdout"] == "stored text: API_TOKEN=<REDACTED>")
                self.assertTrue("safe to continue" in status)
        self.assertFalse(value in status)

    def test_codex_decoded_and_json_encoded_structured_result(self):
        key = "CLIENT_SECRET"
        scalar = "pQ7" * 8 + '"quoted'
        data = {key: scalar, "description": scalar}
        result = {"type": "response_item", "payload": {"type": "function_call_output",
                  "call_id": "active", "output": json.dumps(data)}}
        prior = json.loads(json.dumps(result))
        prior["payload"]["call_id"] = "other"
        self.path.write_text(json.dumps(prior) + "\n" + json.dumps(result) + "\n")
        self.run_hook({"tool_name": "Grep", "tool_use_id": "active", "tool_response": data})
        old, after = map(json.loads, self.path.read_text().splitlines())
        self.assertTrue(old == prior)
        decoded = json.loads(after["payload"]["output"])
        self.assertTrue(decoded[key] == "<REDACTED>")
        self.assertTrue(decoded["description"] == scalar)
        # Legacy adapters can persist a serialized response with no call identifier.
        unbound = {"output": json.dumps(data), "unrelated": json.dumps(data)}
        self.path.write_text(json.dumps(unbound) + "\n")
        self.run_hook({"tool_name": "Grep", "tool_response": data})
        flat = json.loads(self.path.read_text())
        self.assertTrue(json.loads(flat["output"])[key] == "<REDACTED>")
        self.assertTrue(flat["unrelated"] == unbound["unrelated"])

    def test_partial_result_binding_warns(self):
        prefix = "SERVICE_TOKEN="
        present, absent = "ab1C" * 7, "bc2D" * 7
        result = {"type": "tool_result", "tool_use_id": "g", "content": prefix + present}
        self.path.write_text(json.dumps(result) + "\n")
        status = self.run_hook({"tool_name": "Grep", "tool_use_id": "g",
                                "tool_response": {"stdout": prefix + present + "\n" + prefix + absent}})
        self.assertTrue("could not be located" in status and "safe to continue" not in status)
        self.assertTrue(json.loads(self.path.read_text())["content"] == prefix + "<REDACTED>")

    def test_dictionary_word_in_webfetch_cannot_rewrite_transcript_schema(self):
        note = {"type": "assistant", "message": {"role": "assistant", "content": "string"}}
        output = "login form: password: assistant\npassword: string;"
        # These controls checked both catalog rejection and result isolation.
        result = {"type": "tool_result", "tool_use_id": "w", "content": output}
        self.path.write_text(json.dumps(note) + "\n" + json.dumps(result) + "\n")
        status = self.run_hook({"tool_name": "WebFetch", "tool_use_id": "w",
                                "tool_response": {"content": output}})
        before, after = map(json.loads, self.path.read_text().splitlines())
        self.assertTrue(before == note and after == result)
        self.assertEqual(status, "")

    def test_positive_control_for_hook_registration(self):
        post = json.loads((HOOKS / "hooks.json").read_text())["hooks"]["PostToolUse"]
        matchers = [group["matcher"] for group in post for hook in group["hooks"]
                    if "hooks/credential_value_scrub.sh" in hook["command"]]
        self.assertEqual(len(matchers), 1)
        for name in ("Bash", "Read", "Grep", "Glob", "Edit", "MultiEdit", "Write",
                     "NotebookRead", "NotebookEdit", "BashOutput", "WebSearch", "mcp__local__read"):
            self.assertIsNotNone(re.fullmatch(matchers[0], name), name)


if __name__ == "__main__":
    unittest.main()
