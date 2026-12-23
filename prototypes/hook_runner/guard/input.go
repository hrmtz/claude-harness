package guard

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"regexp"
	"sort"
	"strings"
	"unicode"
	"unicode/utf16"
)

// InputLimit is lib.sh read_guard_input's limit.
const InputLimit = 4194304

// Env is the part of the process environment the guard reads.
type Env struct {
	AgyConversationID string // ANTIGRAVITY_CONVERSATION_ID
	NotAgy            bool   // the registration names another CLI (#495): never agy
	GrokSessionID     string // GROK_SESSION_ID
	GrokHookEvent     string // GROK_HOOK_EVENT
	Home              string // HOME
	Faults            Faults // HARNESS_CHECK_FAULT (gate fault replay only)
}

// hookInput is HOOK_INPUT after bash's $(head -c ...): NUL bytes dropped and
// trailing newlines stripped.
func hookInput(raw []byte) string {
	return strings.TrimRight(string(bytes.ReplaceAll(raw, []byte{0}, nil)), "\n")
}

// parsePayload mirrors read_guard_input's validation:
// jq -e -s 'length == 1 and (.[0] | type == "object")'.
func parsePayload(text string) (map[string]any, error) {
	if text == "" {
		return nil, errors.New("empty input")
	}
	if err := checkSurrogates(text); err != nil {
		return nil, err
	}
	text, err := jqLiterals(strings.TrimPrefix(text, "\ufeff"))
	if err != nil {
		return nil, err
	}
	dec := json.NewDecoder(strings.NewReader(text))
	dec.UseNumber()
	var first any
	if err := dec.Decode(&first); err != nil {
		return nil, err
	}
	var extra any
	if err := dec.Decode(&extra); err != io.EOF {
		return nil, errors.New("more than one JSON value")
	}
	obj, ok := first.(map[string]any)
	if !ok {
		return nil, errors.New("not an object")
	}
	return obj, nil
}

// jqLiterals rewrites the bare literals jq 1.7 accepts and JSON does not
// (nan, -NaN, Infinity, inf, 01, 1., .5, +1; probed) to 0, which keeps their
// type (number) for the fields the guard reads. jq's tokenizer takes every
// run of bytes outside strings that is not whitespace or ,:[]{} as one literal.
func jqLiterals(text string) (string, error) {
	var b strings.Builder
	inString := false
	for i := 0; i < len(text); i++ {
		c := text[i]
		if inString {
			b.WriteByte(c)
			if c == '\\' && i+1 < len(text) {
				i++
				b.WriteByte(text[i])
			} else if c == '"' {
				inString = false
			}
			continue
		}
		if c == '"' {
			inString = true
			b.WriteByte(c)
			continue
		}
		if strings.IndexByte(" \t\r\n,:[]{}", c) >= 0 {
			b.WriteByte(c)
			continue
		}
		j := i
		for j < len(text) && text[j] != '"' && strings.IndexByte(" \t\r\n,:[]{}", text[j]) < 0 {
			j++
		}
		tok := text[i:j]
		switch {
		case tok == "true" || tok == "false" || tok == "null" || jsonNumber.MatchString(tok):
			b.WriteString(tok)
		case jqNumber.MatchString(tok):
			b.WriteString("0")
		default:
			return "", errors.New("invalid literal")
		}
		i = j - 1
	}
	return b.String(), nil
}

var (
	jsonNumber = regexp.MustCompile(`^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$`)
	// jq's strtod (dtoa with INFNAN_CHECK): decimal forms and case-insensitive nan/inf/infinity.
	jqNumber = regexp.MustCompile(`^[+-]?(?:(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|(?i:nan|inf|infinity))$`)
)

// checkSurrogates refuses a \u escape of a high surrogate that no low
// surrogate escape follows: jq 1.7 rejects the whole payload (exit 5, probed).
// A lone low surrogate jq turns into U+FFFD, as encoding/json does.
func checkSurrogates(text string) error {
	inString := false
	for i := 0; i < len(text); i++ {
		c := text[i]
		if !inString {
			if c == '"' {
				inString = true
			}
			continue
		}
		switch c {
		case '"':
			inString = false
		case '\\':
			if i+1 < len(text) && text[i+1] == 'u' && i+6 <= len(text) {
				u, ok := hex4(text[i+2 : i+6])
				if ok && utf16.IsSurrogate(rune(u)) {
					if u >= 0xDC00 {
						i += 5
						continue
					}
					if !(i+12 <= len(text) && text[i+6] == '\\' && text[i+7] == 'u') {
						return errors.New("lone high surrogate")
					}
					low, ok := hex4(text[i+8 : i+12])
					if !ok || low < 0xDC00 || low > 0xDFFF {
						return errors.New("lone high surrogate")
					}
					i += 11
					continue
				}
			}
			i++ // skip the escaped character
		}
	}
	return nil
}

func hex4(s string) (uint16, bool) {
	var v uint16
	for i := 0; i < 4; i++ {
		c := s[i]
		var d byte
		switch {
		case c >= '0' && c <= '9':
			d = c - '0'
		case c >= 'a' && c <= 'f':
			d = c - 'a' + 10
		case c >= 'A' && c <= 'F':
			d = c - 'A' + 10
		default:
			return 0, false
		}
		v = v<<4 | uint16(d)
	}
	return v, true
}

// jqPath is jq's .a.b: null passes through, an object is indexed, anything
// else is an error.
func jqPath(v any, keys ...string) (any, error) {
	for _, k := range keys {
		switch t := v.(type) {
		case nil:
			return nil, nil
		case map[string]any:
			v = t[k]
		default:
			return nil, errors.New("cannot index non-object")
		}
	}
	return v, nil
}

// isAgy is lib.sh is_agy_hook: the environment, or the payload's raw text and keys.
func isAgy(env Env, text string, obj map[string]any) bool {
	if env.NotAgy {
		return false
	}
	if env.AgyConversationID != "" {
		return true
	}
	if !strings.Contains(text, `"toolCall"`) && !strings.Contains(text, `"hookEventName"`) {
		return false
	}
	_, hasCall := obj["toolCall"]
	_, hasConv := obj["conversationId"]
	_, hasEvent := obj["hookEventName"]
	return hasCall || (hasConv && hasEvent)
}

// PayloadIsAgy is the bash watchdog's guard_payload_is_agy (#495): the outer
// refusal answers in agy's protocol when the environment or the copied payload
// says agy. The payload must parse as read_guard_input's single object. A
// broken jq or head (the tools that check and copy it there) means not agy.
func PayloadIsAgy(raw []byte, env Env) bool {
	if env.AgyConversationID != "" {
		return true
	}
	if env.Faults["jq"] != "" || env.Faults["head"] != "" {
		return false
	}
	if len(raw) > InputLimit+1 {
		raw = raw[:InputLimit+1]
	}
	text := hookInput(raw)
	obj, err := parsePayload(text)
	return err == nil && isAgy(env, text, obj)
}

// commandStrict is lib.sh parse_tool_command_strict, then $(...) capture.
func commandStrict(obj map[string]any) (string, error) {
	var values []any
	for _, path := range [][]string{
		{"tool_input", "command"}, {"toolInput", "command"}, {"toolCall", "args", "CommandLine"},
	} {
		v, err := jqPath(obj, path...)
		if err != nil {
			return "", err
		}
		values = append(values, v)
	}
	var commands []string
	for _, v := range values {
		if v == nil {
			continue
		}
		s, ok := v.(string)
		if !ok {
			return "", errors.New("command alias has a non-string value")
		}
		if strings.IndexFunc(s, func(r rune) bool { return !unicode.IsSpace(r) }) >= 0 {
			commands = append(commands, s)
		}
	}
	sort.Strings(commands)
	unique := commands[:0]
	for i, c := range commands {
		if i == 0 || c != commands[i-1] {
			unique = append(unique, c)
		}
	}
	if len(unique) > 1 {
		return "", errors.New("conflicting non-empty command aliases")
	}
	if _, has := obj["toolCall"]; has && (values[2] == nil || len(unique) == 0) {
		return "", errors.New("missing agy command")
	}
	if len(unique) == 0 {
		return "", nil
	}
	// jq -r prints the string and a newline; bash drops NULs and trailing newlines.
	return strings.TrimRight(strings.ReplaceAll(unique[0], "\x00", ""), "\n"), nil
}

// jqString encodes s as jq 1.7 prints a string (raw UTF-8, \u00XX for other
// control characters and DEL).
func jqString(s string) string {
	var b strings.Builder
	b.WriteByte('"')
	for _, r := range s {
		switch r {
		case '"':
			b.WriteString(`\"`)
		case '\\':
			b.WriteString(`\\`)
		case '\n':
			b.WriteString(`\n`)
		case '\t':
			b.WriteString(`\t`)
		case '\r':
			b.WriteString(`\r`)
		case '\b':
			b.WriteString(`\b`)
		case '\f':
			b.WriteString(`\f`)
		default:
			if r < 0x20 || r == 0x7f {
				b.WriteString(`\u00`)
				b.WriteByte("0123456789abcdef"[r>>4])
				b.WriteByte("0123456789abcdef"[r&15])
			} else {
				b.WriteRune(r)
			}
		}
	}
	b.WriteByte('"')
	return b.String()
}

// denyJSON is lib.sh emit_deny's payload line for the detected CLI.
func denyJSON(msg string, agy bool, env Env) string {
	switch {
	case agy:
		return `{"decision":"deny","reason":` + jqString(msg) + "}\n"
	case env.GrokSessionID+env.GrokHookEvent != "":
		return "{\n  \"decision\": \"deny\",\n  \"reason\": " + jqString(msg) + "\n}\n"
	default:
		return "{\n  \"hookSpecificOutput\": {\n    \"hookEventName\": \"PreToolUse\",\n" +
			"    \"permissionDecision\": \"deny\",\n    \"permissionDecisionReason\": " +
			jqString(msg) + "\n  }\n}\n"
	}
}
