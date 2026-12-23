// harness-check: stage 7a prototype of the compiled bash guard. Nothing
// registers it as a hook; the gate runner calls it next to today's script.
//
//	harness-check bash-guard   hook mode: hook JSON on stdin, today's output contract
//	harness-check explain      same decision, printed as one JSON line with rule IDs
//	harness-check rules        every deny rule and scanner path ID, one per line
//
// Fail closed: a panic, a deadline overrun or an unreadable stdin refuses the
// tool exactly as the bash watchdog does.
package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"time"

	"harnesscheck/guard"
)

// deadline matches the bash watchdog (3 s, 2 s short of the hook kill at 5 s).
var deadline = 3 * time.Second

const (
	timeoutMsg    = "bash command guard run timed out or its watchdog could not start; refusing tool execution"
	agyTimeoutMsg = `{"decision":"deny","reason":"Bash guard failed or timed out."}`
	// lib.sh emit_deny's fixed answer when jq is broken; the bash trap passes it as is.
	staticDeny = `{"decision":"deny","reason":"Harness could not serialize the guard decision."}`
)

func main() {
	mode := "bash-guard"
	if len(os.Args) > 1 {
		mode = os.Args[1]
	}
	switch mode {
	case "rules":
		for _, id := range guard.RuleIDs() {
			fmt.Printf("%s\t%s\n", id, guard.RuleInfo(id))
		}
		return
	case "sources":
		fmt.Print(guard.Sources())
		return
	case "bash-guard", "explain":
	default:
		fmt.Fprintf(os.Stderr, "harness-check: unknown mode %q; refusing tool execution\n", mode)
		os.Exit(2)
	}
	env := guard.Env{
		AgyConversationID: os.Getenv("ANTIGRAVITY_CONVERSATION_ID"),
		GrokSessionID:     os.Getenv("GROK_SESSION_ID"),
		GrokHookEvent:     os.Getenv("GROK_HOOK_EVENT"),
		Home:              os.Getenv("HOME"),
		Faults:            guard.ParseFaults(os.Getenv("HARNESS_CHECK_FAULT")),
	}
	// #495: the host as registered (registrationHost); the decision and the
	// boundary both follow it, so an inherited marker cannot make another CLI agy.
	switch registrationHost() {
	case "agy":
		if env.AgyConversationID == "" {
			env.AgyConversationID = "registered"
		}
	case "other":
		env.AgyConversationID, env.NotAgy = "", true
	}
	registered := env.AgyConversationID != ""
	done := make(chan guard.Result, 1)
	// The payload as read so far, like the bash watchdog's input copy (#495):
	// a refusal checks it for agy even when stdin never reaches EOF.
	var read atomic.Pointer[[]byte]
	payload := func() []byte {
		if raw := read.Load(); raw != nil {
			return *raw
		}
		return nil
	}
	go func() {
		defer func() {
			if p := recover(); p != nil {
				done <- failed(env, payload())
			}
		}()
		fault()
		var raw []byte
		var err error
		in := io.LimitReader(os.Stdin, guard.InputLimit+1)
		chunk := make([]byte, 32*1024)
		for {
			n, e := in.Read(chunk)
			if n > 0 {
				raw = append(raw, chunk[:n]...)
				seen := raw[:len(raw):len(raw)] // later appends never touch this view
				read.Store(&seen)
			}
			if e == io.EOF {
				break
			}
			if e != nil {
				err = e
				break
			}
		}
		if err != nil {
			const msg = "bash command guard input acquisition failed; refusing tool execution"
			r := guard.Result{Kind: guard.Refuse, IDs: []string{guard.IDInternal}, Stderr: msg + "\n", Exit: 2}
			if registered || guard.PayloadIsAgy(raw, env) {
				r = guard.Result{Kind: guard.Refuse, IDs: []string{guard.IDInternal},
					Stdout: `{"decision":"deny","reason":"` + msg + `"}` + "\n"}
			}
			done <- r
			return
		}
		done <- guard.Decide(raw, env)
	}()
	var res guard.Result
	select {
	case res = <-done:
	case <-time.After(deadline):
		res = guard.Result{Kind: guard.Refuse, IDs: []string{guard.IDTimeout}, Stderr: timeoutMsg + "\n", Exit: 2}
		if guard.PayloadIsAgy(payload(), env) {
			res = guard.Result{Kind: guard.Refuse, IDs: []string{guard.IDTimeout}, Stdout: agyTimeoutMsg + "\n"}
		}
	}
	res = boundary(res, registered, env.Faults["jq"] != "")
	if mode == "explain" {
		line, _ := json.Marshal(map[string]any{"kind": res.Kind.String(), "ids": res.IDs, "files": res.Files,
			"reason": res.Reason, "stdout": res.Stdout, "stderr": res.Stderr, "exit": res.Exit})
		fmt.Println(string(line))
		return
	}
	if _, err := io.WriteString(os.Stdout, res.Stdout); err != nil && res.Kind != guard.Allow {
		os.Exit(2) // a deny that cannot be written must not read as allow
	}
	io.WriteString(os.Stderr, res.Stderr)
	os.Exit(res.Exit)
}

// boundary is the bash watchdog's EXIT trap for a registered agy hook: any
// nonzero exit, and stdout that is not one agy deny object, leave as agy's
// deny with exit 0 (agy reads exit 2 as allow). Empty stdout with exit 0 is
// agy's allow. Other callers are unchanged: an agy answer would read as allow
// in Claude or Codex.
// The bash trap checks stdout with jq, so a broken jq (noJq) fails the check.
func boundary(res guard.Result, registered, noJq bool) guard.Result {
	switch {
	case !registered:
		return res
	case res.Exit != 0:
		res.Kind, res.Stdout, res.Exit = guard.Refuse, agyTimeoutMsg+"\n", 0
	case res.Stdout != "" && res.Stdout != staticDeny+"\n" && (noJq || !agyDecision(res.Stdout)):
		res.Kind, res.Stdout = guard.Refuse, agyTimeoutMsg+"\n"
		res.IDs = append(res.IDs, guard.IDInternal)
		res.Stderr += "bash command guard answer is not an agy decision; refusing tool execution\n"
	}
	return res
}

// agyDecision: exactly one object {"decision":"deny","reason":<string>} and
// nothing after it but white space.
func agyDecision(out string) bool {
	dec := json.NewDecoder(strings.NewReader(out))
	var v map[string]any
	var rest any
	if dec.Decode(&v) != nil || dec.Decode(&rest) != io.EOF || len(v) != 2 || v["decision"] != "deny" {
		return false
	}
	_, ok := v["reason"].(string)
	return ok
}

// registrationHost is the bash watchdog's host rule: "agy" when this program
// runs from the directory `agy plugin install` wrote, as invoked (symlinks not
// resolved), or HARNESS_CHASSIS is agy; "other" for any other HARNESS_CHASSIS
// or a path under $HOME/.claude/; "" when unknown (a checkout), which keeps
// the marker and payload rules of before #495.
func registrationHost() string {
	home := os.Getenv("HOME")
	dir := ""
	if strings.Contains(os.Args[0], "/") {
		if abs, err := filepath.Abs(filepath.Dir(os.Args[0])); err == nil {
			dir = abs
		}
	}
	switch c := os.Getenv("HARNESS_CHASSIS"); {
	case home != "" && dir != "" && dir == filepath.Join(home, ".gemini/config/plugins/harness-core/hooks"):
		return "agy"
	case c == "agy":
		return "agy"
	case c != "":
		return "other"
	case home != "" && dir != "" && strings.HasPrefix(dir+"/", filepath.Join(home, ".claude")+"/"):
		return "other"
	}
	return ""
}

// failed is the outer watchdog's answer for a crashed guard run.
func failed(env guard.Env, raw []byte) guard.Result {
	if guard.PayloadIsAgy(raw, env) {
		return guard.Result{Kind: guard.Refuse, IDs: []string{guard.IDInternal}, Stdout: agyTimeoutMsg + "\n"}
	}
	return guard.Result{Kind: guard.Refuse, IDs: []string{guard.IDInternal},
		Stderr: "bash command guard run failed (internal error); refusing tool execution\n", Exit: 2}
}

// fault injects failures for the fail-closed tests (HARNESS_CHECK_FAULT).
// Every injected fault can only turn a decision into a refusal.
func fault() {
	switch os.Getenv("HARNESS_CHECK_FAULT") {
	case "panic":
		panic("injected fault")
	case "hang":
		select {}
	case "slow":
		time.Sleep(deadline + time.Second)
	}
}
