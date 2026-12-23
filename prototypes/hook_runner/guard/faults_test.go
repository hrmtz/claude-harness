package guard

import (
	"encoding/json"
	"os"
	"testing"
)

// L8: an agy Cwd moves the process only for the decision that asked for it.
func TestAgyCwdRestored(t *testing.T) {
	before, _ := os.Getwd()
	dir := t.TempDir()
	raw, _ := json.Marshal(map[string]any{"conversationId": "c", "hookEventName": "PreToolUse",
		"toolCall": map[string]any{"name": "run_command", "args": map[string]any{"CommandLine": "echo ok", "Cwd": dir}}})
	if r := Decide(raw, Env{}); r.Kind != Allow {
		t.Fatalf("echo ok: %+v", r)
	}
	if after, _ := os.Getwd(); after != before {
		t.Fatalf("cwd left at %s, want %s", after, before)
	}
}

// Each replayable step fault refuses with that step's message once the
// decision reaches the step, and does nothing when it does not.
func TestStepFaults(t *testing.T) {
	for _, c := range []struct{ step, cmd string }{
		{"message scrub", "ls"}, {"de-obfuscation pass", "ls"}, {"pattern match", "ls"},
		{"execution-output classification", "pgrep -f worker_a"},
		{"sops exec-env target classification", "ls sops-notes"},
		{"body-file path scan", "ls"}, {"symlink target scan", "ls"},
	} {
		r := decideCmd(t, c.cmd, Env{Faults: Faults{c.step: "fail"}})
		if r.Kind != Refuse || r.Stderr != "bash command guard "+c.step+" failed; refusing tool execution\n" {
			t.Errorf("%s: %+v", c.step, r)
		}
	}
	if r := decideCmd(t, "ls", Env{Faults: Faults{"execution-output classification": "fail"}}); r.Kind != Allow {
		t.Errorf("exec scanner fault fired without the scanner: %+v", r)
	}
	r := decideCmd(t, "echo ok", Env{AgyConversationID: "c", Faults: Faults{"jq": "fail"}})
	if r.Exit != 0 || r.Stdout != staticAgyDeny+"\n" {
		t.Errorf("agy with broken jq: %+v", r)
	}
	if f := ParseFaults("pattern match=hang;jq=fail;bad"); f["pattern match"] != "hang" || f["jq"] != "fail" || len(f) != 2 {
		t.Errorf("ParseFaults: %v", f)
	}
}

// TestStepIDsListed: every id a failing step reports is one RuleIDs lists,
// and every listed id has a description.
func TestStepIDsListed(t *testing.T) {
	listed := map[string]bool{}
	for _, id := range RuleIDs() {
		listed[id] = true
		if RuleInfo(id) == "" {
			t.Errorf("%s has no description", id)
		}
	}
	for step, id := range stepIDs {
		if !listed[id] {
			t.Errorf("step %q reports %s, which RuleIDs does not list", step, id)
		}
	}
	for _, id := range []string{IDSerialize, IDInternal, IDTimeout} {
		if !listed[id] {
			t.Errorf("%s not listed", id)
		}
	}
}
