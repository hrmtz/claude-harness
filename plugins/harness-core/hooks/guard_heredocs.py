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
# Only known consumers take inert stdin. Shell flags, wrappers and unknown
# readers must not turn a program into prose (#366).
data_reader = re.compile(
    r"[ \t]*(?:(?:/usr)?/bin/)?(?:cat|tee|gh[ \t]+(?:issue|pr)[ \t]+(?:create|edit|comment)"
    r"|git[ \t]+(?:commit|tag|notes))(?=[ \t\n<>;|&]|\Z)"
)
executor = re.compile(
    r"sh|ash|bash|csh|dash|fish|ksh\d*|mksh|pdksh|tcsh|yash|zsh|source|\.|eval|exec|env|xargs|"
    r"(?:pythonw?|pypy|perl|ruby|php|lua|tclsh|node(?:js)?|deno|bun|Rscript|pwsh|powershell)"
    r"(?:\d+(?:\.\d+)*)?"
)


def has_executor(shell, depth=0):
    """Check whole command words, including quoted substitutions and wrappers."""
    if depth > MAX_DEPTH:
        raise ValueError("shell nesting exceeds classifier depth")
    lexer = shlex.shlex(shell, posix=True, punctuation_chars=";&|()<>{}")
    lexer.whitespace_split = True
    lexer.commenters = ""
    if any(executor.fullmatch(word.rsplit("/", 1)[-1]) for word in lexer):
        return True
    return any(has_executor(body, depth + 1) for body in command_substitutions(shell))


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
def without_heredoc_data(source):
    if "<<" not in source:
        return source, (), ()
    result, data, bodies, programs = [], [], [], []
    pending, outer = [], []
    executable_input = False
    quote = None
    arithmetic = False
    start = cursor = command_start = 0
    while cursor < len(source):
        char = source[cursor]
        if char == "\\" and quote != "'":
            cursor += 2
            continue
        if char in {"'", '"'} and (not quote or quote == char):
            quote = None if quote else char
        elif (quote != "'" and source.startswith("$(", cursor)) or (not quote and char == "("):
            # A command substitution starts a new shell even in double quotes.
            outer.append((quote, pending, arithmetic, command_start))
            if char == "$":
                cursor += 1
                arithmetic = False
            arithmetic = arithmetic or source.startswith("((", cursor)
            quote, pending = None, []
            command_start = cursor + 1
        elif quote is None:
            if char == ")" and outer:
                if pending:
                    raise ValueError("missing heredoc body")
                quote, pending, arithmetic, command_start = outer.pop()
            elif char == "#" and (cursor == 0 or source[cursor - 1] in " \t\n;&|()"):
                cursor = source.find("\n", cursor)
                if cursor == -1:
                    break
                continue
            elif source.startswith(("<(", ">("), cursor):
                executable_input = True
            elif source.startswith("<<<", cursor):
                cursor += 3
                continue
            elif not arithmetic and source.startswith("<<", cursor):
                tabs = source.startswith("<<-", cursor)
                word = heredoc_word.match(source, cursor + (3 if tabs else 2))
                if not word:
                    raise ValueError("unsupported heredoc delimiter")
                if not data_reader.match(source, command_start, cursor):
                    executable_input = True
                pending.append((word[1], tabs))
                # Remove the redirection too so recursive inspection of $()
                # sees a complete command, including any suffix on this line.
                result.extend((source[start:cursor], " "))
                start = cursor = word.end()
                continue
            elif char == "\n" and pending:
                cursor += 1
                result.append(source[start:cursor])
                for word, tabs in pending:
                    body = cursor
                    end, cursor = heredoc_end(source, cursor, word, tabs)
                    data.append(source[body:cursor])
                    bodies.append(source[body:end])
                    # The sending shell also expands unquoted input, even when
                    # the receiving shell would treat a substitution as quoted.
                    if word[0] not in "'\"\\":
                        programs.extend(command_substitutions(source[body:end], heredoc=True))
                pending.clear()
                start = command_start = cursor
                continue
            elif source.startswith("||", cursor):
                cursor += 2
                command_start = cursor
                continue
            elif char in ";&|\n":
                if char == "|" and not data_reader.match(source, cursor + 1):
                    executable_input = True
                command_start = cursor + 1
        cursor += 1
    if pending or outer:
        raise ValueError("unterminated heredoc or subshell")
    result.append(source[start:])
    shell = "".join(result)
    # A later command can execute a file written by cat or tee. Decide for all
    # bodies together, after seeing every suffix and every pipeline stage.
    if bodies and (executable_input or has_executor(shell) or any(map(has_executor, programs))):
        programs.extend(bodies)
    return shell, tuple(data), tuple(programs)


def command_substitutions(source, heredoc=False):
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
        if quote != "'" and source.startswith("$(", cursor):
            start = cursor + 2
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
                yield source[start:end]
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
                yield source[cursor + 1:end]
                cursor = end
            elif heredoc:
                raise ValueError("unterminated heredoc backtick")
        cursor += 1


def shell_sources(source, depth=0):
    if depth > MAX_DEPTH:
        raise ValueError("shell nesting exceeds classifier depth")
    shell, _, programs = without_heredoc_data(source)
    yield shell
    for program in programs:
        yield from shell_sources(program, depth + 1)


def path_sources(source):
    """Keep full path coverage without lexing prose and shell as a single command."""
    yield from shell_sources(source)
    _, data, _ = without_heredoc_data(source)
    for text in data:
        # One line's prose quotes must not hide a quoted filename on the next.
        yield from text.split("\n")
