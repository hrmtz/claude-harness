package guard

import (
	"errors"
	"strings"
	"unicode"
)

// errShlex mirrors the ValueError Python's shlex raises on unbalanced input.
var errShlex = errors.New("shlex: no closing quotation or escaped character")

// shlexSplit ports Python 3.12 shlex.shlex(source, posix=True,
// punctuation_chars=punct) with whitespace_split=True, commenters="" and the
// given whitespace, iterated to the end. It works on code points as Python does.
// On error it also returns the tokens produced before the lexer raised, so a
// caller can mirror Python code that stops iterating early (no error then).
func shlexSplit(source, punct, whitespace string) ([]string, error) {
	in := []rune(source)
	pos := 0
	var pushback []rune
	read := func() (rune, bool) {
		if len(pushback) > 0 {
			r := pushback[len(pushback)-1]
			pushback = pushback[:len(pushback)-1]
			return r, true
		}
		if pos >= len(in) {
			return 0, false
		}
		r := in[pos]
		pos++
		return r, true
	}
	isWS := func(r rune) bool { return strings.ContainsRune(whitespace, r) }
	isPunct := func(r rune) bool { return strings.ContainsRune(punct, r) }
	isQuote := func(r rune) bool { return r == '\'' || r == '"' }

	const (
		stSpace = iota
		stWord
		stPunct
		stSingle
		stDouble
		stEscape
		stEOF
	)
	state := stSpace
	var tokens []string
	for {
		var token []rune
		quoted := false
		escapedState := stWord
		done := false
		for !done {
			ch, ok := read()
			switch state {
			case stEOF:
				done = true
			case stSpace:
				switch {
				case !ok:
					state = stEOF
					done = true
				case isWS(ch):
					if len(token) > 0 || quoted {
						done = true
					}
				case ch == '\\':
					escapedState = stWord
					state = stEscape
				case isPunct(ch):
					token = append(token, ch)
					state = stPunct
				case ch == '\'':
					state = stSingle
				case ch == '"':
					state = stDouble
				default:
					token = append(token, ch)
					state = stWord
				}
			case stSingle, stDouble:
				quoted = true
				quoteChar := '\''
				if state == stDouble {
					quoteChar = '"'
				}
				switch {
				case !ok:
					return tokens, errShlex
				case ch == quoteChar:
					state = stWord
				case ch == '\\' && state == stDouble:
					escapedState = stDouble
					state = stEscape
				default:
					token = append(token, ch)
				}
			case stEscape:
				if !ok {
					return tokens, errShlex
				}
				if escapedState == stDouble && ch != '\\' && ch != '"' {
					token = append(token, '\\')
				}
				token = append(token, ch)
				state = escapedState
			case stWord, stPunct:
				switch {
				case !ok:
					state = stEOF
					done = true
				case isWS(ch):
					state = stSpace
					if len(token) > 0 || quoted {
						done = true
					}
				case state == stPunct:
					if isPunct(ch) {
						token = append(token, ch)
					} else {
						if !isWS(ch) {
							pushback = append(pushback, ch)
						}
						state = stSpace
						done = true
					}
				case isQuote(ch):
					if ch == '\'' {
						state = stSingle
					} else {
						state = stDouble
					}
				case ch == '\\':
					escapedState = stWord
					state = stEscape
				case !isPunct(ch):
					token = append(token, ch)
				default:
					pushback = append(pushback, ch)
					state = stSpace
					if len(token) > 0 || quoted {
						done = true
					}
				}
			}
		}
		if !quoted && len(token) == 0 {
			return tokens, nil // Python's posix EOF token (None)
		}
		tokens = append(tokens, string(token))
	}
}

// pyIsSpace is Python's str.isspace for one code point.
func pyIsSpace(r rune) bool {
	return unicode.IsSpace(r) || (r >= 0x1c && r <= 0x1f)
}

// pyStrip is str.strip() with no argument.
func pyStrip(s string) string { return strings.TrimFunc(s, pyIsSpace) }

// pyStripChars is str.strip(chars).
func pyStripChars(s, chars string) string { return strings.Trim(s, chars) }

// pySplit is str.split() with no argument.
func pySplit(s string) []string { return strings.FieldsFunc(s, pyIsSpace) }

// basename is os.path.basename on POSIX.
func basename(p string) string {
	if i := strings.LastIndexByte(p, '/'); i >= 0 {
		return p[i+1:]
	}
	return p
}

// pyIsWord is Python re's \w for str patterns (alphanumeric or underscore).
func pyIsWord(r rune) bool {
	return r == '_' || unicode.IsLetter(r) || unicode.IsNumber(r)
}

// shlexQuote is shlex.quote.
func shlexQuote(s string) string {
	if s == "" {
		return "''"
	}
	for _, r := range s {
		ascii := r < 128 && (r == '_' || r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' ||
			r >= '0' && r <= '9' || strings.ContainsRune("@%+=:,./-", r))
		if !ascii {
			return "'" + strings.ReplaceAll(s, "'", `'"'"'`) + "'"
		}
	}
	return s
}

func shlexJoin(words []string) string {
	quoted := make([]string, len(words))
	for i, w := range words {
		quoted[i] = shlexQuote(w)
	}
	return strings.Join(quoted, " ")
}

// pyIndex resolves a possibly negative Python index; ok=false when out of range.
func pyIndex(n, i int) (int, bool) {
	if i < 0 {
		i += n
	}
	return i, i >= 0 && i < n
}

// pySlice returns xs[lo:hi] with Python's clamping of negative and large bounds.
func pySlice(xs []string, lo, hi int) []string {
	n := len(xs)
	clamp := func(i int) int {
		if i < 0 {
			i += n
			if i < 0 {
				i = 0
			}
		}
		if i > n {
			i = n
		}
		return i
	}
	lo, hi = clamp(lo), clamp(hi)
	if lo >= hi {
		return nil
	}
	return xs[lo:hi]
}

func contains(set []string, s string) bool {
	for _, x := range set {
		if x == s {
			return true
		}
	}
	return false
}

func setOf(xs ...string) map[string]bool {
	m := make(map[string]bool, len(xs))
	for _, x := range xs {
		m[x] = true
	}
	return m
}

func equalStrings(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}
