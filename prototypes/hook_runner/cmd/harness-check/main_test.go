package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Fail-closed contract of the executable: an internal panic, a hang past the
// deadline and an unknown mode all refuse; agy (by environment) gets a JSON deny.
func TestFailClosed(t *testing.T) {
	bin := filepath.Join(t.TempDir(), "harness-check")
	if out, err := exec.Command("go", "build", "-o", bin, ".").CombinedOutput(); err != nil {
		t.Fatalf("build: %v\n%s", err, out)
	}
	allowed := `{"tool_name":"Bash","tool_input":{"command":"git status"}}`
	run := func(env []string, args ...string) (int, string, string, time.Duration) {
		cmd := exec.Command(bin, args...)
		cmd.Env = append(os.Environ(), env...)
		cmd.Stdin = strings.NewReader(allowed)
		var out, errb strings.Builder
		cmd.Stdout, cmd.Stderr = &out, &errb
		start := time.Now()
		err := cmd.Run()
		code := 0
		if ee, ok := err.(*exec.ExitError); ok {
			code = ee.ExitCode()
		}
		return code, out.String(), errb.String(), time.Since(start)
	}
	if code, out, _, _ := run(nil, "bash-guard"); code != 0 || out != "" {
		t.Fatalf("baseline allow: code=%d out=%q", code, out)
	}
	for _, fault := range []string{"panic", "hang", "slow"} {
		code, out, errs, took := run([]string{"HARNESS_CHECK_FAULT=" + fault}, "bash-guard")
		if code != 2 || out != "" || !strings.Contains(errs, "refusing tool execution") {
			t.Errorf("%s: code=%d out=%q err=%q", fault, code, out, errs)
		}
		if took > 4*time.Second {
			t.Errorf("%s: refusal took %v, past the 5 s hook kill margin", fault, took)
		}
		code, out, _, _ = run([]string{"HARNESS_CHECK_FAULT=" + fault, "ANTIGRAVITY_CONVERSATION_ID=c"}, "bash-guard")
		if code != 0 || !strings.Contains(out, `"decision":"deny"`) {
			t.Errorf("%s agy: code=%d out=%q", fault, code, out)
		}
	}
	if code, _, _, _ := run(nil, "no-such-mode"); code != 2 {
		t.Errorf("unknown mode: code=%d", code)
	}
}
