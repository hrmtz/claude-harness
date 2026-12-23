package guard

import (
	"encoding/json"
	"strings"
	"testing"
)

func BenchmarkDecide8KiB(b *testing.B) {
	raw, _ := json.Marshal(map[string]any{"tool_input": map[string]string{"command": "echo " + strings.Repeat("a", 8187)}})
	for i := 0; i < b.N; i++ {
		Decide(raw, Env{})
	}
}
