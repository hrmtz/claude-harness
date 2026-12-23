#!/usr/bin/env python3
"""#495: the bash guard's outermost boundary answers agy in agy's protocol.

agy reads exit 2 as allow. When agy registered the hook (it runs the copy
`agy plugin install` wrote under $HOME/.gemini/config/plugins/harness-core/hooks,
or it sets ANTIGRAVITY_CONVERSATION_ID), every refusal must leave as deny JSON
with exit 0, whatever failed inside: the body's setup, the input copy, the
watchdog, a stdin that never ends, or stdout that is not an agy decision.
Every other registration keeps exit 2, since an agy answer would read as allow
in Claude or Codex. Commands are classified, never executed.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
BASH = shutil.which("bash")
AGY_DENY = '{"decision":"deny","reason":"Bash guard failed or timed out."}\n'
PLAIN = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})


def agy_payload(command):
    return json.dumps({"conversationId": "c", "hookEventName": "PreToolUse", "stepIdx": 1,
                       "toolCall": {"name": "run_command", "args": {"CommandLine": command}}})


def write_exe(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


class AgyGuardBoundary(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = self.tmp / "home"
        self.shim = self.tmp / "shim"
        self.shim.mkdir()

    def install(self, rel):
        """A copy of the hooks at HOME-relative rel (as a plugin installer would)."""
        dest = self.home / rel
        shutil.copytree(HOOKS, dest)
        return dest / "bash_command_guard.sh"

    def agy_copy(self):
        return self.install(".gemini/config/plugins/harness-core/hooks")

    def run_guard(self, guard, payload=PLAIN, env=None, hold_stdin=False):
        e = {k: v for k, v in os.environ.items()
             if not k.startswith("GROK_") and k != "ANTIGRAVITY_CONVERSATION_ID"}
        e.update(HOME=str(self.home), PATH=f"{self.shim}:{e['PATH']}")
        e.update(env or {})
        with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
            start = time.monotonic()
            proc = subprocess.Popen([BASH, str(guard)], stdin=subprocess.PIPE, stdout=out, stderr=err,
                                    text=True, env=e, cwd=self.tmp, start_new_session=True)
            proc.stdin.write(payload)
            proc.stdin.flush()
            if not hold_stdin:
                proc.stdin.close()
            try:
                proc.wait(timeout=30)
            finally:
                if hold_stdin:
                    proc.stdin.close()
            took = time.monotonic() - start
            out.seek(0)
            err.seek(0)
            return proc.returncode, out.read(), err.read(), took

    def hang_pattern_grep(self):
        write_exe(self.shim / "grep", f'case "$1" in -qE) exec sleep 30 ;; esac\nexec "{shutil.which("grep")}" "$@"')

    def assert_agy_deny(self, result):
        rc, out, err, took = result
        self.assertEqual((rc, out), (0, AGY_DENY), err)
        self.assertLess(took, 4.8)

    def assert_exit_2(self, result):
        rc, out, err, took = result
        self.assertEqual((rc, out), (2, ""), err)
        self.assertIn("refusing tool execution", err)

    def test_controls(self):
        # The registered copy still allows and denies as the body decides.
        guard = self.agy_copy()
        self.assertEqual(self.run_guard(guard, agy_payload("ls"))[:2], (0, ""))
        rc, out, _, _ = self.run_guard(guard, agy_payload("cat ." + "env"))
        self.assertEqual(rc, 0)
        self.assertEqual(set(json.loads(out)), {"decision", "reason"})
        self.assertEqual(json.loads(out)["decision"], "deny")

    def test_body_setup_failure(self):
        # lib.sh missing: the body refuses with exit 2 before it reads the input.
        guard = self.agy_copy()
        (guard.parent / "lib.sh").unlink()
        self.assert_agy_deny(self.run_guard(guard))

    def test_timeout(self):
        self.hang_pattern_grep()
        self.assert_agy_deny(self.run_guard(self.agy_copy()))

    def test_no_temp_file_with_timeout(self):
        self.hang_pattern_grep()
        self.assert_agy_deny(self.run_guard(self.agy_copy(), env={"TMPDIR": str(self.tmp / "missing")}))

    def test_stdin_without_eof(self):
        # A complete payload whose writer never closes stdin.
        for payload in (PLAIN, agy_payload("ls") + " " * 16384):
            with self.subTest(size=len(payload)):
                self.assert_agy_deny(self.run_guard(self.agy_copy(), payload, hold_stdin=True))
                shutil.rmtree(self.home)

    def test_stdout_that_is_not_an_agy_decision(self):
        guard = self.agy_copy()
        for body in ('echo garbage; exit 0',
                     'printf \'{"hookSpecificOutput":{"permissionDecision":"deny"}}\\n\'; exit 0'):
            with self.subTest(body=body):
                (guard.parent / "lib.sh").write_text(body + "\n")
                self.assert_agy_deny(self.run_guard(guard))

    def test_broken_jq_keeps_the_fixed_deny(self):
        # With jq broken, lib.sh emit_deny answers with its fixed deny; the
        # boundary cannot check it with jq and passes exactly that answer.
        write_exe(self.shim / "jq", "exit 1")
        rc, out, err, _ = self.run_guard(HOOKS / "bash_command_guard.sh", env={"ANTIGRAVITY_CONVERSATION_ID": "c"})
        self.assertEqual((rc, out), (0, '{"decision":"deny","reason":"Harness could not serialize the guard decision."}\n'), err)

    def test_env_marker_from_a_checkout(self):
        self.hang_pattern_grep()
        self.assert_agy_deny(self.run_guard(HOOKS / "bash_command_guard.sh",
                                            env={"ANTIGRAVITY_CONVERSATION_ID": "c"}))

    def test_other_registrations_keep_exit_2(self):
        # Claude, Codex, Kimi and Grok copies, a checkout, and paths that only
        # look like agy's must not answer in agy's protocol.
        self.hang_pattern_grep()
        other = self.tmp / "other"
        paths = [".claude/plugins/harness-core/hooks", ".codex/plugins/harness-core/hooks",
                 ".kimi-code/plugins/harness-core/hooks", ".grok/plugins/harness-core/hooks",
                 ".gemini/config/plugins/harness-core-copy/hooks",
                 ".gemini/config/plugins/harness-core/hooks/nested",
                 "work/.gemini/config/plugins/harness-core/hooks"]
        guards = [self.install(p) for p in paths] + [HOOKS / "bash_command_guard.sh"]
        shutil.copytree(HOOKS, other / ".gemini/config/plugins/harness-core/hooks")
        guards.append(other / ".gemini/config/plugins/harness-core/hooks/bash_command_guard.sh")
        for guard in guards:
            with self.subTest(guard=str(guard.relative_to(self.tmp)) if self.tmp in guard.parents else "checkout"):
                self.assert_exit_2(self.run_guard(guard))

    def test_symlinked_agy_copy(self):
        # agy's copy reached through a symlinked directory is still agy's copy.
        real = self.agy_copy().parent
        link = self.tmp / "link"
        link.symlink_to(real, target_is_directory=True)
        self.hang_pattern_grep()
        self.assert_agy_deny(self.run_guard(link / "bash_command_guard.sh"))


if __name__ == "__main__":
    unittest.main()
