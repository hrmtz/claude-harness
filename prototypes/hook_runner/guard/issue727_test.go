package guard

import (
	"bytes"
	"encoding/json"
	"os/exec"
	"strings"
	"testing"
)

// Issue #727: a PEM BEGIN marker is a private key value only when a body line
// of 40+ base64 characters follows it. Shell and Go must agree. All values are
// synthetic and the commands are never executed.
func TestIssue727PemBodyLine(t *testing.T) {
	begin := "-----BE" + "GIN PRIVATE KEY-----"
	end := "-----END PRIVATE KEY-----"
	body := strings.Repeat("QUJD", 10)
	short := body[:39]
	cases := []struct {
		name, cmd string
		deny      bool
	}{
		{"bare-marker", "echo '" + begin + "'", false},
		{"bare-marker-and-end", `echo '` + begin + `\n` + end + `'`, false},
		{"body-no-end", `echo '` + begin + `\n` + body + `'`, true},
		{"full-block", `echo '` + begin + `\n` + body + `\n` + body + `\n` + end + `'`, true},
		{"body-39", `echo '` + begin + `\n` + short + `\n` + end + `'`, false},
		{"code-fence", "echo '```" + `\n` + begin + `\n` + body + `\n` + "```'", true},
		{"quoted", `echo '{"private_key": "` + begin + `\n` + body + `\n` + end + `\n"}'`, true},
		// #498 / #712: marker text and short test values from scanner sources.
		{"issue-498", `grep -n '` + begin + `' plugins/harness-core/bin/scan_session_creds.py`, false},
		{"issue-712", `echo 'header = "` + begin + `"\nbody = "QUJD" * 8\n` + strings.Repeat("QUJD", 8) + `'`, false},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			got := decideCmd(t, c.cmd, Env{})
			if (got.Kind != Allow) != c.deny {
				t.Fatalf("go: kind=%v ids=%v want deny=%v", got.Kind, got.IDs, c.deny)
			}
			if c.deny && !equalStrings(got.IDs, []string{IDValueLeak}) {
				t.Fatalf("go: ids=%v, want only the value leak", got.IDs)
			}
			if shell := shellDenies(t, c.cmd); shell != c.deny {
				t.Fatalf("shell deny=%v, go deny=%v", shell, c.deny)
			}
		})
	}
}

func shellDenies(t *testing.T, cmd string) bool {
	t.Helper()
	raw, err := json.Marshal(map[string]any{
		"tool_name":       "Bash",
		"hook_event_name": "PreToolUse",
		"tool_input":      map[string]string{"command": cmd},
	})
	if err != nil {
		t.Fatal(err)
	}
	c := exec.Command("bash", "../../../plugins/harness-core/hooks/bash_command_guard.sh")
	c.Stdin = bytes.NewReader(raw)
	c.Env = shellGuardEnv(t.TempDir())
	var stdout bytes.Buffer
	c.Stdout = &stdout
	err = c.Run()
	if _, ok := err.(*exec.ExitError); err != nil && !ok {
		t.Fatal(err)
	}
	return err != nil || strings.Contains(stdout.String(), `"deny"`)
}
