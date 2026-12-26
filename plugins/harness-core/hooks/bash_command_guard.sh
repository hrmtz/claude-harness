#!/bin/bash
# PreToolUse Bash hook: redirect dangerous command patterns to safe alternatives.
#
# Design: HOOK_OUTPUT_DESIGN.md (silent on success, terse on failure,
# polarity retreat-counter — emit alternative action, not violation framing).
#
# 2026-04-27 dawn: credential leak #1-#13 連発 → input gate level で防衛
# 2026-04-29: B 系 patterns added from red team enumeration (#B1-B15)
# 2026-05-01 audit: prose rewritten per HOOK_OUTPUT_DESIGN — drop "blocked"
#                   wrapper, drop "Review CLAUDE.md..." trail, each pattern's
#                   reason now states the alternative action only.

# #386: the hook is killed at 5s and a killed hook lets the tool run. Run the
# guard as a child in its own process group under a bash-only watchdog: if it
# has not finished within 3s, kill the whole group and refuse (2s short of the
# hook kill, so a loaded machine still refuses in time). The per-step
# deadlines below (guard_timeout) stay as the finer bound.
# Timers call /bin/sleep by absolute path: a broken or hanging `sleep` on PATH
# must not disarm them. Out of scope: code running as the user that deliberately
# attacks the guard's processes or files (it can edit the hook or settings
# directly; a tool that kills the watchdog keeps running), and replacing /bin
# or the bash binary.
# The watcher gets its own process group too, so killing the hook (the outer
# group) cannot take the watcher down and leave a hung body running.
if [ "${BASH_COMMAND_GUARD_INNER:-}" != "$PPID" ]; then
    # The watchdog may outlive a broken guard, lib.sh or jq. agy requires
    # a successful JSON denial even on this path.
    if [ -n "${ANTIGRAVITY_CONVERSATION_ID:-}" ]; then
        agy_guard_exit() {
            if [ "$?" -ne 0 ]; then
                printf '%s\n' '{"decision":"deny","reason":"Bash guard failed or timed out."}'
                exit 0
            fi
        }
        trap agy_guard_exit EXIT
    fi
    set -m
    BASH_COMMAND_GUARD_INNER=$$ "$BASH" "$0" "$@" <&0 &
    _guard_run=$!
    (
        trap 'kill -KILL "$_guard_sleeper" 2>/dev/null; exit 0' TERM
        /bin/sleep 3 &
        _guard_sleeper=$!
        wait "$_guard_sleeper"
        kill -KILL -- "-$_guard_run" "$_guard_run"
    ) >/dev/null 2>&1 &
    _guard_watcher=$!
    set +m
    wait "$_guard_run" 2>/dev/null   # no "Killed" job notice on stderr
    _guard_rc=$?
    # A watcher already gone either fired or never started its timer.
    if ! kill -TERM "$_guard_watcher" 2>/dev/null; then
        wait "$_guard_watcher" 2>/dev/null
        kill -KILL -- "-$_guard_run" 2>/dev/null
        printf '%s\n' "bash command guard run timed out or its watchdog could not start; refusing tool execution" >&2
        exit 2
    fi
    wait "$_guard_watcher" 2>/dev/null
    # Only 0 (allow, or deny JSON already printed) and 2 (refuse) are verdicts;
    # any other status would read as a non-blocking hook error and allow.
    case "$_guard_rc" in
        0|2) exit "$_guard_rc" ;;
    esac
    printf '%s\n' "bash command guard run failed (status $_guard_rc); refusing tool execution" >&2
    exit 2
fi

GUARD_HOOKS="$(dirname "$0")"
if ! source "$GUARD_HOOKS/lib.sh"; then
    printf '%s\n' "bash command guard helper load failed; refusing tool execution" >&2
    exit 2
fi

# #386: every scanner whose result decides allow/deny fails closed. A scanner
# that crashes, cannot start, or exits 0 without finishing must not read as
# "nothing found". Same shape as the input/parse refusals below.
guard_scan_failed() {
    refuse_tool "bash command guard $1 failed; refusing tool execution"
}
# The hook is killed at 5s and a killed hook lets the tool run, so every
# scanner and file read shares one deadline (SECONDS since hook start) and a
# step that runs out of time exits 124 and refuses instead.
GUARD_SCAN_SECONDS=2
GUARD_DEADLINE=3
# Bash-only on purpose: h_timeout runs python3, the very thing that may hang.
# The watcher kills the step when time runs out; if its sleep cannot run, it
# kills the step at once (refuse). Its TERM trap takes the sleeper down with it,
# so nothing is left running once the step returns.
guard_timeout() {
    local left=$((GUARD_DEADLINE - SECONDS)) step watcher rc
    [ "$left" -gt 0 ] || return 124
    [ "$left" -le "$GUARD_SCAN_SECONDS" ] || left=$GUARD_SCAN_SECONDS
    "$@" <&0 &
    step=$!
    (
        trap 'kill -KILL "$sleeper" 2>/dev/null; exit 0' TERM
        /bin/sleep "$left" &
        sleeper=$!
        wait "$sleeper"
        kill -KILL "$step"
    ) >/dev/null 2>&1 &
    watcher=$!
    wait "$step"
    rc=$?
    # A watcher already gone either fired or never started its timer: refuse.
    if ! kill -TERM "$watcher" 2>/dev/null; then
        wait "$watcher" 2>/dev/null
        return 124
    fi
    wait "$watcher" 2>/dev/null
    return "$rc"
}
# A watcher whose sleep fails could lose the race to a fast step; check once.
/bin/sleep 0 >/dev/null 2>&1 || guard_scan_failed "watchdog setup"
# Embedded scanners print this as their last stdout line when they ran to the end.
GUARD_SCAN_OK=__bash_command_guard_scan_ok__
GUARD_SCAN_TAIL=$'\n'"$GUARD_SCAN_OK"
# Sets SCAN_RC and SCAN_OUT (sentinel removed). rc 0 without the sentinel
# (a stand-in python3 that exits 0 silently) becomes SCAN_RC=70.
run_guard_scanner() {
    SCAN_OUT=$("$@")
    SCAN_RC=$?
    [ "$SCAN_RC" -eq 0 ] || return 0
    if [ "$SCAN_OUT" = "$GUARD_SCAN_OK" ]; then
        SCAN_OUT=""
    elif [ "${SCAN_OUT%"$GUARD_SCAN_TAIL"}" != "$SCAN_OUT" ]; then
        SCAN_OUT="${SCAN_OUT%"$GUARD_SCAN_TAIL"}"
    else
        SCAN_RC=70
    fi
}
# grep -qE on the same echo input as before; a grep error (rc >= 2) refuses
# instead of reading as "no match".
guard_match() {
    echo "$1" | grep -qE -- "$2"
    case $? in
        0) return 0 ;;
        1) return 1 ;;
        *) guard_scan_failed "pattern match" ;;
    esac
}

# Keep one bounded copy for all parsers and the CLI-specific deny response.
read_guard_input "bash command guard"
if ! CMD=$(parse_tool_command_strict) || { [ -z "$CMD" ] && is_agy_hook; }; then
    refuse_tool "bash command guard command parsing failed; refusing tool execution"
fi

[ -z "$CMD" ] && exit 0

# ----------------------------------------
# Pre-process: strip documentation-context argument bodies before pattern match.
# Issue #1: commit messages / issue bodies that DESCRIBE patterns by name should
# not trip the guard. `bash -c '<inner>'` and `sh -c '<inner>'` are NOT stripped
# because those inner strings are real command invocations.
# #490: a body holding an unescaped $(, backtick or ${<blank or |> (bash 5.3 ${ cmd;})
# is kept: the shell runs it. A single-quoted body too, since it may sit inside an
# outer double-quoted string. The body is matched whole first, so the scan always
# resumes after its closing quote and cannot pair a quote inside it with a later one.
# ----------------------------------------
SCRUBBED="$CMD"
if command -v perl >/dev/null 2>&1; then
    SCRUBBED=$(perl -0777 -pe '
        sub runs { my ($t) = @_; $t =~ s/\\.//g; $t =~ /\$\(|`|\$\{[ \t\n|]/ }
        # #819: a quoted -m " is not a message flag. Scrubbing it hides the command after it.
        # chr(39) keeps this program inside the shell single quotes.
        sub inside_quotes {
            my ($s, $pos) = @_;
            my $sq = chr(39);
            my $q = "";
            my $i = 0;
            while ($i < $pos) {
                my $c = substr($s, $i, 1);
                if ($q ne $sq && $c eq "\\") { $i += 2; next; }
                if (($c eq $sq || $c eq "\"") && ($q eq "" || $q eq $c)) {
                    $q = ($q eq $c) ? "" : $c;
                }
                $i++;
            }
            return $q ne "";
        }
        sub scrub_one {
            my ($whole, $flag, $body, $pos) = @_;
            return $whole if inside_quotes($_, $pos) || runs($body);
            return "$flag _MSG_REDACTED_";
        }
        s/(--?(?:m|message|b|body|title))\s+("(?:[^"\\]|\\.)*")/scrub_one($&, $1, $2, $-[0])/ge;
        s/(--?(?:m|message|b|body|title))\s+('\''(?:[^'\''\\]|\\.)*'\'')/scrub_one($&, $1, $2, $-[0])/ge;
    ' <<< "$CMD") || guard_scan_failed "message scrub"
else
    # sed cannot decide per body: scrub nothing when any substitution may be present.
    # #819: a single quote can hide -m " around a later command, so do not scrub blindly then either.
    case "$CMD" in
        *'$('*|*'`'*|*'${'*|*"'"*) ;;
        *) SCRUBBED=$(echo "$CMD" | sed -E 's/(-{1,2}(m|message|b|body|title))[[:space:]]+"[^"]*"/\1 _MSG_REDACTED_/g; s/(-{1,2}(m|message|b|body|title))[[:space:]]+'\''[^'\'']*'\''/\1 _MSG_REDACTED_/g') || guard_scan_failed "message scrub" ;;
    esac
fi

# ----------------------------------------
# De-obfuscation pass (issue #36 cross-family REVISE, HIGH):
# the basename layer below matches a *literal contiguous* `.env` / `credentials.<ext>`,
# so reads assembled via shell token construction slip past it. Strip the most
# common, cheap-to-reverse obfuscations into DEOBF so the obvious bypasses surface:
#   cat .e"nv"            → quote-splicing          → strip quotes
#   cat ${PWD}/.e${X:-nv} → ${VAR}/${VAR<op>word}   → collapse param-expansion
#   cat .e${X-nv}         → ${VAR-w} / ${VAR:=w} …  → all :-/-/:=/=/:+/+ op forms
#   cat $'\056env'        → ANSI-C \056 (octal '.') → decode \056 / \x2e to '.'
# Patterns are matched against BOTH SCRUBBED and DEOBF (OR) so quote-dependent
# patterns keep matching SCRUBBED while obfuscated reads get caught in DEOBF.
# RESIDUAL (honest scope note): this is ONE defence-in-depth layer, not a shell
# parser. Genuine token *concatenation* (`open("."+"env")`), command substitution
# (`cat $(printf .env)`), base64/hex-piped reconstruction, and `eval`-built strings
# are NOT decoded here and remain the job of the value-scrub + autorotate layers.
DEOBF=$(echo "$SCRUBBED" | sed -E '
    s/\$\{IFS\}/ /g;
    s/\$IFS([^A-Za-z0-9_]|$)/ \1/g;
    s/\\0?56/./g;
    s/\\x2[eE]/./g;
    s/\$\{[A-Za-z_][A-Za-z0-9_]*:?[-=+]([^}]*)\}/\1/g;
    s/\$\{[A-Za-z_][A-Za-z0-9_]*\}//g;
    s/\$'\''//g;
    s/\$"//g;
    s/['\''"]//g;
') || guard_scan_failed "de-obfuscation pass"

# ----------------------------------------
# Refuse literal `pkill/pgrep -f` patterns that reappear elsewhere in the same
# executable command (#262).
#
# procps matches the full argv. A literal pattern repeated by a later command
# (worker name, script path, marker, etc.) can therefore match the enclosing
# shell/ssh process and kill the command runner before the intended follow-up.
# Parse shell tokens so quoted prose remains inert, and recurse only into bodies
# that are themselves executed (`sh -c` family and ssh remote commands).
#
# This is intentionally literal containment, not regex interpretation:
# `myscrip[t].py` does not occur literally in `myscript.py`, so the documented
# bracket escape remains available. Dynamic patterns are not guessed.
# Message scrubbing can span heredoc boundaries. Keep the original delimiters
# for both shell classifiers, independently of the content scans below.
SHELL_CMD="$SCRUBBED"
if [[ "$CMD" == *'<<'* ]]; then
    SHELL_CMD="$CMD"
fi

classify_execution_output_risks() {
    local check_stdin=false
    if [[ "$DEOBF" == *sh* || "$CMD" == *SHELL* || "$CMD" == *'$0'* || "$CMD" == *'${0}'* ]]; then
        check_stdin=$(jq -r '(has("turn_id") and .tool_name == "Bash") or .toolCall.name == "run_command"' <<< "$HOOK_INPUT") || return 11
        [[ "$check_stdin" == true || "$check_stdin" == false ]] || return 11
    fi
    [[ "$DEOBF" == *pkill* || "$DEOBF" == *pgrep* || "$DEOBF" == *systemctl* \
        || "$CMD" == *TMUX_TMPDIR* || "$CMD" == *'<<'* || "$check_stdin" == true ]] \
        || { printf '%s\n' "$GUARD_SCAN_OK"; return 0; }
    # #419 needs the original message text without duplicating it in argv.
    guard_timeout python3 -IBS - "$SHELL_CMD" "$GUARD_HOOKS" "$check_stdin" 3<<<"$CMD" 2>/dev/null <<'PY'
import os
import re
import shlex
import sys

sys.path.insert(0, sys.argv[2])
from guard_heredocs import (MAX_DEPTH, command_substitutions, program_inputs,
                            quoted_cat_redirect, substitution_spans,
                            without_heredoc_data)

command = sys.argv[1]
shells = {"bash", "sh", "dash", "zsh", "ksh"}
stdin_shells = shells | {"fish", "ash", "mksh", "$SHELL", "$0"}
killers = {"pkill", "pgrep"}
controls = {";", ";;", "&&", "||", "|", "|&", "&", "(", ")", "{", "}", "\n"}
reserved_prefixes = {
    "!", "if", "then", "elif", "else", "while", "until", "do", "time",
    "coproc",
}
simple_wrappers = {"command", "exec", "nohup", "setsid"}
# Both shell prefix operators precede argv[0], including on an isolated invocation.
assign = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=.*$")
dynamic = "$`"


def tokenize(source):
    lexer = shlex.shlex(source, posix=True, punctuation_chars=";&|()<>{}\n")
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    lexer.commenters = ""
    raw = list(lexer)
    normalized = []
    punctuation = set(";&|()<>{}\n")
    operators = re.compile(r"&&|\|\||;;|\|&|<<<|<<|>>|>&|&>|[;|&()<>{}\n]")
    for token in raw:
        if token and all(character in punctuation for character in token):
            normalized.extend(operators.findall(token))
        else:
            normalized.append(token)
    return normalized


def segment_start(tokens, index):
    cursor = index
    while cursor > 0 and tokens[cursor - 1] not in controls:
        cursor -= 1
    return cursor


def segment_end(tokens, index):
    cursor = index
    while cursor < len(tokens) and tokens[cursor] not in controls:
        cursor += 1
    return cursor


def command_position(tokens, index):
    start = segment_start(tokens, index)
    if index == start:
        return True
    prefix = tokens[start:index]
    while prefix and prefix[0] in reserved_prefixes:
        prefix = prefix[1:]
    if not prefix:
        return True
    while prefix and assign.match(prefix[0]):
        prefix = prefix[1:]
    if not prefix:
        return True

    wrapper = os.path.basename(prefix[0])
    rest = prefix[1:]
    if wrapper in simple_wrappers:
        return all(token.startswith("-") or assign.match(token) for token in rest)
    if wrapper == "env":
        cursor = 0
        while cursor < len(rest):
            token = rest[cursor]
            if assign.match(token):
                cursor += 1
            elif token in {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}:
                cursor += 2
            elif token.startswith("-"):
                cursor += 1
            else:
                return False
        return True
    if wrapper in {"sudo", "doas"}:
        value_options = {
            "-C", "-D", "-g", "-h", "-p", "-R", "-r", "-T", "-t", "-U",
            "-u", "--chdir", "--close-from", "--group", "--host", "--prompt",
            "--role", "--type", "--other-user", "--user",
        }
        cursor = 0
        while cursor < len(rest):
            token = rest[cursor]
            if token in value_options:
                cursor += 2
            elif token.startswith("-"):
                cursor += 1
            else:
                return False
        return True
    if wrapper == "timeout":
        cursor = 0
        while cursor < len(rest):
            token = rest[cursor]
            if token in {"-k", "--kill-after", "-s", "--signal"}:
                cursor += 2
            elif token.startswith("-"):
                cursor += 1
            else:
                # duration is the one required non-option prefix
                return cursor == len(rest) - 1
        return False
    if wrapper in {"nice", "ionice", "chrt", "taskset", "stdbuf", "flock"}:
        # These wrappers accept option/value shapes that vary by platform.
        # A pkill/pgrep token following them is executable, not prose.
        return True
    if wrapper == "xargs":
        return all(token.startswith("-") for token in rest)
    return False


# #541, #543: the shell guards see the launch but not later write_stdin or manage_task input.
def script_path(word):
    # Classify literal paths only. Never open a path supplied by a tool call.
    if word.startswith("-") or not re.fullmatch(r"[A-Za-z0-9_./ +@-]+", word):
        return False
    path = os.path.normpath("/" + word.lstrip("/")) if word.startswith("/") else word
    return path == "/dev/null" or not path.startswith(("/dev/", "/proc/", "/sys/"))


def stdin_args(args, supplied=False):
    # The last redirect for fd 0 overrides any pipeline input.
    words = []
    args = iter(args)
    for arg in args:
        if arg.startswith("#"):
            break
        marker = arg.startswith("\0stdin")
        if not marker and arg not in {"<", "<<<", ">", ">>", ">&", "&>"}:
            words.append(arg)
            continue
        fd = words.pop() if words and words[-1].isdecimal() else "0"
        target = "" if marker else next(args, "")
        if fd == "0" and (marker or arg in {"<", "<<<"}):
            supplied = arg != "<" or script_path(target)
    return words, supplied


def finite_pipe(tokens, start):
    if not start or tokens[start - 1] not in {"|", "|&"}:
        return False
    words, supplied = stdin_args(tokens[segment_start(tokens, start - 1):start - 1])
    if not words:
        return False
    producer = os.path.basename(words[0])
    if producer in {"printf", "echo"}:
        return True
    if producer == "tee":
        return supplied  # tee's file operands are outputs.
    if producer == "cat":
        files = [w for w in words[1:] if w == "-" or not w.startswith("-")]
        return all(map(script_path, files)) if files else supplied
    return False


def reads_shell_stdin(name, args, depth):
    if name == "eval":
        return starts_stdin_shell(" ".join(args), depth + 1)
    options = True
    stdin = False
    words = iter(args)
    for arg in words:
        if not options or not arg.startswith(("-", "+")):
            return stdin or arg in {"/dev/stdin", "/dev/fd/0", "/proc/self/fd/0", "/dev/tty"}
        if arg in {"--", "-"}:
            options = False
        elif arg in {"--help", "--version"}:
            return False
        elif arg.startswith("--command="):
            return starts_stdin_shell(arg.partition("=")[2], depth + 1)
        elif arg == "--command" or (not arg.startswith("--") and "c" in arg):
            return starts_stdin_shell(next(words, ""), depth + 1)
        elif (arg in {"--rcfile", "--init-file"}
              or (name == "fish" and arg in {"-C", "--init-command"})):
            next(words, None)
        elif not arg.startswith("--"):
            stdin |= "s" in arg
            if arg.endswith(("o", "O")):
                next(words, None)
    return True


def starts_stdin_shell(source, depth=0):
    if depth > MAX_DEPTH:
        raise ValueError("shell nesting exceeds classifier depth")
    shell, _, _ = without_heredoc_data(source, mark_programs=True)
    tokens = tokenize(shell.replace("${SHELL}", "$SHELL").replace("${0}", "$0"))
    for i, token in enumerate(tokens):
        name = os.path.basename(token)
        if name not in stdin_shells and name != "eval":
            continue
        start = segment_start(tokens, i)
        segment = start
        # A wrapper can itself be wrapped, e.g. exec env LANG=C bash.
        for j in range(start, i):
            if os.path.basename(tokens[j]) in {"command", "exec", "env"} and command_position(tokens[start:], j - start):
                start = j
        if not command_position(tokens[start:], i - start):
            continue
        prefix = tokens[start:i]
        if "command" in prefix and any(re.fullmatch(r"-[pVv]*[Vv][pVv]*", w) for w in prefix):
            continue  # command -v looks up a name.
        args, supplied = stdin_args(tokens[i + 1:segment_end(tokens, i)], finite_pipe(tokens, segment))
        if not supplied and reads_shell_stdin(name, args, depth):
            return True
    return False


def full_pattern(tokens, executable_index):
    end = segment_end(tokens, executable_index)
    full = False
    option_ended = False
    skip_value = False
    value_short = set("dGgOPqrstuUF")
    value_long = {
        "--cgroup", "--delimiter", "--env", "--group", "--namespace",
        "--ns", "--nslist", "--older", "--parent", "--pgroup",
        "--pidfile", "--queue", "--runstates",
        "--session", "--signal", "--terminal", "--euid", "--uid",
    }
    for index in range(executable_index + 1, end):
        token = tokens[index]
        if token in {"<", ">", "<<", ">>"}:
            break
        if skip_value:
            skip_value = False
            continue
        if not option_ended and token == "--":
            option_ended = True
            continue
        if not option_ended and token.startswith("--"):
            name, separator, _ = token.partition("=")
            if name == "--full":
                full = True
            if name in value_long and not separator:
                skip_value = True
            continue
        if not option_ended and token.startswith("-") and token != "-":
            option = token[1:]
            if (
                re.fullmatch(r"(?:SIG)?[A-Z][A-Z0-9]*|[0-9]+", option)
                and not (len(option) == 1 and option in value_short)
            ):
                continue
            for offset, character in enumerate(option):
                if character == "f":
                    full = True
                if character in value_short:
                    # A value-taking short option consumes the rest of this
                    # token, or the next token when no attached value remains.
                    if offset == len(option) - 1:
                        skip_value = True
                    break
            continue
        if not full or any(char in token for char in dynamic):
            return None
        return index, token
    return None


def ssh_remote_body(tokens, executable_index):
    end = segment_end(tokens, executable_index)
    value_options = {
        "-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J",
        "-L", "-l", "-m", "-O", "-o", "-P", "-p", "-Q", "-R", "-S",
        "-W", "-w",
    }
    cursor = executable_index + 1
    while cursor < end:
        token = tokens[cursor]
        if token == "--":
            cursor += 2  # option terminator + destination
            break
        if token in value_options:
            cursor += 2
            continue
        if token.startswith("-"):
            cursor += 1
            continue
        cursor += 1  # destination
        break
    if cursor >= end:
        return None
    return " ".join(tokens[cursor:end])


# systemctl status prints process argv in the CGroup tree (#303). Reuse the
# execution-position and wrapper parsing above; never match inert prose.
# This remains a literal shell classifier, not an evaluator of dynamic programs.
# Runtime-built commands are not resolved; the value scrubber and argv-free
# service configuration remain independent defenses.
def systemctl_status(tokens, index):
    value_options = {
        "-H", "--host", "-M", "--machine", "-t", "--type", "--state",
        "-p", "--property", "--root", "--image", "--image-policy", "-n",
        "--lines", "-o", "--output", "--kill-who", "--kill-whom", "-s",
        "--signal", "--job-mode", "--preset-mode",
        "--boot-loader-menu", "--boot-loader-entry",
    }
    cursor = index + 1
    end = segment_end(tokens, index)
    while cursor < end:
        token = tokens[cursor]
        if token in value_options:
            cursor += 2
        elif token == "--":
            return cursor + 1 < end and tokens[cursor + 1] == "status"
        elif token.startswith("-"):
            cursor += 1
        elif token in {">", ">>", "<", "2>"}:
            cursor += 2
        else:
            return token == "status"
    return False


def systemctl_wrapper_body(tokens, index):
    # Parse wrapper options before inspecting its actual command. Arguments to
    # echo/printf remain data even when those commands have a wrapper.
    base = os.path.basename(tokens[index])
    options = {
        "watch": {"-n", "--interval"},
        "unbuffer": set(),
        "strace": {"-e", "-o", "-p", "-u", "-E", "-P", "-I", "-a", "-s",
                   "-O", "--trace", "--output", "--attach", "--user",
                   "--env", "--trace-path", "--signal", "--string-limit"},
        "ltrace": {"-e", "-l", "-o", "-p", "-u", "-s", "-A", "-F", "-x", "-a"},
        "nice": {"-n", "--adjustment"},
        "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
        "perf": {"-e", "-o", "-p", "-t", "-C", "-r", "-I", "--event",
                 "--output", "--pid", "--tid", "--cpu", "--repeat",
                 "--interval-print", "--timeout", "--delay"},
        "script": {"-I", "-O", "-B", "-T", "--log-in", "--log-out",
                   "--log-io", "--log-timing", "-m", "--logging-format",
                   "-o", "--output-limit"},
    }
    if base not in options:
        return None
    end = segment_end(tokens, index)
    cursor = index + 1
    if base == "perf":
        if cursor >= end or tokens[cursor] != "stat":
            return None
        cursor += 1
    while cursor < end:
        token = tokens[cursor]
        if base == "script":
            if token in {"-c", "--command"}:
                # Conservatively cover an unquoted command body as well.
                return " ".join(tokens[cursor + 1:end])
            if token.startswith("--command="):
                return token.split("=", 1)[1]
            if token.startswith("-c") and len(token) > 2:
                return token[2:]
        if token == "--":
            cursor += 1
            break
        if token in options[base]:
            cursor += 2
        elif token.startswith("-"):
            cursor += 1
        else:
            break
    if base == "script" or cursor >= end:
        return None  # Script's remaining operands name output files.
    body = tokens[cursor:end]
    return " ".join(body) if base == "watch" else shlex.join(body)


def systemctl_command_position(tokens, index):
    if not command_position(tokens, index):
        return False
    prefix = tokens[segment_start(tokens, index):index]
    while prefix and (prefix[0] in reserved_prefixes or assign.match(prefix[0])):
        prefix = prefix[1:]
    # The shared containment classifier accepts arbitrary trailing arguments
    # after these wrappers. A inspects the parsed command body instead.
    return not prefix or os.path.basename(prefix[0]) not in {"nice", "stdbuf"}


def inspect_systemctl(source, depth=0):
    if depth > MAX_DEPTH:
        raise ValueError("shell nesting exceeds classifier depth")
    executable, _, programs = without_heredoc_data(source)
    for body in command_substitutions(executable):
        if inspect_systemctl(body, depth + 1):
            return True
    tokens = tokenize(executable)
    for index, token in enumerate(tokens):
        if not systemctl_command_position(tokens, index):
            continue
        body = systemctl_wrapper_body(tokens, index)
        if body and inspect_systemctl(body, depth + 1):
            return True
        base = os.path.basename(token)
        if base == "systemctl" and systemctl_status(tokens, index):
            return True
        end = segment_end(tokens, index)
        if base in shells:
            for cursor in range(index + 1, end - 1):
                option = tokens[cursor]
                if option == "--command" or (
                    option.startswith("-") and not option.startswith("--")
                    and "c" in option[1:]
                ):
                    if inspect_systemctl(tokens[cursor + 1], depth + 1):
                        return True
                    break
        elif base == "eval":
            if inspect_systemctl(" ".join(tokens[index + 1:end]), depth + 1):
                return True
        elif base == "ssh":
            remote = ssh_remote_body(tokens, index)
            if remote and inspect_systemctl(remote, depth + 1):
                return True
    return any(inspect_systemctl(program, depth + 1) for program in program_inputs(programs))


# #419: an inherited $TMUX takes precedence over TMUX_TMPDIR. Only a global
# socket option selects a server; e.g. send-keys -L is already too late.
tmux_mutations = {
    "respawn-pane", "respawn-window", "kill-pane", "kill-window",
    "kill-session", "kill-server", "send-keys",
}


def tmux_default_command(args):
    cursor = 0
    while cursor < len(args):
        word = args[cursor]
        if word == "--":
            cursor += 1
            break
        if not word.startswith("-"):
            break
        if re.match(r"^-[2CDlNuVv]*[LS]", word):
            return None
        cursor += 2 if re.fullmatch(r"-[2CDlNuVv]*[cfT]", word) else 1
    return cursor


def is_kill_server(word):
    # tmux accepts an unambiguous prefix. kill-ser is the shortest string
    # that names kill-server and not kill-session.
    return len(word) >= len("kill-ser") and "kill-server".startswith(word)


def tmux_mutates_default(args):
    cursor = tmux_default_command(args)
    if cursor is None:
        return False
    return any((args[i] in tmux_mutations or is_kill_server(args[i]))
               and (i == cursor or args[i - 1] == "\0;")
               for i in range(cursor, len(args)))


def _tmux_cluster(word):
    # (has -S, next argv is the option value). None: not a tmux option word.
    # -L takes a socket name. Only -S names a socket path.
    if not word.startswith("-") or word.startswith("--") or word == "-":
        return None
    body = word[1:]
    for i, ch in enumerate(body):
        if ch in "2CDlNuvV":
            continue
        if ch in "cfTLS":
            return ch == "S", i == len(body) - 1
        return None
    return False, False


def tmux_kill_server_without_socket_path(args):
    # kill-server with no global -S. A later -S is too late to select the server.
    seen_s = False
    cursor = 0
    while cursor < len(args):
        word = args[cursor]
        if word == "--":
            cursor += 1
            break
        if not word.startswith("-"):
            break
        parsed = _tmux_cluster(word)
        if parsed is None:
            cursor += 1
            continue
        has_s, takes_next = parsed
        seen_s = seen_s or has_s
        cursor += 2 if takes_next else 1
    if seen_s:
        return False
    return any(is_kill_server(args[i]) and (i == cursor or args[i - 1] == "\0;")
               for i in range(cursor, len(args)))


def tmux_text_command(words):
    # Index of grep, including `git grep`. Words strictly after it are search
    # text. A flag that can execute or write is not text. Option arguments are
    # not skipped, so `git -C dir grep` is not text.
    dangerous = ("--output", "--ext-diff", "--textconv", "--open-files-in-pager", "-O")
    i = 0
    while i < len(words) and assign.match(words[i]):
        i += 1
    if i >= len(words):
        return None
    if words[i] == "grep":
        if any(word.startswith(dangerous) for word in words[i + 1:]):
            return None
        return i
    if words[i] != "git":
        return None
    j = i + 1
    while j < len(words) and words[j].startswith("-"):
        j += 1
    if j >= len(words) or words[j] != "grep":
        return None
    if any(word.startswith(dangerous) for word in words[i + 1:]):
        return None
    return j


def tmux_grep_text_only(tokens):
    # Every segment is grep or git-grep search text. Used only to extend the
    # depth-0 inert allow into a command substitution. A mixed command stays armed.
    saw = False
    start = 0
    while start < len(tokens):
        end = segment_end(tokens, start)
        words = []
        for token in tokens[start:end]:
            if re.fullmatch(r"\0stdin\d+\0", token):
                return False
            words.append(token)
        while words and words[0] in reserved_prefixes:
            words.pop(0)
        if words:
            if tmux_text_command(words) is None:
                return False
            saw = True
        start = end + 1
    return saw


def _stdout_dup_only(words):
    # Bash removes every redirection before argv. One trailing stdout dup
    # is the only shape that cannot name a file: tokens 2, >&, 1.
    angled = [i for i, word in enumerate(words) if "<" in word or ">" in word]
    if not angled:
        return True
    return words[-3:] == ["2", ">&", "1"] and angled == [len(words) - 2]


def tmux_inert_segment(words, stdin_data=False):
    tool, *args = words
    if tool in {"grep", "cat", "head", "tail", "wc"}:
        return True
    if tool == "rg":
        return not any(arg.partition("=")[0] == "--pre" for arg in args)
    if tool == "git" and args and args[0] in {"grep", "diff", "log", "show"}:
        return not any(arg.startswith(("--output", "--ext-diff", "--textconv",
                                       "--open-files-in-pager", "-O")) for arg in args)
    if tool == "sed" and args[:1] == ["-n"]:
        # Only print scripts. Even with -n, sed can execute commands or write files.
        return (len(args) >= 2 and re.fullmatch(r"(?:/[^/]+/|[\d,$+]+)?p", args[1])
                and not any(arg.startswith("-") for arg in args[2:]))
    if tool == "less":
        return not any(arg.startswith(("+", "-o", "-O", "--log")) for arg in args)
    if stdin_data or not _stdout_dup_only(words):
        return False
    if tool == "cd":
        return True
    if tool == "formation" and args:
        return args[0] in {"ack", "msg", "report", "ask", "done", "verdict", "resolve", "review-request",
                           "order", "object", "cancel"}
    if tool == "gh" and len(args) >= 2 and args[0] in {"pr", "issue"} and args[1] in {"comment", "create"}:
        return gh_text_mentions(args)
    return False


# Short options for gh pr|issue create|comment. Value letters take the rest
# of the cluster or the next argv. Boolean letters do not. b/t values are text.
_GH_BOOL = {
    ("pr", "create"): set("dfw"),
    ("pr", "comment"): set("ew"),
    ("issue", "create"): set("w"),
    ("issue", "comment"): set("ew"),
}
_GH_VALUE = {
    ("pr", "create"): set("aBbFHlmprTtR"),
    ("pr", "comment"): set("bFR"),
    ("issue", "create"): set("abFlmpTtR"),
    ("issue", "comment"): set("bFR"),
}
_GH_LONG_BOOL = {
    ("pr", "create"): {
        "--draft", "--fill", "--fill-first", "--fill-verbose",
        "--no-maintainer-edit", "--web",
    },
    ("pr", "comment"): {"--edit-last", "--editor", "--web"},
    ("issue", "create"): {"--web"},
    ("issue", "comment"): {"--edit-last", "--editor", "--web"},
}


def _gh_short(args, index, bools, values):
    # None: unknown short option. Caller must not allow.
    body = args[index][1:]
    pos = 0
    while pos < len(body):
        flag = body[pos]
        if flag in bools and flag not in values:
            pos += 1
            continue
        if flag not in values:
            return None
        attached = body[pos + 1:]
        if attached:
            return (index + 1, {index}) if flag in "bt" else (index + 1, set())
        nxt = index + 1
        if nxt >= len(args):
            return index + 1, set()
        if flag in "bt":
            return index + 2, {nxt}
        return index + 2, set()
    return index + 1, set()


def gh_text_mentions(args):
    # Title/body only in flag position. A bundled value option consumes
    # the next argv, so that word is not text.
    mentions = [i for i, arg in enumerate(args) if "TMUX_TMPDIR" in arg]
    if not mentions or len(args) < 2:
        return False
    key = (args[0], args[1])
    bools, values = _GH_BOOL.get(key), _GH_VALUE.get(key)
    if bools is None:
        return False
    longs = _GH_LONG_BOOL[key]
    text = set()
    index = 2
    while index < len(args):
        arg = args[index]
        if arg == "--":
            break
        if arg.startswith(("--body=", "--title=")):
            text.add(index)
            index += 1
            continue
        if arg in longs:
            index += 1
            continue
        if arg in {"--body", "--title"} or arg.startswith("--"):
            if arg.startswith("--") and "=" in arg:
                index += 1
                continue
            nxt = index + 1
            if arg in {"--body", "--title"} and nxt < len(args):
                text.add(nxt)
            index += 2 if nxt < len(args) else 1
            continue
        if arg.startswith("-"):
            stepped = _gh_short(args, index, bools, values)
            if stepped is None:
                return False
            index, extra = stepped
            text.update(extra)
            continue
        index += 1
    return all(i in text for i in mentions)


def tmux_fd_dup(tokens, index):
    # >&N and >&- copy or close an fd. >&file still opens a file.
    # Bash only treats ASCII digits as fds; Unicode digits name a file.
    target = tokens[index + 1] if index + 1 < len(tokens) else ""
    return re.fullmatch(r"[0-9]+|-", target) is not None


# #440: shlex cannot prove segment boundaries across comments or Bash dollar quotes.
tmux_simple_syntax = re.compile(r"""
    (?:
        [\w \t\n./:=+,%@!?*~|&;<>-]
      | \0stdin[0-9]+\0
      | '[^']*'
      | "(?:[^"\\$`]|\\.|\$(?=\w))*"
    )*
""", re.VERBOSE)


def tmux_inert(tokens, stdin_data=False):
    if any(
        word in {"(", ")", "{", "}", ">", ">>", "&>"}
        or word == ">&" and not tmux_fd_dup(tokens, index)
        for index, word in enumerate(tokens)
    ):
        return False
    start = 0
    while start < len(tokens):
        end = segment_end(tokens, start)
        if end > start and not tmux_inert_segment(tokens[start:end], stdin_data):
            return False
        start = end + 1
    return True


def tmux_cleared(words, cleared):
    env = False
    for i, word in enumerate(words):
        if word.startswith(("TMUX=", "TMUX+=")):
            cleared = word == "TMUX="
        elif os.path.basename(word) == "env":
            env = True
        elif env and word in {"-i", "--ignore-environment"}:
            cleared = True
        elif env and (word in {"-uTMUX", "--unset=TMUX"} or
                      (word == "TMUX" and words[i - 1] in {"-u", "--unset"})):
            cleared = True
    return cleared


def inspect_tmux(source, depth=0, active=False, cleared=False, eval_state=None):
    if depth > MAX_DEPTH:
        raise ValueError("shell nesting exceeds classifier depth")
    # A quoted heredoc consumed only by `cat >file` is text, at any depth.
    if quoted_cat_redirect(source):
        return False
    shell, data, programs = without_heredoc_data(source, mark_programs=True)
    executable = shell.replace("\\\n", "")
    # Leave each substitution in its original shell scope and assignment.
    # A NUL cannot occur in a Bash command argument.
    parts, bodies, pos = [], [], 0
    for begin, end, body in substitution_spans(executable):
        parts.extend((executable[pos:begin], f"\0{len(bodies)}\0"))
        bodies.append(body)
        pos = end
    parts.append(executable[pos:])
    executable = re.sub(r"\$\{(\w+)\}", r"$\1", "".join(parts))
    # An escaped semicolon separates tmux subcommands in the same invocation.
    token_source = re.sub(r"""\\;|(['"]);\1""", "'\0;'", executable)
    tokens = tokenize(token_source)
    # Only inert readers may treat stdin as data. Unbound programs expand in the sender.
    marked = executable.count("\0stdin")
    # Depth 0 keeps the existing inert allow. Inside $(...) only a grep or
    # git-grep whose syntax is already unambiguous is search text.
    if (not bodies and marked == len(programs)
            and token_source == shell and tmux_simple_syntax.fullmatch(shell)
            and tmux_inert(tokens, bool(data))
            and (not depth or tmux_grep_text_only(tokens))):
        return False
    stack = []
    stdin_env = {}
    # Marked bodies are checked below in the receiver's environment.
    pending = active or (not marked and any("TMUX_TMPDIR" in text for text in data))
    active |= pending
    start = 0
    while start < len(tokens):
        end = segment_end(tokens, start)
        words = []
        inputs = []
        for token in tokens[start:end]:
            marker = re.fullmatch(r"\0stdin(\d+)\0", token)
            if marker:
                inputs.append(int(marker[1]))
            else:
                words.append(token)
        separator = tokens[end] if end < len(tokens) else ""
        local = (separator in {"|", "|&", "&"} or
                 (start > 0 and tokens[start - 1] in {"|", "|&"}))
        start = end + 1
        while words and words[0] in reserved_prefixes:
            words.pop(0)
        for key in inputs:
            stdin_env[key] = active, cleared
        for i, word in enumerate(words):
            for key in re.findall(r"\0(\d+)\0", word):
                body = bodies[int(key)]
                # Looking up the executable is not itself an isolated invocation.
                if body.strip() not in {"command -v tmux", "command -V tmux"}:
                    if inspect_tmux(body, depth + 1, active, cleared):
                        return True
                    pending = False
                words[i] = words[i].replace(f"\0{key}\0", "$value")
        # A literal mention arms the check regardless of how the shell uses it.
        # Only shell state persists. Socket flags and env apply to one invocation.
        inherited = active
        mentions = {i for i, word in enumerate(words) if "TMUX_TMPDIR" in word}
        pending |= bool(mentions)
        active |= pending
        if not local and words and (words[0] in {"unset", "export", "declare", "typeset", "local"}
                                    or all(map(assign.match, words))):
            # Standalone statements may never run. They can only revoke inherited isolation.
            if any(w.startswith(("TMUX=", "TMUX+=")) and w != "TMUX=" for w in words):
                cleared = False
        elif words:
            pending = False
            wrapper = 0
            for index, word in enumerate(words):
                if assign.match(word):
                    continue
                base = os.path.basename(word)
                if not command_position(words[wrapper:], index - wrapper):
                    continue
                if base in {"timeout", "env"}:
                    wrapper = index
                    continue
                # Skip wrapper operands, never an unknown argv[0].
                if (base not in shells and base not in {"tmux", "$MUX", "$mux", "$TMUX_BIN", "eval"}
                        and command_position(words[wrapper:], index - wrapper + 1)):
                    continue
                safe = tmux_cleared(words[:index], cleared)
                args = words[index + 1:]
                # kill-server reaches the live server unless -S names a socket.
                # -L and env -u TMUX do not. Checked even when TMUX is cleared.
                if (base in {"tmux", "$MUX", "$mux", "$TMUX_BIN"} and active
                        and tmux_kill_server_without_socket_path(args)):
                    return True
                if base in shells:
                    for key in inputs:
                        stdin_env[key] = active, safe
                    for i, option in enumerate(args[:-1]):
                        if option == "--command" or re.match(r"^-[^-]*c", option):
                            # A mention inside -c belongs to that shell, at its own position.
                            outer = inherited or bool(mentions - {index + i + 2})
                            if inspect_tmux(args[i + 1], depth + 1, outer, safe):
                                return True
                            break
                    else:
                        if active and not safe and not inputs:
                            return True
                elif base == "eval":
                    # eval runs in this shell, so its declarations survive the call.
                    state = [] if not local and index == 0 else None
                    if args[:1] == ["--"]:
                        args = args[1:]
                    if inspect_tmux(" ".join(args), depth + 1, active, safe, state):
                        return True
                    if state is not None:
                        active, cleared, pending = state
                elif active and not safe and tmux_mutates_default(args):
                    return True
                elif active and not safe:
                    # Aliases, abbreviations and computed executables need isolation too.
                    if (base != "tmux" and "$" not in base) or tmux_default_command(args) is not None:
                        return True
                break
            else:
                if active and not tmux_cleared(words, cleared):
                    return True
        if separator in {"(", "{"}:
            # Function-local declarations end at the closing brace. Plain groups share state.
            scoped = separator == "(" or tokens[end - 2:end] == ["(", ")"] or words[:1] == ["function"]
            stack.append((active, cleared) if scoped else None)
        elif separator in {")", "}"} and stack:
            scope = stack.pop()
            if scope:
                if pending and not cleared:
                    return True
                active, cleared = scope
                pending = False
    if eval_state is not None:
        eval_state[:] = active, cleared, pending
    elif pending and not cleared:
        return True
    return any(inspect_tmux(program, depth + 1, *stdin_env.get(i, (active, cleared)))
               for i, program in enumerate(programs))


def inspect(source, depth=0, inherited=()):
    if depth > MAX_DEPTH:
        raise ValueError("shell nesting exceeds classifier depth")
    executable, data, programs = without_heredoc_data(source)
    tokens = tokenize(executable)
    program_ambient = tuple(tokens) + inherited if programs else ()
    if data:
        inherited += data
        for body in command_substitutions(executable):
            if inspect(body, depth + 1, inherited):
                return True

    for index, token in enumerate(tokens):
        base = os.path.basename(token)
        if base in shells and command_position(tokens, index):
            end = segment_end(tokens, index)
            cursor = index + 1
            while cursor + 1 < end:
                option = tokens[cursor]
                if (
                    (
                        option.startswith("-")
                        and not option.startswith("--")
                        and "c" in option[1:]
                    )
                    or option == "--command"
                ):
                    body_index = cursor + 1
                    ambient = tuple(
                        value for token_index, value in enumerate(tokens)
                        if token_index != body_index
                    ) + tuple(inherited)
                    if inspect(tokens[body_index], depth + 1, ambient):
                        return True
                    break
                cursor += 1
        elif base == "eval" and command_position(tokens, index):
            end = segment_end(tokens, index)
            if index + 1 < end:
                body_indices = set(range(index + 1, end))
                ambient = tuple(
                    value for token_index, value in enumerate(tokens)
                    if token_index not in body_indices
                ) + tuple(inherited)
                if inspect(
                    " ".join(tokens[index + 1:end]), depth + 1, ambient
                ):
                    return True
        elif base == "ssh" and command_position(tokens, index):
            remote = ssh_remote_body(tokens, index)
            if remote and inspect(remote, depth + 1):
                return True

    for index, token in enumerate(tokens):
        if os.path.basename(token) not in killers or not command_position(tokens, index):
            continue
        parsed = full_pattern(tokens, index)
        if parsed is None:
            continue
        pattern_index, pattern = parsed
        if not pattern:
            continue
        if any(
            (
                other_index != pattern_index
                and pattern in other
            )
            for other_index, other in enumerate(tokens)
        ) or any(
            pattern in other for other in inherited
        ):
            return True
    return any(inspect(program, depth + 1, program_ambient) for program in program_inputs(programs))


try:
    literal_command = command.replace("'", "").replace('"', "").replace("\\", "")
    if "systemctl" in literal_command and inspect_systemctl(command):
        sys.exit(12)
    with os.fdopen(3) as stream:
        original = stream.read()[:-1]  # Remove the here-string's final newline.
    if "TMUX_TMPDIR" in original and inspect_tmux(original):
        sys.exit(13)
    if sys.argv[3] == "true" and starts_stdin_shell(original):
        sys.exit(14)
    matched = inspect(command)
except (ValueError, IndexError) as exc:
    # Only a fixed scanner sentence may be named. Anything else, including a
    # message that might carry command text, stays an unnamed refusal.
    reason = str(exc).split("\n", 1)[0]
    if reason in {
        "ambiguous heredoc continuation",
        "missing heredoc body",
        "unsupported heredoc delimiter",
        "unterminated heredoc",
        "unterminated heredoc backtick",
        "unterminated heredoc or subshell",
        "unterminated heredoc substitution",
    }:
        print(reason)
    sys.exit(11)
print("__bash_command_guard_scan_ok__")
sys.exit(10 if matched else 0)
PY
}

run_guard_scanner classify_execution_output_risks
if [ "$SCAN_RC" -eq 14 ]; then
    is_agy_hook && emit_deny 'The shell guards do not check manage_task input. Pass a command with -c or run a script file.'
    emit_deny 'Codex does not run PreToolUse on write_stdin. Pass a command with -c or run a script file.'
elif [ "$SCAN_RC" -eq 13 ]; then
    emit_deny '$TMUX overrides TMUX_TMPDIR and can target the operator pane. Use tmux -S <private-socket> …'
elif [ "$SCAN_RC" -eq 12 ]; then
    emit_deny "- 稼働確認は systemctl is-active <unit> / systemctl --user is-active <unit> を使おう。\n- ログ確認は journalctl -u <unit> を使おう。\n次これで行こう。"
elif [ "$SCAN_RC" -eq 10 ]; then
    emit_deny "- pkill/pgrep -f の literal pattern が同じ実行 command に再出現する。myscrip[t].py の bracket 形か PID file を使おう。\n次これで行こう。"
elif [ "$SCAN_RC" -eq 11 ]; then
    case "$SCAN_OUT" in
        "ambiguous heredoc continuation"|"missing heredoc body"|"unsupported heredoc delimiter"|"unterminated heredoc"|"unterminated heredoc backtick"|"unterminated heredoc or subshell"|"unterminated heredoc substitution")
            refuse_tool "heredoc could not be parsed (${SCAN_OUT}); refused, write the text with a file tool or use a different delimiter"
            ;;
        *)
            refuse_tool "bash command guard execution-output classification failed; refusing tool execution"
            ;;
    esac
elif [ "$SCAN_RC" -ne 0 ]; then
    refuse_tool "bash command guard execution-output classification failed; refusing tool execution"
fi

# ----------------------------------------
# Refuse `sops exec-env` when its input is not a flat mapping (gh #156).
#
# `sops exec-env` cannot export nested mappings/lists. Worse, sops includes the
# decrypted value in its own type-error text. Inspect only the encrypted YAML
# structure here, before sops can run; encrypted values remain encrypted while
# key names and container types are readable. Parser/YAML diagnostics are
# suppressed because this guard must never turn an error path into an output
# channel.
#
# Exit status:
#   0  no exec-env invocation, or every inspected file is a flat mapping
#   10 at least one inspected file contains a nested mapping/list
#   11 target/path/YAML could not be inspected safely (fail closed)
classify_sops_exec_env_targets() {
    [[ "$CMD" == *'<<'* || "$DEOBF" == *sops* || "$DEOBF" == *exec-env* ]] \
        || { printf '%s\n' "$GUARD_SCAN_OK"; return 0; }
    # `sops edit` never decrypts into the process environment and needs no
    # structure classification. Keep that remediation usable if PyYAML is
    # unavailable. Any command that also contains exec-env takes the slow path.
    if [[ "$CMD" != *'<<'* && "$DEOBF" != *exec-env* ]] \
       && [[ "$DEOBF" =~ (^|[[:space:]])([^[:space:]]*/)?sops[[:space:]]+edit([[:space:]]|$) ]]; then
        printf '%s\n' "$GUARD_SCAN_OK"
        return 0
    fi
    guard_timeout python3 -B - "$SHELL_CMD" "$GUARD_HOOKS" 2>/dev/null <<'PY'
import os
import re
import shlex
import stat
import sys

sys.path.insert(0, sys.argv[2])
from guard_heredocs import shell_sources

cmd = sys.argv[1]
nested = False
unsupported = False
target_count = 0
MAX_FILE_BYTES = 1024 * 1024
MAX_TARGETS = 8
MAX_SHELL_DEPTH = 8
flag_with_value = {"--user", "--keyservice"}
flag_without_value = {
    "--background",
    "--pristine",
    "--enable-local-keyservice",
}
shells = {"bash", "sh", "dash", "zsh", "ksh"}
control_tokens = {";", "&&", "||", "|", "&", "(", ")"}
dynamic_chars = "$`*?[{"
nonexecuting_contexts = {
    "echo", "printf", "git", "grep", "rg", "sed", "awk", "ls", "stat"
}

def tokenize(command):
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    # A command after a heredoc must not inherit git/printf's argument context.
    return [";" if "\n" in t and not t.strip(";&|()\n") else t for t in lexer]

def command_segment_start(tokens, index):
    cursor = index
    while cursor > 0 and tokens[cursor - 1] not in control_tokens:
        cursor -= 1
    return cursor

def is_command_position(tokens, index):
    start = command_segment_start(tokens, index)
    if index == start:
        return True
    prefix = tokens[start:index]
    assignment = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
    if all(assignment.match(token) for token in prefix):
        return True
    if prefix and os.path.basename(prefix[0]) in {
        "command", "env", "exec", "nohup", "sudo", "timeout"
    }:
        return all(
            token.startswith("-") or assignment.match(token)
            for token in prefix[1:]
        )
    return False

def is_nonexecuting_context(tokens, index):
    start = command_segment_start(tokens, index)
    return start < index and os.path.basename(tokens[start]) in nonexecuting_contexts

def has_active_substitution(command):
    single = False
    escaped = False
    index = 0
    while index < len(command):
        char = command[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\" and not single:
            escaped = True
            index += 1
            continue
        if char == "'":
            single = not single
            index += 1
            continue
        if not single and (
            char == "`"
            or command.startswith("$(", index)
            or command.startswith("<(", index)
            or command.startswith(">(", index)
        ):
            return True
        index += 1
    return False

def has_unquoted_newline(command):
    single = False
    double = False
    escaped = False
    for char in command:
        if escaped:
            escaped = False
            continue
        if char == "\\" and not single:
            escaped = True
            continue
        if char == "'" and not double:
            single = not single
            continue
        if char == '"' and not single:
            double = not double
            continue
        if char == "\n" and not single and not double:
            return True
    return False

def inspect_command(command, depth=0):
    global nested, unsupported, target_count
    try:
        # Keep programs supplied on stdin distinct from the invoking command.
        command = "\n;\n".join(shell_sources(command, depth))
        active_substitution = has_active_substitution(command)
        tokens = tokenize(command)
    except ValueError:
        unsupported = True
        return

    # A quoted shell -c body is one outer token; inspect that body as the
    # command it actually is, rather than allowing it to hide exec-env.
    for index, token in enumerate(tokens):
        if (
            index >= 2
            and tokens[index - 1] in {"-c", "-lc", "-ic"}
            and os.path.basename(tokens[index - 2]) in shells
        ):
            if depth >= MAX_SHELL_DEPTH:
                unsupported = True
            else:
                inspect_command(token, depth + 1)

    # eval interprets its argument as shell source. Inspect it exactly like a
    # shell -c body, regardless of wrapper position.
    for index, token in enumerate(tokens[:-1]):
        if os.path.basename(token) == "eval":
            if depth >= MAX_SHELL_DEPTH:
                unsupported = True
            else:
                inspect_command(tokens[index + 1], depth + 1)

    for index, token in enumerate(tokens):
        if (
            os.path.basename(token) != "sops"
            or (
                not is_command_position(tokens, index)
                and is_nonexecuting_context(tokens, index)
            )
        ):
            continue
        if index + 1 >= len(tokens):
            unsupported = True
            continue
        subcommand = tokens[index + 1]
        if subcommand == "edit":
            continue
        if subcommand != "exec-env":
            # The two-command policy permits only edit and exec-env. Dynamic
            # or otherwise unknown subcommands cannot be proven safe.
            unsupported = True
            continue
        # Substitution makes an actual invocation's executable, target, or
        # consumer mutable after inspection. Do not apply that verdict merely
        # because unrelated orchestration or prose contains the substring
        # "sops" somewhere else in the command.
        if active_substitution:
            unsupported = True
            continue
        # An outer newline can replace the file between classification and
        # execution, just like ";" / "&&". A newline inside the quoted consumer
        # is data for sops' inner shell and is safe at this classification layer.
        # Judge this only after finding an executable invocation: prose, prompt
        # filenames, and multi-line orchestration that merely contain "sops"
        # must not make every Bash call uninspectable.
        if has_unquoted_newline(command):
            unsupported = True
            continue
        # A compound shell command can replace the checked path before sops
        # opens it. The inner exec-env consumer stays one quoted token and is
        # therefore unaffected by this outer-control-token check.
        if any(token in control_tokens for token in tokens):
            unsupported = True
            continue
        target_count += 1
        if target_count > MAX_TARGETS:
            unsupported = True
            continue
        cursor = index + 2
        target = None
        while cursor < len(tokens):
            candidate = tokens[cursor]
            if candidate in flag_with_value:
                cursor += 2
                continue
            if candidate in flag_without_value or any(
                candidate.startswith(flag + "=") for flag in flag_with_value
            ):
                cursor += 1
                continue
            if candidate == "--":
                cursor += 1
                continue
            if candidate.startswith("-"):
                unsupported = True
                break
            target = candidate
            break

        # A dynamic/globbed path cannot be inspected before shell expansion.
        if (
            target is None
            or any(char in target for char in dynamic_chars)
            or not os.path.isabs(target)
        ):
            unsupported = True
            continue
        try:
            import yaml
            from yaml.nodes import MappingNode, ScalarNode
            from yaml.tokens import AliasToken, AnchorToken

            before = os.lstat(target)
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE_BYTES:
                unsupported = True
                continue
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(target, flags)
            opened = os.fstat(descriptor)
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_size > MAX_FILE_BYTES
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
            ):
                os.close(descriptor)
                unsupported = True
                continue
            with os.fdopen(descriptor, encoding="utf-8") as handle:
                source = handle.read()
            yaml_tokens = 0
            for yaml_token in yaml.scan(source):
                yaml_tokens += 1
                if yaml_tokens > 10000 or isinstance(
                    yaml_token, (AnchorToken, AliasToken)
                ):
                    unsupported = True
                    break
            if unsupported:
                continue
            document = yaml.compose(source)
            after = os.stat(target, follow_symlinks=False)
            if (
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                != (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
            ):
                unsupported = True
                continue
        except Exception:
            unsupported = True
            continue
        if not isinstance(document, MappingNode):
            unsupported = True
            continue
        for key_node, value_node in document.value:
            if not isinstance(key_node, ScalarNode):
                unsupported = True
                break
            if key_node.value != "sops" and not isinstance(value_node, ScalarNode):
                nested = True

        # sops passes its command argument to a shell. Treat that argument as
        # another bounded shell body so an allowed flat outer target cannot
        # carry an unclassified nested invocation.
        if cursor + 1 < len(tokens):
            inner = tokens[cursor + 1]
            if depth >= MAX_SHELL_DEPTH:
                if "sops" in inner or "exec-env" in inner:
                    unsupported = True
            else:
                inspect_command(inner, depth + 1)

    # Dynamic executable construction must not turn exec-env into an orphan
    # token that escapes the direct `sops` scan above.
    for index, token in enumerate(tokens):
        if token == "exec-env" and (
            index == 0
            or (
                os.path.basename(tokens[index - 1]) != "sops"
                and any(char in tokens[index - 1] for char in dynamic_chars)
                and is_command_position(tokens, index - 1)
            )
        ):
            unsupported = True

inspect_command(cmd)

if nested:
    sys.exit(10)
if unsupported:
    sys.exit(11)
print("__bash_command_guard_scan_ok__")
sys.exit(0)
PY
}

run_guard_scanner classify_sops_exec_env_targets
SOPS_TARGET_CLASS=$SCAN_RC
case "$SOPS_TARGET_CLASS" in
    0) ;;
    10)
        emit_deny "- nested/complex value を含む SOPS file は sops exec-env で処理せず、sops edit で flat mapping に再構成しよう。\n次これで行こう。"
        ;;
    11)
        emit_deny "- sops exec-env の対象 file を安全に検査できない。absolute literal path の flat mapping にするか、sops edit で構造を確認・再構成しよう。\n次これで行こう。"
        ;;
    *)
        guard_scan_failed "sops exec-env target classification"
        ;;
esac

# ----------------------------------------
# Pattern → alternative action catalog.
# Format: <regex>:::<terse alternative action>[:::<flags>]
# Reason field is action-only: tells the agent what to do, not what was wrong.
# flags (optional, comma-separated):
#   meta → non-reading verbs on the operand are allowed for THIS pattern: pure
#          metadata (test/[/ls/find/stat/git status) plus literal-print verbs
#          (echo/printf, which print their args and cannot read file content).
#          Actual readers (cat/grep/python -c …) stay blocked regardless of verb.
# ----------------------------------------
declare -a PATTERNS_REASONS=(
    # === A 系 ===
    'sops[[:space:]]+(-d|--decrypt)([[:space:]]|$):::sops edit <file> または sops exec-env <file> '"'"'<cmd>'"'"' で行ける'
    'docker[[:space:]]+(container[[:space:]]+)?inspect.*--format.*\.Config\.Env:::compose env_file 経由か sops exec-env で env 参照'
    'env[[:space:]]*\|[[:space:]]*(grep|awk|sed|fgrep|egrep|rg|tr|head|tail):::env | cut -d= -f1 で key 名のみ。値は tool output に出さず repo-baked consumer へ注入'
    'bash[[:space:]]+-x.*(printf|echo).*\$[A-Z_]+:::set +x で expansion 抑制、必要なら [ -n "\$X" ] && echo set で bool 確認'
    # L47 (cat .env|.aws/credentials) は下記 cred-file-read 統合 pattern が subsume、 ack 経路一本化のため削除
    '(^|[^a-zA-Z_/])(head|tail)([[:space:]]+[^[:space:]&|;<>]+)+\.enc\.(yaml|json):::sops edit でそのまま開ける、preview 不要'
    'curl.*(-H[[:space:]]|--header[[:space:]]).*Bearer[[:space:]]+[A-Za-z0-9_+/=-]{30,}:::-H "Authorization: Bearer \$TOKEN" で env 経由 (cmdline 焼付回避)'
    'rclone.*--s3-access-key-id[[:space:]]+[A-Za-z0-9]+:::sops exec-env r2.enc.yaml '"'"'rclone ...'"'"' で env 経由'
    # 2026-05-03 incident #14: rclone -vv が "Setting access_key_id=..." を plaintext で log 出力
    # → verbose flag が env 値 expose、sops exec-env 組合せで credential leak path
    'rclone[[:space:]].*([[:space:]]|^)(-vv|-vvv|--verbose|-d|--debug)([[:space:]]|$):::rclone は plain (no -v) か -v 単発以下に。-vv/--debug は env 値 plaintext print。進捗 monitor は --stats=15s --progress 単独で十分'
    'curl.*\?api[_-]?key=:::-H "Authorization: Bearer \$KEY" で URL log 焼付回避'
    # L55 (tail rclone.conf|.netrc|.aws/credentials) は下記 cred-file-read 統合 pattern が subsume
    # 2026-05-11 incident #21: Read tool で .env 全 dump、 7 key 漏洩。 Bash 経路も同 risk
    # → cat/head/tail/less/more/bat の credential file 直接 dump を統合 block
    '(^|[^a-zA-Z_/])(cat|head|tail|less|more|bat)[[:space:]]+[^|]*?(/\.env([[:space:]]|$|\.[A-Za-z0-9_-]+([[:space:]]|$))|rclone\.conf|/\.netrc|/\.aws/credentials|\.cloudflared/[^[:space:]]+\.json|\.pem([[:space:]]|$)|\.key([[:space:]]|$)|\.p12([[:space:]]|$)|\.pfx([[:space:]]|$)):::key 名のみ取得し、値は sops exec-env <file> <repo-baked-consumer> で tool output に出さず使用:::tmpl'
    # 2026-05-13 incident #22: Magi 2 agent が `grep KEY .env` 実行、 マッチ行全体が stdout に出て value 露出
    # 旧 comment 「grep -n KEY .env で line 番号のみ」 は誤、 grep default は match line 全文表示で value 焼く
    # → grep/egrep/fgrep/rg/awk/sed の credential file 直接 read も block、 ack-bypass 経路一本化
    '(^|[^a-zA-Z_/])(grep|egrep|fgrep|rg|awk|sed)[[:space:]]+[^|]*?(/\.env([[:space:]]|$|\.[A-Za-z0-9_-]+([[:space:]]|$))|rclone\.conf|/\.netrc|/\.aws/credentials|\.cloudflared/[^[:space:]]+\.json|\.pem([[:space:]]|$)|\.key([[:space:]]|$)|\.p12([[:space:]]|$)|\.pfx([[:space:]]|$)):::件数のみ確認または key 名のみ列挙し、値は sops exec-env <file> <repo-baked-consumer> で非表示使用:::tmpl'
    # 2026-06-27 issue #36 (cross-family red-team, all Claude lenses missed):
    # 上記 cat/grep 統合 pattern は slash-prefixed path (/.env) と enumerated reader
    # (cat/head/grep/awk/...) 限定。 → `cat .env` / `grep KEY .env` (bare relative)、
    # `python3 -c 'open(".env").read()'` / node / ruby 等 non-enumerated reader が
    # すり抜け。 reader 非依存・basename ベースで credential file operand (.env / .env.*
    # / credentials.<ext>) を捕捉する補完層。 leading/trailing は path 境界 (空白・引用符
    # ・/・( ・= ・`<` redirection (codex #42: cat<.env 無空白 redirect) ・shell metachar)
    # に固定し、 `printenv` / `exec-env` / `environment.md`
    # / `.environment` / `echo "loading credentials"` 等 substring 'env'/'credentials'
    # の誤爆を回避 (literal '.env' = dot 必須、 credentials は拡張子必須)。
    '(^|[[:space:]/"(=;|&<'\''])(\.env(\.[A-Za-z0-9_-]+)*|credentials\.[A-Za-z0-9_-]+)([[:space:]/")><;|&'\'']|$):::credential file 直接読みは禁止。key 名のみ列挙し、値は sops exec-env <file> <repo-baked-consumer> で非表示使用:::meta,tmpl'
    '(^|[[:space:]/"(=;|&<'\''])(rclone\.conf|\.netrc|\.aws/credentials|\.cloudflared/[^[:space:]/")><;|&'\'']+\.json|[^[:space:]/")><;|&'\'']+\.(pem|key|p12|pfx))([[:space:]/")><;|&'\'']|$):::credential-bearing file 直接読みは禁止。metadata のみ確認し、実使用は値を tool output に出さない consumer 経由:::meta'
    'sops[[:space:]]+exec-env[[:space:]].+['\''"].*[[:space:]]*(curl|wget|http|axios)[[:space:]]:::scripts/ に repo-baked script 置いて sops exec-env <file> <script-path> で呼ぶ'

    # === B 系 (#B1-B15) ===
    # 2026-05-31 issue #10: keyword-gated だと `printenv MARS_POSTGRES_URL` (KEY/TOKEN 等
    # を含まない secret var 名) や `printenv | grep -i postgres` がすり抜け。 L45 (env) と
    # 対称に target-agnostic 化 — printenv の任意 var print / 任意 filter pipe / bare dump を捕捉。
    'printenv([[:space:]]+[A-Za-z_][A-Za-z0-9_]*|[[:space:]]*\||[[:space:]]*$):::env | cut -d= -f1 で key 名のみ。設定確認は [ -n "$X" ] && echo set'
    'echo[[:space:]].*\$\{?[A-Z_]*(TOKEN|PASSWORD|PASSWD|SECRET|CRED)[A-Z_]*\}?:::[ -n "\$X" ] && echo set で bool 確認'
    'printf.*\$\{?[A-Z_]*(TOKEN|PASSWORD|PASSWD|SECRET|CRED)[A-Z_]*\}?:::[ -n "\$X" ] && echo set で bool 確認'
    '(declare|typeset|export)[[:space:]]+-p[[:space:]]+[A-Z_]*(KEY|TOKEN|PASSWORD|PASSWD|SECRET|CRED)[A-Z_]*([[:space:]]|$):::env | cut -d= -f1 で key 名のみ取れる'
    # 2026-05-31 issue #10: set-pipe を任意 filter target に broaden (旧 grep|head|tail|awk|sed
    # 限定だと `set | rg postgres` 等がすり抜け)。 bare `set` 検出は `set -e`/`set -x` を誤爆
    # しないよう ($|;|\n) 終端を維持。
    '(^|;|&&|[[:space:]])set[[:space:]]*($|;|\n)|(^|;|&&|[[:space:]])set[[:space:]]*\|:::env | cut -d= -f1 で key 名のみ取れる (set は env+func 全 dump で過剰)'
    '(^|[^a-zA-Z_/])cat[[:space:]]+/proc/[^[:space:]]+/environ:::ps -o pid,comm で代替 (argv も env も出さない)'
    '(^|[^a-zA-Z_/])ps[[:space:]]+[a-z]*e[a-z]*([[:space:]]|$)|(^|[^a-zA-Z_/])ps[[:space:]]+-o[[:space:]]+[a-z,]*environ:::ps -o pid,comm で env も argv も出さずに取れる'
    # 2026-09-24 issue #316: ps の args/cmd/command 列と BSD 形式 (a/x を含む dashless
    # cluster) は、同一 user の任意
    # プロセスの argv を出す。credential を argv で受け取る呼び出し (psql/mysql/curl -u/
    # rclone 等) の値がそこに乗るため、env 列だけ塞いでも同じ出口から漏れる。
    # 直前の 2 rule が代替として args を勧めていたのが #316 の直接原因だったので、
    # 文面の修正と合わせてここで形自体を止める。
    # 列指定の綴りは -o / -eo / -ocmd / --format / --format= と複数あり、後ろが空白でも
    # pipe でも付着でも成立する。綴りを列挙すると取りこぼすので、ps の呼び出しに argv を出す
    # 列名が現れること自体を見る。
    # 列名の前方境界は捨てる。列指定の綴りは -o / -eo / -ocmd / -Oargs / ocmd / kcmd /
    # --format= と多様で、綴りを追うと必ず取りこぼす (round1 で 8 系統、round2 で更に発覚)。
    # comm / ucomm は cmd も args も含まないので当たらない。ただし ucmd は comm の alias
    # (コマンド名のみで argv は出さない) にも関わらず cmd を含むため deny 側に落ちる。
    # argv は出ないので実害はなく、同じものは comm で取れる。fail-closed 側の誤爆として許容する。
    '(^|[^a-zA-Z_/])ps[[:space:]][^|;&]*(args|cmd|command)([^a-zA-Z]|$):::ps -o pid,comm で argv を出さずに取れる。特定 process の id だけなら pgrep -f の bracket 形'
    # BSD の format letter は ps 直後の token に限って見る。segment 全体に広げると
    # user= や args.txt のような値の文字を拾って metadata 取得まで止まるため、意図的に固定。
    '(^|[^a-zA-Z_/])ps[[:space:]]+[a-z]*[axuwsvf][a-z]*([[:space:]]|[;|&<>]|$):::ps -o pid,comm で argv を出さずに取れる。DB の接続元は pg_stat_activity 側で見る'
    # -f / -F は後続 token にも来る (ps -e -f)。dash 付き token を segment 全体で見る。
    # --format は先頭が -- なので [a-zA-Z]* が - を食えず、ここには当たらない。
    '(^|[^a-zA-Z_/])ps[[:space:]]+([^|;&]*[[:space:]])?-[a-zA-Z]*[fF][a-zA-Z]*([[:space:]]|[;|&<>]|$):::ps -o pid,comm で argv を出さずに取れる。DB の接続元は pg_stat_activity 側で見る'
    '(^|[^a-zA-Z_/])pgrep[[:space:]]+([^|;&]*[[:space:]])?(-[a-zA-Z]*a[a-zA-Z]*|--list-full)([[:space:]]|$):::pgrep -f の bracket 形で id のみ取る。-a は cmdline 全体を出す'
    'sops[[:space:]]+exec-env[[:space:]].+['\''"][[:space:]]*(python[3]?|node|deno|bun|ruby|perl|php|bash|sh|dash|zsh)[[:space:]]+-[ce]([[:space:]]|$):::scripts/ に repo-baked script 置いて sops exec-env <file> <script-path> で呼ぶ'
    'sops[[:space:]]+exec-env[[:space:]].+[^a-zA-Z_]eval[[:space:]]:::eval 抜きで script 化、sops exec-env <file> <script-path>'
    'sops[[:space:]]+exec-env[[:space:]].+['\''"][^'\''"]*[[:space:]]>[[:space:]]*[^[:space:]&|]:::redirect は plain text のみ、credential 値は file 化しない'
    'env[[:space:]]+>[[:space:]]*[^[:space:]&|]:::env | cut -d= -f1 > file で key 名のみ retain'

    # 2026-05-04 incident #15: docker exec <container> env が container 内 env 全 dump
    # POSTGRES_PASSWORD 直撃、container 起動時の compose env_file → env 経路で内部に焼付済値を host scope に出した
    # → key 名のみ取得は cut -d= -f1、値要なら sops exec-env 経由で対象 env 注入
    'docker[[:space:]]+(container[[:space:]]+)?exec[[:space:]].+[[:space:]]env([[:space:]]*$|[[:space:]]+\|[[:space:]]*(grep|awk|sed|fgrep|egrep|rg|tr|head|tail)):::docker exec <ct> env | cut -d= -f1 で key 名のみ、値必要なら sops exec-env <file> '"'"'docker exec <ct> sh -c "..."'"'"' 経由'

    # === C 系 (#24-34、 2026-05-27 cli internal credential dump) ===
    # 既存 cat/head/tail rclone.conf は file 直接 read を block 済、 C 系は cli 内蔵 dump コマンド経路
    # incident #24 (= rclone config show で R2 secret 全 plain stdout、 acusis-migration R2 setup で踏んだ)
    # を契機に、 同種 cli internal dump コマンドを preemptive enum

    # incident #24: rclone config show/dump で secret_access_key 平文 stdout
    'rclone[[:space:]]+config[[:space:]]+(show|dump)([[:space:]]|$):::rclone listremotes で remote 名のみ確認し、値は表示しない'

    # preemptive #25: aws configure get/list で AWS SecretAccessKey 平文 stdout
    'aws[[:space:]]+configure[[:space:]]+(get|list)([[:space:]]|$):::aws configure list-profiles で profile 名のみ確認'

    # preemptive #26: gh auth token で GitHub PAT 平文 stdout
    'gh[[:space:]]+auth[[:space:]]+token([[:space:]]|$):::gh auth status で login 状態のみ確認'

    # preemptive #27: gcloud auth print-(access|identity|refresh)-token で credential 平文 stdout
    'gcloud[[:space:]]+auth[[:space:]]+print-(access-token|identity-token|refresh-token)([[:space:]]|$):::gcloud auth list で account 名のみ確認'

    # preemptive #28: doctl auth list/token で DigitalOcean PAT 平文 stdout
    'doctl[[:space:]]+auth[[:space:]]+(list|token)([[:space:]]|$):::doctl account get で account metadata のみ確認'

    # preemptive #29: kubectl config view --raw で client-cert + bearer token 全 dump (--raw が sanitize 解除)
    'kubectl[[:space:]]+config[[:space:]]+view.*--raw:::kubectl config view (--raw 抜き) で sanitized metadata のみ確認'

    # preemptive #30: kubectl get secret -o yaml/json で base64-encoded secret 全 dump (= base64 -d で trivial 復元)
    'kubectl[[:space:]]+get[[:space:]]+secret.*-o[[:space:]]+(yaml|json):::kubectl get secret で metadata のみ確認'

    # preemptive #31: docker secret/config inspect で stored credential 露出
    'docker[[:space:]]+(secret|config)[[:space:]]+inspect([[:space:]]|$):::docker (secret|config) ls で ID のみ確認'

    # preemptive #32: flyctl auth token で Fly.io PAT 平文 stdout
    'flyctl[[:space:]]+auth[[:space:]]+token([[:space:]]|$):::flyctl auth whoami で login 状態のみ確認'

    # preemptive #33: vercel env pull で env 全 download to .env (file 経路だが downstream cat で leak risk 同等)
    'vercel[[:space:]]+env[[:space:]]+pull([[:space:]]|$):::vercel env ls で key 名のみ確認。agent tool output への download はしない'

    # preemptive #34: pass show / pass -c で stored credential 平文 stdout (-c は clipboard だが pipe で stdout 化可)
    'pass[[:space:]]+(show|-c)([[:space:]]|$):::pass ls で entry 名のみ確認'

    # === D 系 (#35、 2026-05-31 DSN-with-creds-in-argv) ===
    # issue #6 / #8 incident 群: password 入り DSN URI を psql 等の argv に直書きすると
    # (a) process-listing (ps aux | grep) で argv の password が露出、 (b) command 自体が
    # 焼き付く。PostScrub のパスワード付き DSN 検出に対応する事前チェック。
    # `psql "$POSTGRES_URL"` 等の env 展開形は command text に password literal を含まない
    # ので誤爆しない — literal な user:pass@ を書いた時だけ発火。
    '(postgres(ql)?|mysql|mongodb(\+srv)?|redis|amqp|libsql)://[^:/@[:space:]]+:[^@[:space:]]+@:::password 入り DSN を argv に直書きせず、 sops exec-env <file> '"'"'psql "\$POSTGRES_URL" ...'"'"' で env 経由注入 (argv に password を出さない)'
)

VIOLATION_FOUND=0
VIOLATION_MSGS=""

# metadata allow (issue #36 REVISE, MED): basename-based cred-file pattern は
# operation 非依存なので `test -f .env` / `ls .env` / `git status -- .env` /
# `find . -name .env` / `stat .env`、 さらに literal を print するだけの
# `echo "loading .env"` / `printf "%s" .env` まで over-block する。 → 先頭が
# (optional `env [VAR=val]...` prefix 付き) non-reading verb で、 かつ read を
# chain しうる operator (pipe/;/&&/`/$(/-exec) を含まない時のみ、 flags に `meta`
# を持つ pattern を skip。 echo/printf は arg を print するだけで file 内容を読めない
# ので安全 (`echo $(cat .env)` は $( 除外で依然 block)。 read verb (cat/grep/
# python -c ...) や chained read (`ls .env && cat .env`) は依然 block (= 安全側)。
META_ALLOW=0
# Allowed raw shape (#487): ONE line of printable text (tab allowed). grep matches per
# line, so a newline (or \r, line continuation, heredoc) would let one harmless line allow
# the rest; the -m/--body scrub can swallow a newline or $( from SCRUBBED/DEOBF.
_META_RAW_SHAPE='^([^[:cntrl:]]|'$'\t'')*$'
# Parens and braces: `<(cat f)`, `{-exec,cat}`, `"${X@P}"` run or build words the checks
# cannot see. They are allowed only as quoted literals: then the whole command must be
# plain chars, '...' spans and "..." spans with no $ or \ (nothing expands), else no allow.
_META_GROUP='[(){}]'
_META_QUOTED_ONLY="^([^'\"\\\\\$(){}]|'[^']*'|\"[^\"\\\\\$]*\")*\$"
# bash splits words only on space and tab; [[:space:]] would also take U+3000 etc.
_META_SP='[ '$'\t'']'
_META_LEAD="^${_META_SP}*(env${_META_SP}+)?([A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_./:,@%+-]*${_META_SP}+)*"
if guard_match "$DEOBF" '^[[:space:]]*(env[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*[[:space:]]+)*(test|\[|ls|find|stat|echo|printf|git[[:space:]]+status)([[:space:]]|$)' \
   && ! guard_match "$DEOBF" '[|;&`]|\$\(|-exec' \
   && ! guard_match "$CMD" '[|;&`]|\$\(|-exec' \
   && [[ "$CMD" =~ $_META_RAW_SHAPE ]] \
   && { ! [[ "$CMD" =~ $_META_GROUP ]] || [[ "$CMD" =~ $_META_QUOTED_ONLY ]]; } \
   && guard_match "$CMD" "${_META_LEAD}(test|\\[|ls|find|stat|echo|printf|git${_META_SP}+status)(${_META_SP}|\$)"; then
    # the raw command must start with the verb too: DEOBF drops quotes, so
    # `X="a ls" cat f` reads as `X=a ls cat f` there.
    META_ALLOW=1
fi
# find: every option must be a metadata predicate (-files0-from, -fprint, -ok … read or write).
# `\` and `$` can spell an option the token check cannot see (`\-ex\ec`, `$'\x2dexec'`).
# Only when find is the verb: `echo 'find -delete'` is prose.
if [ "$META_ALLOW" -eq 1 ] && guard_match "$CMD" "${_META_LEAD}find(${_META_SP}|\$)"; then
    # Split the raw command into find's real words (DEOBF went through the -m/--body
    # scrub, which can hide an option: `x-m "-files0-from" f`). A word is a run of plain
    # chars, '...' and "..." segments; '' adds empty text, quoted spaces stay inside.
    # What this cannot settle cancels the allow: unterminated quotes, unquoted \ $ < >
    # (escapes, expansions, redirections, `\-ex\ec`, `$'\x2dexec'`), $ or \ in "...".
    _meta_toks=(); _meta_w=''; _meta_in=0; _meta_rest=$CMD
    _META_SEG_SP='^[ '$'\t'']+'
    # bash separates words on space/tab only (U+3000 is an ordinary char); an unquoted
    # glob (* ? [) expands to words we cannot see, so it is not a plain char either.
    _META_SEG_PLAIN="^[^ "$'\t'"'\"\\\\\$<>*?[]+"
    _META_SEG_SQ="^'([^']*)'"
    _META_SEG_DQ="^\"([^\"\\\\\$]*)\""
    while [ -n "$_meta_rest" ]; do
        if [[ "$_meta_rest" =~ $_META_SEG_SP ]]; then
            [ "$_meta_in" -eq 1 ] && _meta_toks+=("$_meta_w"); _meta_w=''; _meta_in=0
        elif [[ "$_meta_rest" =~ $_META_SEG_PLAIN ]]; then
            # an unquoted # starting a word begins a comment
            [ "$_meta_in" -eq 0 ] && [[ "${BASH_REMATCH[0]}" == '#'* ]] && { META_ALLOW=0; break; }
            _meta_w+=${BASH_REMATCH[0]}; _meta_in=1
        elif [[ "$_meta_rest" =~ $_META_SEG_SQ ]] || [[ "$_meta_rest" =~ $_META_SEG_DQ ]]; then
            _meta_w+=${BASH_REMATCH[1]}; _meta_in=1
        else
            META_ALLOW=0; break
        fi
        _meta_rest=${_meta_rest:${#BASH_REMATCH[0]}}
    done
    [ "$_meta_in" -eq 1 ] && _meta_toks+=("$_meta_w")
    # walk positionally: a predicate that takes a value consumes the next word as data
    # (`-name '-foo'` is a pattern, not an option). An empty word elsewhere cancels.
    _meta_value=0
    for _tok in "${_meta_toks[@]}"; do
        if [ "$_meta_value" -eq 1 ]; then _meta_value=0; continue; fi
        [ -z "$_tok" ] && META_ALLOW=0
        case "$_tok" in
            -name|-iname|-path|-ipath|-type|-maxdepth|-mindepth|-newer|-mtime|-mmin|-size|-perm|-user|-group) _meta_value=1 ;;
            -print|-print0|-ls|-empty|-prune|-depth|-xdev|-mount|-follow|-not|-o|-a|-or|-and|-H|-L|-P|-[0-9]*) ;;
            -*) META_ALLOW=0 ;;
        esac
    done
fi

# template-file allow (FP regression from the #36 basename pattern, issue #47):
# .env.example / .sample / .template / .dist / .test / .local-example are credential
# TEMPLATES (no real secrets) — the Read-tool guard (credential_file_read_guard.sh)
# already exempts these suffixes. The #36 basename pattern over-blocks them for reader
# verbs (`cat .env.example`). Strip template-suffixed tokens (anchored at a token
# boundary so `.env.exampleXYZ` is NOT treated as a template) and re-test the basename
# pattern: exempt only if no real cred-file reference survives. Robust to mixed reads
# like `cat .env.example .env` — the real .env survives the strip and still blocks.
TEMPLATE_ALLOW=0
_CRED_BASENAME_RE='(^|[[:space:]/"(=;|&<'\''])(\.env(\.[A-Za-z0-9_-]+)*|credentials\.[A-Za-z0-9_-]+)([[:space:]/")><;|&'\'']|$)'
# terminator = the SAME boundary set the basename pattern uses; crucially it EXCLUDES
# '.', so a template token only counts when it is the FINAL filename segment. This
# blocks codex cross-family finding (issue #47): `.env.test.local` / `.env.example.bak`
# are NOT pure templates (real secrets possible) and must still block. `/` stays a
# terminator so `.env.example/.env` strips to `ENVTMPL/.env` whose inner real `.env`
# the re-test still catches.
if guard_match "$DEOBF" '\.env\.(example|sample|template|dist|test|local-example)([[:space:]/")><;|&'\'']|$)'; then
    _STRIPPED=$(echo "$DEOBF" | sed -E 's#\.env\.(example|sample|template|dist|test|local-example)([[:space:]/")><;|&'\'']|$)#ENVTMPL\2#g') \
        || guard_scan_failed "template-name strip"
    if ! guard_match "$_STRIPPED" "$_CRED_BASENAME_RE"; then
        TEMPLATE_ALLOW=1
    fi
fi

for entry in "${PATTERNS_REASONS[@]}"; do
    pattern="${entry%%:::*}"
    rest="${entry#*:::}"
    reason="${rest%%:::*}"
    flags=""
    [ "$rest" != "$reason" ] && flags="${rest#*:::}"
    # Match against SCRUBBED (literal form) OR DEOBF (de-obfuscated form) so the
    # common token-construction bypasses surface without losing quote-dependent
    # patterns that only match the literal form.
    if guard_match "$SCRUBBED" "$pattern" || guard_match "$DEOBF" "$pattern"; then
        if [ "$META_ALLOW" -eq 1 ] && [[ ",$flags," == *",meta,"* ]]; then
            hook_log "bash_command_guard" "ALLOW pure-metadata verb (meta flag) for cred-file pattern"
            continue
        fi
        if [ "$TEMPLATE_ALLOW" -eq 1 ] && [[ ",$flags," == *",tmpl,"* ]]; then
            hook_log "bash_command_guard" "ALLOW credential-template file (.env.example etc.) for cred-file pattern"
            continue
        fi
        VIOLATION_FOUND=1
        VIOLATION_MSGS="${VIOLATION_MSGS}- ${reason}\n"
        prefix=$(echo "$pattern" | head -c 40)
        hook_log "bash_command_guard" "matched pattern: ${prefix}..."
    fi
done

# ----------------------------------------
# Issue #361 (audit 2026-08-03 #1): credential VALUES are matched on the raw
# command, not SCRUBBED. The --body/--message/--title strip above exists so text
# that DESCRIBES a pattern does not trip command-shape rules; a value-shaped
# literal inside that text is still an outbound leak (gh/discord/git push it off
# the machine before any PostToolUse scrub can run). Files handed over with
# --body-file/--notes-file (any command), -F/--file (git commit/tag/notes and gh,
# where they mean "message from file") and `@file` arguments of upload commands
# (curl/wget/httpie/gh api) are read, bounded and text-only, and scanned too.
# ponytail: `--body "$(cat f)"` is not followed.
# Only the vendor/DSN/JWT shapes deny here; the generic KEY=<16+ chars> shape
# stays a scrub-side rule because build ids like CACHE_KEY=linux-build-x match it.
# ponytail: generic SECRET=<value> in a body still relies on the HMAC scrub.
# Placeholders and regex source text are exempted by the catalog's allowlist.
# ----------------------------------------
{ source "$GUARD_HOOKS/credential_patterns.sh" && [ "${#PATTERNS[@]}" -gt 0 ]; } \
    || guard_scan_failed "credential catalog load"
# Bash 3.2 expands Python sets as shell braces inside <(...). Keep both heredocs outside it.
body_file_paths() {
    guard_timeout python3 -IBS - "$CMD" "$GUARD_HOOKS" 2>/dev/null <<'PY'
import re, shlex, sys
# Per command segment, so `git status && grep -F p f` does not read f. The lexer
# keeps quoted text whole, so `-m 'a; b'` is one token, not a segment boundary.
OPS = {";", "&", "&&", "|", "||", "\n", ";;", "|&"}
VALUE_OPTS = {"-m", "--message", "-e", "--regexp", "-t", "--title", "-b", "--body"}
UPLOAD_FILE_OPTS = {"-T", "--upload-file", "--post-file", "--body-file"}
sources = [sys.argv[1]]
if "<<" in sys.argv[1]:
    sys.path.insert(0, sys.argv[2])
    from guard_heredocs import path_sources
    sources = path_sources(sys.argv[1])
all_toks = []
for source in sources:
    if not source:
        continue
    lex = shlex.shlex(source, posix=True, punctuation_chars=";&|\n<>")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""   # `a#; cat f` must not hide `cat f`
    try:
        all_toks.extend(list(lex))
    except ValueError:
        all_toks.extend(source.split())
    all_toks.append("\n")
segments, cur = [], []
for t in all_toks:
    if t in OPS or (t and set(t) <= set(";&|\n")):
        segments.append(cur)
        cur = []
    else:
        cur.append(t)
segments.append(cur)
for toks in segments:
    words = list(toks)
    while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words.pop(0)  # leading VAR=value assignments only
    if not words:
        continue
    head = words[0].rsplit("/", 1)[-1]
    sub = words[1] if len(words) > 1 else ""
    msg_file = (head == "git" and sub in ("commit", "tag", "notes")) or head == "gh"
    upload = head in ("curl", "wget", "http", "https") or (head == "gh" and sub == "api")
    if "--" in words:
        words = words[:words.index("--")]  # after `--` nothing is an option
    for i, t in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        prev = words[i - 1] if i else ""
        if prev in VALUE_OPTS:
            continue  # this token is the value of -m/-e/--title..., not a flag
        for flag in (("--body-file", "--notes-file", "-F", "--file") if msg_file else ("--body-file", "--notes-file")):
            if t == flag and nxt:
                print(nxt)
            elif t.startswith(flag + "="):
                print(t.split("=", 1)[1])
        if (msg_file or upload) and t == "<" and nxt:
            # stdin bodies: `--body-file - < f`, `-F- <f`, `-d@- <f`. Every
            # redirect target of these commands is scanned: detecting the stdin
            # marker has too many spellings (fail closed; `curl --version < f`
            # with a credential-shaped f is denied too).
            # The lexer splits only unquoted `<`, so `--data-raw '<x'` is literal.
            print(nxt)
        if not upload:
            continue
        # curl/wget/httpie read a file only for a leading @ (and not after
        # --data-raw/--form-string); gh api only for -F/--field key=@file.
        if head != "gh" and t.startswith("@") and prev not in ("--data-raw", "--form-string"):
            print(t[1:])
        elif head == "gh" and prev in ("-F", "--field") and "=@" in t:
            print(t.split("=@", 1)[1])
        elif head != "gh" and prev in ("-F", "--form"):
            m = re.match(r"^[^=]*=[@<]([^;]+)", t)   # name=@path / name=<path[;type=..]
            if m:
                print(m.group(1))
        elif prev == "--data-urlencode":
            m = re.match(r"^[^=@]*@(.+)$", t)         # @file / name@file
            if m:
                print(m.group(1))
        if prev in UPLOAD_FILE_OPTS and (prev != "-T" or head == "curl"):
            print(t)
        for opt in UPLOAD_FILE_OPTS:
            if opt.startswith("--") and t.startswith(opt + "="):
                print(t.split("=", 1)[1])
print("__bash_command_guard_scan_ok__")
PY
}
# agy starts hooks inside the plugin. Switch only after resolving the trusted
# helper directory and loading the scanner that imports third-party modules.
if is_agy_hook; then
    GUARD_HOOKS=$(cd "$GUARD_HOOKS" && pwd) || guard_scan_failed "hook root"
    parse_tool_cwd || guard_scan_failed "working directory"
    if [ -n "$CWD" ]; then cd -- "$CWD" || guard_scan_failed "working directory"; fi
fi
run_guard_scanner body_file_paths
[ "$SCAN_RC" -eq 0 ] || guard_scan_failed "body-file path scan"
BODY_FILE_PATHS="$SCAN_OUT"
RAW_SCAN="$CMD"
while IFS= read -r _bf; do
    _bf="${_bf/#\~/$HOME}"
    [ -f "$_bf" ] || continue
    guard_timeout grep -Iq . -- "$_bf" 2>/dev/null
    case $? in
        0) ;;
        1) continue ;;   # binary or empty
        *) guard_scan_failed "body-file read" ;;
    esac
    _bf_body=$(guard_timeout head -c 1048576 -- "$_bf" 2>/dev/null) || guard_scan_failed "body-file read"
    [ -n "$_bf_body" ] || guard_scan_failed "body-file read"
    RAW_SCAN="$RAW_SCAN
$_bf_body"
done <<< "$BODY_FILE_PATHS"
VALUE_HITS=$(printf '%s' "$RAW_SCAN" | grep -oE -f <(printf '%s\n' "${PATTERNS[@]%|*}"))
VALUE_RC=$?
[ "$VALUE_RC" -le 1 ] || guard_scan_failed "credential value scan"
VALUE_LEAK=1
if [ "$VALUE_RC" -eq 0 ]; then
    printf '%s\n' "$VALUE_HITS" | grep -qvE "$ALLOWLIST_REGEX|://user:pass(word)?@"
    VALUE_LEAK=$?
    [ "$VALUE_LEAK" -le 1 ] || guard_scan_failed "credential value allowlist"
fi
if [ "$VALUE_LEAK" -eq 0 ]; then
    VIOLATION_FOUND=1
    VIOLATION_MSGS="${VIOLATION_MSGS}- credential 値の形をした文字列が command 引数か本文ファイルに入っている。本文は伏字 (<REDACTED>) にし、値は sops exec-env で env 経由に\n"
    hook_log "bash_command_guard" "matched credential value shape in raw command or body file (#361)"
fi

# ----------------------------------------
# Issue #363 (audit 2026-08-03 #3): an innocently named symlink to a credential
# file passes every basename rule. Resolve each existing path token and run
# the Read guard's classifier on the target. Hardlinks are not covered here:
# creating one needs `ln <credential-name>`, which the basename rules already deny.
# ----------------------------------------
credential_symlink_targets() {
    guard_timeout python3 -IBS - "$CMD" "$GUARD_HOOKS" 2>/dev/null <<'PY'
import os, re, shlex, sys
NAME = re.compile(r"(^|/)(\.env(\.|$)|credentials\.|rclone\.conf$|\.netrc$)|\.aws/credentials$|\.cloudflared/[^/]*\.json$|\.(pem|key|p12|pfx)$")
seen = set()
sources = [sys.argv[1]]
if "<<" in sys.argv[1]:
    sys.path.insert(0, sys.argv[2])
    from guard_heredocs import path_sources
    sources = path_sources(sys.argv[1])
RUNS = re.compile(r"\$\(|`|\$\{[ \t\n|]")
BLIND_SPLIT = re.compile(r"""\$\(|\$\{[ \t\n|]|[ \t\n\r\f\v;&|<>()`'"]+""")
def subst_bodies(source):
    # Where the shell may run something, guessed fail-closed: for every $( the text up to
    # its paren-counted ) and up to the end; for every ${<blank or |> the text up to the
    # end; with any backtick, every segment between backticks (\` unescaped first, and
    # again with \\ \" \$ \` unescaped as bash does inside double quotes).
    out = []
    for m in RUNS.finditer(source):
        if m.group() == "`":
            continue
        out.append(source[m.end():])
        if m.group() == "$(":
            depth, j = 1, m.end()
            while j < len(source) and depth:
                depth += {"(": 1, ")": -1}.get(source[j], 0)
                j += 1
            out.append(source[m.end():j - 1 if depth == 0 else j])
    if "`" in source:
        out += source.replace("\\`", "`").split("`")
        out += re.sub(r'\\([\\"$`])', r"\1", source).split("`")  # as inside "...": \" -> "
        # #823: each nested backtick level adds another round of those escapes.
        cur = source
        for _ in range(8):
            nxt = re.sub(r'\\([\\"$`])', r"\1", cur)
            if nxt == cur:
                break
            cur = nxt
            out += cur.split("`")
    return out
def body_words(body):
    # the words before a lexing error, then the plain split as well
    lex = shlex.shlex(body, posix=True, punctuation_chars=";&|<>()\n")
    lex.whitespace_split = True
    lex.commenters = ""
    out = []
    try:
        for t in lex:
            out.append(t)
    except ValueError:
        out += re.split(r"[\s;&|<>()]+", body)
    return out
def lex_words(source):
    # punctuation_chars splits unquoted `<f` / `2>f` / `$(f)` into their own tokens
    lex = shlex.shlex(source, posix=True, punctuation_chars=";&|<>()\n")
    lex.whitespace_split = True
    lex.commenters = ""   # `a#; cat <link` must not hide the read
    try:
        return list(lex)
    except ValueError:
        return re.split(r"[\s;&|<>()]+", source)
toks, blind = [], []
for source in sources:
    if not source:
        continue
    toks.extend(lex_words(source))
    toks.append("\n")
    # #490: the shell runs $( `...` ${ cmd;} even inside quotes, where the lexer keeps
    # one token (or splits it at an inner quote). Lex each body on its own, and also
    # check every word of the source split ignoring quotes; extra words cost an lexists.
    if RUNS.search(source):
        for body in subst_bodies(source):
            blind.extend(body_words(body))
        blind.extend(BLIND_SPLIT.split(source))
def candidates(tok):
    tok = re.sub(r"^[0-9]*[<>]+&?", "", tok)      # <f, 0<f, >>f, 2>f
    out = [tok]
    if "=" in tok:
        out.append(tok.split("=", 1)[1])          # --file=f, key=f, if=f
    return [os.path.expanduser(c.lstrip("@")) for c in out if c]
MSG_OPTS = {"-m", "--message", "-t", "--title", "-b", "--body"}
# Message text of git/gh only, decided per command segment; every other
# command's tokens are all checked.
SEG_BREAK = set(";&|()\n")
seg_head = None
words = []
# No token cap: lexists/realpath are cheap and a cap is a bypass.
for i, tok in enumerate(toks):
    # operator-only token holding a control char (`;`, `;<`, `)>`) ends a segment
    if tok and set(tok) <= set(";&|()<>\n") and set(tok) & SEG_BREAK:
        seg_head = None
        continue
    if seg_head is None and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
        seg_head = tok.rsplit("/", 1)[-1]
    if seg_head in ("git", "gh") and i and toks[i - 1] in MSG_OPTS:
        continue  # git/gh message text, not a path
    words += candidates(tok)
for t in words + [c for w in blind if w for c in candidates(w)]:
    # Any existing path whose resolved form differs: the token itself or
    # one of its parent directories is a symlink.
    if os.path.lexists(t):
        r = os.path.realpath(t)
        # cheap pre-filter so ordinary symlinked trees (/bin -> usr/bin) do
        # not spawn the classifier per token; mirrors classify_credential_path.
        if r != os.path.abspath(t) and NAME.search(r):
            seen.add(r)
for r in sorted(seen):
    print(r)
print("__bash_command_guard_scan_ok__")
PY
}
run_guard_scanner credential_symlink_targets
[ "$SCAN_RC" -eq 0 ] || guard_scan_failed "symlink target scan"
SYMLINK_TARGETS="$SCAN_OUT"
_CLASSIFIER="$GUARD_HOOKS/credential_file_read_guard.sh"
while IFS= read -r _target; do
    [ -n "$_target" ] || continue
    # ls/stat/test on the link itself read no content (same META_ALLOW as above)
    [ "$META_ALLOW" -eq 1 ] && break
    guard_timeout bash "$_CLASSIFIER" --classify-path "$_target" >/dev/null 2>&1
    _class=$?
    # 0 credential, 10 not one, 11 template; anything else is a classifier failure.
    [ "$_class" -eq 10 ] || [ "$_class" -eq 11 ] || [ "$_class" -eq 0 ] \
        || guard_scan_failed "symlink target classification"
    if [ "$_class" -eq 0 ]; then
        VIOLATION_FOUND=1
        VIOLATION_MSGS="${VIOLATION_MSGS}- symlink の先が credential file。リンク経由でも中身は読まない。key 名だけ要るなら件数か key 名一覧で確認\n"
        hook_log "bash_command_guard" "symlink token resolves to credential file (#363)"
        break
    fi
done <<< "$SYMLINK_TARGETS"

if [ "$VIOLATION_FOUND" -eq 1 ]; then
    # Redirect via deny: action-only bullet list + retreat-counter close.
    # `printf -- '%b'` so VIOLATION_MSGS leading "- " isn't parsed as a flag,
    # and so embedded \n escape sequences are interpreted as real newlines.
    MSG=$(printf -- '%b\n次これで行こう。' "$VIOLATION_MSGS")
    # emit_deny picks the CLI-correct shape (Claude/Codex hookSpecificOutput vs
    # Grok {"decision":"deny"}) and exits 0.
    emit_deny "$MSG"
fi

exit 0
