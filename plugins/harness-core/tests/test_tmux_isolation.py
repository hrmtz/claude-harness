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
                for text in ("$TMUX", "TMUX_TMPDIR", "private-socket", "tmux -S"):
                    self.assertIn(text, reason)
                self.assertNotIn("env -u TMUX", reason)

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
            'unset TMUX; TMUX+="$operator" TMUX_TMPDIR=/a tmux kill-server',
            'TMUX="$(tmux -S "$sock" display-message -p \'#{socket_path},#{pid},0\')" '
            'TMUX_TMPDIR=/a tmux kill-pane',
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

    def test_literal_mentions_require_isolation(self):
        for command in (
            'TMUX_TMPDIR+=/a tmux killp',
            'export TMUX_TMPDIR+=/a; tmux kill-pane',
            'declare -x TMUX_TMPDIR+=/a; tmux kill-pane',
            'typeset -x TMUX_TMPDIR+=/a; tmux kill-pane',
            'run() { local -x TMUX_TMPDIR+=/a; tmux killp; }; run',
            "bash <<'EOF'\nTMUX_TMPDIR+=/a tmux killp\nEOF",
            "sh -c 'export TMUX_TMPDIR; tmux killp'",
            'command export TMUX_TMPDIR=/a; tmux killp',
            'builtin export TMUX_TMPDIR=/a; tmux killp',
            'command declare -x TMUX_TMPDIR=/a; tmux killp',
            'builtin declare -x TMUX_TMPDIR=/a; tmux killp',
            'printf -v TMUX_TMPDIR /a; export TMUX_TMPDIR; tmux killp',
            'd=TMUX_TMPDIR; declare -x "$d=/a"; tmux killp',
            'd=TMUX_TMPDIR; export "$d=/a"; tmux killp',
            "export $'TMUX_TMPDIR=/a'; tmux killp",
            'env --split-string=TMUX_TMPDIR=/a tmux killp',
            'export TMUX_TMPDIR',
            'TMUX_TMPDIR=/a bash -c ""',
            "command eval 'export TMUX_TMPDIR'",
            'TMUX_TMPDIR=/a; exe=$(command -v tmux)',
            'unset -f TMUX; TMUX_TMPDIR+=/a tmux killp',
            'echo "TMUX_TMPDIR=/a tmux kill-pane"',
            'printf "%s\\n" TMUX_TMPDIR=/a',
            'echo --body "TMUX_TMPDIR"',
            'echo --title "TMUX_TMPDIR"',
            "printf '%s' <<'EOF'\nTMUX_TMPDIR\nEOF",
            'python3 -c "print(\'TMUX_TMPDIR\')"',
            'tmux -S private list-panes; TMUX_TMPDIR+=/a tmux killp',
            'env -u TMUX tmux list-panes; command export TMUX_TMPDIR=/a; tmux killp',
            'export TMUX_TMPDIR; tmux send-keys -L hello',
            'export TMUX_TMPDIR; tmux -L private list-panes; tmux killp',
        ):
            with self.subTest(command=command):
                self.assertIn("TMUX_TMPDIR", self.decision(command) or "")

    def test_read_only_searches_and_messages(self):
        for command in (
            'rg -n TMUX_TMPDIR plugins | head -20',
            'grep -F "TMUX_TMPDIR=" guard.sh && tail -n 5 guard.sh',
            'git grep TMUX_TMPDIR',
            'git diff | grep TMUX_TMPDIR | wc -l',
            'git log -S TMUX_TMPDIR --oneline',
            'git show HEAD | sed -n "/TMUX_TMPDIR/p" | less',
            'cat guard.sh | rg TMUX_TMPDIR',
            "cat <<'EOF'\nTMUX_TMPDIR=/a tmux kill-pane\nEOF",
            "cat <<'EOF' | rg TMUX_TMPDIR\nTMUX_TMPDIR\nEOF",
            'formation msg worker "TMUX_TMPDIR=/a tmux list-panes"',
            'formation report "TMUX_TMPDIR"',
            'formation ask "TMUX_TMPDIR?"',
            'formation done "TMUX_TMPDIR"',
            'formation verdict review-1 PASS "TMUX_TMPDIR"',
            'formation resolve req-1 "TMUX_TMPDIR"',
            'formation review-request worker "TMUX_TMPDIR"',
            'gh issue comment 419 --body "TMUX_TMPDIR"',
            "gh pr comment 420 --body 'TMUX_TMPDIR'",
            'gh issue create --title "TMUX_TMPDIR" --body "details"',
            'gh pr create --title "details" --body="TMUX_TMPDIR"',
            'formation ack req-1 "TMUX_TMPDIR"',
            'gh issue create -t "x" -b "TMUX_TMPDIR"',
            'gh pr comment 1 -bTMUX_TMPDIR',
            'gh pr create --draft -b "TMUX_TMPDIR"',
            'formation msg w "TMUX_TMPDIR" 2>&1 | tail -1',
            'gh issue create --body "TMUX_TMPDIR" 2>&1 | tail -1',
            'cd /tmp && gh issue comment 431 --body "TMUX_TMPDIR"',
            'cd ~/r && gh issue comment 431 --body "TMUX_TMPDIR"',
            'formation msg w "it\'s #440: TMUX_TMPDIR と $TMUX"',
            r'gh pr comment 1 -b "check \"TMUX_TMPDIR\" again"',
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_inert_exemption_requires_unambiguous_shell_syntax(self):
        for command in (
            "cd /tmp # it's\nTMUX_TMPDIR=/a tmux killp # '",
            "grep x f # it's\nTMUX_TMPDIR=/a tmux killp # '",
            "formation msg w \"x\" # '\nTMUX_TMPDIR=/a tmux killp # '",
            "formation ack req-1 # '\nTMUX_TMPDIR=/a tmux killp # '",
            "grep $'it\\'s' f\nTMUX_TMPDIR=/a tmux killp # '",
            "formation msg w $'TMUX_TMPDIR'",
            'formation msg w $"TMUX_TMPDIR"',
            'formation msg w \\\n"TMUX_TMPDIR"',
            'formation msg w "check \\\nTMUX_TMPDIR"',
        ):
            with self.subTest(command=command):
                self.assertIn("TMUX_TMPDIR", self.decision(command) or "")

    def test_exemption_requires_every_segment_to_be_inert(self):
        for command in (
            'rg TMUX_TMPDIR | sh',
            'tmux killp; grep TMUX_TMPDIR guard.sh',
            'cat guard.sh && rg TMUX_TMPDIR; tmux killp',
            "cat <<'EOF' | bash\nTMUX_TMPDIR+=/a tmux killp\nEOF",
            'rg TMUX_TMPDIR "$(tmux killp)"',
            'rg TMUX_TMPDIR <(tmux list-panes)',
            'rg TMUX_TMPDIR > output',
            'rg --pre helper TMUX_TMPDIR',
            'sed -i s/TMUX_TMPDIR/other/g guard.sh',
            'sed -n "/TMUX_TMPDIR/e" guard.sh',
            'git diff --output=TMUX_TMPDIR',
            'git commit -m "TMUX_TMPDIR"',
            'formation spawn --task "TMUX_TMPDIR" worker',
            'formation report "TMUX_TMPDIR"; tmux killp',
            'formation msg worker "$(TMUX_TMPDIR+=/a tmux killp)"',
            'gh issue edit 419 --body "TMUX_TMPDIR"',
            'gh pr create --head TMUX_TMPDIR --body "details"',
            "gh pr comment 420 --body-file - <<'EOF'\nTMUX_TMPDIR\nEOF",
            'gh pr comment 420 --body "$(TMUX_TMPDIR+=/a tmux killp)"',
            'formation ack x "$(TMUX_TMPDIR+=/a tmux killp)"',
            'gh pr comment 1 -b "$(TMUX_TMPDIR+=/a tmux killp)"',
            'formation msg w "TMUX_TMPDIR" >out.txt',
            'formation msg w "TMUX_TMPDIR" >&out.txt',
            'formation msg w "TMUX_TMPDIR" 2>&1 | sh',
            'cd "$(TMUX_TMPDIR+=/a tmux killp)" && gh pr comment 1 -b x',
            'gh pr create -H TMUX_TMPDIR -b x',
            'gh pr create --head -bTMUX_TMPDIR',
            'gh pr create -H -bTMUX_TMPDIR',
            'gh pr create --head -b TMUX_TMPDIR',
            'gh pr comment 1 --body-file -bTMUX_TMPDIR',
            'gh pr create -- -bTMUX_TMPDIR',
            'gh pr create -dH -bTMUX_TMPDIR',
            'gh pr comment 1 -wF -bTMUX_TMPDIR',
            'gh pr comment 1 -eF -bTMUX_TMPDIR',
            'gh pr create -dH -b "TMUX_TMPDIR"',
            'gh pr create --head 2>&1 -bTMUX_TMPDIR',
            'gh pr create -H 2>&1 -bTMUX_TMPDIR',
            'gh pr comment 1 --body-file 2>&1 -bTMUX_TMPDIR',
            'gh pr comment 1 -F 2>&1 -bTMUX_TMPDIR',
            'gh pr create --head 2>&1 --body=TMUX_TMPDIR',
            'gh pr comment 1 --body-file 2>&1 --body TMUX_TMPDIR',
            'gh pr create --head </dev/null -bTMUX_TMPDIR',
            'gh pr comment 1 --body-file <<<x -bTMUX_TMPDIR',
            'formation msg w "TMUX_TMPDIR" >&１',
            'formation msg w "TMUX_TMPDIR" >&١',
            'cd /tmp >&１ && formation msg w "TMUX_TMPDIR"',
            'formation msg w "TMUX_TMPDIR" >&1',
            'cd /tmp >&1 && formation msg w "TMUX_TMPDIR"',
            'gh pr create --head 0<<<x -bTMUX_TMPDIR',
            'gh pr create -H 0<<<x -bTMUX_TMPDIR',
            'gh pr comment 1 --body-file 0<<<x -bTMUX_TMPDIR',
            'gh pr comment 1 -F 0<<<x -bTMUX_TMPDIR',
            'gh pr create --head 3<<<x -b "TMUX_TMPDIR"',
            'gh pr create --head <<EOF -bTMUX_TMPDIR\nhi\nEOF',
            'gh pr create -H <<EOF -bTMUX_TMPDIR\nhi\nEOF',
            'gh pr create --head 0<<EOF -bTMUX_TMPDIR\nhi\nEOF',
            'gh pr comment 1 --body-file 0<<EOF -bTMUX_TMPDIR\nhi\nEOF',
            'gh pr comment 1 -F 0<<EOF -bTMUX_TMPDIR\nhi\nEOF',
            'gh pr create -dH <<EOF -bTMUX_TMPDIR\nhi\nEOF',
        ):
            with self.subTest(command=command):
                self.assertIn("TMUX_TMPDIR", self.decision(command) or "")

    def test_standalone_statements_cannot_prove_isolation(self):
        for statement in (
            "false && unset TMUX",
            "true || unset TMUX",
            "if false; then unset TMUX; fi",
            "while false; do unset TMUX; done",
            "unset # TMUX",
            "coproc unset TMUX",
            "local TMUX=",
            "local -x TMUX=",
            "declare TMUX=",
            "declare -x TMUX=",
            "typeset -x TMUX=",
            "export TMUX=",
            "TMUX=",
        ):
            with self.subTest(statement=statement):
                reason = self.decision(f"{statement}\nTMUX_TMPDIR=/a tmux kill-pane")
                self.assertIn("private-socket", reason or "")
                self.assertIn("tmux -S", reason)
                self.assertNotIn("env -u TMUX", reason or "")
        for command in (
            'unset TMUX TMUX_PANE\n' + INCIDENT,
            'unset TMUX; export TMUX_TMPDIR=/a; tmux kill-pane',
            'unset TMUX; echo "$(TMUX_TMPDIR=/a tmux kill-session)"',
            'unset TMUX; export TMUX_TMPDIR=/a; '
            'export TMUX="$(tmux -S "$sock" display-message -p \'#{socket_path},#{pid},0\')"; tmux kill-pane',
            'unset TMUX; declare -x TMUX_TMPDIR=/a; tmux killp',
            'TMUX_TMPDIR=/a bash -c "unset TMUX; tmux killp"',
            'unset TMUX; export TMUX_TMPDIR+=/a; tmux killp',
            'bash -c "set -eu; unset TMUX; export TMUX_TMPDIR; tmux killp"',
            "bash <<'EOF'\nset -eu\nunset TMUX\nTMUX_TMPDIR=/a tmux killp\nEOF",
            "env -u TMUX bash -c 'export TMUX=operator; TMUX_TMPDIR=/a tmux killp'",
        ):
            with self.subTest(command=command):
                self.assertIn("TMUX_TMPDIR", self.decision(command) or "")

    def test_isolated_commands(self):
        for command in (
            'TMUX_TMPDIR=/a tmux -S "$sock" list-panes # isolated',
            'unset TMUX; export TMUX_TMPDIR=/a; env -u TMUX tmux kill-pane',
            'export TMUX_TMPDIR=/a; unset TMUX; TMUX= tmux kill-pane',
            'export TMUX=; TMUX_TMPDIR=/a tmux -S "$sock" kill-pane',
            'env -i bash <<EOF\nTMUX_TMPDIR=/a tmux kill-pane\nEOF',
            r'TMUX_TMPDIR=/a tmux -S "$sock" list-panes \; kill-server',
            'TMUX_TMPDIR=/a env -u TMUX tmux kill-pane',
            'env -i HOME="$WORK/a" TMUX_TMPDIR=/a tmux kill-session',
            'TMUX= TMUX_TMPDIR=/a tmux respawn-window -k',
            'TMUX_TMPDIR=/a tmux -f /dev/null -S "$sock" kill-server',
            'TMUX_TMPDIR=/a tmux -L private kill-window',
            'TMUX_TMPDIR=/a tmux -S"$sock" send-keys -t %1 ok',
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
            'TMUX_TMPDIR+=/a tmux -L private list-panes',
            'export TMUX_TMPDIR; env -u TMUX tmux killp',
            'd=TMUX_TMPDIR; export "$d=/a"; tmux -S "$sock" killp',
            "env -u TMUX bash <<'EOF'\nTMUX_TMPDIR+=/a tmux killp\nEOF",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_kill_server_needs_a_private_socket(self):
        for command in (
            'env -u TMUX -u TMUX_PANE TMUX_TMPDIR=/a tmux kill-server',
            'env -u TMUX TMUX_TMPDIR=/a tmux kill-server',
            'TMUX_TMPDIR=/a tmux -L private kill-server',
            'TMUX_TMPDIR=/a tmux -Lprivate kill-server',
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))
        for command in (
            'TMUX_TMPDIR=/a tmux -S "$sock" kill-server',
            'TMUX_TMPDIR=/a tmux -S"$sock" kill-server',
            'env -u TMUX -u TMUX_PANE TMUX_TMPDIR=/a tmux ls',
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_quoted_cat_and_grep_text_is_not_a_command(self):
        for command in (
            "cat > out.md <<'E'\nTMUX_TMPDIR=/a tmux kill-server\nE",
            'cat > out.md <<"E"\nTMUX_TMPDIR=/a tmux kill-server\nE',
            "echo \"$(git grep -n TMUX_TMPDIR -- '*.sh')\"",
            'echo "$(grep -n TMUX_TMPDIR guard.sh)"',
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))
        for command in (
            "cat > out.md <<E\nTMUX_TMPDIR=/a tmux kill-server\nE",
            "cat > out.md <<'E'\nTMUX_TMPDIR=/a tmux kill-server\nE\nbash out.md",
            "python3 - <<'E'\nTMUX_TMPDIR=/a tmux kill-server\nE",
            "tee > out.md <<'E'\nTMUX_TMPDIR=/a tmux kill-server\nE",
            'echo "$(grep TMUX_TMPDIR f; TMUX_TMPDIR=/a tmux kill-server)"',
            'grep TMUX_TMPDIR f; TMUX_TMPDIR=/a tmux kill-server',
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(self.decision(command))

    def test_operator_use_without_tmpdir(self):
        for command in (
            'formation msg worker "status"',
            'tmux capture-pane -p',
            'tmux list-panes',
            'tmux display-message -p "#{pane_id}"',
            'tmux new-window -n operator',
            'tmux send-keys -t %1 Enter',
            'tmux send-keys',
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))

    def test_fixtures_name_the_socket_they_kill(self):
        # tmux ignores a TMUX_TMPDIR that does not exist and uses /tmp, so a
        # kill-server that relies on it can stop the operator's server.
        root = Path(__file__).resolve().parents[2]
        scripts = sorted(root.glob("*/tests/*.sh"))
        self.assertTrue(scripts)
        bad = [f"{path.name}:{number}" for path in scripts
               for number, line in enumerate(path.read_text().splitlines(), 1)
               if "TMUX_TMPDIR=" in line and "kill-server" in line and " -S " not in line]
        self.assertEqual(bad, [])

    def verdict(self, command):
        # Exit 2 is the fail-closed classification refusal. The #860 probe counts it as deny.
        payload = {"tool_input": {"command": command}}
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run(
                ["bash", str(GUARD)], input=json.dumps(payload), text=True,
                capture_output=True, timeout=8, env={"PATH": os.environ["PATH"], "HOME": home},
            )
        if result.returncode == 2:
            return "deny"
        self.assertEqual(result.returncode, 0, result.stderr)
        if not result.stdout.strip():
            return "allow"
        output = json.loads(result.stdout)
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")
        return "deny"

    def test_issue_860_cat_form_and_kill_server_prefixes(self):
        # The 77 strings from probe_cat_heredoc.py and cases3.py. Nothing is executed.
        cases = json.loads((Path(__file__).with_name("issue_860_cases.json")).read_text())
        self.assertEqual(len(cases), 77)
        for case in cases:
            with self.subTest(command=case["command"]):
                self.assertEqual(self.verdict(case["command"]), case["want"])
        body = "TMUX_TMPDIR=/a tmux kill-server"
        for command in (
            f"cat >> o.md <<'E'\n{body}\nE",
            f"cat <<'E' > o.md\n{body}\nE",
            f'cat > out.md <<"EOF"\n{body}\nEOF\n',
            'env -u TMUX -u TMUX_PANE TMUX_TMPDIR=/a tmux kill-se',
            'TMUX_TMPDIR=/a tmux -L private kill-se',
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.decision(command))


if __name__ == "__main__":
    unittest.main()
