package main

import (
	"io"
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

// #495: a timeout or crash answers in agy's protocol when agy is known from the
// payload alone, as the bash watchdog does; anything else keeps exit 2.
func TestAgyPayloadWatchdog(t *testing.T) {
	bin := filepath.Join(t.TempDir(), "harness-check")
	if out, err := exec.Command("go", "build", "-o", bin, ".").CombinedOutput(); err != nil {
		t.Fatalf("build: %v\n%s", err, out)
	}
	const agyDeny = `{"decision":"deny","reason":"Bash guard failed or timed out."}` + "\n"
	const agy = `{"conversationId":"c","hookEventName":"PreToolUse","stepIdx":1,"toolCall":{"name":"run_command","args":{"CommandLine":"ls"}}}`
	const plain = `{"tool_name":"Bash","tool_input":{"command":"ls"}}`
	for _, c := range []struct {
		name, payload, fault, env string
		code                      int
		out                       string
	}{
		{"agy payload timeout", agy, "pattern match=hang", "", 0, agyDeny},
		{"agy env timeout", plain, "pattern match=hang", "c", 0, agyDeny},
		{"agy payload crash", agy, "input=die", "", 0,
			`{"decision":"deny","reason":"bash command guard internal step failed; refusing tool execution"}` + "\n"},
		{"plain timeout", plain, "pattern match=hang", "", 2, ""},
		{"grok-like timeout", `{"hookEventName":"PreToolUse","tool_input":{"command":"ls"}}`, "pattern match=hang", "", 2, ""},
		{"unparsable timeout", `{"toolCall":`, "input=hang", "", 2, ""},
		{"agy payload, jq hangs", agy, "input=hang;jq=hang", "", 2, ""},
		{"agy payload, head hangs", agy, "input=hang;head=hang", "", 2, ""},
	} {
		cmd := exec.Command(bin, "bash-guard")
		cmd.Env = append(os.Environ(), "HARNESS_CHECK_FAULT="+c.fault, "ANTIGRAVITY_CONVERSATION_ID="+c.env)
		cmd.Stdin = strings.NewReader(c.payload)
		var out, errb strings.Builder
		cmd.Stdout, cmd.Stderr = &out, &errb
		err := cmd.Run()
		code := 0
		if ee, ok := err.(*exec.ExitError); ok {
			code = ee.ExitCode()
		}
		if code != c.code || out.String() != c.out || (c.code == 2) != strings.Contains(errb.String(), "refusing tool execution") {
			t.Errorf("%s: code=%d out=%q err=%q", c.name, code, out.String(), errb.String())
		}
	}
}

// #495 boundary: when agy registered the hook (the binary runs from agy's
// plugin copy, or ANTIGRAVITY_CONVERSATION_ID is set), any failure leaves as
// agy's deny with exit 0, as the bash watchdog's EXIT trap does. Other
// locations keep exit 2. A payload whose writer never closes stdin is seen
// as far as it arrived.
func TestAgyBoundary(t *testing.T) {
	tmp := t.TempDir()
	home := filepath.Join(tmp, "home")
	plugin := filepath.Join(home, ".gemini/config/plugins/harness-core/hooks")
	elsewhere := filepath.Join(home, ".gemini/config/plugins/harness-core-copy/hooks")
	for _, dir := range []string{plugin, elsewhere} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
		if out, err := exec.Command("go", "build", "-o", filepath.Join(dir, "harness-check"), ".").CombinedOutput(); err != nil {
			t.Fatalf("build: %v\n%s", err, out)
		}
	}
	const agyDeny = `{"decision":"deny","reason":"Bash guard failed or timed out."}` + "\n"
	const plain = `{"tool_name":"Bash","tool_input":{"command":"ls"}}`
	const plainDeny = `{"tool_name":"Bash","tool_input":{"command":"cat .env"}}`
	agy := `{"conversationId":"c","hookEventName":"PreToolUse","stepIdx":1,"toolCall":{"name":"run_command","args":{"CommandLine":"ls"}}}`
	run := func(dir, payload, fault, agyEnv string, holdStdin bool) (int, string, string, time.Duration) {
		cmd := exec.Command(filepath.Join(dir, "harness-check"), "bash-guard")
		cmd.Env = append(os.Environ(), "HOME="+home, "HARNESS_CHECK_FAULT="+fault, "ANTIGRAVITY_CONVERSATION_ID="+agyEnv)
		stdin, err := cmd.StdinPipe()
		if err != nil {
			t.Fatal(err)
		}
		var out, errb strings.Builder
		cmd.Stdout, cmd.Stderr = &out, &errb
		start := time.Now()
		if err := cmd.Start(); err != nil {
			t.Fatal(err)
		}
		io.WriteString(stdin, payload)
		if !holdStdin {
			stdin.Close()
		}
		err = cmd.Wait()
		stdin.Close()
		code := 0
		if ee, ok := err.(*exec.ExitError); ok {
			code = ee.ExitCode()
		}
		return code, out.String(), errb.String(), time.Since(start)
	}
	for _, c := range []struct {
		name, dir, payload, fault, env string
		hold                           bool
		code                           int
		out                            string
	}{
		{"registered allow", plugin, plain, "", "", false, 0, ""},
		{"registered panic before input", plugin, plain, "panic", "", false, 0, agyDeny},
		{"registered hang before input", plugin, plain, "hang", "", false, 0, agyDeny},
		{"registered crash in a step", plugin, plain, "input=die", "", false, 0, agyDeny},
		{"registered timeout", plugin, plain, "pattern match=hang", "", false, 0, agyDeny},
		{"registered stdin without EOF", plugin, plain, "", "", true, 0, agyDeny},
		{"registered non-agy answer", plugin, plainDeny, "", "", false, 0, agyDeny},
		{"env marker, stdin without EOF", elsewhere, plain, "", "c", true, 0, agyDeny},
		{"agy payload without EOF", elsewhere, agy + strings.Repeat(" ", 16384), "", "", true, 0, agyDeny},
		{"other location timeout", elsewhere, plain, "pattern match=hang", "", false, 2, ""},
		{"other location panic", elsewhere, plain, "panic", "", false, 2, ""},
		{"other location stdin without EOF", elsewhere, plain, "", "", true, 2, ""},
	} {
		code, out, errs, took := run(c.dir, c.payload, c.fault, c.env, c.hold)
		// agy's deny keeps the cause on stderr, as the bash trap does.
		if code != c.code || out != c.out || (c.code == 2 && !strings.Contains(errs, "refusing tool execution")) {
			t.Errorf("%s: code=%d out=%q err=%q", c.name, code, out, errs)
		}
		if took > 4*time.Second {
			t.Errorf("%s: answer took %v, past the 5 s hook kill margin", c.name, took)
		}
	}
}
