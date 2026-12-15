"""Exercise the notification CLIs with a recording SOPS stub and no network."""

import contextlib
import io
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError


BIN = Path(__file__).resolve().parents[1] / "bin"


class DiscordArgsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.calls = self.home / "calls"
        self.env = {
            "HOME": str(self.home),
            "TMPDIR": str(self.home),
            "PATH": f"{self.home}:{BIN}:/usr/bin:/bin",
            "DISCORD_SOPS_FILE": "fixture.yaml",
        }
        stub = self.home / "sops"
        stub.write_text("""#!/bin/sh
printf '%s %s\\n' "$1" "$2" >> "$HOME/calls"
cp "$DISCORD_BOT_ARGS_FILE" "$HOME/args"
cp "$DISCORD_BOT_SCRIPT_FILE" "$HOME/discord.py"
exit "${STUB_STATUS:-0}"
""")
        stub.chmod(0o700)

    def invoke(self, cli, *args):
        self.calls.unlink(missing_ok=True)
        return subprocess.run([BIN / cli, *args], env=self.env, text=True,
                              capture_output=True, timeout=5)

    def test_help_and_invalid_args_never_call_sops(self):
        for cli, invalid in (
            ("discord-bot", [(), ("unknown",), ("list", "extra"), ("post",),
                             ("post", "tag"), ("post", "", "msg"), ("post", "tag", " "),
                             ("post", "tag", "msg", "extra"), ("ensure-channel",),
                             ("ensure-channel", ""), ("ensure-channel", "tag", "extra")]),
            ("discord-notify", [(), ("",), (" ",), ("msg", ""), ("msg", "file", "extra")]),
        ):
            for args in invalid:
                with self.subTest(cli=cli, args=args):
                    result = self.invoke(cli, *args)
                    self.assertFalse(self.calls.exists())
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("usage:", result.stderr.lower())
            prefixes = [(), ("post",), ("post", "tag"), ("ensure-channel",), ("list",)] \
                if cli == "discord-bot" else [(), ("msg",)]
            for prefix in prefixes:
                for flag in ("-h", "--help"):
                    with self.subTest(cli=cli, prefix=prefix, flag=flag):
                        result = self.invoke(cli, *prefix, flag)
                        self.assertFalse(self.calls.exists())
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertIn("usage:", result.stdout.lower())

    def test_valid_commands_forward_exact_arguments_once(self):
        message = "line one\n'quoted' $text"
        for args in (("list",), ("ensure-channel", "tag"), ("post", "tag", message)):
            with self.subTest(args=args):
                result = self.invoke("discord-bot", *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.calls.read_text(), "exec-env fixture.yaml\n")
                self.assertEqual((self.home / "args").read_bytes(), b"".join(
                    arg.encode() + b"\0" for arg in args))

    def test_notify_compatibility(self):
        result = self.invoke("discord-notify", "msg")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "HTTP 204")
        self.assertEqual(self.calls.read_text(), "exec-env fixture.yaml\n")
        self.assertEqual((self.home / "args").read_bytes(), b"post\0PRS-LLM\0msg\0")
        self.env.update(DISCORD_BOT_PROJECT_TAG="custom", STUB_STATUS="7")
        result = self.invoke("discord-notify", "msg", "alternate.yaml")
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stdout.splitlines()[-1], "HTTP 500")
        self.assertEqual(self.calls.read_text(), "exec-env alternate.yaml\n")
        self.assertEqual((self.home / "args").read_bytes(), b"post\0custom\0msg\0")

    def test_only_forbidden_channel_creation_can_use_a_fallback(self):
        result = self.invoke("discord-bot", "post", "new", "msg")
        self.assertEqual(result.returncode, 0, result.stderr)
        env = {"DISCORD_BOT_ARGS_FILE": str(self.home / "args"),
               "DISCORD_GUILD_ID": "1", "DISCORD_BOT_TOKEN": self.id()}
        for status in (403, 500):
            responses = [
                io.BytesIO(b'[{"type":0,"name":"general","id":"8"}]'),
                HTTPError("offline", status, "error", {}, io.BytesIO(b"private body")),
                io.BytesIO(b"{}"),
            ]
            stderr = io.StringIO()
            with self.subTest(status=status), patch.dict(os.environ, env, clear=True), \
                    patch("urllib.request.urlopen", side_effect=responses) as send, \
                    contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
                if status == 403:
                    runpy.run_path(str(self.home / "discord.py"))
                    self.assertEqual(send.call_count, 3)
                    self.assertIn(b"**[new]** msg", send.call_args.kwargs["data"])
                else:
                    with self.assertRaises(SystemExit) as stop:
                        runpy.run_path(str(self.home / "discord.py"))
                    self.assertEqual(stop.exception.code, 2)
                    self.assertEqual(send.call_count, 2)
                self.assertNotIn("private body", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
