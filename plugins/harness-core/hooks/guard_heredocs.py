"""Separate literal here-documents from executable shell input for bash_command_guard."""

from functools import lru_cache
import re
import shlex

MAX_DEPTH = 8


# shlex loses the difference between '<<' and <<. Recognize literal delimiters
# before tokenization and retain the stdin text for full-argv matches (#262).
heredoc_word = re.compile(
    r"""[ \t]*('[^'\n]+'|"[^"\\\n]+"|\\?[\w./:+-]+)(?=[ \t\n;&|()<>]|\Z)"""
)
# Bash can join the two characters of $( across physical lines.
substitution_open = re.compile(r"\$(?:\\\n)*\(")


def data_command(words):
    if words[0] in {"cat", "tee", "printf", "echo", "true"}:
        return True
    if (len(words) >= 3 and words[0] == "gh" and words[1] in {"issue", "pr"}
            and words[2] in {"create", "edit", "comment"}):
        file_flag = "--body-file"
    elif words[:2] == ["git", "commit"]:
        file_flag = "--file"
    else:
        return False
    for index, word in enumerate(words):
        if word == "--":
            break
        if word == "-F-" or (word.startswith(file_flag + "=") and word != file_flag + "="):
            return True
        if word in {"-F", file_flag} and index + 1 < len(words):
            value = words[index + 1]
            return value == "-" or bool(value and value[0] not in "-<>")
    return False


def shell_words(shell):
    lexer = shlex.shlex(shell, posix=True, punctuation_chars=";&|(){}\n<>")
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    lexer.commenters = ""
    return lexer


# Paired strings within one line, escapes, and any other quote character.
line_strings = re.compile(r"""(\\.|'[^'\n]*'|"(?:\\.|[^"\\\n])*")|['"]""")


def quoted_program(body):
    """Keep valid programs intact, including multiline shell strings."""
    if "'" in body or '"' in body:
        try:
            list(shell_words(body))
        except ValueError:
            # Ignore stray quotes line by line, keeping escapes and paired
            # strings such as os.system("...") visible to program_inputs.
            return line_strings.sub(r"\1", body)
    return body


def data_only(shell, depth=0):
    """Only literal, known data commands may exclude here-document bodies."""
    if depth > MAX_DEPTH:
        raise ValueError("shell nesting exceeds classifier depth")
    words = []
    for word in shell_words(shell):
        if word and not word.strip(";&|(){}\n<>") and word.strip("<>"):
            if words and not data_command(words):
                return False
            words.clear()
        else:
            words.append(word)
    if words and not data_command(words):
        return False
    return all(data_only(body, depth + 1) for body in command_substitutions(shell))


def heredoc_end(source, cursor, word, tabs):
    delimiter = word[1:-1] if word[0] in "'\"" else word.lstrip("\\")
    while cursor < len(source):
        end = source.find("\n", cursor)
        if end == -1:
            end = len(source)
        line = source[cursor:end]
        if word == delimiter and (len(line) - len(line.rstrip("\\"))) % 2:
            # Bash can assemble the terminator across a backslash-newline.
            raise ValueError("ambiguous heredoc continuation")
        if (line.lstrip("\t") if tabs else line) == delimiter:
            return cursor, end + 1
        cursor = end + 1
    raise ValueError("unterminated heredoc")


@lru_cache(maxsize=MAX_DEPTH)
def without_heredoc_data(source, *, mark_programs=False):
    if "<<" not in source:
        return source, (), ()
    result, data, bodies, programs = [], [], [], []
    pending, outer = [], []
    process_substitution = False
    quote = None
    arithmetic = False
    start = cursor = 0
    while cursor < len(source):
        char = source[cursor]
        if char == "\\" and quote != "'":
            cursor += 2
            continue
        opening = char == "$" and quote != "'" and substitution_open.match(source, cursor)
        if char in {"'", '"'} and (not quote or quote == char):
            quote = None if quote else char
        elif not quote and outer and char == outer[-1][3]:
            if pending:
                raise ValueError("missing heredoc body")
            quote, pending, arithmetic, _ = outer.pop()
        elif opening or (not quote and char == "(") or (char == "`" and quote != "'"):
            # A command substitution starts a new shell even in double quotes.
            outer.append((quote, pending, arithmetic, "`" if char == "`" else ")"))
            if opening:
                cursor = opening.end() - 1
            arithmetic = (char == "(" and arithmetic) or source.startswith("((", cursor)
            quote, pending = None, []
        elif quote is None:
            if char == "#" and (cursor == 0 or source[cursor - 1] in " \t\n;&|()"):
                cursor = source.find("\n", cursor)
                if cursor == -1:
                    break
                continue
            elif source.startswith(("<(", ">("), cursor):
                process_substitution = True
            elif source.startswith("<<<", cursor):
                cursor += 3
                continue
            elif not arithmetic and source.startswith("<<", cursor):
                tabs = source.startswith("<<-", cursor)
                word = heredoc_word.match(source, cursor + (3 if tabs else 2))
                if not word:
                    raise ValueError("unsupported heredoc delimiter")
                pending.append((word[1], tabs, len(result) + 1))
                # Remove the redirection too so recursive inspection of $()
                # sees a complete command, including any suffix on this line.
                result.extend((source[start:cursor], " "))
                start = cursor = word.end()
                continue
            elif char == "\n" and pending:
                cursor += 1
                result.append(source[start:cursor])
                for word, tabs, position in pending:
                    body = cursor
                    end, cursor = heredoc_end(source, cursor, word, tabs)
                    data.append(source[body:cursor])
                    quoted = word[0] in "'\"\\"
                    bodies.append((position, source[body:end], quoted))
                    # The sending shell also expands unquoted input, even when
                    # the receiving shell would treat a substitution as quoted.
                    if not quoted:
                        programs.extend(command_substitutions(source[body:end], heredoc=True))
                pending.clear()
                start = cursor
                continue
        cursor += 1
    if pending or outer:
        raise ValueError("unterminated heredoc or subshell")
    result.append(source[start:])
    shell = "".join(result)
    # A later command can execute a file written by cat or tee. Decide for all
    # bodies together, after seeing every suffix and every pipeline stage.
    if bodies and (
        "\\\n" in shell or process_substitution or not all(map(data_only, (shell, *programs)))
    ):
        for position, body, quoted in bodies:
            if mark_programs:
                # Keep the receiving command's environment attached to its input.
                result[position] = f" \0stdin{len(programs)}\0 "
            programs.append(quoted_program(body) if quoted else body)
        if mark_programs:
            shell = "".join(result)
    return shell, tuple(data), tuple(programs)


# #860: the exemption is one anchored form, not a scan of shell_words.
# A quote in a comment or a substitution in the redirect target must not hide
# a later command. Anything else goes through the normal checks.
_PLAIN_PATH = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_./~-")
_PLAIN_DELIM = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_")


def _skip_hws(source, index):
    while index < len(source) and source[index] in " \t":
        index += 1
    return index


def _terminator_then_ws(body, delim):
    lines = body.split("\n")
    for index, line in enumerate(lines):
        if line == delim:
            tail = "\n".join(lines[index + 1:])
            return tail.strip(" \t\n") == ""
    return False


def quoted_cat_redirect(source):
    """True only for one anchored cat command.

    The whole text is `cat`, one `>` or `>>` of a plain path, and one heredoc
    with a quoted plain delimiter, in either order. Then the body, the
    terminator, and nothing but whitespace. shell_words is not used.
    """
    if len(source) < 4 or not source.startswith("cat") or source[3] not in " \t":
        return False
    index = _skip_hws(source, 3)
    saw_path = False
    delim = None
    while index < len(source) and source[index] != "\n":
        if source[index] in " \t":
            index += 1
            continue
        if source[index] == ">":
            if saw_path:
                return False
            index += 2 if source.startswith(">>", index) else 1
            index = _skip_hws(source, index)
            start = index
            while index < len(source) and source[index] in _PLAIN_PATH:
                index += 1
            if index == start:
                return False
            saw_path = True
            continue
        if source.startswith("<<", index) and not source.startswith("<<<", index):
            if delim is not None:
                return False
            index = _skip_hws(source, index + 2)
            if index >= len(source) or source[index] not in "'\"":
                return False
            quote = source[index]
            index += 1
            start = index
            while index < len(source) and source[index] in _PLAIN_DELIM:
                index += 1
            if index == start or index >= len(source) or source[index] != quote:
                return False
            delim = source[start:index]
            index += 1
            continue
        return False
    if not saw_path or delim is None or index >= len(source) or source[index] != "\n":
        return False
    return _terminator_then_ws(source[index + 1:], delim)


def command_substitutions(source, heredoc=False):
    for _, _, body in substitution_spans(source, heredoc):
        yield body


def substitution_spans(source, heredoc=False):
    """Yield the entire expansion's start, exclusive end and inner command."""
    # Quoted $() still executes inside double quotes, but single-quoted prose
    # and escaped dollar/backtick characters stay inert.
    quote = None
    cursor = 0
    while cursor < len(source):
        char = source[cursor]
        if char == "\\" and quote != "'":
            cursor += 2
            continue
        if not heredoc and char in {"'", '"'}:
            if quote == char:
                quote = None
            elif quote is None:
                quote = char
        opening = char == "$" and quote != "'" and substitution_open.match(source, cursor)
        if opening:
            start = opening.end()
            end = start
            balance = 1
            inner_quote = None
            while end < len(source):
                current = source[end]
                if current == "\\" and inner_quote != "'":
                    end += 2
                    continue
                if current in {"'", '"'}:
                    if inner_quote == current:
                        inner_quote = None
                    elif inner_quote is None:
                        inner_quote = current
                elif inner_quote is None:
                    if current == "(":
                        balance += 1
                    elif current == ")":
                        balance -= 1
                        if balance == 0:
                            break
                end += 1
            if balance == 0:
                yield cursor, end + 1, source[start:end]
                cursor = end
            elif heredoc:
                raise ValueError("unterminated heredoc substitution")
        elif quote != "'" and char == "`":
            end = cursor + 1
            while end < len(source):
                if source[end] == "\\":
                    end += 2
                    continue
                if source[end] == "`":
                    break
                end += 1
            if end < len(source):
                yield cursor, end + 1, source[cursor + 1:end]
                cursor = end
            elif heredoc:
                raise ValueError("unterminated heredoc backtick")
        cursor += 1


def program_inputs(programs):
    """A non-shell program may also pass a quoted command to a shell."""
    for source in programs:
        texts = [source]
        if "'" in source or '"' in source:
            # Shell quotes in interpreter source can pair across lines and hide
            # the code between them (#807). Also scan it without any quotes, and
            # with only the strings that open and close on one line.
            texts += [re.sub("['\"]", "", source), line_strings.sub(r"\1", source)]
        for program in dict.fromkeys(texts):
            yield program
            shell, _, _ = without_heredoc_data(program)
            for word in shell_words(shell):
                if any(c.isspace() for c in word) and any(
                    name in word for name in ("systemctl", "pkill", "pgrep", "sops", "exec-env")
                ):
                    yield word
                    # `args=<command>` reads as an assignment prefix in a shell (#811),
                    # and `"args":"<command>"` puts a key before the command (#816).
                    # #828: JSON inside a quoted string keeps the quotes on that suffix.
                    # #829: with no space, "," and "[" stay in the same shell word.
                    for i, c in enumerate(word):
                        if c in "=:":
                            yield word[i + 1:]
                            bare = word[i + 1:].replace("'", "").replace('"', "")
                            if bare != word[i + 1:]:
                                yield bare
                        elif c in ",[":
                            yield word[i + 1:]
                            bare = word[i + 1:].replace("'", "").replace('"', "")
                            if bare != word[i + 1:]:
                                yield bare


def shell_sources(source, depth=0):
    if depth > MAX_DEPTH:
        raise ValueError("shell nesting exceeds classifier depth")
    shell, _, programs = without_heredoc_data(source)
    yield shell
    for program in program_inputs(programs):
        yield from shell_sources(program, depth + 1)


def path_sources(source):
    """Keep full path coverage without lexing prose and shell as a single command."""
    yield from shell_sources(source)
    _, data, _ = without_heredoc_data(source)
    for text in data:
        # One line's prose quotes must not hide a quoted filename on the next.
        yield from text.split("\n")
