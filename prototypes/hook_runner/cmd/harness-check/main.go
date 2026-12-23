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
	"sync/atomic"
	"time"

	"harnesscheck/guard"
)

// deadline matches the bash watchdog (3 s, 2 s short of the hook kill at 5 s).
var deadline = 3 * time.Second

const (
	timeoutMsg    = "bash command guard run timed out or its watchdog could not start; refusing tool execution"
	agyTimeoutMsg = `{"decision":"deny","reason":"Bash guard failed or timed out."}`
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
	done := make(chan guard.Result, 1)
	// The payload as the watchdog copied it (#495): a refusal checks it for agy.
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
		raw, err := io.ReadAll(io.LimitReader(os.Stdin, guard.InputLimit+1))
		read.Store(&raw)
		if err != nil {
			const msg = "bash command guard input acquisition failed; refusing tool execution"
			r := guard.Result{Kind: guard.Refuse, IDs: []string{guard.IDInternal}, Stderr: msg + "\n", Exit: 2}
			if guard.PayloadIsAgy(raw, env) {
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
