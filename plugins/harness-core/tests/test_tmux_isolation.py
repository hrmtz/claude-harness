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

    def test_isolated_read_only_and_operator_use(self):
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
            'tmux new-window -n operator',
            'tmux send-keys -t %1 Enter',
            'TMUX_TMPDIR=/a tmux display-message -p "kill-server"',
            'TMUX_TMPDIR=/a tmux list-panes',
            'TMUX_TMPDIR=/a tmux capture-pane -p',
            'TMUX_TMPDIR=/a tmux capture-pane -p; tmux send-keys -t %1 Enter',
            'echo "TMUX_TMPDIR=/a tmux kill-pane"',
            "cat <<'EOF'\nTMUX_TMPDIR=/a tmux kill-pane\nEOF",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))


if __name__ == "__main__":
    unittest.main()
