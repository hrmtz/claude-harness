"""#419. Send command text to the hook. Never execute a tmux fixture."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

GUARD = Path(__file__).resolve().parents[1] / "hooks" / "bash_command_guard.sh"
INCIDENT = '''env -i TMUX_TMPDIR="$WORK/a" "$MUX" -f /dev/null new-session -d
PANE="$(TMUX_TMPDIR="$WORK/a" "$MUX" display-message -p '#{pane_id}')"
TMUX_TMPDIR="$WORK/a" "$MUX" respawn-pane -k -t "$PANE" /bin/bash -c "work; exec sleep 60"'''


class TmuxIsolation(unittest.TestCase):
    def decision(self, command, *, agy=False):
        payload = ({"toolCall": {"name": "run_command", "args": {"CommandLine": command}}}
                   if agy else {"tool_input": {"command": command}})
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run(
                ["bash", str(GUARD)], input=json.dumps(payload), text=True,
                capture_output=True, timeout=8, env={"PATH": os.environ["PATH"], "HOME": home},
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        if not result.stdout.strip():
            return None
        output = json.loads(result.stdout)
        if agy:
            self.assertEqual(output["decision"], "deny")
            return output["reason"]
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")
        return output["hookSpecificOutput"]["permissionDecisionReason"]

    def test_incident(self):
        for agy in (True, False):
            with self.subTest(agy=agy):
                reason = self.decision(INCIDENT, agy=agy)
                self.assertIsNotNone(reason)
                for text in ("$TMUX", "TMUX_TMPDIR", "env -u TMUX", "tmux -S"):
                    self.assertIn(text, reason)

    def test_mutations_require_isolation_on_the_same_invocation(self):
        for verb in ("respawn-pane", "respawn-window", "kill-pane", "kill-window",
                     "kill-session", "kill-server", "send-keys"):
            with self.subTest(verb=verb):
                self.assertIsNotNone(self.decision(f'TMUX_TMPDIR="$WORK/a" tmux {verb} -t "$PANE"'))
        for command in (
            'TMUX_TMPDIR=/a /usr/bin/tmux -f /dev/null respawn-pane -k -t "$PANE" "sleep 60"',
            'env -u TMUX_PANE TMUX_TMPDIR=/a tmux kill-server',
            'tmux -S "$sock" display-message; TMUX_TMPDIR=/a tmux kill-server',
            'TMUX_TMPDIR=/a tmux send-keys -t %2 -L hello',
            'env -u TMUX tmux list-panes; TMUX_TMPDIR=/a tmux kill-pane',
            'export TMUX_TMPDIR=/a; tmux kill-pane',
            'bash -c "TMUX_TMPDIR=/a tmux kill-pane"',
            'bash <<EOF\nTMUX_TMPDIR=/a tmux kill-pane\nEOF',
            'TMUX_TMPDIR=$(mktemp -d) tmux kill-window',
            'env TMUX_TMPDIR=/a timeout 5 "$mux" kill-pane',
            'TMUX_TMPDIR=/a bash <<EOF\ntmux kill-pane\nEOF',
            'env -i bash -c true; bash <<EOF\nTMUX_TMPDIR=/a tmux kill-server\nEOF',
            'bash <<EOF\nTMUX_TMPDIR=/a tmux kill-pane\nEOF\nunset TMUX',
            'export TMUX_TMPDIR=/a; echo "$(tmux kill-session)"',
            r'TMUX_TMPDIR=/a tmux display-message -p id \; kill-server',
            'unset TMUX | cat; TMUX_TMPDIR=/a tmux kill-pane',
            '(unset TMUX); TMUX_TMPDIR=/a tmux kill-server',
            'unset TMUX; TMUX="$operator" TMUX_TMPDIR=/a tmux kill-server',
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))

    def test_tmpdir_requires_isolation_regardless_of_command_spelling(self):
        for verb in ("killp", "respawnp", "killw", "respawnw", "kill-serv", "kill-sess"):
            for prefix in ("TMUX_TMPDIR=/a", "export TMUX_TMPDIR=/a;"):
                with self.subTest(verb=verb, prefix=prefix):
                    self.assertIn("TMUX_TMPDIR", self.decision(f"{prefix} tmux {verb}") or "")
        for command in (
            'TMUX_TMPDIR=/a',
            'export TMUX_TMPDIR=/a',
            'env TMUX_TMPDIR=/a',
            'TMUX_TMPDIR=/work/tmux "$runner" arbitrary-command',
            'declare -x TMUX_TMPDIR=/a; tmux kill-pane',
            'typeset -x TMUX_TMPDIR=/a; tmux kill-pane',
            'run() { local -x TMUX_TMPDIR=/a; tmux kill-pane; }; run',
            'eval "TMUX_TMPDIR=/a tmux kill-pane"',
            "eval 'export TMUX_TMPDIR=/a'; tmux killp",
            "eval -- 'TMUX_TMPDIR=/a tmux killp'",
            'TMUX_TMPDIR=/a $tmux kill-pane',
            'TMUX_TMPDIR=/a $(command -v tmux) kill-pane',
            'env TMUX_TMPDIR=/a "$runner" arbitrary-command',
            'TMUX_TMPDIR=/a tmux display-message -p "kill-server"',
            'TMUX_TMPDIR=/a tmux list-panes',
            'TMUX_TMPDIR=/a tmux capture-pane -p',
            'TMUX_TMPDIR=/a tmux capture-pane -p; tmux send-keys -t %1 Enter',
            'export TMUX_TMPDIR=/a; tmux -L private list-panes; tmux killp',
            'TMUX_TMPDIR=/a "$runner" send -L hello',
            'TMUX_TMPDIR=/a python3 -S helper.py',
            'TMUX_TMPDIR=/a bash helper.sh',
            'TMUX_TMPDIR=/a bash -c "tmux killp"',
        ):
            with self.subTest(command=command):
                self.assertIn("TMUX_TMPDIR", self.decision(command) or "")

    def test_isolated_commands(self):
        for command in (
            'unset TMUX TMUX_PANE\n' + INCIDENT,
            'unset TMUX; export TMUX_TMPDIR=/a; tmux kill-pane',
            'unset TMUX; echo "$(TMUX_TMPDIR=/a tmux kill-session)"',
            'unset TMUX; export TMUX_TMPDIR=/a; '
            'export TMUX="$(tmux -S "$sock" display-message -p \'#{socket_path},#{pid},0\')"; tmux kill-pane',
            'env -i bash <<EOF\nTMUX_TMPDIR=/a tmux kill-pane\nEOF',
            r'TMUX_TMPDIR=/a tmux -S "$sock" list-panes \; kill-server',
            'env -u TMUX -u TMUX_PANE TMUX_TMPDIR=/a tmux kill-server',
            'TMUX_TMPDIR=/a env -u TMUX tmux kill-pane',
            'env -i HOME="$WORK/a" TMUX_TMPDIR=/a tmux kill-session',
            'TMUX= TMUX_TMPDIR=/a tmux respawn-window -k',
            'TMUX_TMPDIR=/a tmux -f /dev/null -S "$sock" kill-server',
            'TMUX_TMPDIR=/a tmux -L private kill-window',
            'TMUX_TMPDIR=/a tmux -S"$sock" send-keys -t %1 ok',
            'unset TMUX; declare -x TMUX_TMPDIR=/a; tmux killp',
            'typeset -x TMUX_TMPDIR=/a; env -u TMUX "$tmux" respawnp',
            'run() { local -x TMUX_TMPDIR=/a; TMUX= tmux killw; }; run',
            'eval "TMUX_TMPDIR=/a TMUX= tmux kill-sess"',
            "eval 'export TMUX_TMPDIR=/a'; tmux -L private killp",
            'export TMUX_TMPDIR=/a; "$tmux" -S "$sock" respawnw',
            'export TMUX_TMPDIR=/a; pane="$(tmux -S "$sock" display-message -p id)"',
            'export TMUX_TMPDIR=/a; (tmux -L private list-panes)',
            'TMUX_TMPDIR=/a $(command -v tmux) -L private kill-serv',
            'export TMUX_TMPDIR=/a; $(command -v tmux) -S "$sock" killp',
            'env TMUX_TMPDIR=/a timeout 5 "$tmux" -S "$sock" respawnp',
            'TMUX_TMPDIR=/a bash -c "unset TMUX; tmux killp"',
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_operator_use_and_inert_text(self):
        for command in (
            'formation msg worker "status"',
            'formation msg worker "TMUX_TMPDIR=/a tmux list-panes"',
            'tmux capture-pane -p',
            'tmux list-panes',
            'tmux display-message -p "#{pane_id}"',
            'tmux new-window -n operator',
            'tmux send-keys -t %1 Enter',
            'tmux send-keys',
            'echo "TMUX_TMPDIR=/a tmux kill-pane"',
            'printf "%s\\n" TMUX_TMPDIR=/a',
            "cat <<'EOF'\nTMUX_TMPDIR=/a tmux kill-pane\nEOF",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))


if __name__ == "__main__":
    unittest.main()
