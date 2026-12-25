// Package guard is the decision of plugins/harness-core/hooks/bash_command_guard.sh
// (stage 7a prototype): the same inputs give the same allow, deny or refusal,
// with the same reason text, as today's script with its four Python scanners.
package guard

import (
	"errors"
	"os"
	"regexp"
	"strings"
	"unicode/utf8"
)

// Kind is the hook's answer.
type Kind int

const (
	Allow  Kind = iota
	Deny        // JSON deny on stdout, exit 0
	Refuse      // refuse_tool: stderr and exit 2 (agy: JSON deny, exit 0)
)

func (k Kind) String() string {
	return [...]string{"allow", "deny", "refuse"}[k]
}

// Result is one decision. Stdout/Stderr/Exit are what the hook prints.
type Result struct {
	Kind   Kind
	Files  FileChecks
	Reason string
	IDs    []string // rule and scanner path IDs that decided (and allow paths taken)
	Stdout string
	Stderr string
	Exit   int
}

// FileChecks reports probes, including missing targets in an empty replay tree.
type FileChecks struct {
	Body, Symlink, Sops, AgyCwd bool
}

// stepError is a failure inside a named step: guard_scan_failed "<step>".
type stepError struct{ step string }

func (e stepError) Error() string { return e.step }

func failStep(step string) { panic(stepError{step}) }

// oneLinePrintable is bash's `[[ $CMD =~ ^([^[:cntrl:]]|$'\t')*$ ]]` (#487)
// in C.UTF-8: glibc's cntrl is U+0001-001F, U+007F-009F, U+2028, U+2029, and
// an invalid UTF-8 byte matches no bracket (harness/probe_cntrl.sh).
func oneLinePrintable(s string) bool {
	if !utf8.ValidString(s) {
		return false
	}
	for _, r := range s {
		if r < 0x20 && r != '\t' || r >= 0x7f && r <= 0x9f || r == 0x2028 || r == 0x2029 {
			return false
		}
	}
	return true
}

// findWordsAreMetadata is the #491 find check: split the raw command into
// bash words (plain runs, '...' and "..." without $ or \); anything else, an
// unquoted # starting a word, an empty word, or an option that is not a
// metadata predicate cancels the allow. A predicate's value is data.
func findWordsAreMetadata(cmd string) bool {
	ok := true
	var words []string
	word, in, rest := "", false, cmd
	for rest != "" {
		var m []string
		if m = segSpace.FindStringSubmatch(rest); m != nil {
			if in {
				words = append(words, word)
			}
			word, in = "", false
		} else if m = segPlain.FindStringSubmatch(rest); m != nil {
			if !in && strings.HasPrefix(m[0], "#") {
				ok = false
				break
			}
			word, in = word+m[0], true
		} else if m = segSingle.FindStringSubmatch(rest); m != nil {
			word, in = word+m[1], true
		} else if m = segDouble.FindStringSubmatch(rest); m != nil {
			word, in = word+m[1], true
		} else {
			ok = false
			break
		}
		rest = rest[len(m[0]):]
	}
	if in {
		words = append(words, word)
	}
	value := false
	for _, w := range words {
		if value {
			value = false
			continue
		}
		if w == "" {
			ok = false
		}
		switch w {
		case "-name", "-iname", "-path", "-ipath", "-type", "-maxdepth", "-mindepth", "-newer",
			"-mtime", "-mmin", "-size", "-perm", "-user", "-group":
			value = true
		case "-print", "-print0", "-ls", "-empty", "-prune", "-depth", "-xdev", "-mount", "-follow",
			"-not", "-o", "-a", "-or", "-and", "-H", "-L", "-P":
		default:
			// bash `-[0-9]*` is allowed; any other `-*` cancels.
			if strings.HasPrefix(w, "-") && !(len(w) > 1 && w[1] >= '0' && w[1] <= '9') {
				ok = false
			}
		}
	}
	return ok
}

// stepIDs names the fail-closed steps the gate inputs reach on purpose.
var stepIDs = map[string]string{
	"body-file path scan":                 IDBodyFileScan,
	"symlink target scan":                 IDSymlinkScan,
	"sops exec-env target classification": IDSopsScan,
	"working directory":                   IDCwd,
	"execution-output classification":     IDExecFail,
	"body-file read":                      IDBodyFileRead,
	"message scrub":                       IDScrub,
	"de-obfuscation pass":                 IDDeobf,
	"pattern match":                       IDMatch,
	"symlink target classification":       IDSymlinkClass,
	"credential value scan":               IDValueScan,
}

// Messages of today's guard, byte for byte.
const (
	msgStdinShell = "Codex does not run PreToolUse on write_stdin. Pass a command with -c or run a script file."
	msgAgyStdin   = "The shell guards do not check manage_task input. Pass a command with -c or run a script file."
	msgTmux       = "$TMUX overrides TMUX_TMPDIR and can target the operator pane. Use tmux -S <private-socket> …"
	// The script passes "\n" inside double quotes: a literal backslash and n.
	msgSystemctl  = `- 稼働確認は systemctl is-active <unit> / systemctl --user is-active <unit> を使おう。\n- ログ確認は journalctl -u <unit> を使おう。\n次これで行こう。`
	msgPkill      = `- pkill/pgrep -f の literal pattern が同じ実行 command に再出現する。myscrip[t].py の bracket 形か PID file を使おう。\n次これで行こう。`
	msgSopsNest   = `- nested/complex value を含む SOPS file は sops exec-env で処理せず、sops edit で flat mapping に再構成しよう。\n次これで行こう。`
	msgSopsUnsafe = `- sops exec-env の対象 file を安全に検査できない。absolute literal path の flat mapping にするか、sops edit で構造を確認・再構成しよう。\n次これで行こう。`
	msgValueLeak  = `credential 値の形をした文字列が command 引数か本文ファイルに入っている。本文は伏字 (<REDACTED>) にし、値は sops exec-env で env 経由に`
	msgSymlink    = `symlink の先が credential file。リンク経由でも中身は読まない。key 名だけ要るなら件数か key 名一覧で確認`
	msgClose      = "\n次これで行こう。"
)

// heredocParseRefusal names a fixed heredoc-scanner sentence. Unknown text,
// including a shlex error that the shell and Go word differently, stays unnamed.
func heredocParseRefusal(cause string) (string, bool) {
	switch cause {
	case "ambiguous heredoc continuation",
		"missing heredoc body",
		"unsupported heredoc delimiter",
		"unterminated heredoc",
		"unterminated heredoc backtick",
		"unterminated heredoc or subshell",
		"unterminated heredoc substitution":
		return "heredoc could not be parsed (" + cause + "); refused, write the text with a file tool or use a different delimiter", true
	default:
		return "", false
	}
}

var (
	scrubDouble = regexp.MustCompile(`(--?(?:m|message|b|body|title))[\t\n\v\f\r ]+"(?:[^"\\]|\\.)*"`)
	scrubSingle = regexp.MustCompile(`(--?(?:m|message|b|body|title))[\t\n\v\f\r ]+'(?:[^'\\]|\\.)*'`)
	// #490: a body the shell would run something in ($(, backtick, ${ cmd;}) is kept.
	scrubRuns   = regexp.MustCompile("\\$\\(|`|\\$\\{[ \t\n|]")
	scrubEscape = regexp.MustCompile(`\\.`)

	deobfCmds = []sedCmd{
		{ereRegex(`\$\{IFS\}`), " "},
		{ereRegex(`\$IFS([^A-Za-z0-9_]|$)`), " ${1}"},
		{ereRegex(`\\0?56`), "."},
		{ereRegex(`\\x2[eE]`), "."},
		{ereRegex(`\$\{[A-Za-z_][A-Za-z0-9_]*:?[-=+]([^}]*)\}`), "${1}"},
		{ereRegex(`\$\{[A-Za-z_][A-Za-z0-9_]*\}`), ""},
		{ereRegex(`\$'`), ""},
		{ereRegex(`\$"`), ""},
		{ereRegex(`['"]`), ""},
	}

	metaVerb  = ereRegex(`^[[:space:]]*(env[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*[[:space:]]+)*(test|\[|ls|find|stat|echo|printf|git[[:space:]]+status)([[:space:]]|$)`)
	metaChain = ereRegex("[|;&`]|\\$\\(|-exec")
	// #491 checks on the raw command (one valid UTF-8 line by then): bash [[ =~ ]]
	// and guard_match; plain RE2 suffices, only whether a match exists counts.
	metaGroup      = regexp.MustCompile(`[(){}]`)
	metaQuotedOnly = regexp.MustCompile(`^([^'"\\$(){}]|'[^']*'|"[^"\\$]*")*$`)
	metaLead       = `^[ \t]*(env[ \t]+)?([A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_./:,@%+-]*[ \t]+)*`
	metaRawVerb    = regexp.MustCompile(metaLead + `(test|\[|ls|find|stat|echo|printf|git[ \t]+status)([ \t]|$)`)
	metaFind       = regexp.MustCompile(metaLead + `find([ \t]|$)`)
	segSpace       = regexp.MustCompile(`^[ \t]+`)
	segPlain       = regexp.MustCompile(`^[^ \t'"\\$<>*?\[]+`)
	segSingle      = regexp.MustCompile(`^'([^']*)'`)
	segDouble      = regexp.MustCompile(`^"([^"\\$]*)"`)
	tmplName       = ereRegex(`\.env\.(example|sample|template|dist|test|local-example)([[:space:]/")><;|&']|$)`)
	tmplStrip      = []sedCmd{{tmplName, "ENVTMPL${2}"}}
	credBase       = ereRegex(`(^|[[:space:]/"(=;|&<'])(\.env(\.[A-Za-z0-9_-]+)*|credentials\.[A-Za-z0-9_-]+)([[:space:]/")><;|&']|$)`)
)

// Decide runs the whole guard on one hook input. dir is the process working
// directory used for relative paths; agy payloads may move it (parse_tool_cwd).
// Internal errors become refusals: every failure path denies.
func Decide(raw []byte, env Env) (res Result) {
	var files FileChecks
	defer func() { res.Files = files }()
	at := env.Faults.at
	if wd, err := os.Getwd(); err == nil {
		defer os.Chdir(wd) // an agy Cwd must not outlive this decision
	}
	if len(raw) > InputLimit+1 {
		raw = raw[:InputLimit+1] // head -c $((limit + 1))
	}
	text := hookInput(raw)
	obj, parseErr := parsePayload(text)
	agy := isAgy(env, text, obj)
	refuse := func(msg string, ids ...string) Result {
		r := Result{Kind: Refuse, Reason: msg, IDs: ids}
		if agy {
			r.Stdout = denyJSON(msg, true, env)
		} else {
			r.Stderr, r.Exit = msg+"\n", 2
		}
		return r
	}
	var ids []string // rules matched before a failing step stay reported
	defer func() {
		if p := recover(); p != nil {
			var se stepError
			if e, ok := p.(stepError); ok {
				se = e
			} else {
				se = stepError{"internal step"}
			}
			id, ok := stepIDs[se.step]
			if !ok {
				id = IDInternal
			}
			res = refuse("bash command guard "+se.step+" failed; refusing tool execution", append(ids, id)...)
		}
	}()

	at("input") // dirname, head, wc, jq: before any answer
	if env.Faults["jq"] == "fail" {
		const msg = "bash command guard input validation failed; refusing tool execution"
		if env.AgyConversationID != "" { // is_agy_hook's payload check needs jq too
			return Result{Kind: Refuse, Reason: msg, IDs: []string{IDSerialize}, Stdout: staticAgyDeny + "\n"}
		}
		return Result{Kind: Refuse, Reason: msg, IDs: []string{IDInputInvalid}, Stderr: msg + "\n", Exit: 2}
	}
	if len(text) > InputLimit {
		return refuse("bash command guard input exceeds size limit; refusing tool execution", IDInputSize)
	}
	if parseErr != nil {
		return refuse("bash command guard input validation failed; refusing tool execution", IDInputInvalid)
	}
	cmd, err := commandStrict(obj)
	if err != nil || (cmd == "" && agy) {
		return refuse("bash command guard command parsing failed; refusing tool execution", IDCommandParse)
	}
	if cmd == "" {
		return Result{Kind: Allow}
	}

	at("message scrub")
	scrubbed := strings.TrimRight(scrubBodies(scrubSingle, scrubBodies(scrubDouble, cmd+"\n")), "\n")
	at("de-obfuscation pass")
	deobf := sedRun(scrubbed, deobfCmds)
	shellCmd := scrubbed
	if strings.Contains(cmd, "<<") {
		shellCmd = cmd
	}
	deny := func(msg, id string) Result {
		return Result{Kind: Deny, Reason: msg, IDs: []string{id}, Stdout: denyJSON(msg, agy, env)}
	}

	_, turn := obj["turn_id"]
	codex := turn && obj["tool_name"] == "Bash"
	call, _ := obj["toolCall"].(map[string]any)
	checkStdin := (codex || call["name"] == "run_command") && (strings.Contains(deobf, "sh") ||
		strings.Contains(cmd, "SHELL") || strings.Contains(cmd, "$0") || strings.Contains(cmd, "${0}"))
	switch risk, cause := execRisk(shellCmd, cmd, deobf, checkStdin, at); risk {
	case 0:
	case 14:
		if agy {
			return deny(msgAgyStdin, IDExecStdin)
		}
		return deny(msgStdinShell, IDExecStdin)
	case 13:
		return deny(msgTmux, IDExecTmux)
	case 12:
		return deny(msgSystemctl, IDExecSystemctl)
	case 10:
		return deny(msgPkill, IDExecPkill)
	default:
		if msg, ok := heredocParseRefusal(cause); ok {
			return refuse(msg, IDExecFail)
		}
		return refuse("bash command guard execution-output classification failed; refusing tool execution", IDExecFail)
	}

	switch sopsClass(shellCmd, cmd, deobf, at, &files.Sops) {
	case 0:
	case 10:
		return deny(msgSopsNest, IDSopsNested)
	case 11:
		return deny(msgSopsUnsafe, IDSopsUnsafe)
	default:
		failStep("sops exec-env target classification")
	}

	at("pattern match")
	metaAllow := grepMatch(deobf, metaVerb) && !grepMatch(deobf, metaChain) &&
		!grepMatch(cmd, metaChain) && oneLinePrintable(cmd) &&
		(!metaGroup.MatchString(cmd) || metaQuotedOnly.MatchString(cmd)) &&
		grepMatch(cmd, metaRawVerb)
	if metaAllow && grepMatch(cmd, metaFind) {
		metaAllow = findWordsAreMetadata(cmd)
	}
	templateAllow := grepMatch(deobf, tmplName) && !grepMatch(sedRun(deobf, tmplStrip), credBase)
	var msgs strings.Builder
	for _, r := range guardRules {
		if !grepMatch(scrubbed, r.re) && !grepMatch(deobf, r.re) {
			continue
		}
		at("log") // hook_log's date
		if metaAllow && r.has("meta") {
			ids = append(ids, IDMetaAllow+":"+r.ID)
			continue
		}
		if templateAllow && r.has("tmpl") {
			ids = append(ids, IDTemplateAllow+":"+r.ID)
			continue
		}
		ids = append(ids, r.ID)
		msgs.WriteString("- " + r.Reason + `\n`)
	}

	// Credential values: raw command plus body/upload files (#361).
	if agy {
		files.AgyCwd = true
		if err := agyChdir(text); err != nil {
			failStep("working directory")
		}
	}
	if !pythonArgsFit(cmd) {
		failStep("body-file path scan") // execve E2BIG
	}
	at("body-file path scan")
	paths, err := bodyFilePaths(cmd)
	files.Body = len(paths) > 0
	if err != nil {
		failStep("body-file path scan")
	}
	rawScan := cmd
	fromFiles := false
	for _, p := range strings.Split(strings.Join(paths, "\n"), "\n") {
		if strings.HasPrefix(p, "~") {
			p = env.Home + p[1:]
		}
		if st, err := os.Stat(p); err == nil && st.Mode().IsRegular() {
			at("body-file read") // [ -f ] passed: grep -Iq runs
		}
		body, ok, err := readBodyFile(p)
		if err != nil {
			return refuse("bash command guard body-file read failed; refusing tool execution", IDBodyFileRead)
		}
		if ok {
			rawScan += "\n" + body
			fromFiles = true
		}
	}
	at("credential value scan")
	leak := false
	for _, hit := range grepOnly(rawScan, valueRegex) {
		if !allowlistRe.MatchString(hit) {
			leak = true
		}
	}
	if leak {
		at("log")
		id := IDValueLeak
		if fromFiles && !commandLeaks(cmd) {
			id = IDValueBodyFile
		}
		ids = append(ids, id)
		msgs.WriteString("- " + msgValueLeak + `\n`)
	}

	if !pythonArgsFit(cmd) {
		failStep("symlink target scan") // execve E2BIG
	}
	at("symlink target scan")
	targets, err := symlinkTargets(cmd, &files.Symlink)
	if err != nil {
		failStep("symlink target scan")
	}
	for _, t := range targets {
		if t == "" {
			continue
		}
		if metaAllow {
			break
		}
		at("symlink target classification")
		if classifyCredentialPath(t) == 0 {
			at("log")
			ids = append(ids, IDSymlink)
			msgs.WriteString("- " + msgSymlink + `\n`)
			break
		}
	}

	if msgs.Len() == 0 {
		return Result{Kind: Allow, IDs: ids}
	}
	msg := strings.TrimRight(percentB(msgs.String()+msgClose), "\n")
	r := Result{Kind: Deny, Reason: msg, IDs: ids, Stdout: denyJSON(msg, agy, env)}
	return r
}

func commandLeaks(cmd string) bool {
	for _, hit := range grepOnly(cmd, valueRegex) {
		if !allowlistRe.MatchString(hit) {
			return true
		}
	}
	return false
}

// agyChdir is lib.sh parse_tool_cwd followed by cd -- "$CWD".
func agyChdir(text string) error {
	obj, err := parsePayload(text)
	if err != nil {
		return err
	}
	base, err := jqPath(obj, "cwd")
	if err != nil {
		return err
	}
	dir, err := jqPath(obj, "toolCall", "args", "Cwd")
	if err != nil {
		return err
	}
	alt := func(v any) (any, error) { // jq `// ""`
		if v == nil || v == false {
			return "", nil
		}
		return v, nil
	}
	b, _ := alt(base)
	d, _ := alt(dir)
	bs, bok := b.(string)
	ds, dok := d.(string)
	var cwd string
	switch {
	case dok && ds == "":
		if !bok {
			return errors.New("non-string cwd")
		}
		cwd = bs
	case !dok:
		return errors.New("non-string Cwd")
	case strings.HasPrefix(ds, "/") || (bok && bs == ""):
		cwd = ds
	default:
		if !bok {
			return errors.New("non-string cwd")
		}
		cwd = bs + "/" + ds
	}
	if cwd == "" {
		return nil
	}
	return os.Chdir(cwd)
}

// percentB is bash printf '%b' (echo -e escapes); \c stops the output.
func percentB(s string) string {
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] != '\\' || i+1 >= len(s) {
			b.WriteByte(s[i])
			continue
		}
		i++
		switch c := s[i]; c {
		case 'a':
			b.WriteByte(7)
		case 'b':
			b.WriteByte(8)
		case 'e', 'E':
			b.WriteByte(27)
		case 'f':
			b.WriteByte(12)
		case 'n':
			b.WriteByte('\n')
		case 'r':
			b.WriteByte('\r')
		case 't':
			b.WriteByte('\t')
		case 'v':
			b.WriteByte(11)
		case '\\':
			b.WriteByte('\\')
		case 'c':
			return b.String()
		case '0':
			v, j := 0, i+1
			for ; j < len(s) && j < i+4 && s[j] >= '0' && s[j] <= '7'; j++ {
				v = v*8 + int(s[j]-'0')
			}
			b.WriteByte(byte(v))
			i = j - 1
		default:
			// \x, \u and \U do not occur in the guard's reasons; keep them literal
			// like every other unknown escape (TestReasonsHaveNoHexEscapes).
			b.WriteByte('\\')
			b.WriteByte(c)
		}
	}
	return b.String()
}

// matchInsideQuotes reports whether byte pos is inside a single or double quote.
// #819: a -m that itself sits in quotes is not a message flag.
func matchInsideQuotes(s string, pos int) bool {
	quote := byte(0)
	for i := 0; i < pos && i < len(s); {
		c := s[i]
		if quote != '\'' && c == '\\' {
			i += 2
			continue
		}
		if (c == '\'' || c == '"') && (quote == 0 || quote == c) {
			if quote == c {
				quote = 0
			} else {
				quote = c
			}
		}
		i++
	}
	return quote != 0
}

// scrubBodies is the guard's perl `s/(opt)\s+(body)/runs($2) ? $& : "$1 _MSG_REDACTED_"/ge`.
func scrubBodies(re *regexp.Regexp, s string) string {
	spans := re.FindAllStringIndex(s, -1)
	if len(spans) == 0 {
		return s
	}
	var b strings.Builder
	last := 0
	for _, sp := range spans {
		b.WriteString(s[last:sp[0]])
		m := s[sp[0]:sp[1]]
		if matchInsideQuotes(s, sp[0]) || scrubRuns.MatchString(scrubEscape.ReplaceAllString(m, "")) {
			b.WriteString(m)
		} else {
			b.WriteString(re.ReplaceAllString(m, "${1} _MSG_REDACTED_"))
		}
		last = sp[1]
	}
	b.WriteString(s[last:])
	return b.String()
}
