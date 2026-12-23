package guard

import (
	"errors"
	"io"
	"os"
	"regexp"
	"strings"
	"syscall"
	"unicode/utf8"

	"gopkg.in/yaml.v3"
)

// Port of the guard's second embedded scanner, classify_sops_exec_env_targets
// (#156). Exit codes: 0 every target flat, 10 nested, 11 uninspectable.

var sopsEditOnly = regexp.MustCompile(translateERE(`(^|[[:space:]])([^[:space:]]*/)?sops[[:space:]]+edit([[:space:]]|$)`))

const (
	sopsMaxFileBytes  = 1024 * 1024
	sopsMaxTargets    = 8
	sopsMaxShellDepth = 8
	sopsMaxYAMLTokens = 10000
)

var (
	sopsFlagWithValue    = setOf("--user", "--keyservice")
	sopsFlagWithoutValue = setOf("--background", "--pristine", "--enable-local-keyservice")
	sopsControls         = setOf(";", "&&", "||", "|", "&", "(", ")")
	sopsNonexecuting     = setOf("echo", "printf", "git", "grep", "rg", "sed", "awk", "ls", "stat")
	sopsAssignRe         = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*=[^\n]*\n?$`)
	sopsDynamic          = "$`*?[{"
)

type sopsScan struct {
	nested, unsupported bool
	probed              *bool
	targets             int
}

func sopsTokenize(command string) []string {
	raw, err := shlexSplit(command, ";&|()\n", " \t\r")
	if err != nil {
		raiseValue(err.Error())
	}
	out := make([]string, len(raw))
	for i, t := range raw {
		if strings.Contains(t, "\n") && pyStripChars(t, ";&|()\n") == "" {
			out[i] = ";"
		} else {
			out[i] = t
		}
	}
	return out
}

func sopsSegmentStart(tokens []string, index int) int {
	c := index
	for c > 0 && !sopsControls[tokens[c-1]] {
		c--
	}
	return c
}

func sopsCommandPosition(tokens []string, index int) bool {
	start := sopsSegmentStart(tokens, index)
	if index == start {
		return true
	}
	prefix := tokens[start:index]
	all := true
	for _, t := range prefix {
		if !sopsAssignRe.MatchString(t) {
			all = false
		}
	}
	if all {
		return true
	}
	if len(prefix) > 0 && contains([]string{"command", "env", "exec", "nohup", "sudo", "timeout"}, basename(prefix[0])) {
		for _, t := range prefix[1:] {
			if !strings.HasPrefix(t, "-") && !sopsAssignRe.MatchString(t) {
				return false
			}
		}
		return true
	}
	return false
}

func sopsNonexecutingContext(tokens []string, index int) bool {
	start := sopsSegmentStart(tokens, index)
	return start < index && sopsNonexecuting[basename(tokens[start])]
}

func hasActiveSubstitution(command string) bool {
	rs := []rune(command)
	single, escaped := false, false
	for i := 0; i < len(rs); i++ {
		c := rs[i]
		if escaped {
			escaped = false
			continue
		}
		if c == '\\' && !single {
			escaped = true
			continue
		}
		if c == '\'' {
			single = !single
			continue
		}
		if !single && (c == '`' || hasPrefixAt(rs, i, "$(") || hasPrefixAt(rs, i, "<(") || hasPrefixAt(rs, i, ">(")) {
			return true
		}
	}
	return false
}

func hasUnquotedNewline(command string) bool {
	single, double, escaped := false, false, false
	for _, c := range command {
		if escaped {
			escaped = false
			continue
		}
		if c == '\\' && !single {
			escaped = true
			continue
		}
		if c == '\'' && !double {
			single = !single
			continue
		}
		if c == '"' && !single {
			double = !double
			continue
		}
		if c == '\n' && !single && !double {
			return true
		}
	}
	return false
}

func (s *sopsScan) inspect(command string, depth int) {
	var activeSub bool
	var tokens []string
	if e := catchPy(func() {
		command = strings.Join(shellSources(command, depth), "\n;\n")
		activeSub = hasActiveSubstitution(command)
		tokens = sopsTokenize(command)
	}); e != nil {
		s.unsupported = true
		return
	}
	for index, token := range tokens {
		if index >= 2 && contains([]string{"-c", "-lc", "-ic"}, tokens[index-1]) && execShells[basename(tokens[index-2])] {
			if depth >= sopsMaxShellDepth {
				s.unsupported = true
			} else {
				s.inspect(token, depth+1)
			}
		}
	}
	for index := 0; index+1 < len(tokens); index++ {
		if basename(tokens[index]) == "eval" {
			if depth >= sopsMaxShellDepth {
				s.unsupported = true
			} else {
				s.inspect(tokens[index+1], depth+1)
			}
		}
	}
	for index, token := range tokens {
		if basename(token) != "sops" || (!sopsCommandPosition(tokens, index) && sopsNonexecutingContext(tokens, index)) {
			continue
		}
		if index+1 >= len(tokens) {
			s.unsupported = true
			continue
		}
		sub := tokens[index+1]
		if sub == "edit" {
			continue
		}
		if sub != "exec-env" || activeSub || hasUnquotedNewline(command) {
			s.unsupported = true
			continue
		}
		control := false
		for _, t := range tokens {
			if sopsControls[t] {
				control = true
			}
		}
		if control {
			s.unsupported = true
			continue
		}
		s.targets++
		if s.targets > sopsMaxTargets {
			s.unsupported = true
			continue
		}
		cursor := index + 2
		target, haveTarget := "", false
		for cursor < len(tokens) {
			c := tokens[cursor]
			if sopsFlagWithValue[c] {
				cursor += 2
				continue
			}
			if sopsFlagWithoutValue[c] || strings.HasPrefix(c, "--user=") || strings.HasPrefix(c, "--keyservice=") {
				cursor++
				continue
			}
			if c == "--" {
				cursor++
				continue
			}
			if strings.HasPrefix(c, "-") {
				s.unsupported = true
				break
			}
			target, haveTarget = c, true
			break
		}
		if !haveTarget || strings.ContainsAny(target, sopsDynamic) || !strings.HasPrefix(target, "/") {
			s.unsupported = true
			continue
		}
		*s.probed = true
		doc, ok := s.loadTarget(target)
		if !ok {
			s.unsupported = true
			continue
		}
		if doc == nil {
			continue // `if unsupported: continue` after the token scan
		}
		if doc.Kind != yaml.MappingNode {
			s.unsupported = true
			continue
		}
		for i := 0; i+1 < len(doc.Content); i += 2 {
			key, value := doc.Content[i], doc.Content[i+1]
			if key.Kind != yaml.ScalarNode {
				s.unsupported = true
				break
			}
			if key.Value != "sops" && value.Kind != yaml.ScalarNode {
				s.nested = true
			}
		}
		if cursor+1 < len(tokens) {
			inner := tokens[cursor+1]
			if depth >= sopsMaxShellDepth {
				if strings.Contains(inner, "sops") || strings.Contains(inner, "exec-env") {
					s.unsupported = true
				}
			} else {
				s.inspect(inner, depth+1)
			}
		}
	}
	for index, token := range tokens {
		if token == "exec-env" && (index == 0 || (basename(tokens[index-1]) != "sops" &&
			strings.ContainsAny(tokens[index-1], sopsDynamic) && sopsCommandPosition(tokens, index-1))) {
			s.unsupported = true
		}
	}
}

// loadTarget mirrors the try block: ok=false is "except Exception" or a
// failed check; doc=nil with ok=true means the scan set unsupported (or it
// was already set) and the target's structure is not examined.
func (s *sopsScan) loadTarget(target string) (*yaml.Node, bool) {
	var before syscall.Stat_t
	if err := syscall.Lstat(target, &before); err != nil {
		return nil, false
	}
	if before.Mode&syscall.S_IFMT != syscall.S_IFREG || before.Size > sopsMaxFileBytes {
		return nil, false
	}
	fd, err := syscall.Open(target, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, false
	}
	file := os.NewFile(uintptr(fd), target)
	defer file.Close()
	var opened syscall.Stat_t
	if err := syscall.Fstat(fd, &opened); err != nil {
		return nil, false
	}
	if opened.Mode&syscall.S_IFMT != syscall.S_IFREG || opened.Size > sopsMaxFileBytes ||
		opened.Dev != before.Dev || opened.Ino != before.Ino {
		return nil, false
	}
	raw, err := io.ReadAll(file)
	if err != nil || !utf8.Valid(raw) {
		return nil, false // UnicodeDecodeError
	}
	// Python's text mode reads universal newlines.
	source := strings.ReplaceAll(strings.ReplaceAll(string(raw), "\r\n", "\n"), "\r", "\n")
	if !pyyamlPrintable(source) {
		return nil, false // yaml.reader.ReaderError
	}
	doc, tokens, anchors, err := composeYAML(source)
	if err != nil {
		return nil, false
	}
	if anchors || tokens > sopsMaxYAMLTokens {
		s.unsupported = true
		return nil, true
	}
	if s.unsupported {
		return nil, true
	}
	var after syscall.Stat_t
	if err := syscall.Lstat(target, &after); err != nil {
		return nil, false
	}
	if after.Dev != opened.Dev || after.Ino != opened.Ino || after.Size != opened.Size ||
		statMtimeNs(&after) != statMtimeNs(&opened) {
		return nil, false
	}
	if doc == nil {
		return &yaml.Node{Kind: 0}, true // compose returned None: not a mapping
	}
	return doc, true
}

// pyyamlPrintable is PyYAML Reader.check_printable.
func pyyamlPrintable(s string) bool {
	for _, r := range s {
		switch {
		case r == 0x09 || r == 0x0A || r == 0x0D || (r >= 0x20 && r <= 0x7E) || r == 0x85:
		case r >= 0xA0 && r <= 0xD7FF, r >= 0xE000 && r <= 0xFFFD, r >= 0x10000 && r <= 0x10FFFF:
		default:
			return false
		}
	}
	return true
}

// composeYAML parses one document. It returns the document's root node (nil
// for an empty stream), an estimate of PyYAML's scanner token count, and
// whether any anchor or alias occurs. A second document is an error, as in
// yaml.compose.
// shortcut: the token count is an estimate from the node tree, not PyYAML's
// scanner; files near 10,000 tokens may classify differently. Upgrade with a
// real YAML 1.1 scanner if sops files ever approach that size.
func composeYAML(source string) (*yaml.Node, int, bool, error) {
	dec := yaml.NewDecoder(strings.NewReader(source))
	var doc yaml.Node
	if err := dec.Decode(&doc); err != nil {
		if err == io.EOF {
			return nil, 2, false, nil
		}
		return nil, 0, false, err
	}
	var extra yaml.Node
	if err := dec.Decode(&extra); err != io.EOF {
		return nil, 0, false, errors.New("expected a single document")
	}
	tokens, anchors := 2, false // StreamStart, StreamEnd
	var walk func(n *yaml.Node)
	walk = func(n *yaml.Node) {
		if n.Anchor != "" || n.Kind == yaml.AliasNode {
			anchors = true
		}
		switch n.Kind {
		case yaml.MappingNode:
			tokens += 2 + len(n.Content) // start, end, key and value markers
		case yaml.SequenceNode:
			tokens += 2 + len(n.Content)/1
		default:
			tokens++
		}
		for _, c := range n.Content {
			walk(c)
		}
	}
	if len(doc.Content) == 0 {
		return nil, tokens, false, nil
	}
	root := doc.Content[0]
	walk(root)
	return root, tokens, anchors, nil
}

func sopsClass(shellCmd, cmd, deobf string, at func(string), probed *bool) int {
	if !strings.Contains(cmd, "<<") && !strings.Contains(deobf, "sops") && !strings.Contains(deobf, "exec-env") {
		return 0
	}
	if !strings.Contains(cmd, "<<") && !strings.Contains(deobf, "exec-env") && sopsEditOnly.MatchString(deobf) {
		return 0
	}
	if !pythonArgsFit(shellCmd) {
		return 126 // execve E2BIG
	}
	at("sops exec-env target classification")
	s := sopsScan{probed: probed}
	s.inspect(shellCmd, 0)
	switch {
	case s.nested:
		return 10
	case s.unsupported:
		return 11
	}
	return 0
}
