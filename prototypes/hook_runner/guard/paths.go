package guard

import (
	"bytes"
	"io"
	"os"
	"os/user"
	"regexp"
	"sort"
	"strings"
	"syscall"
	"unicode/utf8"
)

// Ports of the guard's third and fourth embedded scanners (body_file_paths,
// #361, and credential_symlink_targets, #363) and of
// credential_file_read_guard.sh --classify-path.

var (
	bodyOps         = setOf(";", "&", "&&", "|", "||", "\n", ";;", "|&")
	bodyValueOpts   = setOf("-m", "--message", "-e", "--regexp", "-t", "--title", "-b", "--body")
	uploadFileOpts  = []string{"-T", "--upload-file", "--post-file", "--body-file"}
	leadAssignRe    = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*=`)
	formFileRe      = regexp.MustCompile(`^[^=]*=[@<]([^;]+)`)
	urlencodeFileRe = regexp.MustCompile(`^[^=@]*@([^\n]+)\n?$`) // re `^[^=@]*@(.+)$`
	redirectPrefix  = regexp.MustCompile(`^[0-9]*[<>]+&?`)
	// re NAME with every `$` rewritten as `\n?$` (Python's `$` also matches
	// before a final newline; RE2's does not).
	credentialName = regexp.MustCompile(`(^|/)(\.env(\.|\n?$)|credentials\.|rclone\.conf\n?$|\.netrc\n?$)|\.aws/credentials\n?$|\.cloudflared/[^/]*\.json\n?$|\.(pem|key|p12|pfx)\n?$`)
)

func onlyChars(s, set string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if !strings.ContainsRune(set, r) {
			return false
		}
	}
	return true
}

// pathSourcesFor is `sources = [cmd]` or path_sources(cmd) when it holds "<<".
func pathSourcesFor(cmd string) []string {
	if strings.Contains(cmd, "<<") {
		return pathSources(cmd)
	}
	return []string{cmd}
}

// bodyFilePaths returns the printed paths; err means the scanner crashed.
func bodyFilePaths(cmd string) (paths []string, err error) {
	defer func() {
		if p := recover(); p != nil {
			if _, ok := p.(pyError); ok {
				err = errScannerCrash // uncaught ValueError from path_sources
				return
			}
			panic(p)
		}
	}()
	var all []string
	for _, source := range pathSourcesFor(cmd) {
		if source == "" {
			continue
		}
		toks, lexErr := shlexSplit(source, ";&|\n<>", " \t\r")
		if lexErr != nil {
			toks = pySplit(source)
		}
		all = append(all, toks...)
		all = append(all, "\n")
	}
	var segments [][]string
	var cur []string
	for _, t := range all {
		if bodyOps[t] || onlyChars(t, ";&|\n") {
			segments = append(segments, cur)
			cur = nil
		} else {
			cur = append(cur, t)
		}
	}
	segments = append(segments, cur)
	emit := func(p string) { paths = append(paths, p) }
	for _, toks := range segments {
		words := append([]string{}, toks...)
		for len(words) > 0 && leadAssignRe.MatchString(words[0]) {
			words = words[1:]
		}
		if len(words) == 0 {
			continue
		}
		head := basename(words[0])
		sub := ""
		if len(words) > 1 {
			sub = words[1]
		}
		msgFile := (head == "git" && contains([]string{"commit", "tag", "notes"}, sub)) || head == "gh"
		upload := contains([]string{"curl", "wget", "http", "https"}, head) || (head == "gh" && sub == "api")
		for i, w := range words {
			if w == "--" {
				words = words[:i]
				break
			}
		}
		flags := []string{"--body-file", "--notes-file"}
		if msgFile {
			flags = []string{"--body-file", "--notes-file", "-F", "--file"}
		}
		for i, t := range words {
			nxt, prev := "", ""
			if i+1 < len(words) {
				nxt = words[i+1]
			}
			if i > 0 {
				prev = words[i-1]
			}
			if bodyValueOpts[prev] {
				continue
			}
			for _, flag := range flags {
				if t == flag && nxt != "" {
					emit(nxt)
				} else if strings.HasPrefix(t, flag+"=") {
					_, v, _ := strings.Cut(t, "=")
					emit(v)
				}
			}
			if (msgFile || upload) && t == "<" && nxt != "" {
				emit(nxt)
			}
			if !upload {
				continue
			}
			switch {
			case head != "gh" && strings.HasPrefix(t, "@") && prev != "--data-raw" && prev != "--form-string":
				emit(t[1:])
			case head == "gh" && (prev == "-F" || prev == "--field") && strings.Contains(t, "=@"):
				_, v, _ := strings.Cut(t, "=@")
				emit(v)
			case head != "gh" && (prev == "-F" || prev == "--form"):
				if m := formFileRe.FindStringSubmatch(t); m != nil {
					emit(m[1])
				}
			case prev == "--data-urlencode":
				if m := urlencodeFileRe.FindStringSubmatch(t); m != nil {
					emit(m[1])
				}
			}
			if contains(uploadFileOpts, prev) && (prev != "-T" || head == "curl") {
				emit(t)
			}
			for _, opt := range uploadFileOpts {
				if strings.HasPrefix(opt, "--") && strings.HasPrefix(t, opt+"=") {
					_, v, _ := strings.Cut(t, "=")
					emit(v)
				}
			}
		}
	}
	return paths, nil
}

type scannerError string

func (e scannerError) Error() string { return string(e) }

const errScannerCrash = scannerError("scanner raised an uncaught exception")

// readBodyFile is the guard's per-path loop body: [ -f ], grep -Iq ., head -c 1 MiB.
// ok=false skips the path; err refuses.
func readBodyFile(path string) (string, bool, error) {
	st, err := os.Stat(path)
	if err != nil || !st.Mode().IsRegular() {
		return "", false, nil
	}
	f, err := os.Open(path)
	if err != nil {
		return "", false, err // grep exits 2
	}
	defer f.Close()
	text, err := grepTextHasLine(f)
	if err != nil {
		return "", false, err
	}
	if !text {
		return "", false, nil
	}
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		return "", false, err
	}
	body, err := io.ReadAll(io.LimitReader(f, 1048576))
	if err != nil {
		return "", false, err
	}
	out := strings.TrimRight(string(bytes.ReplaceAll(body, []byte{0}, nil)), "\n")
	if out == "" {
		return "", false, scannerError("empty body")
	}
	return out, true, nil
}

// grepBuffer is GNU grep 3.11's first read size: a NUL before this offset
// makes `grep -Iq .` treat the file as binary (probed, harness/probe_grep_binary2.sh).
const grepBuffer = 98304

// grepTextHasLine is `grep -Iq . FILE` exiting 0. grep reads buffer by
// buffer; a buffer holding a NUL ends the search as binary, otherwise the
// first line with one valid character matches. An invalid UTF-8 byte is not
// binary under -q, but "." does not match it.
// shortcut: later buffers are modelled as fixed 96 KiB windows; grep keeps a
// partial last line between reads, so a NUL right at a later boundary may be
// judged in the neighbouring buffer. Upgrade if body files with NULs past
// 96 KiB ever matter.
func grepTextHasLine(r io.Reader) (bool, error) {
	buf := make([]byte, grepBuffer)
	var carry []byte
	for {
		n, err := io.ReadFull(r, buf)
		chunk := buf[:n]
		if bytes.IndexByte(chunk, 0) >= 0 {
			return false, nil
		}
		data := append(carry, chunk...)
		carry = nil
		for i := 0; i < len(data); {
			c, size := utf8.DecodeRune(data[i:])
			invalid := c == utf8.RuneError && size <= 1
			if !invalid && c != '\n' {
				return true, nil
			}
			if invalid && !utf8.FullRune(data[i:]) && err == nil {
				carry = append([]byte{}, data[i:]...) // a rune cut by the read
				break
			}
			i += size
		}
		if err == io.EOF || err == io.ErrUnexpectedEOF {
			return false, nil
		}
		if err != nil {
			return false, err
		}
	}
}

// #490: the shell runs $( `...` ${ cmd;} even inside quotes, where the lexer
// keeps one token (or splits it at an inner quote).
var (
	substRuns     = regexp.MustCompile("\\$\\(|`|\\$\\{[ \t\n|]")
	substDQEscape = regexp.MustCompile(`\\([\\"$` + "`" + `])`)
	substBlind    = regexp.MustCompile("\\$\\(|\\$\\{[ \t\n|]|[ \t\n\r\f\v;&|<>()`'\"]+")
)

// substBodies is where the shell may run something, guessed fail-closed: for
// every $( the text up to its paren-counted ) and up to the end; for every
// ${<blank or |> the text up to the end; with any backtick, every segment
// between backticks (\` unescaped first, and again with \\ \" \$ \` unescaped
// as bash does inside double quotes).
func substBodies(source string) []string {
	var out []string
	for _, m := range substRuns.FindAllStringIndex(source, -1) {
		op := source[m[0]:m[1]]
		if op == "`" {
			continue
		}
		out = append(out, source[m[1]:])
		if op == "$(" {
			depth, j := 1, m[1]
			for j < len(source) && depth > 0 {
				switch source[j] {
				case '(':
					depth++
				case ')':
					depth--
				}
				j++
			}
			end := j
			if depth == 0 {
				end = j - 1
			}
			out = append(out, source[m[1]:end])
		}
	}
	if strings.Contains(source, "`") {
		out = append(out, strings.Split(strings.ReplaceAll(source, "\\`", "`"), "`")...)
		out = append(out, strings.Split(substDQEscape.ReplaceAllString(source, "$1"), "`")...)
		// #823: each nested backtick level adds another round of those escapes.
		cur := source
		for i := 0; i < 8; i++ {
			nxt := substDQEscape.ReplaceAllString(cur, "$1")
			if nxt == cur {
				break
			}
			cur = nxt
			out = append(out, strings.Split(cur, "`")...)
		}
	}
	return out
}

// bodyWords is the words before a lexing error, then the plain split as well.
func bodyWords(body string) []string {
	t, err := shlexSplit(body, ";&|<>()\n", " \t\r\n")
	if err != nil {
		t = append(t, pyReSplitSpaceOps(body)...)
	}
	return t
}

// symlinkTargets returns the credential-named targets of symlinked tokens.
func symlinkTargets(cmd string, probed *bool) (targets []string, err error) {
	defer func() {
		if p := recover(); p != nil {
			if _, ok := p.(pyError); ok {
				err = errScannerCrash
				return
			}
			panic(p)
		}
	}()
	lexWords := func(source string) []string {
		t, lexErr := shlexSplit(source, ";&|<>()\n", " \t\r\n")
		if lexErr != nil {
			t = pyReSplitSpaceOps(source)
		}
		return t
	}
	var toks, blind []string
	for _, source := range pathSourcesFor(cmd) {
		if source == "" {
			continue
		}
		toks = append(toks, lexWords(source)...)
		toks = append(toks, "\n")
		// lex each substitution body on its own, and also check every word of the
		// source split ignoring quotes
		if substRuns.MatchString(source) {
			for _, body := range substBodies(source) {
				blind = append(blind, bodyWords(body)...)
			}
			blind = append(blind, substBlind.Split(source, -1)...)
		}
	}
	msgOpts := setOf("-m", "--message", "-t", "--title", "-b", "--body")
	seen := map[string]bool{}
	segHead, haveHead := "", false
	var words []string
	for i, tok := range toks {
		if onlyChars(tok, ";&|()<>\n") && strings.ContainsAny(tok, ";&|()\n") {
			haveHead = false
			continue
		}
		if !haveHead && !leadAssignRe.MatchString(tok) {
			segHead, haveHead = basename(tok), true
		}
		if haveHead && (segHead == "git" || segHead == "gh") && i > 0 && msgOpts[toks[i-1]] {
			continue
		}
		words = append(words, symlinkCandidates(tok)...)
	}
	for _, w := range blind {
		if w != "" {
			words = append(words, symlinkCandidates(w)...)
		}
	}
	for _, t := range words {
		*probed = true
		if _, err := os.Lstat(t); err == nil {
			r := pyRealpath(t)
			if r != pyAbspath(t) && credentialName.MatchString(r) {
				seen[r] = true
			}
		}
	}
	for r := range seen {
		targets = append(targets, r)
	}
	sort.Strings(targets)
	return targets, nil
}

// pyReSplitSpaceOps is re.split(r"[\s;&|<>()]+", source).
func pyReSplitSpaceOps(s string) []string {
	isSep := func(r rune) bool { return pyIsSpace(r) || strings.ContainsRune(";&|<>()", r) }
	var out []string
	rs := []rune(s)
	start := 0
	for i := 0; i < len(rs); {
		if isSep(rs[i]) {
			j := i
			for j < len(rs) && isSep(rs[j]) {
				j++
			}
			out = append(out, string(rs[start:i]))
			start, i = j, j
			continue
		}
		i++
	}
	return append(out, string(rs[start:]))
}

func symlinkCandidates(tok string) []string {
	tok = redirectPrefix.ReplaceAllString(tok, "")
	out := []string{tok}
	if strings.Contains(tok, "=") {
		_, v, _ := strings.Cut(tok, "=")
		out = append(out, v)
	}
	var res []string
	for _, c := range out {
		if c != "" {
			res = append(res, pyExpanduser(strings.TrimLeft(c, "@")))
		}
	}
	return res
}

// pyExpanduser is Python 3.12 posixpath.expanduser.
func pyExpanduser(p string) string {
	if !strings.HasPrefix(p, "~") {
		return p
	}
	i := strings.Index(p[1:], "/")
	if i < 0 {
		i = len(p)
	} else {
		i++
	}
	var home string
	if i == 1 {
		if h, ok := os.LookupEnv("HOME"); ok {
			home = h
		} else if u, err := user.Current(); err == nil {
			home = u.HomeDir
		} else {
			return p
		}
	} else {
		u, err := user.Lookup(p[1:i])
		if err != nil {
			return p
		}
		home = u.HomeDir
	}
	home = strings.TrimRight(home, "/")
	if r := home + p[i:]; r != "" {
		return r
	}
	return "/"
}

func pyJoin(a string, ps ...string) string {
	path := a
	for _, b := range ps {
		switch {
		case strings.HasPrefix(b, "/"):
			path = b
		case path == "" || strings.HasSuffix(path, "/"):
			path += b
		default:
			path += "/" + b
		}
	}
	return path
}

func pySplitPath(p string) (string, string) {
	i := strings.LastIndex(p, "/") + 1
	head, tail := p[:i], p[i:]
	if head != "" && head != strings.Repeat("/", len(head)) {
		head = strings.TrimRight(head, "/")
	}
	return head, tail
}

func pyNormpath(path string) string {
	if path == "" {
		return "."
	}
	initial := 0
	if strings.HasPrefix(path, "/") {
		initial = 1
		if strings.HasPrefix(path, "//") && !strings.HasPrefix(path, "///") {
			initial = 2
		}
	}
	var comps []string
	for _, c := range strings.Split(path, "/") {
		if c == "" || c == "." {
			continue
		}
		if c != ".." || (initial == 0 && len(comps) == 0) || (len(comps) > 0 && comps[len(comps)-1] == "..") {
			comps = append(comps, c)
		} else if len(comps) > 0 {
			comps = comps[:len(comps)-1]
		}
	}
	out := strings.Repeat("/", initial) + strings.Join(comps, "/")
	if out == "" {
		return "."
	}
	return out
}

func pyAbspath(p string) string {
	if !strings.HasPrefix(p, "/") {
		wd, err := syscall.Getwd()
		if err != nil {
			panic(err)
		}
		p = pyJoin(wd, p)
	}
	return pyNormpath(p)
}

// pyRealpath is Python 3.12 posixpath.realpath(strict=False).
func pyRealpath(filename string) string {
	path, _ := joinRealpath("", filename, map[string]*string{})
	return pyAbspath(path)
}

func joinRealpath(path, rest string, seen map[string]*string) (string, bool) {
	if strings.HasPrefix(rest, "/") {
		rest = rest[1:]
		path = "/"
	}
	for rest != "" {
		var name string
		name, rest, _ = strings.Cut(rest, "/")
		if name == "" || name == "." {
			continue
		}
		if name == ".." {
			if path != "" {
				path, name = pySplitPath(path)
				if name == ".." {
					path = pyJoin(path, "..", "..")
				}
			} else {
				path = ".."
			}
			continue
		}
		newpath := pyJoin(path, name)
		st, err := os.Lstat(newpath)
		if err != nil || st.Mode()&os.ModeSymlink == 0 {
			path = newpath
			continue
		}
		if p, ok := seen[newpath]; ok {
			if p != nil {
				path = *p
				continue
			}
			return pyJoin(newpath, rest), false
		}
		seen[newpath] = nil
		link, err := os.Readlink(newpath)
		if err != nil {
			panic(err) // os.readlink raises outside the try in Python too
		}
		var ok bool
		path, ok = joinRealpath(path, link, seen)
		if !ok {
			return pyJoin(path, rest), false
		}
		resolved := path
		seen[newpath] = &resolved
	}
	return path, true
}

// classifyCredentialPath is credential_file_read_guard.sh classify_credential_path:
// 0 credential, 10 not one, 11 template.
func classifyCredentialPath(p string) int {
	for _, s := range []string{".env.example", ".env.template", ".env.sample", ".env.dist", ".env.test", ".env.local-example"} {
		if strings.HasSuffix(p, s) {
			return 11
		}
	}
	switch {
	case p == ".env" || strings.HasSuffix(p, "/.env"),
		strings.HasPrefix(p, ".env.") || strings.Contains(p, "/.env."),
		strings.HasPrefix(p, "credentials.") || strings.Contains(p, "/credentials."),
		p == "rclone.conf" || strings.HasSuffix(p, "/rclone.conf") || strings.HasSuffix(p, ".config/rclone/rclone.conf"),
		p == ".aws/credentials" || strings.HasSuffix(p, "/.aws/credentials"),
		p == ".netrc" || strings.HasSuffix(p, "/.netrc"),
		strings.HasSuffix(p, ".json") && strings.Contains(p[:len(p)-5], "/.cloudflared/"),
		strings.HasSuffix(p, ".pem") || strings.HasSuffix(p, ".key") || strings.HasSuffix(p, ".p12") || strings.HasSuffix(p, ".pfx"):
		return 0
	}
	return 10
}
