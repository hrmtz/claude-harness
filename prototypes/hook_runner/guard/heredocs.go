package guard

import (
	"fmt"
	"regexp"
	"slices"
	"strings"
)

// Port of plugins/harness-core/hooks/guard_heredocs.py. Python exceptions are
// panics of type pyError so callers can catch exactly what Python catches.
// Strings are handled as []rune so every index equals Python's.

const maxDepth = 8

type pyError struct {
	kind string // "ValueError", "IndexError"
	msg  string
}

func raiseValue(msg string) { panic(pyError{"ValueError", msg}) }

// catchPy runs f and returns the Python exception it raised, if any. Any
// other panic propagates (a crash of the scanner).
func catchPy(f func()) (err *pyError) {
	defer func() {
		if p := recover(); p != nil {
			if e, ok := p.(pyError); ok {
				err = &e
				return
			}
			panic(p)
		}
	}()
	f()
	return nil
}

func runeSlice(rs []rune, lo, hi int) string {
	if hi > len(rs) {
		hi = len(rs)
	}
	if lo > hi {
		return ""
	}
	return string(rs[lo:hi])
}

func hasPrefixAt(rs []rune, pos int, prefix string) bool {
	p := []rune(prefix)
	if pos < 0 || pos+len(p) > len(rs) {
		return false
	}
	for i, r := range p {
		if rs[pos+i] != r {
			return false
		}
	}
	return true
}

func findRune(rs []rune, r rune, from int) int {
	for i := from; i < len(rs); i++ {
		if rs[i] == r {
			return i
		}
	}
	return -1
}

// substitutionOpen is re `\$(?:\\\n)*\(` matched at pos; returns end or -1.
func substitutionOpen(rs []rune, pos int) int {
	if pos >= len(rs) || rs[pos] != '$' {
		return -1
	}
	i := pos + 1
	for i+1 < len(rs) && rs[i] == '\\' && rs[i+1] == '\n' {
		i += 2
	}
	if i < len(rs) && rs[i] == '(' {
		return i + 1
	}
	return -1
}

// heredocWord is re `[ \t]*('[^'\n]+'|"[^"\\\n]+"|\\?[\w./:+-]+)(?=[ \t\n;&|()<>]|\Z)`
// matched at pos (rewritten: Go has no lookahead). Returns group 1 and the end.
func heredocWord(rs []rune, pos int) (string, int, bool) {
	i := pos
	for i < len(rs) && (rs[i] == ' ' || rs[i] == '\t') {
		i++
	}
	start := i
	if i >= len(rs) {
		return "", 0, false
	}
	switch rs[i] {
	case '\'', '"':
		q := rs[i]
		j := i + 1
		for j < len(rs) && rs[j] != q && rs[j] != '\n' && !(q == '"' && rs[j] == '\\') {
			j++
		}
		if j == i+1 || j >= len(rs) || rs[j] != q {
			return "", 0, false
		}
		i = j + 1
	default:
		if rs[i] == '\\' {
			i++
		}
		j := i
		for j < len(rs) && (pyIsWord(rs[j]) || strings.ContainsRune("./:+-", rs[j])) {
			j++
		}
		if j == i {
			return "", 0, false
		}
		i = j
	}
	if i < len(rs) && !strings.ContainsRune(" \t\n;&|()<>", rs[i]) {
		return "", 0, false
	}
	return string(rs[start:i]), i, true
}

func dataCommand(words []string) bool {
	switch words[0] {
	case "cat", "tee", "printf", "echo", "true":
		return true
	}
	var fileFlag string
	switch {
	case len(words) >= 3 && words[0] == "gh" && (words[1] == "issue" || words[1] == "pr") &&
		(words[2] == "create" || words[2] == "edit" || words[2] == "comment"):
		fileFlag = "--body-file"
	case len(words) >= 2 && words[0] == "git" && words[1] == "commit":
		fileFlag = "--file"
	default:
		return false
	}
	for index, word := range words {
		if word == "--" {
			break
		}
		if word == "-F-" || (strings.HasPrefix(word, fileFlag+"=") && word != fileFlag+"=") {
			return true
		}
		if (word == "-F" || word == fileFlag) && index+1 < len(words) {
			value := words[index+1]
			return value == "-" || (value != "" && !strings.ContainsRune("-<>", []rune(value)[0]))
		}
	}
	return false
}

const shellWordPunct = ";&|(){}\n<>"

func shellWords(shell string) ([]string, error) {
	return shlexSplit(shell, shellWordPunct, " \t\r")
}

// #860: the exemption is one anchored form. shellWords is not used.
func skipHWS(rs []rune, index int) int {
	for index < len(rs) && (rs[index] == ' ' || rs[index] == '\t') {
		index++
	}
	return index
}

func plainPathRune(c rune) bool {
	return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
		c == '_' || c == '.' || c == '/' || c == '~' || c == '-'
}

func plainDelimRune(c rune) bool {
	return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_'
}

func terminatorThenWS(body, delim string) bool {
	lines := strings.Split(body, "\n")
	for index, line := range lines {
		if line == delim {
			tail := strings.Join(lines[index+1:], "\n")
			return strings.Trim(tail, " \t\n") == ""
		}
	}
	return false
}

func quotedCatRedirect(source string) bool {
	rs := []rune(source)
	if len(rs) < 4 || string(rs[:3]) != "cat" || (rs[3] != ' ' && rs[3] != '\t') {
		return false
	}
	index := skipHWS(rs, 3)
	sawPath := false
	delim := ""
	for index < len(rs) && rs[index] != '\n' {
		if rs[index] == ' ' || rs[index] == '\t' {
			index++
			continue
		}
		if rs[index] == '>' {
			if sawPath {
				return false
			}
			if index+1 < len(rs) && rs[index+1] == '>' {
				index += 2
			} else {
				index++
			}
			index = skipHWS(rs, index)
			start := index
			for index < len(rs) && plainPathRune(rs[index]) {
				index++
			}
			if index == start {
				return false
			}
			sawPath = true
			continue
		}
		if index+1 < len(rs) && rs[index] == '<' && rs[index+1] == '<' &&
			(index+2 >= len(rs) || rs[index+2] != '<') {
			if delim != "" {
				return false
			}
			index = skipHWS(rs, index+2)
			if index >= len(rs) || (rs[index] != '\'' && rs[index] != '"') {
				return false
			}
			quote := rs[index]
			index++
			start := index
			for index < len(rs) && plainDelimRune(rs[index]) {
				index++
			}
			if index == start || index >= len(rs) || rs[index] != quote {
				return false
			}
			delim = string(rs[start:index])
			index++
			continue
		}
		return false
	}
	if !sawPath || delim == "" || index >= len(rs) || rs[index] != '\n' {
		return false
	}
	return terminatorThenWS(string(rs[index+1:]), delim)
}

// Paired strings within one line, escapes, and any other quote character.
var bodyQuotes = regexp.MustCompile(`(\\.|'[^'\n]*'|"(?:\\.|[^"\\\n])*")|['"]`)

func quotedProgram(body string) string {
	if strings.ContainsAny(body, "'\"") {
		if _, err := shellWords(body); err != nil {
			return bodyQuotes.ReplaceAllString(body, "$1")
		}
	}
	return body
}

func dataOnly(shell string, depth int) bool {
	if depth > maxDepth {
		raiseValue("shell nesting exceeds classifier depth")
	}
	tokens, err := shellWords(shell)
	var words []string
	for _, word := range tokens {
		if word != "" && pyStripChars(word, ";&|(){}\n<>") == "" && pyStripChars(word, "<>") != "" {
			if len(words) > 0 && !dataCommand(words) {
				return false
			}
			words = words[:0]
		} else {
			words = append(words, word)
		}
	}
	if err != nil {
		raiseValue(err.Error())
	}
	if len(words) > 0 && !dataCommand(words) {
		return false
	}
	for _, body := range commandSubstitutions(shell, false) {
		if !dataOnly(body, depth+1) {
			return false
		}
	}
	return true
}

func heredocEnd(rs []rune, cursor int, word string, tabs bool) (int, int) {
	w := []rune(word)
	var delimiter string
	if w[0] == '\'' || w[0] == '"' {
		delimiter = string(w[1 : len(w)-1])
	} else {
		delimiter = strings.TrimLeft(word, "\\")
	}
	for cursor < len(rs) {
		end := findRune(rs, '\n', cursor)
		if end == -1 {
			end = len(rs)
		}
		line := string(rs[cursor:end])
		if word == delimiter && (len(line)-len(strings.TrimRight(line, "\\")))%2 == 1 {
			raiseValue("ambiguous heredoc continuation")
		}
		cmp := line
		if tabs {
			cmp = strings.TrimLeft(line, "\t")
		}
		if cmp == delimiter {
			return cursor, end + 1
		}
		cursor = end + 1
	}
	raiseValue("unterminated heredoc")
	return 0, 0
}

type heredocSplit struct {
	shell    string
	data     []string
	programs []string
}

type pendingDoc struct {
	word     string
	tabs     bool
	position int
}

type outerFrame struct {
	quote      rune
	pending    []pendingDoc
	arithmetic bool
	closer     rune
}

func withoutHeredocData(source string, markPrograms bool) heredocSplit {
	if !strings.Contains(source, "<<") {
		return heredocSplit{shell: source}
	}
	rs := []rune(source)
	var result, data, programs []string
	type bodyAt struct {
		position int
		body     string
		quoted   bool
	}
	var bodies []bodyAt
	var pending []pendingDoc
	var outer []outerFrame
	processSubstitution := false
	var quote rune // 0 = None
	arithmetic := false
	start, cursor := 0, 0
loop:
	for cursor < len(rs) {
		char := rs[cursor]
		if char == '\\' && quote != '\'' {
			cursor += 2
			continue
		}
		opening := -1
		if char == '$' && quote != '\'' {
			opening = substitutionOpen(rs, cursor)
		}
		switch {
		case (char == '\'' || char == '"') && (quote == 0 || quote == char):
			if quote != 0 {
				quote = 0
			} else {
				quote = char
			}
		case quote == 0 && len(outer) > 0 && char == outer[len(outer)-1].closer:
			if len(pending) > 0 {
				raiseValue("missing heredoc body")
			}
			top := outer[len(outer)-1]
			outer = outer[:len(outer)-1]
			quote, pending, arithmetic = top.quote, top.pending, top.arithmetic
		case opening >= 0 || (quote == 0 && char == '(') || (char == '`' && quote != '\''):
			closer := ')'
			if char == '`' {
				closer = '`'
			}
			outer = append(outer, outerFrame{quote, pending, arithmetic, closer})
			if opening >= 0 {
				cursor = opening - 1
			}
			arithmetic = (char == '(' && arithmetic) || hasPrefixAt(rs, cursor, "((")
			quote, pending = 0, nil
		case quote == 0:
			switch {
			case char == '#' && (cursor == 0 || strings.ContainsRune(" \t\n;&|()", rs[cursor-1])):
				cursor = findRune(rs, '\n', cursor)
				if cursor == -1 {
					break loop
				}
				continue
			case hasPrefixAt(rs, cursor, "<(") || hasPrefixAt(rs, cursor, ">("):
				processSubstitution = true
			case hasPrefixAt(rs, cursor, "<<<"):
				cursor += 3
				continue
			case !arithmetic && hasPrefixAt(rs, cursor, "<<"):
				tabs := hasPrefixAt(rs, cursor, "<<-")
				skip := 2
				if tabs {
					skip = 3
				}
				word, end, ok := heredocWord(rs, cursor+skip)
				if !ok {
					raiseValue("unsupported heredoc delimiter")
				}
				pending = append(pending, pendingDoc{word, tabs, len(result) + 1})
				result = append(result, runeSlice(rs, start, cursor), " ")
				start, cursor = end, end
				continue
			case char == '\n' && len(pending) > 0:
				cursor++
				result = append(result, runeSlice(rs, start, cursor))
				for _, p := range pending {
					body := cursor
					var end int
					end, cursor = heredocEnd(rs, cursor, p.word, p.tabs)
					data = append(data, runeSlice(rs, body, cursor))
					quoted := strings.ContainsRune("'\"\\", []rune(p.word)[0])
					text := runeSlice(rs, body, end)
					bodies = append(bodies, bodyAt{p.position, text, quoted})
					if !quoted {
						programs = append(programs, commandSubstitutions(text, true)...)
					}
				}
				pending = nil
				start = cursor
				continue
			}
		}
		cursor++
	}
	if len(pending) > 0 || len(outer) > 0 {
		raiseValue("unterminated heredoc or subshell")
	}
	result = append(result, runeSlice(rs, start, len(rs)))
	shell := strings.Join(result, "")
	if len(bodies) > 0 && (strings.Contains(shell, "\\\n") || processSubstitution ||
		!allDataOnly(shell, programs)) {
		for _, b := range bodies {
			if markPrograms {
				result[b.position] = fmt.Sprintf(" \x00stdin%d\x00 ", len(programs))
			}
			if b.quoted {
				b.body = quotedProgram(b.body)
			}
			programs = append(programs, b.body)
		}
		if markPrograms {
			shell = strings.Join(result, "")
		}
	}
	return heredocSplit{shell, data, programs}
}

func allDataOnly(shell string, programs []string) bool {
	if !dataOnly(shell, 0) {
		return false
	}
	for _, p := range programs {
		if !dataOnly(p, 0) {
			return false
		}
	}
	return true
}

type span struct {
	start, end int // rune indices, end exclusive
	body       string
}

func commandSubstitutions(source string, heredoc bool) []string {
	var out []string
	for _, s := range substitutionSpans(source, heredoc) {
		out = append(out, s.body)
	}
	return out
}

func substitutionSpans(source string, heredoc bool) []span {
	rs := []rune(source)
	var out []span
	var quote rune
	cursor := 0
	for cursor < len(rs) {
		char := rs[cursor]
		if char == '\\' && quote != '\'' {
			cursor += 2
			continue
		}
		if !heredoc && (char == '\'' || char == '"') {
			if quote == char {
				quote = 0
			} else if quote == 0 {
				quote = char
			}
		}
		opening := -1
		if char == '$' && quote != '\'' {
			opening = substitutionOpen(rs, cursor)
		}
		if opening >= 0 {
			start := opening
			end := start
			balance := 1
			var inner rune
			for end < len(rs) {
				current := rs[end]
				if current == '\\' && inner != '\'' {
					end += 2
					continue
				}
				if current == '\'' || current == '"' {
					if inner == current {
						inner = 0
					} else if inner == 0 {
						inner = current
					}
				} else if inner == 0 {
					if current == '(' {
						balance++
					} else if current == ')' {
						balance--
						if balance == 0 {
							break
						}
					}
				}
				end++
			}
			if balance == 0 {
				out = append(out, span{cursor, end + 1, runeSlice(rs, start, end)})
				cursor = end
			} else if heredoc {
				raiseValue("unterminated heredoc substitution")
			}
		} else if quote != '\'' && char == '`' {
			end := cursor + 1
			for end < len(rs) {
				if rs[end] == '\\' {
					end += 2
					continue
				}
				if rs[end] == '`' {
					break
				}
				end++
			}
			if end < len(rs) {
				out = append(out, span{cursor, end + 1, runeSlice(rs, cursor+1, end)})
				cursor = end
			} else if heredoc {
				raiseValue("unterminated heredoc backtick")
			}
		}
		cursor++
	}
	return out
}

// programInputs is the lazy generator program_inputs: f returns true to stop
// (Python's any() short-circuit), and an exception surfaces only when reached.
func programInputs(programs []string, f func(string) bool) bool {
	for _, source := range programs {
		texts := []string{source}
		if strings.ContainsAny(source, "'\"") {
			// Shell quotes in interpreter source can pair across lines and hide
			// the code between them (#807). Also scan it without any quotes, and
			// with only the strings that open and close on one line.
			texts = append(texts, strings.NewReplacer("'", "", "\"", "").Replace(source),
				bodyQuotes.ReplaceAllString(source, "$1"))
		}
		for i, program := range texts {
			if slices.Contains(texts[:i], program) {
				continue
			}
			if programWords(program, f) {
				return true
			}
		}
	}
	return false
}

func programWords(program string, f func(string) bool) bool {
	if f(program) {
		return true
	}
	shell := withoutHeredocData(program, false).shell
	tokens, err := shellWords(shell)
	for _, word := range tokens {
		if strings.IndexFunc(word, pyIsSpace) >= 0 {
			for _, name := range []string{"systemctl", "pkill", "pgrep", "sops", "exec-env"} {
				if strings.Contains(word, name) {
					if f(word) {
						return true
					}
					// `args=<command>` reads as an assignment prefix in a shell (#811),
					// and `"args":"<command>"` puts a key before the command (#816).
					// #828: JSON inside a quoted string keeps the quotes on that suffix.
					// #829: with no space, "," and "[" stay in the same shell word.
					for i, c := range word {
						if c == '=' || c == ':' || c == ',' || c == '[' {
							if f(word[i+1:]) {
								return true
							}
							bare := strings.NewReplacer("'", "", "\"", "").Replace(word[i+1:])
							if bare != word[i+1:] && f(bare) {
								return true
							}
						}
					}
					break
				}
			}
		}
	}
	if err != nil {
		raiseValue(err.Error())
	}
	return false
}

func shellSources(source string, depth int) []string {
	if depth > maxDepth {
		raiseValue("shell nesting exceeds classifier depth")
	}
	split := withoutHeredocData(source, false)
	out := []string{split.shell}
	programInputs(split.programs, func(p string) bool {
		out = append(out, shellSources(p, depth+1)...)
		return false
	})
	return out
}

func pathSources(source string) []string {
	out := shellSources(source, 0)
	for _, text := range withoutHeredocData(source, false).data {
		out = append(out, strings.Split(text, "\n")...)
	}
	return out
}
