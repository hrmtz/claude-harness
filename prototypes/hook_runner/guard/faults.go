package guard

import (
	"strconv"
	"strings"
	"time"
)

// Faults injects a failure at a named step (HARNESS_CHECK_FAULT=step=mode;...).
// The gate harness uses it to replay the fail-closed tests of today's guard:
// a stand-in tool first on PATH breaks one step of the shell guard, and
// harness/faults.py translates that stand-in into the same step here (the
// step names are the ones in today's "<step> failed" refusals). A fault can
// only turn a decision into a refusal.
//
// Modes: fail (the step's own refusal), hang (block; the outer deadline
// refuses), die (a crash outside any step), sleep=<seconds>.
// Step "jq" with mode fail is today's guard with a broken jq: validation
// fails, agy is known only from the environment, and an agy deny falls back
// to emit_deny's static payload.
type Faults map[string]string

// ParseFaults reads "step=mode;step=mode". Unknown text yields no fault.
func ParseFaults(s string) Faults {
	f := Faults{}
	for _, part := range strings.Split(s, ";") {
		if step, mode, ok := strings.Cut(part, "="); ok && step != "" {
			f[step] = mode
		}
	}
	return f
}

func (f Faults) at(step string) {
	mode := f[step]
	switch {
	case mode == "":
	case mode == "fail":
		failStep(step)
	case mode == "hang":
		select {}
	case mode == "die":
		panic("injected crash")
	case strings.HasPrefix(mode, "sleep="):
		if s, err := strconv.ParseFloat(strings.TrimPrefix(mode, "sleep="), 64); err == nil {
			time.Sleep(time.Duration(s * float64(time.Second)))
		}
	}
}

const staticAgyDeny = `{"decision":"deny","reason":"Harness could not serialize the guard decision."}`
