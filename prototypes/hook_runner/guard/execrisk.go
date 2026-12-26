package guard

import (
	"fmt"
	"path"
	"regexp"
	"strconv"
	"strings"
)

// Port of the guard's first embedded scanner, classify_execution_output_risks
// (pkill/pgrep -f literal reuse #262, systemctl status #303, $TMUX #419, stdin shells #541/#543).
// Exit codes: 0 none, 10 pkill, 12 systemctl, 13 tmux, 14 stdin shell,
// 11 ValueError/IndexError, 1 any other exception (a crash).

var (
	execShells       = setOf("bash", "sh", "dash", "zsh", "ksh")
	killers          = setOf("pkill", "pgrep")
	controls         = setOf(";", ";;", "&&", "||", "|", "|&", "&", "(", ")", "{", "}", "\n")
	reservedPrefixes = setOf("!", "if", "then", "elif", "else", "while", "until", "do", "time", "coproc")
	simpleWrappers   = setOf("command", "exec", "nohup", "setsid")
	// re `^[A-Za-z_][A-Za-z0-9_]*\+?=.*$` with re.match: `.` stops at a newline
	// and `$` also matches before a final newline (rewritten for RE2).
	assignRe     = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*\+?=[^\n]*\n?$`)
	signalOptRe  = regexp.MustCompile(`^(?:(?:SIG)?[A-Z][A-Z0-9]*|[0-9]+)$`)
	tmuxSocketRe = regexp.MustCompile(`^-[2CDlNuVv]*[LS]`)
	tmuxValueRe  = regexp.MustCompile(`^-[2CDlNuVv]*[cfT]$`)
	shellCOptRe  = regexp.MustCompile(`^-[^-]*c`)
	lookupOptRe  = regexp.MustCompile("^-[pVv]*[Vv][pVv]*$")
	scriptPathRe = regexp.MustCompile("^[A-Za-z0-9_./ +@-]+$")
	decimalRe    = regexp.MustCompile("^\\p{Nd}+$")
	fdDupRe      = regexp.MustCompile(`^(?:[0-9]+|-)$`)
	sedPrintRe   = regexp.MustCompile(`^(?:/[^/]+/|[\p{Nd},$+]+)?p$`)
	stdinMarkRe  = regexp.MustCompile("^\x00stdin([\\p{Nd}]+)\x00$")
	bodyMarkRe   = regexp.MustCompile("\x00([\\p{Nd}]+)\x00")
	braceVarRe   = regexp.MustCompile(`\$\{([\p{L}\p{N}_]+)\}`)
)

func isAssign(s string) bool { return assignRe.MatchString(s) }

func pyInt(s string) int {
	n, err := strconv.Atoi(s) // markers are ASCII digits the scanner wrote itself
	if err != nil {
		panic(err)
	}
	return n
}

var operatorOrder = []string{"&&", "||", ";;", "|&", "<<<", "<<", ">>", ">&", "&>"}

// tokenizeExec is the scanner's tokenize(): shlex, then each all-punctuation
// token split by re.findall(r"&&|\|\||;;|\|&|<<<|<<|>>|>&|&>|[;|&()<>{}\n]").
func tokenizeExec(source string) []string {
	raw, err := shlexSplit(source, ";&|()<>{}\n", " \t\r")
	if err != nil {
		raiseValue(err.Error())
	}
	var out []string
	for _, tok := range raw {
		if tok != "" && pyStripChars(tok, ";&|()<>{}\n") == "" {
			for i := 0; i < len(tok); {
				matched := false
				for _, op := range operatorOrder {
					if strings.HasPrefix(tok[i:], op) {
						out = append(out, op)
						i += len(op)
						matched = true
						break
					}
				}
				if !matched {
					out = append(out, tok[i:i+1])
					i++
				}
			}
		} else {
			out = append(out, tok)
		}
	}
	return out
}

func segmentStart(tokens []string, index int) int {
	c := index
	for c > 0 && !controls[tokens[c-1]] {
		c--
	}
	return c
}

func segmentEnd(tokens []string, index int) int {
	c := index
	for c < len(tokens) && !controls[tokens[c]] {
		c++
	}
	return c
}

func commandPosition(tokens []string, index int) bool {
	start := segmentStart(tokens, index)
	if index == start {
		return true
	}
	prefix := tokens[start:index]
	for len(prefix) > 0 && reservedPrefixes[prefix[0]] {
		prefix = prefix[1:]
	}
	if len(prefix) == 0 {
		return true
	}
	for len(prefix) > 0 && isAssign(prefix[0]) {
		prefix = prefix[1:]
	}
	if len(prefix) == 0 {
		return true
	}
	wrapper := basename(prefix[0])
	rest := prefix[1:]
	switch {
	case simpleWrappers[wrapper]:
		for _, t := range rest {
			if !strings.HasPrefix(t, "-") && !isAssign(t) {
				return false
			}
		}
		return true
	case wrapper == "env":
		for c := 0; c < len(rest); {
			t := rest[c]
			switch {
			case isAssign(t):
				c++
			case contains([]string{"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}, t):
				c += 2
			case strings.HasPrefix(t, "-"):
				c++
			default:
				return false
			}
		}
		return true
	case wrapper == "sudo" || wrapper == "doas":
		valueOptions := setOf("-C", "-D", "-g", "-h", "-p", "-R", "-r", "-T", "-t", "-U",
			"-u", "--chdir", "--close-from", "--group", "--host", "--prompt",
			"--role", "--type", "--other-user", "--user")
		for c := 0; c < len(rest); {
			t := rest[c]
			switch {
			case valueOptions[t]:
				c += 2
			case strings.HasPrefix(t, "-"):
				c++
			default:
				return false
			}
		}
		return true
	case wrapper == "timeout":
		for c := 0; c < len(rest); {
			t := rest[c]
			switch {
			case contains([]string{"-k", "--kill-after", "-s", "--signal"}, t):
				c += 2
			case strings.HasPrefix(t, "-"):
				c++
			default:
				return c == len(rest)-1
			}
		}
		return false
	case contains([]string{"nice", "ionice", "chrt", "taskset", "stdbuf", "flock"}, wrapper):
		return true
	case wrapper == "xargs":
		for _, t := range rest {
			if !strings.HasPrefix(t, "-") {
				return false
			}
		}
		return true
	}
	return false
}

func scriptPath(word string) bool {
	if strings.HasPrefix(word, "-") || !scriptPathRe.MatchString(word) {
		return false
	}
	if strings.HasPrefix(word, "/") {
		word = path.Clean(word)
	}
	return word == "/dev/null" || !hasAnyPrefix(word, "/dev/", "/proc/", "/sys/")
}

func stdinArgs(args []string, supplied bool) ([]string, bool) {
	var words []string
	for i := 0; i < len(args); i++ {
		arg := args[i]
		if strings.HasPrefix(arg, "#") {
			break
		}
		marker := strings.HasPrefix(arg, "\x00stdin")
		if !marker && !contains([]string{"<", "<<<", ">", ">>", ">&", "&>"}, arg) {
			words = append(words, arg)
			continue
		}
		fd, target := "0", ""
		if n := len(words); n > 0 && decimalRe.MatchString(words[n-1]) {
			fd, words = words[n-1], words[:n-1]
		}
		if !marker {
			i++
			if i < len(args) {
				target = args[i]
			}
		}
		if fd == "0" && (marker || arg == "<" || arg == "<<<") {
			supplied = arg != "<" || scriptPath(target)
		}
	}
	return words, supplied
}

func finitePipe(tokens []string, start int) bool {
	if start == 0 || (tokens[start-1] != "|" && tokens[start-1] != "|&") {
		return false
	}
	words, supplied := stdinArgs(tokens[segmentStart(tokens, start-1):start-1], false)
	if len(words) == 0 {
		return false
	}
	switch basename(words[0]) {
	case "printf", "echo":
		return true
	case "tee":
		return supplied
	case "cat":
		files := false
		for _, word := range words[1:] {
			if word == "-" || !strings.HasPrefix(word, "-") {
				if !scriptPath(word) {
					return false
				}
				files = true
			}
		}
		return files || supplied
	}
	return false
}

func readsShellStdin(name string, args []string, depth int) bool {
	if name == "eval" {
		return startsStdinShell(strings.Join(args, " "), depth+1)
	}
	options, stdin := true, false
	for i := 0; i < len(args); i++ {
		arg := args[i]
		switch {
		case !options || !(strings.HasPrefix(arg, "-") || strings.HasPrefix(arg, "+")):
			return stdin || contains([]string{"/dev/stdin", "/dev/fd/0", "/proc/self/fd/0", "/dev/tty"}, arg)
		case arg == "--" || arg == "-":
			options = false
		case arg == "--help" || arg == "--version":
			return false
		case strings.HasPrefix(arg, "--command="):
			return startsStdinShell(strings.TrimPrefix(arg, "--command="), depth+1)
		case arg == "--command" || (!strings.HasPrefix(arg, "--") && strings.Contains(arg, "c")):
			body := ""
			if i+1 < len(args) {
				body = args[i+1]
			}
			return startsStdinShell(body, depth+1)
		case arg == "--rcfile" || arg == "--init-file" ||
			name == "fish" && (arg == "-C" || arg == "--init-command"):
			i++
		case !strings.HasPrefix(arg, "--"):
			stdin = stdin || strings.Contains(arg, "s")
			if strings.HasSuffix(arg, "o") || strings.HasSuffix(arg, "O") {
				i++
			}
		}
	}
	return true
}

func startsStdinShell(source string, depth int) bool {
	if depth > maxDepth {
		raiseValue("shell nesting exceeds classifier depth")
	}
	shell := withoutHeredocData(source, true).shell
	tokens := tokenizeExec(strings.ReplaceAll(strings.ReplaceAll(shell, "${SHELL}", "$SHELL"), "${0}", "$0"))
next:
	for i, token := range tokens {
		name := basename(token)
		if !execShells[name] && !contains([]string{"fish", "ash", "mksh", "$SHELL", "$0", "eval"}, name) {
			continue
		}
		start := segmentStart(tokens, i)
		segment := start
		for j := start; j < i; j++ {
			if contains([]string{"command", "exec", "env"}, basename(tokens[j])) && commandPosition(tokens[start:], j-start) {
				start = j
			}
		}
		if !commandPosition(tokens[start:], i-start) {
			continue
		}
		prefix := tokens[start:i]
		if contains(prefix, "command") {
			for _, word := range prefix {
				if lookupOptRe.MatchString(word) {
					continue next
				}
			}
		}
		args, supplied := stdinArgs(tokens[i+1:segmentEnd(tokens, i)], finitePipe(tokens, segment))
		if !supplied && readsShellStdin(name, args, depth) {
			return true
		}
	}
	return false
}

func fullPattern(tokens []string, executable int) (int, string, bool) {
	end := segmentEnd(tokens, executable)
	full, optionEnded, skipValue := false, false, false
	valueShort := "dGgOPqrstuUF"
	valueLong := setOf("--cgroup", "--delimiter", "--env", "--group", "--namespace",
		"--ns", "--nslist", "--older", "--parent", "--pgroup", "--pidfile", "--queue",
		"--runstates", "--session", "--signal", "--terminal", "--euid", "--uid")
	for index := executable + 1; index < end; index++ {
		token := tokens[index]
		if contains([]string{"<", ">", "<<", ">>"}, token) {
			break
		}
		if skipValue {
			skipValue = false
			continue
		}
		if !optionEnded && token == "--" {
			optionEnded = true
			continue
		}
		if !optionEnded && strings.HasPrefix(token, "--") {
			name, _, found := strings.Cut(token, "=")
			if name == "--full" {
				full = true
			}
			if valueLong[name] && !found {
				skipValue = true
			}
			continue
		}
		if !optionEnded && strings.HasPrefix(token, "-") && token != "-" {
			option := token[1:]
			ro := []rune(option)
			if signalOptRe.MatchString(option) && !(len(ro) == 1 && strings.ContainsRune(valueShort, ro[0])) {
				continue
			}
			for offset, ch := range ro {
				if ch == 'f' {
					full = true
				}
				if strings.ContainsRune(valueShort, ch) {
					if offset == len(ro)-1 {
						skipValue = true
					}
					break
				}
			}
			continue
		}
		if !full || strings.ContainsAny(token, "$`") {
			return 0, "", false
		}
		return index, token, true
	}
	return 0, "", false
}

func sshRemoteBody(tokens []string, executable int) (string, bool) {
	end := segmentEnd(tokens, executable)
	valueOptions := setOf("-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J",
		"-L", "-l", "-m", "-O", "-o", "-P", "-p", "-Q", "-R", "-S", "-W", "-w")
	cursor := executable + 1
	for cursor < end {
		token := tokens[cursor]
		if token == "--" {
			cursor += 2
			break
		}
		if valueOptions[token] {
			cursor += 2
			continue
		}
		if strings.HasPrefix(token, "-") {
			cursor++
			continue
		}
		cursor++
		break
	}
	if cursor >= end {
		return "", false
	}
	return strings.Join(tokens[cursor:end], " "), true
}

func systemctlStatus(tokens []string, index int) bool {
	valueOptions := setOf("-H", "--host", "-M", "--machine", "-t", "--type", "--state",
		"-p", "--property", "--root", "--image", "--image-policy", "-n", "--lines", "-o",
		"--output", "--kill-who", "--kill-whom", "-s", "--signal", "--job-mode",
		"--preset-mode", "--boot-loader-menu", "--boot-loader-entry")
	cursor := index + 1
	end := segmentEnd(tokens, index)
	for cursor < end {
		token := tokens[cursor]
		switch {
		case valueOptions[token]:
			cursor += 2
		case token == "--":
			return cursor+1 < end && tokens[cursor+1] == "status"
		case strings.HasPrefix(token, "-"):
			cursor++
		case contains([]string{">", ">>", "<", "2>"}, token):
			cursor += 2
		default:
			return token == "status"
		}
	}
	return false
}

var wrapperOptions = map[string]map[string]bool{
	"watch":    setOf("-n", "--interval"),
	"unbuffer": setOf(),
	"strace": setOf("-e", "-o", "-p", "-u", "-E", "-P", "-I", "-a", "-s", "-O", "--trace",
		"--output", "--attach", "--user", "--env", "--trace-path", "--signal", "--string-limit"),
	"ltrace": setOf("-e", "-l", "-o", "-p", "-u", "-s", "-A", "-F", "-x", "-a"),
	"nice":   setOf("-n", "--adjustment"),
	"stdbuf": setOf("-i", "-o", "-e", "--input", "--output", "--error"),
	"perf": setOf("-e", "-o", "-p", "-t", "-C", "-r", "-I", "--event", "--output", "--pid",
		"--tid", "--cpu", "--repeat", "--interval-print", "--timeout", "--delay"),
	"script": setOf("-I", "-O", "-B", "-T", "--log-in", "--log-out", "--log-io",
		"--log-timing", "-m", "--logging-format", "-o", "--output-limit"),
}

func systemctlWrapperBody(tokens []string, index int) (string, bool) {
	base := basename(tokens[index])
	opts, ok := wrapperOptions[base]
	if !ok {
		return "", false
	}
	end := segmentEnd(tokens, index)
	cursor := index + 1
	if base == "perf" {
		if cursor >= end || tokens[cursor] != "stat" {
			return "", false
		}
		cursor++
	}
	for cursor < end {
		token := tokens[cursor]
		if base == "script" {
			if token == "-c" || token == "--command" {
				return strings.Join(pySlice(tokens, cursor+1, end), " "), true
			}
			if strings.HasPrefix(token, "--command=") {
				_, v, _ := strings.Cut(token, "=")
				return v, true
			}
			if strings.HasPrefix(token, "-c") && len([]rune(token)) > 2 {
				return token[2:], true
			}
		}
		if token == "--" {
			cursor++
			break
		}
		if opts[token] {
			cursor += 2
		} else if strings.HasPrefix(token, "-") {
			cursor++
		} else {
			break
		}
	}
	if base == "script" || cursor >= end {
		return "", false
	}
	body := tokens[cursor:end]
	if base == "watch" {
		return strings.Join(body, " "), true
	}
	return shlexJoin(body), true
}

func systemctlCommandPosition(tokens []string, index int) bool {
	if !commandPosition(tokens, index) {
		return false
	}
	prefix := tokens[segmentStart(tokens, index):index]
	for len(prefix) > 0 && (reservedPrefixes[prefix[0]] || isAssign(prefix[0])) {
		prefix = prefix[1:]
	}
	return len(prefix) == 0 || !contains([]string{"nice", "stdbuf"}, basename(prefix[0]))
}

func inspectSystemctl(source string, depth int) bool {
	if depth > maxDepth {
		raiseValue("shell nesting exceeds classifier depth")
	}
	split := withoutHeredocData(source, false)
	for _, body := range commandSubstitutions(split.shell, false) {
		if inspectSystemctl(body, depth+1) {
			return true
		}
	}
	tokens := tokenizeExec(split.shell)
	for index, token := range tokens {
		if !systemctlCommandPosition(tokens, index) {
			continue
		}
		if body, ok := systemctlWrapperBody(tokens, index); ok && body != "" && inspectSystemctl(body, depth+1) {
			return true
		}
		base := basename(token)
		if base == "systemctl" && systemctlStatus(tokens, index) {
			return true
		}
		end := segmentEnd(tokens, index)
		switch {
		case execShells[base]:
			for cursor := index + 1; cursor < end-1; cursor++ {
				option := tokens[cursor]
				if option == "--command" || (strings.HasPrefix(option, "-") &&
					!strings.HasPrefix(option, "--") && strings.Contains(option[1:], "c")) {
					if inspectSystemctl(tokens[cursor+1], depth+1) {
						return true
					}
					break
				}
			}
		case base == "eval":
			if inspectSystemctl(strings.Join(pySlice(tokens, index+1, end), " "), depth+1) {
				return true
			}
		case base == "ssh":
			if remote, ok := sshRemoteBody(tokens, index); ok && remote != "" && inspectSystemctl(remote, depth+1) {
				return true
			}
		}
	}
	return programInputs(split.programs, func(p string) bool { return inspectSystemctl(p, depth+1) })
}

var tmuxMutations = setOf("respawn-pane", "respawn-window", "kill-pane", "kill-window",
	"kill-session", "kill-server", "send-keys")

func tmuxDefaultCommand(args []string) (int, bool) {
	cursor := 0
	for cursor < len(args) {
		word := args[cursor]
		if word == "--" {
			cursor++
			break
		}
		if !strings.HasPrefix(word, "-") {
			break
		}
		if tmuxSocketRe.MatchString(word) {
			return 0, false
		}
		if tmuxValueRe.MatchString(word) {
			cursor += 2
		} else {
			cursor++
		}
	}
	return cursor, true
}

// isKillServer is an unambiguous tmux prefix of kill-server.
// kill-ser is the shortest string that is not also a prefix of kill-session.
func isKillServer(word string) bool {
	return len(word) >= len("kill-ser") && strings.HasPrefix("kill-server", word)
}

func tmuxMutatesDefault(args []string) bool {
	cursor, ok := tmuxDefaultCommand(args)
	if !ok {
		return false
	}
	for i := cursor; i < len(args); i++ {
		if (tmuxMutations[args[i]] || isKillServer(args[i])) && (i == cursor || args[i-1] == "\x00;") {
			return true
		}
	}
	return false
}

// tmuxCluster reports whether word is a tmux global option, whether it is -S,
// and whether the next argv is that option's value. -L takes a socket name.
func tmuxCluster(word string) (hasS, takesNext, ok bool) {
	if !strings.HasPrefix(word, "-") || strings.HasPrefix(word, "--") || word == "-" {
		return false, false, false
	}
	body := word[1:]
	for i := 0; i < len(body); i++ {
		switch body[i] {
		case '2', 'C', 'D', 'l', 'N', 'u', 'v', 'V':
			continue
		case 'c', 'f', 'T', 'L', 'S':
			return body[i] == 'S', i == len(body)-1, true
		default:
			return false, false, false
		}
	}
	return false, false, true
}

// tmuxKillServerWithoutSocket is true when this invocation runs kill-server
// and no global -S names a socket path. A later -S does not select the server.
func tmuxKillServerWithoutSocket(args []string) bool {
	seenS := false
	cursor := 0
	for cursor < len(args) {
		word := args[cursor]
		if word == "--" {
			cursor++
			break
		}
		if !strings.HasPrefix(word, "-") {
			break
		}
		hasS, takesNext, ok := tmuxCluster(word)
		if !ok {
			cursor++
			continue
		}
		seenS = seenS || hasS
		if takesNext {
			cursor += 2
		} else {
			cursor++
		}
	}
	if seenS {
		return false
	}
	for i := cursor; i < len(args); i++ {
		if isKillServer(args[i]) && (i == cursor || args[i-1] == "\x00;") {
			return true
		}
	}
	return false
}

func tmuxDangerousText(word string) bool {
	return hasAnyPrefix(word, "--output", "--ext-diff", "--textconv", "--open-files-in-pager", "-O")
}

// tmuxTextCommand is the index of grep, including `git grep`. Words strictly
// after it are search text. A flag that can execute or write is not text.
// Option arguments are not skipped, so `git -C dir grep` is not text.
func tmuxTextCommand(words []string) (int, bool) {
	i := 0
	for i < len(words) && isAssign(words[i]) {
		i++
	}
	if i >= len(words) {
		return 0, false
	}
	if words[i] == "grep" {
		for _, w := range words[i+1:] {
			if tmuxDangerousText(w) {
				return 0, false
			}
		}
		return i, true
	}
	if words[i] != "git" {
		return 0, false
	}
	j := i + 1
	for j < len(words) && strings.HasPrefix(words[j], "-") {
		j++
	}
	if j >= len(words) || words[j] != "grep" {
		return 0, false
	}
	for _, w := range words[i+1:] {
		if tmuxDangerousText(w) {
			return 0, false
		}
	}
	return j, true
}

func tmuxGrepTextOnly(tokens []string) bool {
	saw := false
	for start := 0; start < len(tokens); {
		end := segmentEnd(tokens, start)
		var words []string
		for _, token := range tokens[start:end] {
			if stdinMarkRe.MatchString(token) {
				return false
			}
			words = append(words, token)
		}
		for len(words) > 0 && reservedPrefixes[words[0]] {
			words = words[1:]
		}
		if len(words) > 0 {
			if _, ok := tmuxTextCommand(words); !ok {
				return false
			}
			saw = true
		}
		start = end + 1
	}
	return saw
}

func stdoutDupOnly(words []string) bool {
	var angled []int
	for i, w := range words {
		if strings.ContainsAny(w, "<>") {
			angled = append(angled, i)
		}
	}
	if len(angled) == 0 {
		return true
	}
	return equalStrings(pySlice(words, -3, len(words)), []string{"2", ">&", "1"}) &&
		len(angled) == 1 && angled[0] == len(words)-2
}

func hasAnyPrefix(s string, prefixes ...string) bool {
	for _, p := range prefixes {
		if strings.HasPrefix(s, p) {
			return true
		}
	}
	return false
}

func tmuxInertSegment(words []string, stdinData bool) bool {
	tool, args := words[0], words[1:]
	switch {
	case contains([]string{"grep", "cat", "head", "tail", "wc"}, tool):
		return true
	case tool == "rg":
		for _, a := range args {
			if name, _, _ := strings.Cut(a, "="); name == "--pre" {
				return false
			}
		}
		return true
	case tool == "git" && len(args) > 0 && contains([]string{"grep", "diff", "log", "show"}, args[0]):
		for _, a := range args {
			if hasAnyPrefix(a, "--output", "--ext-diff", "--textconv", "--open-files-in-pager", "-O") {
				return false
			}
		}
		return true
	case tool == "sed" && len(args) > 0 && args[0] == "-n":
		if len(args) < 2 || !sedPrintRe.MatchString(args[1]) {
			return false
		}
		for _, a := range args[2:] {
			if strings.HasPrefix(a, "-") {
				return false
			}
		}
		return true
	case tool == "less":
		for _, a := range args {
			if hasAnyPrefix(a, "+", "-o", "-O", "--log") {
				return false
			}
		}
		return true
	}
	if stdinData || !stdoutDupOnly(words) {
		return false
	}
	switch {
	case tool == "cd":
		return true
	case tool == "formation" && len(args) > 0:
		return contains([]string{"ack", "msg", "report", "ask", "done", "verdict", "resolve", "review-request",
			"order", "object", "cancel"}, args[0])
	case tool == "gh" && len(args) >= 2 && (args[0] == "pr" || args[0] == "issue") &&
		(args[1] == "comment" || args[1] == "create"):
		return ghTextMentions(args)
	}
	return false
}

var (
	ghBool = map[[2]string]string{
		{"pr", "create"}: "dfw", {"pr", "comment"}: "ew",
		{"issue", "create"}: "w", {"issue", "comment"}: "ew",
	}
	ghValue = map[[2]string]string{
		{"pr", "create"}: "aBbFHlmprTtR", {"pr", "comment"}: "bFR",
		{"issue", "create"}: "abFlmpTtR", {"issue", "comment"}: "bFR",
	}
	ghLongBool = map[[2]string]map[string]bool{
		{"pr", "create"}: setOf("--draft", "--fill", "--fill-first", "--fill-verbose",
			"--no-maintainer-edit", "--web"),
		{"pr", "comment"}:    setOf("--edit-last", "--editor", "--web"),
		{"issue", "create"}:  setOf("--web"),
		{"issue", "comment"}: setOf("--edit-last", "--editor", "--web"),
	}
)

func ghShort(args []string, index int, bools, values string) (int, []int, bool) {
	body := []rune(args[index])[1:]
	for pos := 0; pos < len(body); {
		flag := body[pos]
		if strings.ContainsRune(bools, flag) && !strings.ContainsRune(values, flag) {
			pos++
			continue
		}
		if !strings.ContainsRune(values, flag) {
			return 0, nil, false
		}
		textFlag := flag == 'b' || flag == 't'
		if pos+1 < len(body) {
			if textFlag {
				return index + 1, []int{index}, true
			}
			return index + 1, nil, true
		}
		nxt := index + 1
		if nxt >= len(args) {
			return index + 1, nil, true
		}
		if textFlag {
			return index + 2, []int{nxt}, true
		}
		return index + 2, nil, true
	}
	return index + 1, nil, true
}

func ghTextMentions(args []string) bool {
	var mentions []int
	for i, a := range args {
		if strings.Contains(a, "TMUX_TMPDIR") {
			mentions = append(mentions, i)
		}
	}
	if len(mentions) == 0 || len(args) < 2 {
		return false
	}
	key := [2]string{args[0], args[1]}
	bools, ok := ghBool[key]
	if !ok {
		return false
	}
	values := ghValue[key]
	longs := ghLongBool[key]
	text := map[int]bool{}
	index := 2
	for index < len(args) {
		arg := args[index]
		if arg == "--" {
			break
		}
		if hasAnyPrefix(arg, "--body=", "--title=") {
			text[index] = true
			index++
			continue
		}
		if longs[arg] {
			index++
			continue
		}
		if arg == "--body" || arg == "--title" || strings.HasPrefix(arg, "--") {
			if strings.HasPrefix(arg, "--") && strings.Contains(arg, "=") {
				index++
				continue
			}
			nxt := index + 1
			if (arg == "--body" || arg == "--title") && nxt < len(args) {
				text[nxt] = true
			}
			if nxt < len(args) {
				index += 2
			} else {
				index++
			}
			continue
		}
		if strings.HasPrefix(arg, "-") {
			next, extra, ok := ghShort(args, index, bools, values)
			if !ok {
				return false
			}
			index = next
			for _, e := range extra {
				text[e] = true
			}
			continue
		}
		index++
	}
	for _, m := range mentions {
		if !text[m] {
			return false
		}
	}
	return true
}

func tmuxFdDup(tokens []string, index int) bool {
	target := ""
	if index+1 < len(tokens) {
		target = tokens[index+1]
	}
	return fdDupRe.MatchString(target)
}

// tmuxSimpleSyntax is the VERBOSE re.fullmatch of tmux_simple_syntax, written
// as a scanner because RE2 has no lookahead for `\$(?=\w)`.
func tmuxSimpleSyntax(s string) bool {
	rs := []rune(s)
	for i := 0; i < len(rs); {
		c := rs[i]
		switch {
		case pyIsWord(c) || strings.ContainsRune(" \t\n./:=+,%@!?*~|&;<>-", c):
			i++
		case c == 0:
			j := i + 1
			if !hasPrefixAt(rs, j, "stdin") {
				return false
			}
			j += 5
			k := j
			for k < len(rs) && rs[k] >= '0' && rs[k] <= '9' {
				k++
			}
			if k == j || k >= len(rs) || rs[k] != 0 {
				return false
			}
			i = k + 1
		case c == '\'':
			j := findRune(rs, '\'', i+1)
			if j < 0 {
				return false
			}
			i = j + 1
		case c == '"':
			j := i + 1
			for {
				if j >= len(rs) {
					return false
				}
				d := rs[j]
				if d == '"' {
					break
				}
				switch {
				case d == '\\':
					if j+1 >= len(rs) || rs[j+1] == '\n' {
						return false
					}
					j += 2
				case d == '$':
					if j+1 >= len(rs) || !pyIsWord(rs[j+1]) {
						return false
					}
					j++
				case d == '`':
					return false
				default:
					j++
				}
			}
			i = j + 1
		default:
			return false
		}
	}
	return true
}

func tmuxInert(tokens []string, stdinData bool) bool {
	for index, word := range tokens {
		if contains([]string{"(", ")", "{", "}", ">", ">>", "&>"}, word) ||
			(word == ">&" && !tmuxFdDup(tokens, index)) {
			return false
		}
	}
	for start := 0; start < len(tokens); {
		end := segmentEnd(tokens, start)
		if end > start && !tmuxInertSegment(tokens[start:end], stdinData) {
			return false
		}
		start = end + 1
	}
	return true
}

func tmuxCleared(words []string, cleared bool) bool {
	env := false
	for i, word := range words {
		switch {
		case hasAnyPrefix(word, "TMUX=", "TMUX+="):
			cleared = word == "TMUX="
		case basename(word) == "env":
			env = true
		case env && (word == "-i" || word == "--ignore-environment"):
			cleared = true
		case env && (word == "-uTMUX" || word == "--unset=TMUX" ||
			(word == "TMUX" && func() bool {
				j, _ := pyIndex(len(words), i-1)
				return words[j] == "-u" || words[j] == "--unset"
			}())):
			cleared = true
		}
	}
	return cleared
}

// replaceTmuxSemicolons is re.sub(r"""\\;|(['"]);\1""", "'\0;'", s)
// (rewritten: RE2 has no backreference).
func replaceTmuxSemicolons(s string) string {
	var b strings.Builder
	for i := 0; i < len(s); {
		switch {
		case strings.HasPrefix(s[i:], `\;`):
			b.WriteString("'\x00;'")
			i += 2
		case strings.HasPrefix(s[i:], `';'`) || strings.HasPrefix(s[i:], `";"`):
			b.WriteString("'\x00;'")
			i += 3
		default:
			b.WriteByte(s[i])
			i++
		}
	}
	return b.String()
}

type tmuxState struct{ active, cleared, pending bool }

func inspectTmux(source string, depth int, active, cleared bool, evalState **tmuxState) bool {
	if depth > maxDepth {
		raiseValue("shell nesting exceeds classifier depth")
	}
	if quotedCatRedirect(source) {
		return false
	}
	split := withoutHeredocData(source, true)
	shell, data, programs := split.shell, split.data, split.programs
	executable := strings.ReplaceAll(shell, "\\\n", "")
	var parts, bodies []string
	ers := []rune(executable)
	pos := 0
	for _, sp := range substitutionSpans(executable, false) {
		parts = append(parts, runeSlice(ers, pos, sp.start), fmt.Sprintf("\x00%d\x00", len(bodies)))
		bodies = append(bodies, sp.body)
		pos = sp.end
	}
	parts = append(parts, runeSlice(ers, pos, len(ers)))
	executable = braceVarRe.ReplaceAllString(strings.Join(parts, ""), "$$$1")
	tokenSource := replaceTmuxSemicolons(executable)
	tokens := tokenizeExec(tokenSource)
	marked := strings.Count(executable, "\x00stdin")
	if len(bodies) == 0 && marked == len(programs) && tokenSource == shell &&
		tmuxSimpleSyntax(shell) && tmuxInert(tokens, len(data) > 0) &&
		(depth == 0 || tmuxGrepTextOnly(tokens)) {
		return false
	}
	type scope struct {
		set             bool
		active, cleared bool
	}
	var stack []scope
	stdinEnv := map[int][2]bool{}
	dataMention := false
	for _, t := range data {
		if strings.Contains(t, "TMUX_TMPDIR") {
			dataMention = true
		}
	}
	pending := active || (marked == 0 && dataMention)
	active = active || pending
	for start := 0; start < len(tokens); {
		end := segmentEnd(tokens, start)
		var words []string
		var inputs []int
		for _, token := range tokens[start:end] {
			if m := stdinMarkRe.FindStringSubmatch(token); m != nil {
				inputs = append(inputs, pyInt(m[1]))
			} else {
				words = append(words, token)
			}
		}
		separator := ""
		if end < len(tokens) {
			separator = tokens[end]
		}
		local := contains([]string{"|", "|&", "&"}, separator) ||
			(start > 0 && (tokens[start-1] == "|" || tokens[start-1] == "|&"))
		start = end + 1
		for len(words) > 0 && reservedPrefixes[words[0]] {
			words = words[1:]
		}
		for _, key := range inputs {
			stdinEnv[key] = [2]bool{active, cleared}
		}
		for i, word := range words {
			for _, m := range bodyMarkRe.FindAllStringSubmatch(word, -1) {
				key := m[1]
				body := bodies[pyInt(key)]
				if s := pyStrip(body); s != "command -v tmux" && s != "command -V tmux" {
					if inspectTmux(body, depth+1, active, cleared, nil) {
						return true
					}
					pending = false
				}
				words[i] = strings.ReplaceAll(words[i], "\x00"+key+"\x00", "$value")
			}
		}
		inherited := active
		mentions := map[int]bool{}
		for i, w := range words {
			if strings.Contains(w, "TMUX_TMPDIR") {
				mentions[i] = true
			}
		}
		pending = pending || len(mentions) > 0
		active = active || pending
		allAssign := len(words) > 0
		for _, w := range words {
			if !isAssign(w) {
				allAssign = false
			}
		}
		if !local && len(words) > 0 && (contains([]string{"unset", "export", "declare", "typeset", "local"}, words[0]) || allAssign) {
			for _, w := range words {
				if hasAnyPrefix(w, "TMUX=", "TMUX+=") && w != "TMUX=" {
					cleared = false
					break
				}
			}
		} else if len(words) > 0 {
			pending = false
			wrapper := 0
			found := false
			for index, word := range words {
				if isAssign(word) {
					continue
				}
				base := basename(word)
				if !commandPosition(words[wrapper:], index-wrapper) {
					continue
				}
				if base == "timeout" || base == "env" {
					wrapper = index
					continue
				}
				if !execShells[base] && !contains([]string{"tmux", "$MUX", "$mux", "$TMUX_BIN", "eval"}, base) &&
					commandPosition(words[wrapper:], index-wrapper+1) {
					continue
				}
				safe := tmuxCleared(words[:index], cleared)
				args := words[index+1:]
				if contains([]string{"tmux", "$MUX", "$mux", "$TMUX_BIN"}, base) && active &&
					tmuxKillServerWithoutSocket(args) {
					return true
				}
				switch {
				case execShells[base]:
					for _, key := range inputs {
						stdinEnv[key] = [2]bool{active, safe}
					}
					broke := false
					for i := 0; i < len(args)-1; i++ {
						option := args[i]
						if option == "--command" || shellCOptRe.MatchString(option) {
							outer := inherited
							for m := range mentions {
								if m != index+i+2 {
									outer = true
								}
							}
							if inspectTmux(args[i+1], depth+1, outer, safe, nil) {
								return true
							}
							broke = true
							break
						}
					}
					if !broke && active && !safe && len(inputs) == 0 {
						return true
					}
				case base == "eval":
					var state *tmuxState
					var statePtr **tmuxState
					if !local && index == 0 {
						statePtr = &state
					}
					if len(args) > 0 && args[0] == "--" {
						args = args[1:]
					}
					if inspectTmux(strings.Join(args, " "), depth+1, active, safe, statePtr) {
						return true
					}
					if statePtr != nil {
						active, cleared, pending = state.active, state.cleared, state.pending
					}
				case active && !safe && tmuxMutatesDefault(args):
					return true
				case active && !safe:
					_, ok := tmuxDefaultCommand(args)
					if (base != "tmux" && !strings.Contains(base, "$")) || ok {
						return true
					}
				}
				found = true
				break
			}
			if !found && active && !tmuxCleared(words, cleared) {
				return true
			}
		}
		if separator == "(" || separator == "{" {
			scoped := separator == "(" || equalStrings(pySlice(tokens, end-2, end), []string{"(", ")"}) ||
				(len(words) > 0 && words[0] == "function")
			if scoped {
				stack = append(stack, scope{true, active, cleared})
			} else {
				stack = append(stack, scope{})
			}
		} else if (separator == ")" || separator == "}") && len(stack) > 0 {
			sc := stack[len(stack)-1]
			stack = stack[:len(stack)-1]
			if sc.set {
				if pending && !cleared {
					return true
				}
				active, cleared = sc.active, sc.cleared
				pending = false
			}
		}
	}
	if evalState != nil {
		*evalState = &tmuxState{active, cleared, pending}
	} else if pending && !cleared {
		return true
	}
	for i, program := range programs {
		env, ok := stdinEnv[i]
		if !ok {
			env = [2]bool{active, cleared}
		}
		if inspectTmux(program, depth+1, env[0], env[1], nil) {
			return true
		}
	}
	return false
}

func inspectPkill(source string, depth int, inherited []string) bool {
	if depth > maxDepth {
		raiseValue("shell nesting exceeds classifier depth")
	}
	split := withoutHeredocData(source, false)
	tokens := tokenizeExec(split.shell)
	var programAmbient []string
	if len(split.programs) > 0 {
		programAmbient = append(append([]string{}, tokens...), inherited...)
	}
	if len(split.data) > 0 {
		inherited = append(append([]string{}, inherited...), split.data...)
		for _, body := range commandSubstitutions(split.shell, false) {
			if inspectPkill(body, depth+1, inherited) {
				return true
			}
		}
	}
	for index, token := range tokens {
		base := basename(token)
		switch {
		case execShells[base] && commandPosition(tokens, index):
			end := segmentEnd(tokens, index)
			for cursor := index + 1; cursor+1 < end; cursor++ {
				option := tokens[cursor]
				if (strings.HasPrefix(option, "-") && !strings.HasPrefix(option, "--") &&
					strings.Contains(option[1:], "c")) || option == "--command" {
					bodyIndex := cursor + 1
					var ambient []string
					for ti, v := range tokens {
						if ti != bodyIndex {
							ambient = append(ambient, v)
						}
					}
					ambient = append(ambient, inherited...)
					if inspectPkill(tokens[bodyIndex], depth+1, ambient) {
						return true
					}
					break
				}
			}
		case base == "eval" && commandPosition(tokens, index):
			end := segmentEnd(tokens, index)
			if index+1 < end {
				var ambient []string
				for ti, v := range tokens {
					if ti < index+1 || ti >= end {
						ambient = append(ambient, v)
					}
				}
				ambient = append(ambient, inherited...)
				if inspectPkill(strings.Join(tokens[index+1:end], " "), depth+1, ambient) {
					return true
				}
			}
		case base == "ssh" && commandPosition(tokens, index):
			if remote, ok := sshRemoteBody(tokens, index); ok && remote != "" && inspectPkill(remote, depth+1, nil) {
				return true
			}
		}
	}
	for index, token := range tokens {
		if !killers[basename(token)] || !commandPosition(tokens, index) {
			continue
		}
		patternIndex, pattern, ok := fullPattern(tokens, index)
		if !ok || pattern == "" {
			continue
		}
		for otherIndex, other := range tokens {
			if otherIndex != patternIndex && strings.Contains(other, pattern) {
				return true
			}
		}
		for _, other := range inherited {
			if strings.Contains(other, pattern) {
				return true
			}
		}
	}
	return programInputs(split.programs, func(p string) bool { return inspectPkill(p, depth+1, programAmbient) })
}

// execRisk is the scanner's exit status for SHELL_CMD (argv) and CMD (fd 3).
// On code 11, cause is the scanner's own ValueError/IndexError text when it
// is a fixed sentence. Callers must not put the command into the refusal.
func execRisk(shellCmd, cmd, deobf string, checkStdin bool, at func(string)) (code int, cause string) {
	if !(checkStdin || strings.Contains(deobf, "pkill") || strings.Contains(deobf, "pgrep") ||
		strings.Contains(deobf, "systemctl") || strings.Contains(cmd, "TMUX_TMPDIR") ||
		strings.Contains(cmd, "<<")) {
		return 0, ""
	}
	if !pythonArgsFit(shellCmd) {
		return 126, "" // execve E2BIG
	}
	at("execution-output classification") // a failure is recovered below as an unexpected exit
	defer func() {
		if p := recover(); p != nil {
			if e, ok := p.(pyError); ok {
				code = 11
				cause = e.msg
				return
			}
			code = 1 // an uncaught exception: python3 exits 1
		}
	}()
	literal := strings.NewReplacer("'", "", `"`, "", `\`, "").Replace(shellCmd)
	if strings.Contains(literal, "systemctl") && inspectSystemctl(shellCmd, 0) {
		return 12, ""
	}
	if strings.Contains(cmd, "TMUX_TMPDIR") && inspectTmux(cmd, 0, false, false, nil) {
		return 13, ""
	}
	if checkStdin && startsStdinShell(cmd, 0) {
		return 14, ""
	}
	if inspectPkill(shellCmd, 0, nil) {
		return 10, ""
	}
	return 0, ""
}
