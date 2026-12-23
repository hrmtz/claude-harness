package guard

import (
	"bufio"
	"encoding/json"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"testing"
)

// TestEREMatchesGrep checks every catalog ERE, as translated for RE2, against
// GNU grep line by line on a corpus of command lines (HC_ERE_LINES, one per
// line; written by harness/in_container.sh ere). Value shapes are compared as
// grep -o extracts them, the way the value scan uses them.
func TestEREMatchesGrep(t *testing.T) {
	path := os.Getenv("HC_ERE_LINES")
	if path == "" {
		t.Fatal("HC_ERE_LINES not set (run the container gate)")
	}
	if out, _ := exec.Command("grep", "--version").Output(); !strings.Contains(string(out), "GNU grep") {
		t.Fatal("needs GNU grep")
	}
	f, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	var lines []string
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 1<<20), 1<<24)
	for sc.Scan() {
		lines = append(lines, sc.Text())
	}
	f.Close()
	if sc.Err() != nil || len(lines) == 0 {
		t.Fatalf("incomplete ERE corpus: lines=%d, err=%v", len(lines), sc.Err())
	}

	grep := func(args ...string) []string {
		cmd := exec.Command("grep", append(args, "--", path)...)
		cmd.Env = append(os.Environ(), "LC_ALL=C.UTF-8")
		out, err := cmd.Output()
		if err != nil && (cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != 1) {
			t.Fatalf("grep: %v", err)
		}
		var res []string
		for _, l := range strings.Split(strings.TrimSuffix(string(out), "\n"), "\n") {
			if l != "" {
				res = append(res, l)
			}
		}
		return res
	}
	total := 0
	for _, r := range guardRules {
		want := map[int]bool{}
		for _, l := range grep("-nE", r.Pattern) {
			n, _ := strconv.Atoi(l[:strings.IndexByte(l, ':')])
			want[n] = true
		}
		hits := 0
		for i, line := range lines {
			got := r.re.MatchString(line)
			if got != want[i+1] {
				t.Errorf("%s line %d: go=%v grep=%v", r.ID, i+1, got, want[i+1]) // line text may hold fake credentials
			}
			if got {
				hits++
			}
		}
		total += hits
		t.Logf("%s matched %d lines", r.ID, hits)
	}
	want := grep("-noE", "-f", credentialPatternsFile(t))
	var got []string
	for i, line := range lines {
		for _, m := range valueRegex.FindAllString(line, -1) {
			if m != "" {
				got = append(got, strconv.Itoa(i+1)+":"+m)
			}
		}
	}
	if !equalStrings(got, want) {
		t.Errorf("value shapes: go %d extracts, grep %d; first difference %s", len(got), len(want), firstDiff(got, want))
	}
	t.Logf("%d lines, %d rule hits, %d value extracts", len(lines), total, len(got))
}

func credentialPatternsFile(t *testing.T) string {
	var c struct {
		CredentialPatterns []string `json:"credential_patterns"`
	}
	if err := json.Unmarshal(catalogJSON, &c); err != nil {
		t.Fatal(err)
	}
	p := t.TempDir() + "/patterns"
	if err := os.WriteFile(p, []byte(strings.Join(c.CredentialPatterns, "\n")+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	return p
}

func lineNo(s string) string {
	if i := strings.IndexByte(s, ':'); i >= 0 {
		return s[:i]
	}
	return "-"
}

func firstDiff(a, b []string) string {
	for i := 0; i < len(a) || i < len(b); i++ {
		var x, y string
		if i < len(a) {
			x = a[i]
		}
		if i < len(b) {
			y = b[i]
		}
		if x != y {
			// line numbers only: the extracts are credential-shaped
			return "index " + strconv.Itoa(i) + " go line " + lineNo(x) + " grep line " + lineNo(y)
		}
	}
	return "none"
}
