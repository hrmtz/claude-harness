package guard

import (
	"fmt"
	"regexp"
	"strings"
)

// The guard matches with GNU grep -E and GNU sed -E in a UTF-8 locale. These
// helpers translate such a POSIX ERE into Go's RE2 syntax and reproduce the
// tools' line-by-line behaviour.
//
// Differences handled here (measured in the container, see harness/probe_tools.sh):
//   - inside a bracket expression a backslash is a literal character;
//   - [[:space:]] and [[:blank:]] follow glibc's UTF-8 classes, not ASCII;
//   - GNU grep reads "\n" outside brackets as the letter n;
//   - "x*?" is ERE "(x*)?", the same language as Go's lazy "x*?";
//   - an unmatched "{" is a literal.

// glibc C.UTF-8 classes, probed with grep 3.11 / glibc 2.39.
const (
	classSpace = `\t\x{0b}\x{0c}\r \x{1680}\x{2000}-\x{2006}\x{2008}-\x{200a}\x{2028}\x{2029}\x{205f}\x{3000}`
	classBlank = `\t \x{1680}\x{2000}-\x{2006}\x{2008}-\x{200a}\x{205f}\x{3000}`
)

var posixClasses = map[string]string{
	"space":  classSpace + `\n`,
	"blank":  classBlank,
	"alpha":  `\p{L}`,
	"digit":  `0-9`,
	"alnum":  `\p{L}0-9`,
	"upper":  `\p{Lu}`,
	"lower":  `\p{Ll}`,
	"punct":  `!-/:-@\[-` + "`" + `{-~`,
	"xdigit": `0-9A-Fa-f`,
}

// translateERE converts a GNU ERE into Go syntax. It panics on syntax it does
// not model, so an unsupported pattern fails the build's tests, never a call.
func translateERE(ere string) string {
	var b strings.Builder
	rs := []rune(ere)
	for i := 0; i < len(rs); i++ {
		c := rs[i]
		switch c {
		case '\\':
			if i+1 >= len(rs) {
				panic("trailing backslash in " + ere)
			}
			i++
			n := rs[i]
			switch {
			case n == 'n':
				b.WriteString("n") // GNU grep: "\n" is the letter n
			case strings.ContainsRune(`.[]()*+?{}|^$\/-"'<>;&=:,@#%!~`+"`", n):
				b.WriteString(regexp.QuoteMeta(string(n)))
			default:
				panic(fmt.Sprintf("unsupported escape \\%c in %s", n, ere))
			}
		case '[':
			end, class := translateBracket(rs, i)
			b.WriteString(class)
			i = end
		case '{':
			// An interval only when it is well formed; otherwise a literal.
			j := i + 1
			for j < len(rs) && (rs[j] >= '0' && rs[j] <= '9' || rs[j] == ',') {
				j++
			}
			body := string(rs[i+1 : min(j, len(rs))])
			if j < len(rs) && rs[j] == '}' && regexp.MustCompile(`^[0-9]+(,[0-9]*)?$`).MatchString(body) {
				b.WriteString("{" + body + "}")
				i = j
			} else {
				b.WriteString(`\{`)
			}
		case '}':
			b.WriteString(`\}`)
		default:
			b.WriteRune(c)
		}
	}
	return b.String()
}

// translateBracket parses a POSIX bracket expression starting at rs[start]
// == '[' and returns the index of its closing ']' and the Go class.
func translateBracket(rs []rune, start int) (int, string) {
	i := start + 1
	var b strings.Builder
	b.WriteString("[")
	if i < len(rs) && rs[i] == '^' {
		b.WriteString("^")
		i++
	}
	first := true
	for i < len(rs) {
		c := rs[i]
		if c == ']' && !first {
			b.WriteString("]")
			return i, b.String()
		}
		first = false
		if c == '[' && i+1 < len(rs) && rs[i+1] == ':' {
			j := i + 2
			for j+1 < len(rs) && !(rs[j] == ':' && rs[j+1] == ']') {
				j++
			}
			if j+1 >= len(rs) {
				panic("unterminated class in bracket")
			}
			name := string(rs[i+2 : j])
			class, ok := posixClasses[name]
			if !ok {
				panic("unsupported class [:" + name + ":]")
			}
			b.WriteString(class)
			i = j + 2
			continue
		}
		if c == '[' && i+1 < len(rs) && (rs[i+1] == '=' || rs[i+1] == '.') {
			panic("unsupported collating element in bracket")
		}
		// A range a-z, or a literal character (backslash included).
		if i+2 < len(rs) && rs[i+1] == '-' && rs[i+2] != ']' {
			b.WriteString(quoteClassRune(c) + "-" + quoteClassRune(rs[i+2]))
			i += 3
			continue
		}
		b.WriteString(quoteClassRune(c))
		i++
	}
	panic("unterminated bracket expression")
}

func quoteClassRune(r rune) string {
	if r < 128 && strings.ContainsRune(`\]^-[`, r) {
		return `\` + string(r)
	}
	return string(r)
}

// ereRegex compiles a translated ERE for leftmost-longest matching, as grep -o
// and sed s/// choose their match.
func ereRegex(ere string) *regexp.Regexp {
	re := regexp.MustCompile(translateERE(ere))
	re.Longest()
	return re
}

// echoLines reproduces `echo "$s"` piped into a line tool: bash's echo takes
// an argument made only of -n/-e/-E letters as options and prints nothing.
func echoLines(s string) []string {
	if isEchoOption(s) {
		if strings.Contains(s[1:], "n") {
			return nil
		}
		return []string{""}
	}
	return strings.Split(s, "\n")
}

func isEchoOption(s string) bool {
	if len(s) < 2 || s[0] != '-' {
		return false
	}
	for _, c := range s[1:] {
		if c != 'n' && c != 'e' && c != 'E' {
			return false
		}
	}
	return true
}

// grepMatch is `echo "$text" | grep -qE -- "$ere"`.
func grepMatch(text string, re *regexp.Regexp) bool {
	for _, line := range echoLines(text) {
		if re.MatchString(line) {
			return true
		}
	}
	return false
}

// sedSub applies GNU `sed -E 's/re/repl/g'` commands in order to each line of
// `echo "$text"`, then strips trailing newlines as $(...) does.
type sedCmd struct {
	re   *regexp.Regexp
	repl string // Go Expand template (${1})
}

func sedRun(text string, cmds []sedCmd) string {
	lines := echoLines(text)
	if lines == nil {
		return ""
	}
	for i, line := range lines {
		for _, c := range cmds {
			line = c.re.ReplaceAllString(line, c.repl)
		}
		lines[i] = line
	}
	return strings.TrimRight(strings.Join(lines, "\n")+"\n", "\n")
}

// grepOnly is `printf '%s' "$text" | grep -oE -f patterns`: every non-empty
// leftmost-longest match of the combined alternation, line by line.
func grepOnly(text string, re *regexp.Regexp) []string {
	var hits []string
	if text == "" {
		return nil
	}
	for _, line := range strings.Split(strings.TrimSuffix(text, "\n"), "\n") {
		for _, m := range re.FindAllString(line, -1) {
			if m != "" {
				hits = append(hits, m)
			}
		}
	}
	return hits
}
