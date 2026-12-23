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


class Harness(unittest.TestCase):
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
        return self.run_argv([BASH, str(guard)], payload, env, hold_stdin, self.tmp)

    def run_argv(self, argv, payload, env, hold_stdin, cwd):
        e = {k: v for k, v in os.environ.items()
             if not k.startswith("GROK_") and k not in ("ANTIGRAVITY_CONVERSATION_ID", "HARNESS_CHASSIS",
                                                        "PLUGIN_ROOT", "CLAUDE_PLUGIN_ROOT")}
        e.update(HOME=str(self.home), PATH=f"{self.shim}:{e['PATH']}", HISTFILE="/dev/null")
        e.update(env or {})
        with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
            start = time.monotonic()
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=out, stderr=err,
                                    text=True, env=e, cwd=cwd, start_new_session=True)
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



class AgyGuardBoundary(Harness):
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
        guard = self.agy_copy()
        for payload in (PLAIN, agy_payload("ls") + " " * 16384):
            with self.subTest(size=len(payload)):
                self.assert_agy_deny(self.run_guard(guard, payload, hold_stdin=True))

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

    def test_links_follow_the_invoked_path(self):
        # The registered path is compared as invoked, symlinks not resolved,
        # so a link never makes another CLI's hook agy's (and bash and Go agree).
        self.hang_pattern_grep()
        agy = self.agy_copy()
        other = self.install(".claude/hooks")
        (self.tmp / "dirlink").symlink_to(agy.parent, target_is_directory=True)
        filelink_dir = self.tmp / "filelink"
        shutil.copytree(HOOKS, filelink_dir)
        (filelink_dir / "bash_command_guard.sh").unlink()
        (filelink_dir / "bash_command_guard.sh").symlink_to(agy)
        cases = [("directory link to agy's copy", self.tmp / "dirlink/bash_command_guard.sh", False),
                 ("file link to agy's guard from elsewhere", filelink_dir / "bash_command_guard.sh", False)]
        (agy.parent / "other_guard.sh").symlink_to(other)
        cases.append(("file link in agy's copy to Claude's guard", agy.parent / "other_guard.sh", True))
        for name, guard, deny in cases:
            with self.subTest(name):
                result = self.run_guard(guard)
                self.assert_agy_deny(result) if deny else self.assert_exit_2(result)

    def test_shared_directory_link_runs_as_claude(self):
        # agy's plugin directory is a link to Claude's hooks; Claude runs its own path.
        claude = self.install(".claude/hooks")
        agy_dir = self.home / ".gemini/config/plugins/harness-core/hooks"
        agy_dir.parent.mkdir(parents=True)
        agy_dir.symlink_to(claude.parent, target_is_directory=True)
        self.hang_pattern_grep()
        self.assert_exit_2(self.run_guard(claude))

    def test_inherited_marker_does_not_make_other_clis_agy(self):
        # ANTIGRAVITY_CONVERSATION_ID reaches every child of an agy session.
        # Explicit registrations (HARNESS_CHASSIS, Claude's own directory) win.
        marker = {"ANTIGRAVITY_CONVERSATION_ID": "inherited"}
        guards = [(f"chassis={c}", HOOKS / "bash_command_guard.sh", {"HARNESS_CHASSIS": c})
                  for c in ("claude", "codex", "kimi", "grok")]
        guards.append(("Claude live hooks", self.install(".claude/hooks"), {}))
        command = "systemctl status fixture"
        for name, guard, chassis in guards:
            with self.subTest(name, case="deny"):
                rc, out, err, _ = self.run_guard(guard, json.dumps(
                    {"tool_name": "Bash", "tool_input": {"command": command}}), env={**marker, **chassis})
                self.assertEqual(rc, 0, err)
                self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.hang_pattern_grep()
        for name, guard, chassis in guards:
            for payload in (PLAIN, '{"tool_name":'):
                with self.subTest(name, case="refuse", payload=payload):
                    self.assert_exit_2(self.run_guard(guard, payload, env={**marker, **chassis}))
            with self.subTest(name, case="agy payload"):
                self.assert_exit_2(self.run_guard(guard, agy_payload("ls"), env={**marker, **chassis}))

    def test_dispatcher_link_with_inherited_marker(self):
        # yoichi's Claude: settings.json runs ~/.local/bin/harness-hook, a link
        # to the checkout's dispatcher, which runs the checkout's guard.
        bin_dir = self.home / ".local/bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "harness-hook").symlink_to(HOOKS.parent / "bin/harness-hook")
        command = 'export HARNESS_CHASSIS=claude; exec "$HOME/.local/bin/harness-hook" harness-core hooks/bash_command_guard.sh'
        script = self.tmp / "claude_hook.sh"
        script.write_text(command + "\n")
        self.hang_pattern_grep()
        self.assert_exit_2(self.run_guard(script, env={"ANTIGRAVITY_CONVERSATION_ID": "inherited"}))


class RegisteredCommands(Harness):
    """The guard's real registration (hooks.json) run as each CLI runs it."""

    @staticmethod
    def manifest_command():
        manifest = json.loads((HOOKS / "hooks.json").read_text())
        found = [h["command"] for b in manifest["hooks"]["PreToolUse"] for h in b["hooks"]
                 if "bash_command_guard.sh" in h["command"]]
        assert len(found) == 1, found
        return found[0]

    def plugin(self, rel):
        """A plugin copy at HOME-relative rel; returns its root."""
        root = self.home / rel
        shutil.copytree(HOOKS.parent, root, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        return root

    def dispatcher(self):
        link = self.home / ".local/bin/harness-hook"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(HOOKS.parent / "bin/harness-hook")

    def run_plugin_host(self, root, payload, env=None, hold_stdin=False):
        # Codex and a Claude plugin expand ${CLAUDE_PLUGIN_ROOT} from the environment.
        env = {"CLAUDE_PLUGIN_ROOT": str(root), "PLUGIN_ROOT": str(root), **(env or {})}
        return self.run_argv([BASH, "-c", self.manifest_command()], payload, env, hold_stdin, self.tmp)

    def run_agy_converted(self, payload, env=None, hold_stdin=False):
        # agy's converter writes ${CLAUDE_PLUGIN_ROOT} as "." and runs in the plugin copy.
        root = self.agy_copy().parent.parent
        command = self.manifest_command().replace("${CLAUDE_PLUGIN_ROOT}", ".")
        return self.run_argv([BASH, "-c", command], payload, env, hold_stdin, root)

    def assert_cli_deny(self, result):
        rc, out, err, _ = result
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_codex_and_claude_plugins_with_an_inherited_marker(self):
        # No chassis in the environment: the registration names it. Claude and
        # Codex share the deny contract, so a "codex" label is safe for Claude.
        marker = {"ANTIGRAVITY_CONVERSATION_ID": "inherited"}
        status = json.dumps({"tool_name": "Bash", "tool_input": {"command": "systemctl status fixture"}})
        for name, rel in (("Codex native", ".codex/plugins/cache/claude-harness/harness-core/1.0.0"),
                          ("Claude plugin", ".claude/plugins/cache/claude-harness/harness-core/1.0.0")):
            root = self.plugin(rel)
            for dispatcher in (False, True):
                if dispatcher:
                    self.dispatcher()
                with self.subTest(name, dispatcher=dispatcher):
                    self.assert_cli_deny(self.run_plugin_host(root, status, marker))
                    self.assertEqual(self.run_plugin_host(root, PLAIN, marker)[:2], (0, ""))
                    self.assert_exit_2(self.run_plugin_host(root, '{"tool_name":', marker))
                    # An agy-shaped payload does not switch the answer to agy's shape.
                    self.assert_cli_deny(self.run_plugin_host(root, agy_payload("cat ." + "env"), marker))
            shutil.rmtree(self.home / ".local", ignore_errors=True)

    def test_converted_agy_command_without_marker_uses_its_copy(self):
        # A dispatcher is installed and agy sets no marker: the converted
        # command still runs agy's copy, which answers in agy's protocol.
        self.dispatcher()
        payload = agy_payload("ls")
        self.assertEqual(len(payload), 136)
        self.assert_agy_deny(self.run_agy_converted(payload, hold_stdin=True))
        shutil.rmtree(self.home / ".gemini")
        self.assertEqual(self.run_agy_converted(payload)[:2], (0, ""))
        shutil.rmtree(self.home / ".gemini")
        rc, out, err, _ = self.run_agy_converted(agy_payload("cat ." + "env"))
        self.assertEqual((rc, json.loads(out)["decision"]), (0, "deny"), err)


if __name__ == "__main__":
    unittest.main()
