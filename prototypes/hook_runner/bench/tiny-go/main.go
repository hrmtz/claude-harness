// Tiny guard: the same three rules as tiny-rust, for the language micro-benchmark.
package main

import (
	"encoding/json"
	"io"
	"os"
	"regexp"
	"strings"
)

var rules = []struct{ re, reason string }{
	{`sops[[:space:]]+(-d|--decrypt)([[:space:]]|$)`, "use sops edit or sops exec-env"},
	{`printenv([[:space:]]+[A-Za-z_][A-Za-z0-9_]*|[[:space:]]*\||[[:space:]]*$)`, "env | cut -d= -f1"},
	{`(postgres(ql)?|mysql|mongodb(\+srv)?|redis|amqp|libsql)://[^:/@[:space:]]+:[^@[:space:]]+@`, "no password DSN in argv"},
}

func main() {
	raw, err := io.ReadAll(io.LimitReader(os.Stdin, 4<<20+1))
	if err != nil || len(raw) > 4<<20 {
		os.Stderr.WriteString("input refused\n")
		os.Exit(2)
	}
	var in struct {
		ToolInput struct {
			Command string `json:"command"`
		} `json:"tool_input"`
	}
	if json.Unmarshal(raw, &in) != nil {
		os.Stderr.WriteString("input refused\n")
		os.Exit(2)
	}
	var reasons []string
	for _, line := range strings.Split(in.ToolInput.Command, "\n") {
		for _, r := range rules {
			if regexp.MustCompile(r.re).MatchString(line) {
				reasons = append(reasons, r.reason)
			}
		}
	}
	if len(reasons) == 0 {
		return
	}
	out, _ := json.Marshal(map[string]any{"hookSpecificOutput": map[string]string{
		"hookEventName": "PreToolUse", "permissionDecision": "deny",
		"permissionDecisionReason": strings.Join(reasons, "\n")}})
	os.Stdout.Write(append(out, '\n'))
}
