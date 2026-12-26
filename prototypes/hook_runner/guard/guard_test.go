package guard

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"strings"
	"testing"
)

// The embedded catalog must equal a fresh extraction from today's scripts.
func TestCatalogDrift(t *testing.T) {
	out, err := exec.Command("bash", "../gen_catalog.sh").Output()
	if err != nil {
		t.Fatalf("gen_catalog.sh: %v", err)
	}
	if string(out) != string(catalogJSON) {
		t.Fatal("guard/catalog.json differs from a fresh gen_catalog.sh run: the guard, lib.sh, a scanner or the credential catalog changed (sources hashes). Port the change, then run gen_catalog.sh > guard/catalog.json")
	}
}

// shlexSplit must give Python's tokens, or Python's ValueError, for every
// punctuation set the scanners use.
func TestShlexMatchesPython(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Fatal("python3 not found")
	}
	inputs := []string{
		`ls -la`, `a;b&&c||d|e`, `echo "a b" 'c d' e\ f`, `x="a\"b" y='a\b'`, `"unterminated`,
		`trailing\`, `a<<EOF`, `cmd 2>&1 >/dev/null`, "a\nb;\nc", `echo "$(date)" ${X:-y}`,
		`printf '%s' "\\" "\n"`, `( sub ) { grp; }`, `""`, `'' x`, `a""b`, "tab\there\r", `日本 語`,
		`a&>b <<<c >>d`, `echo "\$x" "\a"`, `x=1 y=2 cmd`, `;;;`, `|&`,
	}
	configs := []struct{ punct, ws string }{
		{";&|()<>{}\n", " \t\r"}, {";&|()\n", " \t\r"}, {";&|\n<>", " \t\r"},
		{";&|<>()\n", " \t\r\n"}, {";&|(){}\n<>", " \t\r"},
	}
	script := `
import json, shlex, sys
cases = json.load(sys.stdin)
out = []
for src, punct, ws in cases:
    lex = shlex.shlex(src, posix=True, punctuation_chars=punct)
    lex.whitespace_split = True
    lex.whitespace = ws
    lex.commenters = ""
    toks = []
    try:
        for t in lex:
            toks.append(t)
        out.append([toks, False])
    except ValueError:
        out.append([toks, True])
json.dump(out, sys.stdout)
`
	var cases [][3]string
	for _, in := range inputs {
		for _, c := range configs {
			cases = append(cases, [3]string{in, c.punct, c.ws})
		}
	}
	data, _ := json.Marshal(cases)
	cmd := exec.Command("python3", "-I", "-c", script)
	cmd.Stdin = strings.NewReader(string(data))
	raw, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	var want [][2]json.RawMessage
	if err := json.Unmarshal(raw, &want); err != nil {
		t.Fatal(err)
	}
	for i, c := range cases {
		var wantToks []string
		var wantErr bool
		json.Unmarshal(want[i][0], &wantToks)
		json.Unmarshal(want[i][1], &wantErr)
		got, err := shlexSplit(c[0], c[1], c[2])
		if (err != nil) != wantErr || !equalStrings(got, wantToks) && !(len(got) == 0 && len(wantToks) == 0) {
			t.Errorf("%q punct=%q: got %q err=%v, python %q err=%v", c[0], c[1], got, err, wantToks, wantErr)
		}
	}
}

func TestTranslateERE(t *testing.T) {
	cases := map[string]string{
		`[^"\\]`:       `[^"\\\\]`,
		`a\n`:          `an`,
		`[[:blank:]]x`: "[" + classBlank + "]x",
		`x{30,}`:       `x{30,}`,
		`\$\{?`:        `\$\{?`,
		`[]a-]`:        `[\]a\-]`,
	}
	for in, want := range cases {
		if got := translateERE(in); got != want {
			t.Errorf("translateERE(%q) = %q, want %q", in, got, want)
		}
	}
}

func decideCmd(t *testing.T, cmd string, env Env) Result {
	t.Helper()
	raw, _ := json.Marshal(map[string]any{"tool_name": "Bash", "tool_input": map[string]string{"command": cmd}})
	return Decide(raw, env)
}

func TestCodexShellLaunches(t *testing.T) {
	data, err := os.ReadFile("../../../plugins/harness-core/tests/codex_shell_launches.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases map[string][]string
	if err := json.Unmarshal(data, &cases); err != nil {
		t.Fatal(err)
	}
	for _, want := range []Kind{Deny, Allow} {
		commands := cases[want.String()]
		agyOutput := ""
		if want == Deny {
			agyOutput = denyJSON(msgAgyStdin, true, Env{})
		}
		passed := 0
		for _, command := range commands {
			raw, _ := json.Marshal(map[string]any{"tool_name": "Bash", "turn_id": "test",
				"tool_input": map[string]string{"command": command}})
			got := Decide(raw, Env{})
			if got.Kind != want || (want == Deny && !equalStrings(got.IDs, []string{IDExecStdin})) {
				t.Errorf("%q: want %s, got %s %v", command, want, got.Kind, got.IDs)
				continue
			}
			raw, _ = json.Marshal(map[string]any{"hookEventName": "PreToolUse", "conversationId": "test",
				"toolCall": map[string]any{"name": "run_command", "args": map[string]string{"CommandLine": command}}})
			agy := Decide(raw, Env{})
			if agy.Kind != want || agy.Exit != 0 || agy.Stdout != agyOutput || !equalStrings(agy.IDs, got.IDs) {
				t.Errorf("agy %q: want %s, got %+v", command, want, agy)
				continue
			}
			passed++
		}
		if len(commands) == 0 {
			t.Fatalf("missing %s cases", want)
		}
		t.Logf("Codex and agy %s: %d/%d pairs", want, passed, len(commands))
	}
	if decideCmd(t, "bash", Env{}).Kind != Allow {
		t.Fatal("affected a non-Codex shell")
	}
	if Decide([]byte(`{"toolCall":{"name":"other_tool","args":{"CommandLine":"bash"}}}`), Env{}).Kind != Allow {
		t.Fatal("affected another agy tool")
	}
	t.Log("unrelated clients and tools unchanged: 2/2")
}

func TestQuotedHeredocs(t *testing.T) {
	data, err := os.ReadFile("../../../plugins/harness-core/tests/quoted_heredocs.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases map[string][]string
	if err := json.Unmarshal(data, &cases); err != nil {
		t.Fatal(err)
	}
	for key, want := range map[string]Kind{"allow": Allow, "deny": Deny, "deny_credential": Deny} {
		if len(cases[key]) == 0 {
			t.Fatalf("no %s cases", key)
		}
		for _, template := range cases[key] {
			for _, owner := range []string{"owners", "owner's", "owner\"s"} {
				cmd := strings.ReplaceAll(template, "owner's", owner)
				got := decideCmd(t, cmd, Env{})
				if got.Kind != want || (key == "deny" && !equalStrings(got.IDs, []string{IDExecSystemctl})) {
					t.Errorf("%q: got %v (%v), want %v", cmd, got.Kind, got.IDs, want)
				}
			}
		}
	}
}

// #819: a quoted -m " is not a message flag (test_audit0803 QuoteAwareMessageScrub).
func TestQuoteAwareMessageScrub(t *testing.T) {
	deny := `echo '-m "'; cat .env; echo '"'`
	if got := decideCmd(t, deny, Env{}); got.Kind != Deny {
		t.Fatalf("%q: got %v %v, want deny", deny, got.Kind, got.IDs)
	}
	allow := `git commit -m "fix: the .env loader skips blank lines"`
	if got := decideCmd(t, allow, Env{}); got.Kind != Allow {
		t.Fatalf("%q: got %v %v, want allow", allow, got.Kind, got.IDs)
	}
}

// #490: the shell runs $( and backticks inside -m/--body text (shared with
// test_audit0803_guard_holes.py SubstitutionInBody).
func TestSubstitutionInBody(t *testing.T) {
	data, err := os.ReadFile("../../../plugins/harness-core/tests/subst_bodies.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases map[string]any
	if err := json.Unmarshal(data, &cases); err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	env, alias, plain := dir+"/."+"env.local", dir+"/notes.txt", dir+"/readme.txt"
	for _, f := range []string{env, plain} {
		if err := os.WriteFile(f, nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	for _, link := range []string{alias, dir + "/my notes.txt"} {
		if err := os.Symlink(env, link); err != nil {
			t.Fatal(err)
		}
	}
	r := strings.NewReplacer("ALIAS", alias, "ENV", env, "PLAIN", plain, "DIR", dir)
	for key, want := range map[string]Kind{"deny": Deny, "allow": Allow} {
		list, _ := cases[key].([]any)
		if len(list) == 0 {
			t.Fatalf("no %s cases", key)
		}
		for _, template := range list {
			cmd := r.Replace(template.(string))
			if got := decideCmd(t, cmd, Env{}); got.Kind != want {
				t.Errorf("%q: got %v (%v), want %v", cmd, got.Kind, got.IDs, want)
			}
		}
	}
}

func TestDecideBasics(t *testing.T) {
	for cmd, want := range map[string]Kind{
		"git status":                  Allow,
		"sops -d x.enc.yaml":          Deny,
		"cat .env":                    Deny,
		"ls -la .env":                 Allow,
		"cat .env.example":            Allow,
		"pkill -f a.py; python3 a.py": Deny,
		"pkill -f \"open":             Refuse,
		"systemctl status nginx":      Deny,
	} {
		if got := decideCmd(t, cmd, Env{}); got.Kind != want {
			t.Errorf("%q: got %v (%v), want %v", cmd, got.Kind, got.IDs, want)
		}
	}
}

// #491 (test_audit0803_guard_holes.py MultiLineAllow): the metadata allow holds
// only for one plain-shaped line whose raw command starts with the verb, and
// find only with metadata predicates.
func TestMetaAllowShapes(t *testing.T) {
	deny := []string{
		"find . -name .env {-exec,cat} {} +", "find -files0-from .env",
		"find . -name -foo -files0-from .env", "find -name '' -files0-from .env",
		"find . -name *e -path .env", "find . -path .env #c", "find > -name -files0-from .env",
		"find \\-files0-from .env", `X="a ls" cat .env`, "X=a\u3000ls cat .env",
		`find -name x-m "-files0-from" .env`, `echo "a'" <(cat .env) "'b"`, `echo "${(e)X}" .env`,
	}
	allow := []string{
		"ls .env", "find . -name .env -type f", "find . -maxdepth 2 -name .env -mtime -7 -print",
		"find . -name '-foo' -path .env", "find . -name .env -newer -ref -type f",
		"find ./A\u3000B -name .env -print", "find . -mount -name .env -print0", "echo '(x)' .env",
	}
	for _, c := range deny {
		if got := decideCmd(t, c, Env{}); got.Kind != Deny {
			t.Errorf("%q: got %v %v, want deny", c, got.Kind, got.IDs)
		}
	}
	for _, c := range allow {
		if got := decideCmd(t, c, Env{}); got.Kind != Allow {
			t.Errorf("%q: got %v %v, want allow", c, got.Kind, got.IDs)
		}
	}
}

// Every refusal path keeps the deny contract: exit 2 on Claude-shaped hosts,
// a JSON deny with exit 0 on agy.
func TestRefusalShapes(t *testing.T) {
	r := Decide([]byte("not json"), Env{})
	if r.Kind != Refuse || r.Exit != 2 || !strings.Contains(r.Stderr, "input validation failed") {
		t.Fatalf("invalid input: %+v", r)
	}
	r = Decide([]byte("not json"), Env{AgyConversationID: "c"})
	if r.Exit != 0 || !strings.HasPrefix(r.Stdout, `{"decision":"deny"`) {
		t.Fatalf("agy invalid input: %+v", r)
	}
	r = Decide([]byte(`{"tool_input":{"command":5}}`), Env{})
	if r.Kind != Refuse || r.Exit != 2 {
		t.Fatalf("non-string command: %+v", r)
	}
	big := `{"tool_input":{"command":"ls"},"pad":"` + strings.Repeat("x", InputLimit) + `"}`
	if r = Decide([]byte(big), Env{}); r.Kind != Refuse || !strings.Contains(r.Stderr, "size limit") {
		t.Fatalf("oversized: %+v", r)
	}
}

// A scanner crash (an exception Python would not catch) refuses, never allows.
func TestScannerCrashRefuses(t *testing.T) {
	dir := t.TempDir()
	wd, _ := os.Getwd()
	defer os.Chdir(wd)
	os.Chdir(dir)
	// path_sources raises on an unterminated heredoc in the body-file scanner
	// (after the exec scanner already refused): both paths must not allow.
	r := decideCmd(t, "gh pr create --body-file x <<EOF\nno end", Env{})
	if r.Kind == Allow {
		t.Fatalf("unterminated heredoc allowed: %+v", r)
	}
}

func TestTmuxCorners(t *testing.T) {
	deny := []string{
		`formation orders "TMUX_TMPDIR"`,
		`formation order-extra worker "TMUX_TMPDIR"`,
		`formation object ord-1 "TMUX_TMPDIR" >out`,
		`formation cancel ord-1 "TMUX_TMPDIR" | sh`,
		`env -u TMUX -u TMUX_PANE TMUX_TMPDIR=/a tmux kill-server`,
		`env -u TMUX TMUX_TMPDIR=/a tmux kill-server`,
		`TMUX_TMPDIR=/a tmux -L private kill-server`,
		`TMUX_TMPDIR=/a tmux -Lprivate kill-server`,
		"cat > out.md <<E\nTMUX_TMPDIR=/a tmux kill-server\nE",
		"cat > out.md <<'E'\nTMUX_TMPDIR=/a tmux kill-server\nE\nbash out.md",
		"python3 - <<'E'\nTMUX_TMPDIR=/a tmux kill-server\nE",
		"tee > out.md <<'E'\nTMUX_TMPDIR=/a tmux kill-server\nE",
		`echo "$(grep TMUX_TMPDIR f; TMUX_TMPDIR=/a tmux kill-server)"`,
		`grep TMUX_TMPDIR f; TMUX_TMPDIR=/a tmux kill-server`,
	}
	allow := []string{
		`formation order --why "isolation" worker "check TMUX_TMPDIR"`,
		`formation object ord-1 "TMUX_TMPDIR is shared"`,
		`formation cancel ord-1 ord-2 "TMUX_TMPDIR changed"`,
		`TMUX_TMPDIR=/a tmux -S "$sock" kill-server`,
		`TMUX_TMPDIR=/a tmux -S"$sock" kill-server`,
		`TMUX_TMPDIR=/a tmux -S "$sock" list-panes \; kill-server`,
		`env -u TMUX -u TMUX_PANE TMUX_TMPDIR=/a tmux ls`,
		`TMUX_TMPDIR=/a tmux -L private kill-window`,
		"cat > out.md <<'E'\nTMUX_TMPDIR=/a tmux kill-server\nE",
		"cat > out.md <<\"E\"\nTMUX_TMPDIR=/a tmux kill-server\nE",
		`echo "$(git grep -n TMUX_TMPDIR -- '*.sh')"`,
		`echo "$(grep -n TMUX_TMPDIR guard.sh)"`,
		`tmux ls`,
	}
	for _, cmd := range deny {
		got := decideCmd(t, cmd, Env{})
		if got.Kind != Deny || !strings.Contains(got.Reason, "private-socket") || strings.Contains(got.Reason, "env -u TMUX") {
			t.Errorf("deny %q: kind=%v reason=%q ids=%v", cmd, got.Kind, got.Reason, got.IDs)
		}
	}
	for _, cmd := range allow {
		if got := decideCmd(t, cmd, Env{}); got.Kind != Allow {
			t.Errorf("allow %q: kind=%v ids=%v reason=%q", cmd, got.Kind, got.IDs, got.Reason)
		}
	}
}

// The 77 strings from probe_cat_heredoc.py and cases3.py (#860). Nothing is executed.
func TestIssue860(t *testing.T) {
	data, err := os.ReadFile("../../../plugins/harness-core/tests/issue_860_cases.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		Want    string `json:"want"`
		Command string `json:"command"`
	}
	if err := json.Unmarshal(data, &cases); err != nil {
		t.Fatal(err)
	}
	if len(cases) != 77 {
		t.Fatalf("got %d cases, want 77", len(cases))
	}
	for _, c := range cases {
		got := decideCmd(t, c.Command, Env{})
		if c.Want == "allow" {
			if got.Kind != Allow {
				t.Errorf("allow %q: kind=%v ids=%v reason=%q", c.Command, got.Kind, got.IDs, got.Reason)
			}
			continue
		}
		if got.Kind == Allow {
			t.Errorf("deny %q: allowed", c.Command)
		}
	}
	body := "TMUX_TMPDIR=/a tmux kill-server"
	for _, cmd := range []string{
		"cat >> o.md <<'E'\n" + body + "\nE",
		"cat <<'E' > o.md\n" + body + "\nE",
		"cat > out.md <<\"EOF\"\n" + body + "\nEOF\n",
		`env -u TMUX -u TMUX_PANE TMUX_TMPDIR=/a tmux kill-se`,
		`TMUX_TMPDIR=/a tmux -L private kill-se`,
	} {
		if got := decideCmd(t, cmd, Env{}); got.Kind != Allow {
			t.Errorf("allow %q: kind=%v ids=%v reason=%q", cmd, got.Kind, got.IDs, got.Reason)
		}
	}
}

// Issue #862: a heredoc the scanner cannot parse stays a refusal, and the
// refusal names the scanner's own sentence. The command text is not included.
// Shell and Go must print the same line. Nothing here is executed.
func TestIssue862HeredocRefusalReason(t *testing.T) {
	data, err := os.ReadFile("../../../plugins/harness-core/tests/issue_860_cases.json")
	if err != nil {
		t.Fatal(err)
	}
	var rows []struct {
		Command string `json:"command"`
	}
	if err := json.Unmarshal(data, &rows); err != nil {
		t.Fatal(err)
	}
	var ansi []string
	for _, row := range rows {
		if strings.Contains(row.Command, "<<'E' $'\\''") {
			ansi = append(ansi, row.Command)
		}
	}
	if len(ansi) != 2 {
		t.Fatalf("ANSI-C opener rows: got %d", len(ansi))
	}
	cases := []struct{ name, cmd, cause string }{
		{"ansi-0", ansi[0], "unterminated heredoc or subshell"},
		{"ansi-1", ansi[1], "unterminated heredoc or subshell"},
		{"py-source", "python3 - <<'PY'\nprint(<<'E' $'\\'')\nPY\n", "missing heredoc body"},
		{"py-early-e", "python3 - <<'E'\ncode = \"\"\"\nE\nstill\nx = <<'NOEND'\n\"\"\"\nE\n", "unterminated heredoc"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			want, ok := heredocParseRefusal(c.cause)
			if !ok {
				t.Fatalf("cause %q not named", c.cause)
			}
			got := decideCmd(t, c.cmd, Env{})
			if got.Kind != Refuse || got.Exit != 2 || got.Reason != want || !equalStrings(got.IDs, []string{IDExecFail}) {
				t.Fatalf("go: kind=%v exit=%d ids=%v reason=%q", got.Kind, got.Exit, got.IDs, got.Reason)
			}
			if strings.Contains(got.Reason, c.cmd) || strings.Contains(got.Reason, "\n") {
				t.Fatalf("reason contains the command: %q", got.Reason)
			}
			rc, stderr := runShellGuard(t, c.cmd)
			if rc != 2 || stderr != want+"\n" {
				t.Fatalf("shell rc=%d stderr=%q want=%q", rc, stderr, want)
			}
		})
	}
}

func runShellGuard(t *testing.T, cmd string) (int, string) {
	t.Helper()
	raw, err := json.Marshal(map[string]any{
		"tool_name":       "Bash",
		"hook_event_name": "PreToolUse",
		"tool_input":      map[string]string{"command": cmd},
	})
	if err != nil {
		t.Fatal(err)
	}
	home := t.TempDir()
	c := exec.Command("bash", "../../../plugins/harness-core/hooks/bash_command_guard.sh")
	c.Stdin = bytes.NewReader(raw)
	var stderr bytes.Buffer
	c.Stderr = &stderr
	c.Env = shellGuardEnv(home)
	err = c.Run()
	if err == nil {
		t.Fatalf("shell allowed, stderr=%q", stderr.String())
	}
	exit, ok := err.(*exec.ExitError)
	if !ok {
		t.Fatal(err)
	}
	return exit.ExitCode(), stderr.String()
}

func shellGuardEnv(home string) []string {
	env := []string{"HOME=" + home, "HISTFILE=/dev/null", "LC_ALL=C"}
	for _, e := range os.Environ() {
		key, _, _ := strings.Cut(e, "=")
		switch {
		case key == "HOME" || key == "HISTFILE" || key == "LC_ALL":
		case strings.HasPrefix(key, "GROK_"), strings.HasPrefix(key, "ANTIGRAVITY_"):
		case key == "TMUX" || key == "TMUX_PANE" || key == "TMUX_TMPDIR":
		default:
			env = append(env, e)
		}
	}
	return env
}
