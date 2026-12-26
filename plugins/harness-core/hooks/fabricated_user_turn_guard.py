#!/usr/bin/env python3
"""Per-tool quarantine for sessions latched by fabricated-user-turn detection.

State and payload failures are fail-open; on Claude the first one in a
session shows a warning (#284). During quarantine, ambiguous shell syntax or an
exhausted scan budget requires operator acknowledgement.

Before each Claude tool call, the last assistant message in the transcript tail
is checked with the Stop advisor's detector, so a fabricated turn quarantines the
tools of the message that contains it, not only those after the next Stop (#284).
"""
from __future__ import annotations

import contextlib
import datetime as dt
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import tempfile
import time
from typing import Iterator


VERSION = 1
# Bound each parser pass and leave room for locking and I/O under the 5 s hook timeout.
MAX_COMMAND_CHARS = 32 * 1024
MAX_SCAN_SECONDS = 0.5
MAX_SCAN_DEPTH = 4
SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
ASK_REASON = (
    "acknowledgement-gate quarantine: operator acknowledgement required "
    "before any tool use"
)
ALL_TOOL_QUARANTINE_REASONS = frozenset({"fabricated_user_turn"})
SHELL_PUNCTUATION = "();<>|&"
WORD_BREAKS = " \t\n" + SHELL_PUNCTUATION
DOLLAR_EXPANSION = re.compile(r"\$[A-Za-z0-9_{(@*#?$!-]")
# Keep standalone [ and [[ test commands literal.
UNQUOTED_EXPANSION = re.compile(r"""[$]['"]|[*?]|\[(?=[^\s\[();<>|&])""")
HEREDOC_STDIN = re.compile(r" \x00stdin(\d+)\x00 ")
CONTROL_TOKENS = {";", ";;", ";&", ";;&", "&&", "||", "|", "|&", "&", "(", ")"}
RESERVED_PREFIXES = {"!", "{", "if", "then", "elif", "else", "while", "until", "do", "coproc"}
FILE_ACTIONS = {
    "find": {"-exec", "-execdir", "-ok", "-okdir"},
    "fd": {"-x", "--exec", "-X", "--exec-batch"},
}
RUNNER_VALUE_OPTIONS = {
    "arch": {"-arch", "-d", "-e"},
    "caffeinate": {"-t", "-w"},
    "chronic": set(),
    "doas": {"-C", "-u"},
    "ionice": {"-c", "--class", "-n", "--classdata", "-p", "--pid", "-P", "--pgid", "-u", "--uid"},
    "parallel": {"-j", "--jobs", "-a", "--arg-file", "-S", "--sshlogin"},
    "sandbox-exec": {"-f", "-n", "-p", "-D"},
    "taskset": set(),
    "watch": {"-n", "--interval"},
}
WRAPPERS = {
    "builtin", "command", "env", "exec", "flock", "nice", "nohup", "setsid", "stdbuf",
    "sudo", "time", "timeout", "xargs", *RUNNER_VALUE_OPTIONS,
}
SHELLS = {"ash", "bash", "csh", "dash", "fish", "ksh", "mksh", "posh", "sh", "tcsh", "yash", "zsh"}
SCRIPT_READERS = SHELLS | {"source", "."}
RUNNER_TARGETS = {"git", "gh", "formation", "mailbox-send", "discord-bot"}
GH_MUTATIONS = {
    "issue": {
        "close", "comment", "create", "delete", "develop", "edit", "lock",
        "pin", "reopen", "transfer", "unlock", "unpin",
    },
    "pr": {
        "close", "comment", "create", "edit", "lock", "merge", "ready",
        "reopen", "review", "unlock",
    },
    "release": {"create", "delete", "delete-asset", "edit", "upload"},
    "repo": {"archive", "create", "delete", "edit", "fork", "rename", "sync"},
    "workflow": {"disable", "enable", "run"},
    "run": {"cancel", "delete", "rerun"},
    "label": {"clone", "create", "delete", "edit"},
    "secret": {"delete", "set"},
    "variable": {"delete", "set"},
    "gist": {"create", "delete", "edit", "rename"},
}


class GuardError(Exception):
    """Expected state, payload or shell parsing error."""


def _state_dir() -> Path:
    override = os.environ.get("FABRICATED_USER_TURN_GUARD_STATE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".claude" / "state" / "fabricated_user_turn_guard"


def _validate_session_id(value: object) -> str:
    if not isinstance(value, str) or not SESSION_ID.fullmatch(value):
        raise GuardError("invalid session_id")
    return value


def _ensure_state_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (
        path.is_symlink()
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
    ):
        raise GuardError("state directory is not a directory")
    os.chmod(path, 0o700)


def _log(message: str) -> None:
    """Write metadata-only diagnostics without ever affecting hook behavior."""
    try:
        directory = _state_dir()
        _ensure_state_dir(directory)
        path = directory / "guard.log"
        fd = os.open(
            path,
            os.O_WRONLY
            | os.O_APPEND
            | os.O_CREAT
            | os.O_NONBLOCK
            | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                return
            os.fchmod(fd, 0o600)
            stamp = dt.datetime.now(dt.timezone.utc).isoformat()
            os.write(fd, f"{stamp} {message}\n".encode())
        finally:
            os.close(fd)
    except Exception:
        pass


def log_unverified_payload(session_id: object) -> None:
    """Correlate incomplete Stop scans without storing payload or transcript data."""
    sid = "unknown"
    if isinstance(session_id, str) and SESSION_ID.fullmatch(session_id):
        sid = hashlib.sha256(session_id.encode()).hexdigest()[:16]
    _log(f"envelope_scan source=last_assistant_message coverage=unverified session_sha256_16={sid}")


@contextlib.contextmanager
def _session_lock(session_id: str, timeout: float = 1.0) -> Iterator[Path]:
    directory = _state_dir()
    _ensure_state_dir(directory)
    lock_path = directory / f"{session_id}.lock"
    fd = os.open(
        lock_path,
        os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        os.close(fd)
        raise GuardError("unsafe lock file")
    os.fchmod(fd, 0o600)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                    raise GuardError("lock failed") from exc
                if time.monotonic() >= deadline:
                    raise GuardError("lock timeout")
                time.sleep(0.01)
        yield directory / f"{session_id}.json"
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_state(path: Path) -> dict | None:
    try:
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise GuardError("unsafe state file")
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise GuardError("state read failed") from exc
    try:
        state = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise GuardError("state JSON malformed") from exc
    if (
        not isinstance(state, dict)
        or state.get("version") != VERSION
        or state.get("status") not in {"active", "acknowledged"}
        or not isinstance(state.get("armed_by"), str)
        or not isinstance(state.get("incident_fingerprint"), str)
        or not isinstance(state.get("pending_tool_use_ids"), list)
        or not all(isinstance(item, str) for item in state["pending_tool_use_ids"])
    ):
        raise GuardError("state schema invalid")
    return state


def _write_state(path: Path, state: dict) -> None:
    directory = path.parent
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=directory)
    temp_path = Path(name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, ensure_ascii=False, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
        os.chmod(path, 0o600)
        dir_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def arm_session(session_id: object, fingerprint: str, armed_by: str) -> bool:
    """Arm a session for one detector/reason.  Return False on fail-open error."""
    try:
        sid = _validate_session_id(session_id)
        if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise GuardError("invalid fingerprint")
        if not isinstance(armed_by, str) or not re.fullmatch(
            r"[a-z][a-z0-9_]{0,63}", armed_by
        ):
            raise GuardError("invalid armed_by")
        with _session_lock(sid) as path:
            _, written = _arm_locked(path, _read_state(path), fingerprint, armed_by)
        if written:
            _log(f"armed session={sid} armed_by={armed_by}")
        return True
    except Exception as exc:
        _log(f"arm fail-open: {type(exc).__name__}")
        return False


def _arm_locked(path: Path, state: dict | None, fingerprint: str, armed_by: str) -> tuple[dict, bool]:
    """Return the session state after arming and whether it was rewritten. Hold the lock."""
    if state is not None and (
        (
            state["status"] == "active"
            and state["armed_by"] in ALL_TOOL_QUARANTINE_REASONS
            and armed_by not in ALL_TOOL_QUARANTINE_REASONS
        )
        or (state["incident_fingerprint"] == fingerprint and state["armed_by"] == armed_by)
    ):
        return state, False
    state = {
        "version": VERSION,
        "status": "active",
        "armed_by": armed_by,
        "incident_fingerprint": fingerprint,
        "detected_at": _now(),
        "pending_tool_use_ids": [],
    }
    _write_state(path, state)
    return state, True


def _transcript_fingerprint(payload: dict, sid: str, directory: Path) -> str | None:
    """Fingerprint a fabricated tail in the transcript's last assistant message, if any.

    Claude only: the detector is calibrated on Claude transcripts. An unchanged
    transcript (same size and mtime) is not parsed again.
    """
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not os.path.isabs(path) or os.path.basename(path) != f"{sid}.jsonl":
        return None
    from hook_compat import host

    if host(payload) != "claude":
        return None
    try:
        info = os.stat(path)
        cache = directory / f"{sid}.scan"
        key = [info.st_size, info.st_mtime_ns]
        with contextlib.suppress(OSError, ValueError):
            if json.loads(cache.read_text(encoding="utf-8")) == key:
                return None
        if __name__ in sys.modules:  # run as a script: let the advisor reuse this module
            sys.modules.setdefault("fabricated_user_turn_guard", sys.modules[__name__])
        import fabricated_user_turn_advisor as advisor

        tail = advisor._stop_tail(path)
    except OSError:
        return None  # an unreadable transcript stays silent, as in the Stop advisor
    # Split on the JSONL delimiter only: str.splitlines also breaks records at U+2028 etc.
    lines = (raw.decode("utf-8", "replace") for raw in tail.split(b"\n"))
    text, whole = advisor.last_assistant_text_lines(lines)
    if not isinstance(text, str):
        return None  # nothing scanned, so nothing to cache
    detection = advisor.detect_fabricated_tail(text, whole)
    if detection is None:
        with contextlib.suppress(OSError):  # the cache only saves time
            _write_state(cache, key)
        return None
    if detection == "forged_transport_envelope" and whole:
        text = whole
    # surrogatepass: a JSON \ud800 escape must not turn a detection into an error.
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _warn_once(payload: dict, error: str) -> dict | None:
    """Return a warning for the first guard failure of a Claude session, else None."""
    try:
        sid = _validate_session_id(payload.get("session_id"))
        from hook_compat import host

        if host(payload) != "claude":
            return None
        directory = _state_dir()
        _ensure_state_dir(directory)
        # Without a latch every later call would warn again, so stay silent instead.
        os.close(os.open(
            directory / f"{sid}.warned",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        ))
    except Exception:
        return None
    return {
        "systemMessage": (
            f"fabricated_user_turn_guard: the PreToolUse check failed ({error}). "
            "This tool call ran without the fabricated-turn check, and so may later ones "
            f"in this session. Shown once per session; details in {directory / 'guard.log'}."
        )
    }


def _tokenize(command: str) -> list[str]:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=SHELL_PUNCTUATION)
        lexer.whitespace_split = True
        lexer.commenters = ""
        return list(lexer)
    except (TypeError, ValueError) as exc:
        raise GuardError("command parse failed") from exc


def _script_reader(tokens: list[str]) -> str | None:
    return next((word for word in map(os.path.basename, tokens) if word in SCRIPT_READERS), None)


def _check_script_channels(tokens: list[str]) -> None:
    # A named pipe can already exist. Compare paths lexically without opening files.
    written = set()
    other = set()
    for index, word in enumerate(tokens):
        if os.path.basename(word) in {"mkfifo", "coproc"} or word.startswith("/dev/fd/"):
            raise GuardError("indirect script input")
        if word.strip(SHELL_PUNCTUATION):
            output = index > 0 and tokens[index - 1] in {">", ">>", ">|", "&>", "&>>", "tee"}
            (written if output else other).add(os.path.normpath(word))
    if written & other:
        raise GuardError("possible script written in the same command")


def _segments(tokens: list[str]) -> Iterator[tuple[list[str], list[str] | None]]:
    # Keep the original reading for quoted arguments such as git -C '()' push.
    yield from _split_segments(tokens)
    # An exec fd or group redirection can feed a reader in a different segment.
    reader = _script_reader(tokens)
    if reader:
        _check_script_channels(tokens)
    # shlex coalesces adjacent operators, e.g. '()', '&&(' and ')<<<'.
    expanded = []
    for index, token in enumerate(tokens):
        if len(token) > 1 and not token.strip(SHELL_PUNCTUATION):
            if reader and "<(" in token:
                producer = _process_producer(tokens, index + 1) if token.endswith("<(") else []
                yield [reader], producer
            if reader and "<<<" in token:
                yield [reader, "<<<", *tokens[index + 1:index + 2]], None
            expanded.extend(re.findall(r"[()]|[^()]+", token))
        else:
            expanded.append(token)
    if expanded != tokens:
        yield from _split_segments(expanded)


def _process_producer(tokens: list[str], start: int) -> list[str]:
    """Return a simple process substitution producer, or unknown input."""
    words = []
    for index in range(start, len(tokens)):
        word = tokens[index]
        if not word.strip(SHELL_PUNCTUATION):
            if not word.startswith(")"):
                return []
            return _producer_words(words)
        words.append(word)
    return []


def _producer_words(words: list[str]) -> list[str]:
    if len(words) > 2 and words[0] == "echo" and not words[1].startswith("-"):
        return ["echo", " ".join(words[1:])]
    return words


def _split_segments(tokens: list[str]) -> Iterator[tuple[list[str], list[str] | None]]:
    if FILE_ACTIONS.keys().isdisjoint(map(os.path.basename, tokens)):
        yield from _shell_segments(tokens)
        return
    # shlex removes the escapes on find's parentheses and semicolons. Keep
    # checking its expression across those boundaries and inspect every action.
    actions = None
    for segment, pipe in _shell_segments(tokens):
        yield segment, pipe
        if not segment[0].startswith("-") and segment[0] not in {"!", ","}:
            args = _unwrap(segment, exec_name=True)
            actions = FILE_ACTIONS.get(os.path.basename(args[0])) if args else None
        if not actions:
            continue
        # Each action receives filenames like an xargs command. Reuse that
        # classification on its argv, including any wrapped executable.
        start = None
        for index, word in enumerate([*segment, "+"]):
            if word in actions or word == "+":
                if start is not None:
                    yield ["xargs", "--", *segment[start:index]], pipe
                start = index + 1 if word in actions else None


def _shell_segments(tokens: list[str]) -> Iterator[tuple[list[str], list[str] | None]]:
    current: list[str] = []
    pipe = None
    skip_redirect_target = False
    for token in tokens:
        if skip_redirect_target:
            skip_redirect_target = False
            continue
        if token in CONTROL_TOKENS:
            if current:
                yield current, pipe
            # An opening subshell still receives the preceding pipeline.
            if token != "(" or current:
                pipe = current if token in {"|", "|&"} else None
            current = []
            continue
        if token in {"<", ">", "<<", ">>", "<>", ">&", "<&"}:
            if current and current[-1].isdigit():
                current.pop()
            skip_redirect_target = True
            continue
        current.append(token)
    if current:
        yield current, pipe


def _shell_command_option(token: str) -> bool:
    return "c" in token and bool(re.fullmatch(r"-[a-zA-Z]+", token))


def _check_parallel_template(words: list[str]) -> None:
    # A replacement can form just part of an executable. Keep placeholders
    # in ordinary arguments (e.g. wc -l {}) out of the command-word check.
    end = next((i for i, word in enumerate(words) if word.startswith(":::")), len(words))
    candidates = []
    replacement = None
    index = 0
    while index < end and words[index].startswith("-"):
        option = words[index]
        index += 1
        if option == "--":
            break
        flag, sep, value = option.partition("=")
        # These options redefine the replacement grammar using Perl.
        if flag in {"--rpl", "--parens"}:
            raise GuardError("custom parallel replacement syntax")
        short = re.fullmatch(r"-[A-Za-z]*?[Ii](.*)", option, re.DOTALL)
        if short or (flag.startswith("--") and flag.endswith("replace")):
            if short:
                value = short[1]
            if not value and not sep and index < end:
                value = words[index]
                index += 1
            if not value or (replacement and replacement != value):
                raise GuardError("ambiguous parallel replacement")
            replacement = value
        elif option in RUNNER_VALUE_OPTIONS["parallel"]:
            index += 1
        elif option in {"-k", "--keep-order", "--bar", "--tag", "--plus"}:
            continue
        elif (not sep and not option[-1].isdigit() and index < end
              and not words[index].startswith("-")):
            # An unfamiliar option might consume the apparent template.
            candidates.append(words[index])
            index += 1
    candidates.append(" ".join(words[index:end]))
    for template in candidates:
        # Mark before tokenization since even a space can be part of -I.
        if replacement:
            template = template.replace(replacement, "\x00")
        if "{" not in template and "\x00" not in template:
            continue
        for segment, _ in _shell_segments(_tokenize(template.replace("{", "\x00"))):
            _check_dynamic_words(_unwrap(segment, exec_name=True, checked_parallel=True))


def _check_parallel_words(words: list[str]) -> None:
    # An unknown option can consume the apparent command. Inspect every
    # candidate once, including arguments inside a quoted command template.
    shell = command_flag = False
    for word in words:
        if ("\x00" in word or "`" in word or DOLLAR_EXPANSION.search(word)
                or UNQUOTED_EXPANSION.search(word)):
            raise GuardError("nonliteral parallel input")
        for part in _tokenize(word) if re.search(r"""[\s'"\\();|&<>]""", word) else (word,):
            name = os.path.basename(part)
            if name in RUNNER_TARGETS:
                raise GuardError("parallel supplies target arguments")
            shell |= name in SHELLS
            command_flag |= _shell_command_option(part)
    if shell and command_flag:
        raise GuardError("parallel supplies shell arguments")


def _unwrap(tokens: list[str], *, exec_name: bool = False, pipe: list[str] | None = None,
            checked_parallel: bool = False) -> list[str]:
    index = 0
    supplied_args = False
    assignment = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$", re.DOTALL)
    while index < len(tokens):
        while index < len(tokens) and assignment.fullmatch(tokens[index]):
            index += 1
        if index >= len(tokens):
            return []
        word = tokens[index]
        if word == "function" or (
            word == "coproc" and index + 2 < len(tokens)
            and tokens[index + 2] in {"{", "if", "while", "until"}
        ):
            index += 2  # function name or named coprocess
            continue
        if word in RESERVED_PREFIXES:
            index += 1
            continue
        # A brace glued to a prefix or command (do{, {git) is ambiguous.
        if word.startswith("{") or word.partition("{")[0] in RESERVED_PREFIXES:
            raise GuardError("ambiguous compound prefix")
        base = os.path.basename(word)
        if base not in WRAPPERS:
            # A runner can supply the subcommand at runtime, even through another wrapper.
            if supplied_args:
                if base in RUNNER_TARGETS:
                    raise GuardError("runner supplies target arguments")
                if base in SHELLS and any(_shell_command_option(t) for t in tokens[index + 1:]):
                    raise GuardError("runner supplies shell arguments")
            return tokens[index:]
        index += 1
        if base == "env":
            while index < len(tokens):
                token = tokens[index]
                if assignment.fullmatch(token):
                    index += 1
                elif token == "--":
                    index += 1
                    break
                elif token in {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}:
                    index += 2
                elif token.startswith("-"):
                    index += 1
                else:
                    break
        elif base == "timeout":
            while index < len(tokens) and tokens[index].startswith("-"):
                if tokens[index] in {"-k", "--kill-after", "-s", "--signal"}:
                    index += 2
                else:
                    index += 1
            index += 1  # duration
        elif base == "flock":
            while index < len(tokens) and tokens[index].startswith("-"):
                if tokens[index] in {"-w", "--wait", "-E", "--conflict-exit-code"}:
                    index += 2
                else:
                    index += 1
            index += 1  # lock file or fd
        elif base in {"nice", "sudo"}:
            value_options = (
                {"-n", "--adjustment"}
                if base == "nice"
                else {
                    "-C", "-D", "-g", "-h", "-p", "-R", "-r", "-t", "-u",
                    "--chdir", "--close-from", "--group", "--host", "--prompt",
                    "--role", "--type", "--user",
                }
            )
            while index < len(tokens) and tokens[index].startswith("-"):
                if tokens[index] in value_options:
                    index += 2
                else:
                    index += 1
        elif base in RUNNER_VALUE_OPTIONS:
            if base == "parallel" and not checked_parallel:
                words = tokens[index:]
                _check_parallel_template(words)
                if pipe is not None:
                    words.append(_literal_script(_pipe_source(_producer_words(pipe))))
                _check_parallel_words(words)
                checked_parallel = True
            options = index
            while index < len(tokens) and tokens[index].startswith("-"):
                option = tokens[index]
                index += 1
                if option == "--":
                    break
                if option in RUNNER_VALUE_OPTIONS[base]:
                    index += 1
            if base == "taskset":
                index += 1  # CPU mask or list
            if base == "parallel":
                supplied_args = True
                # Without a command template, each input is itself a command.
                if index >= len(tokens) or tokens[index].startswith(":::"):
                    if any(t.startswith(("-a", "--arg-file")) for t in tokens[options:index]):
                        raise GuardError("parallel reads commands from a file")
                    return ["parallel", *tokens[index:]]
            if base in {"parallel", "watch"} and index < len(tokens) and any(
                char.isspace() for char in tokens[index]
            ):
                # These runners accept a shell command as a single argument.
                return ["parallel" if base == "parallel" else "eval", *tokens[index:]]
        elif base == "xargs":
            supplied_args = True
            value_options = {
                "-a", "--arg-file", "-d", "--delimiter", "-E", "-I",
                "--replace", "-L", "--max-lines", "-n", "--max-args", "-P",
                "--max-procs", "-s", "--max-chars",
            }
            while index < len(tokens) and tokens[index].startswith("-"):
                if tokens[index] in value_options:
                    index += 2
                else:
                    index += 1
        else:
            while index < len(tokens) and (tokens[index].startswith("-") or tokens[index] == "--"):
                if exec_name and base == "exec" and re.fullmatch(r"-[cl]*a", tokens[index]):
                    index += 1  # exec -a NAME changes argv[0], not the executable.
                index += 1
    return []


def _git_subcommand(args: list[str]) -> str | None:
    index = 1
    options_with_value = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
    while index < len(args):
        token = args[index]
        if token == "--":
            index += 1
            break
        if token in options_with_value:
            index += 2
            continue
        if any(token.startswith(f"{option}=") for option in options_with_value if option.startswith("--")):
            index += 1
            continue
        if token.startswith("-"):
            index += 1
            continue
        return token
    return args[index] if index < len(args) else None


def _gh_words(args: list[str]) -> tuple[str | None, str | None]:
    words: list[str] = []
    index = 1
    global_value_options = {"-R", "--repo", "--hostname"}
    while index < len(args):
        token = args[index]
        if token == "--":
            index += 1
            break
        if token in global_value_options:
            index += 2
            continue
        if token.startswith("--repo=") or token.startswith("--hostname="):
            index += 1
            continue
        if token.startswith("-"):
            index += 1
            continue
        words.append(token)
        index += 1
        if len(words) == 2:
            break
    while index < len(args) and len(words) < 2:
        if not args[index].startswith("-"):
            words.append(args[index])
        index += 1
    return (
        words[0] if words else None,
        words[1] if len(words) > 1 else None,
    )


def _segment_is_target(segment: list[str], pipe: list[str] | None, depth: int, deadline: float) -> bool:
    args = _unwrap(segment, pipe=pipe)
    if _args_are_targeted(args, depth, deadline):
        return True

    # Keep the original reading above, then account for exec -a and here-strings.
    here_strings = []
    if "<<<" in segment:
        words = iter(segment)
        segment = []
        for word in words:
            if word == "<<<":
                if segment and segment[-1].isdigit():
                    segment.pop()
                here_strings.append(next(words, None))
            else:
                segment.append(word)
    effective = _unwrap(segment, exec_name=True, pipe=pipe)
    if effective != args and _args_are_targeted(effective, depth, deadline):
        return True
    parallel_stdin = effective == ["parallel"]
    if not parallel_stdin and (not effective or os.path.basename(effective[0]) not in SCRIPT_READERS):
        return False
    if here_strings:
        if len(here_strings) != 1 or here_strings[0] is None:
            return True
        source = here_strings[0]
    elif pipe is None:
        return parallel_stdin  # No known producer for the command stream.
    else:
        source = _pipe_source(pipe)
    return command_is_target(_literal_script(source), depth + 1, deadline)


def _pipe_source(pipe: list[str]) -> str:
    if len(pipe) == 2 and pipe[0] == "echo":
        return pipe[1]
    if len(pipe) == 3 and pipe[0] == "printf" and pipe[1] in {"%s", r"%s\n"}:
        return pipe[2]
    raise GuardError("unknown script producer")


def _literal_script(source: str) -> str:
    # Only a literal, single command can be inspected without running its producer.
    if not re.fullmatch(r"[A-Za-z0-9_./ :+=-]*", source):
        raise GuardError("nonliteral script input")
    return source


def _args_are_targeted(args: list[str], depth: int, deadline: float) -> bool:
    if not args:
        return False
    executable = os.path.basename(args[0])
    if executable == "parallel":
        if len(args) == 1:
            return False  # _segment_is_target checks the stdin producer.
        if args[1].startswith(":::"):
            # Only one literal input list is unambiguous. Files and combined
            # input sources can construct commands we cannot see here.
            return args[1] != ":::" or len(args) == 2 or any(
                word.startswith(":::") or command_is_target(_literal_script(word), depth + 1, deadline)
                for word in args[2:]
            )
        # Check the template with the same argument-supply rule as xargs,
        # including wrappers. Keep the original shell-string scan as well.
        if command_is_target("xargs -- " + args[1], depth + 1, deadline):
            return True
        executable = "eval"
    if executable in {"eval", "source", "."}:
        # A substitution can read code or a script path from stdin. shlex splits
        # an unquoted $(...) at the opening parenthesis, leaving the dollar here.
        if any("$(" in arg or "`" in arg for arg in args[1:]) or args[-1].endswith("$"):
            return True
    if executable in SHELLS:
        after_c = None
        for index, token in enumerate(args[1:], 1):
            if _shell_command_option(token) and index + 1 < len(args):
                if after_c is None:
                    after_c = index + 1
                script = index + 1
                if args[script] == "--" and script + 1 < len(args):
                    script += 1
                if command_is_target(args[script], depth + 1, deadline):
                    return True
        # Bash also accepts options between -c and the command string.
        if after_c is not None:
            script = after_c
            while script < len(args) and args[script].startswith(("-", "+")):
                option = args[script]
                script += 1
                if option == "--":
                    break
                if option in {"--rcfile", "--init-file"} or option.endswith(("o", "O")):
                    script += 1
            if script >= len(args):
                raise GuardError("missing shell command")
            if script != after_c:
                return command_is_target(args[script], depth + 1, deadline)
    if executable == "eval":
        return command_is_target(" ".join(args[1:]), depth + 1, deadline)
    if executable == "discord-bot":
        return len(args) > 1 and args[1] == "post"
    if executable == "formation":
        return len(args) > 1 and args[1] in {"spawn", "msg", "resolve", "ack"}
    if executable == "mailbox-send":
        return True
    if executable == "git":
        return _git_subcommand(args) == "push"
    if executable == "gh":
        group, action = _gh_words(args)
        if group == "api":
            return True
        return bool(group in GH_MUTATIONS and action in GH_MUTATIONS[group])
    return False


def _check_dynamic_words(args: list[str]) -> None:
    if not args:
        return
    if "\x00" in args[0]:
        raise GuardError("dynamic command word")
    executable = os.path.basename(args[0])
    if executable == "git":
        words = (_git_subcommand(args),)
    elif executable == "gh":
        words = _gh_words(args)
    elif executable in {"formation", "discord-bot"}:
        words = args[1:2]
    else:
        return
    if any(word and "\x00" in word for word in words):
        raise GuardError("dynamic subcommand")


def _quoted_message(command: str, shell: str, block: str) -> bool:
    # The block includes its terminator. Only an unambiguous body can be edited.
    body, _, _ = block.removesuffix("\n").rpartition("\n")
    if body.count("'") != 1 or command.find(block) != command.rfind(block):
        return False
    # The splitter replaces the redirection with one space. With one document
    # the first difference locates its opener, even in a command substitution.
    opener = next((i for i, (a, b) in enumerate(zip(command, shell)) if a != b), len(shell))
    return re.match(r"""<<-?[ \t]*['"\\]""", command[opener:]) is not None


def _heredoc_commands(command: str) -> tuple[str, list[tuple[str, bool]]]:
    try:
        from guard_heredocs import command_substitutions, data_only, without_heredoc_data

        marked, data, programs = without_heredoc_data(command, mark_programs=True)
        if not data:
            return command, []
        # The helper appends marked stdin bodies after sender-side substitutions.
        # The sender expands $(date) even when cat just copies the resulting text.
        shell, bodies = HEREDOC_STDIN.subn(" ", marked)
        sources = [(shell, True)]
        inert = set()
        if bodies and data_only(shell):
            inert.update(range(len(programs) - bodies, len(programs)))
        elif bodies:
            # In x=$(cat ...) only the inner shell receives the marked stdin.
            # Do not exempt other inputs in the same command.
            for receiver in command_substitutions(marked):
                ids = HEREDOC_STDIN.findall(receiver)
                if ids and data_only(HEREDOC_STDIN.sub(" ", receiver)):
                    inert.update(map(int, ids))
        if len(data) == 1 and (not bodies or inert) and _quoted_message(command, shell, data[0]):
            # Keep the raw checks. A prose apostrophe in literal data must not
            # open a shell quote in either scan. Only the analysis copy changes.
            command = command.replace(data[0], data[0].replace("'", "\u2019", 1), 1)
            programs = tuple(
                p.replace("'", "\u2019", 1) if i in inert else p for i, p in enumerate(programs)
            )
        sources.extend((program, i not in inert) for i, program in enumerate(programs))
        return command, sources
    except (ImportError, ValueError) as exc:
        raise GuardError("ambiguous here-document") from exc


def command_is_target(
    command: str, depth: int = 0, deadline: float | None = None, *, mark_dynamic: bool = True,
) -> bool:
    if not isinstance(command, str):
        return False
    if len(command) > MAX_COMMAND_CHARS or depth > MAX_SCAN_DEPTH:
        return True
    if not command or "\x00" in command:
        return False
    if deadline is None:
        deadline = time.monotonic() + MAX_SCAN_SECONDS
    elif time.monotonic() >= deadline:
        return True
    try:
        if "<<" in command and "\n" in command:
            command, sources = _heredoc_commands(command)
            for source, executable in sources:
                if command_is_target(source, depth + 1, deadline, mark_dynamic=mark_dynamic and executable):
                    return True
            if sources:
                # Preserve the original scan too, but data lines are not command words.
                mark_dynamic = False
        for nested in _nested_commands(command, mark_dynamic=mark_dynamic):
            if command_is_target(nested, depth + 1, deadline, mark_dynamic=mark_dynamic):
                return True
        for segment, pipe in _segments(_tokenize(command)):
            if time.monotonic() >= deadline or _segment_is_target(segment, pipe, depth, deadline):
                return True
        return time.monotonic() >= deadline
    except GuardError:
        return True


def _nested_commands(command: str, *, mark_dynamic: bool, strip_comments: bool = False) -> Iterator[str]:
    """Yield substitutions and split lines only outside quotes and substitutions."""
    single = False
    double = False
    escaped = False
    line_start = 0
    producer_start = 0
    word_start = 0
    marked = None
    continued = []
    piece_start = 0
    index = 0
    while index < len(command):
        char = command[index]
        if escaped:
            if char == "\n":
                continued.append(command[piece_start:index - 1])
                piece_start = index + 1
            escaped = False
            index += 1
            continue
        if char == "\\" and not single:
            escaped = True
            index += 1
            continue
        if char == "'" and not double:
            single = not single
            index += 1
            continue
        if char == '"' and not single:
            double = not double
            index += 1
            continue
        if not single and not double and char in WORD_BREAKS:
            word_start = index + 1
            if char in ";&|":
                producer_start = index + 1
        if mark_dynamic and not single and char in "$`*?[" and (
            char == "`" or DOLLAR_EXPANSION.match(command, index)
            or (not double and UNQUOTED_EXPANSION.match(command, index))
        ):
            # shlex removes quotes. Mark expansions before splitting, including
            # inside double quotes. NUL cannot occur in the original command.
            if marked is None:
                marked = list(command)
            marked[index] = "\x00"
        if strip_comments and char == "#" and index == word_start:
            yield command[line_start:index]
            index = command.find("\n", index)
            if index < 0:
                return
            line_start = word_start = index + 1
        elif char == "\n" and not single and not double:
            yield command[line_start:index]
            line_start = index + 1
        elif char == "`" and not single:
            end = index + 1
            inner_escaped = False
            while end < len(command):
                if inner_escaped:
                    inner_escaped = False
                elif command[end] == "\\":
                    inner_escaped = True
                elif command[end] == "`":
                    body = command[index + 1 : end]
                    yield body
                    # Bash removes one layer of backtick escapes before parsing the body.
                    decoded = re.sub(r"\\([\\`$])", r"\1", body)
                    if decoded != body:
                        yield decoded
                    index = end
                    break
                end += 1
        elif not single and (
            command.startswith("$(", index)
            or (not double and command.startswith(("<(", ">("), index))
        ):
            end = _matching_paren(command, index + 2, strip_comments=strip_comments)
            body = command[index + 2 : end]
            yield body
            if char == ">" and _script_reader(_tokenize(body)):
                # Each output substitution consumes at most one disjoint prefix.
                prefix = _tokenize(command[max(line_start, producer_start):index])
                if prefix and prefix[-1] == ">":
                    yield _literal_script(_pipe_source(_producer_words(prefix[:-1])))
                # A plain echo/printf argument prints the path without writing to it.
                elif not prefix or prefix[0] not in {"echo", "printf"} or any(
                    not word.strip(SHELL_PUNCTUATION) for word in prefix
                ):
                    raise GuardError("unknown output substitution writer")
                producer_start = end + 1
            index = end
        index += 1
    if marked is not None:
        for segment, _ in _segments(_tokenize("".join(marked))):
            _check_dynamic_words(_unwrap(segment, exec_name=True))
    if line_start:
        yield command[line_start:]
    if continued:
        continued.append(command[piece_start:])
        yield "".join(continued)
    # Keep the raw reading, then prevent quotes in comments from swallowing later lines.
    if not strip_comments and "#" in command and "\n" in command:
        yield from _nested_commands(command, mark_dynamic=mark_dynamic, strip_comments=True)


def _matching_paren(command: str, start: int, *, strip_comments: bool) -> int:
    substitutions: list[bool] = []
    single = False
    double = False
    escaped = False
    word_start = start
    index = start
    while index < len(command):
        char = command[index]
        if escaped:
            escaped = False
        elif char == "\\" and not single:
            escaped = True
        elif char == "'" and not double:
            single = not single
        elif char == '"' and not single:
            double = not double
        elif not single and not double:
            if strip_comments and char == "#" and index == word_start:
                index = command.find("\n", index)
                if index < 0:
                    break
                char = "\n"
            if char == ")":
                if not substitutions:
                    return index
                # A nested $(...) can be part of a word, as in $(cmd)#suffix.
                if not substitutions.pop():
                    word_start = index + 1
            elif char in WORD_BREAKS:
                word_start = index + 1
                if char == "(":
                    substitutions.append(command[index - 1] == "$")
        index += 1
    # Retrying every inner opener would rescan the same suffix quadratically.
    raise GuardError("unmatched command substitution")


def _payload_targeted(payload: dict) -> bool:
    tool_name = payload.get("tool_name")
    if tool_name in {"Agent", "Task"}:
        return True
    if tool_name not in {"Bash", "Monitor"}:
        return False
    tool_input = payload.get("tool_input")
    return (
        isinstance(tool_input, dict)
        and isinstance(tool_input.get("command"), str)
        and command_is_target(tool_input["command"])
    )


def pre_tool_use(payload: dict) -> dict | None:
    try:
        sid = _validate_session_id(payload.get("session_id"))
        tool_use_id = payload.get("tool_use_id")
        if not isinstance(tool_use_id, str) or not tool_use_id:
            raise GuardError("invalid tool_use_id")
        tool_name = payload.get("tool_name")
        if not isinstance(tool_name, str) or not tool_name:
            raise GuardError("invalid tool_name")
        scan_error = None
        with _session_lock(sid) as path:
            state = _read_state(path)
            if (
                state is None
                or state["status"] != "active"
                or state["armed_by"] not in ALL_TOOL_QUARANTINE_REASONS
            ):
                try:
                    fingerprint = _transcript_fingerprint(payload, sid, path.parent)
                except Exception as exc:  # still enforce the state that is already armed
                    scan_error = type(exc).__name__
                    _log(f"pre scan fail-open: {scan_error}")
                    fingerprint = None
                if fingerprint is not None:
                    state, written = _arm_locked(path, state, fingerprint, "fabricated_user_turn")
                    if written:
                        _log(f"armed session={sid} armed_by=fabricated_user_turn source=pre_tool_use")
            if (
                state is None
                or state["status"] != "active"
                or (
                    state["armed_by"] not in ALL_TOOL_QUARANTINE_REASONS
                    and not _payload_targeted(payload)
                )
            ):
                return _warn_once(payload, scan_error) if scan_error else None
            if tool_use_id not in state["pending_tool_use_ids"]:
                state["pending_tool_use_ids"].append(tool_use_id)
                _write_state(path, state)
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "ask",
                "permissionDecisionReason": ASK_REASON,
            }
        }
    except Exception as exc:
        _log(f"pre fail-open: {type(exc).__name__}")
        return _warn_once(payload, type(exc).__name__)


def post_tool_use(payload: dict) -> None:
    try:
        sid = _validate_session_id(payload.get("session_id"))
        tool_use_id = payload.get("tool_use_id")
        if not isinstance(tool_use_id, str) or not tool_use_id:
            raise GuardError("invalid tool_use_id")
        with _session_lock(sid) as path:
            state = _read_state(path)
            if (
                state is None
                or state["status"] != "active"
                or tool_use_id not in state["pending_tool_use_ids"]
            ):
                return
            if state["armed_by"] in ALL_TOOL_QUARANTINE_REASONS:
                state["pending_tool_use_ids"].remove(tool_use_id)
                _write_state(path, state)
                return
            state["status"] = "acknowledged"
            state["acknowledged_tool_use_id"] = tool_use_id
            state["acknowledged_at"] = _now()
            state["pending_tool_use_ids"] = []
            _write_state(path, state)
    except Exception as exc:
        _log(f"post fail-open: {type(exc).__name__}")


def _hook() -> int:
    from hook_compat import normalize, permission

    try:
        payload = normalize(json.load(sys.stdin))
        if not isinstance(payload, dict):
            raise GuardError("payload is not an object")
        event = payload.get("hook_event_name")
        if event == "PreToolUse":
            output = pre_tool_use(payload)
            if output is not None and "hookSpecificOutput" in output:
                decision = output["hookSpecificOutput"]
                print(permission(payload, decision["permissionDecision"], decision["permissionDecisionReason"]))
            elif output is not None:
                print(json.dumps(output, ensure_ascii=False))
        elif event in {"PostToolUse", "PostToolUseFailure"}:
            post_tool_use(payload)
    except Exception as exc:
        _log(f"hook fail-open: {type(exc).__name__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_hook())
