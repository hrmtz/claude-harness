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

	// Unreadable stdin (a directory: read fails with EISDIR): refuse_tool's
	// shape, exit 2 elsewhere, and on agy a JSON deny with exit 0, since agy
	// treats exit 2 as allow.
	const msg = "bash command guard input acquisition failed; refusing tool execution"
	for _, agy := range []bool{false, true} {
		dir, err := os.Open(t.TempDir())
		if err != nil {
			t.Fatal(err)
		}
		cmd := exec.Command(bin, "bash-guard")
		cmd.Env = os.Environ()
		if agy {
			cmd.Env = append(cmd.Env, "ANTIGRAVITY_CONVERSATION_ID=c")
		}
		cmd.Stdin = dir
		var out, errb strings.Builder
		cmd.Stdout, cmd.Stderr = &out, &errb
		err = cmd.Run()
		dir.Close()
		code := 0
		if ee, ok := err.(*exec.ExitError); ok {
			code = ee.ExitCode()
		}
		if agy && (code != 0 || out.String() != `{"decision":"deny","reason":"`+msg+`"}`+"\n") {
			t.Errorf("agy unreadable stdin: code=%d out=%q err=%q", code, out.String(), errb.String())
		}
		if !agy && (code != 2 || out.String() != "" || errb.String() != msg+"\n") {
			t.Errorf("unreadable stdin: code=%d out=%q err=%q", code, out.String(), errb.String())
		}
	}
}
