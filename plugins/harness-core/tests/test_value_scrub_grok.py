#!/usr/bin/env python3
"""harness-grok (gh #55): credential_value_scrub must work on a Grok-shaped
PostToolUse payload — tool output under camelCase `.toolResponse.stdout`, and the
transcript resolved by `.sessionId` / GROK_SESSION_ID to the Grok session file
`~/.grok/sessions/<enc-workspace>/<sid>/chat_history.jsonl` (there is no
transcript_path). If either the parse or the path resolution were Claude-only,
the leak would survive in the Grok transcript.
Run: python3 plugins/harness-core/tests/test_value_scrub_grok.py"""
import json
import unittest

if __package__:
    from .value_scrub_fixture import ValueScrubFixture
else:
    from value_scrub_fixture import ValueScrubFixture

# Synthetic fake key — never real. Matches the sk-ant-[A-Za-z0-9_-]{20,} pattern.
FAKE_KEY = "sk-ant-" + "A" * 30
SID = "019f2706-012e-74e1-b421-c5b2ef479b06"


class GrokScrub(ValueScrubFixture):
    def run_grok(self, text):
        path = self.home / ".grok/sessions/%2Fhome%2Fexample%2Fproj" / SID / "chat_history.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"type": "assistant", "content": text}) + "\n")
        self.run_hook({
            "hookEventName": "post_tool_use",
            "sessionId": SID,
            "toolName": "run_terminal_command",
            "toolInput": {"command": "echo test"},
            "toolResponse": {"stdout": text},
        }, GROK_SESSION_ID=SID)
        out = path.read_text()
        for line in out.splitlines():
            if line.strip():
                json.loads(line)
        return out

    def test_camel_case_response_and_session_path(self):
        out = self.run_grok(f"leaked key here: {FAKE_KEY}")
        self.assertNotIn(FAKE_KEY, out)
        self.assertIn("sk-ant-<REDACTED>", out)

    def test_filename_safe_dsn(self):
        name = "postgresql::fixture_user:fixture_password@db.invalid-dump.sql"
        out = self.run_grok(f"backup filename: {name}")
        self.assertNotIn("fixture_user", out)
        self.assertNotIn("fixture_password", out)
        self.assertIn("postgresql::<REDACTED>:<REDACTED>@", out)


if __name__ == "__main__":
    unittest.main()
