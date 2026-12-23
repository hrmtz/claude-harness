"""Read only session logs. The host never invokes a command from a transcript."""
import codecs
import collections
import errno
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import stat
import tempfile
from urllib.parse import unquote, urlsplit

from codex_blocks import CodeMode, OVERSIZE
from evidence import CLIS, Invalid, parse, require, sha

# Each root is walked recursively, including Claude and Kimi subagents.
SOURCES = {
    "claude": [(".claude/projects", "*.jsonl")],
    "codex": [(".codex/sessions", "rollout-*.jsonl")],
    "kimi": [(".kimi-code/sessions", "wire.jsonl"), (".kimi/sessions", "wire.jsonl")],
    "grok": [(".grok/sessions", "chat_history.jsonl")],
    "agy": [(".gemini/antigravity-cli/" + p, "*.jsonl")
            for p in ("transcripts", "conversations", "sessions", "brain", "log")] +
           [(".gemini/antigravity/brain", "*.jsonl"), (".agy/sessions", "*.jsonl")],
}
SKIP = re.compile(r"^(?:\.env|\.aws$|\.netrc|credentials?(?:[._-]|$)|rclone\.conf|secrets?(?:[._-]|$))"
                  r"|\.(?:enc\.ya?ml|pem|p12|key|pfx)$", re.I)
IDENT = re.compile(r"[a-zA-Z0-9_-]{1,160}")
TOOL_ID = re.compile(r"(?:(?:toolu_|tool_|call_|exec-|fc_|tc_|toolcall_|tool_call_)[a-zA-Z0-9_-]{1,148}"
                     r"|[a-fA-F0-9-]{16,64})")
GROK_ID = re.compile(r"call-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}-[0-9]{1,2}")
TOOL_NAME_ERROR = re.compile(r"<tool_use_error>(?:Error: )?No such tool available: [^<\n]{1,64}</tool_use_error>")
LEGACY_EXCLUSIONS = ("no-command", "no-cwd", "unparseable", "duplicate", "blocked-unresolved")
UNKNOWN_SHAPE = "unknown-record-shape"
UNRECOGNIZED = "unrecognized-candidate"
UNMATCHED = "unrecognized-unmatched"
REJECTED_TOOL_NAME = "rejected-tool-name"
DATAFLOW_ONLY = "dataflow-only"
CLAUDE_CLASSES = (REJECTED_TOOL_NAME, DATAFLOW_ONLY)
CLASS_FIELDS = tuple(k + suffix for k in CLAUDE_CLASSES for suffix in ("", "-ceiling", "-records"))
UNOBSERVED = "unobserved-hook"
NO_ID = "shell-named-no-id"
DEFINITION = "no-id-definition"
OTHER = "no-id-other"
CUT_EDGE = "cut-edge-row"
ALL_CUT = "all-cut-file"
UNOBSERVED_CANDIDATE = "unobserved-candidate"
FIRST_CUT = object()
LAST_CUT = object()
SINGLE_CUT = object()
AGY_BRAIN = (Path(".gemini/antigravity-cli/brain"), Path(".gemini/antigravity/brain"))
SHELL_NAME = re.compile(r"(?:functions\.)?(?:bash|shell|shell_command|exec_command|local_shell_call|"
                        r"run_terminal_command|run_command)", re.I)
COMMAND_FIELD = re.compile(r"(?:cmd|command|command_?line)", re.I)
CALL_IDS = ("toolUseID", "toolUseId", "tool_use_id", "toolCallId", "toolCallID", "tool_call_id",
            "call_id", "callId", "callID", "id")
EXCLUSIONS = (*LEGACY_EXCLUSIONS, OVERSIZE, UNKNOWN_SHAPE)
DIR = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
VANISHED = "vanished-before-snapshot"
SYMLINK_SKIPPED = "symlink-skipped"
SYMLINK = object()
CHANGED = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ESTALE)


def valid_tool_id(cli, uid):
    return isinstance(uid, str) and bool(TOOL_ID.fullmatch(uid) or cli == "grok" and GROK_ID.fullmatch(uid))


def logs(home, root, pattern):
    """Yield live entries relative to open directories, None for losses and SYMLINK for links."""
    def walk(fd, relative):
        try:
            names = sorted(os.listdir(fd))
        except OSError as error:
            if error.errno not in CHANGED:
                raise
            yield None
            return
        if not names and not os.fstat(fd).st_nlink:
            yield None
        for name in names:
            if SKIP.search(name):
                continue
            path = relative / name
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    yield SYMLINK
                elif stat.S_ISDIR(info.st_mode):
                    child = os.open(name, DIR, dir_fd=fd)
                    try:
                        if os.path.samestat(info, os.fstat(child)):
                            yield from walk(child, path)
                        else:
                            yield None
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode) and fnmatch.fnmatchcase(name, pattern):
                    yield path, fd, info
            except OSError as error:
                if error.errno not in CHANGED:
                    raise
                yield None

    fd = os.open(home, DIR)
    try:
        for part in Path(root).parts:
            try:
                child = os.open(part, DIR, dir_fd=fd)
            except FileNotFoundError:
                return
            os.close(fd)
            fd = child
        yield from walk(fd, Path(root))
    finally:
        os.close(fd)


def copy_log(parent, name, before, dest):
    """Copy at most the original size. A changing file contributes no prefix."""
    def version(s):
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_nlink

    require(before.st_nlink == 1, "unsafe-log")
    try:
        source = os.open(name, READ, dir_fd=parent)
    except OSError as error:
        if error.errno in CHANGED:
            return None
        raise
    try:
        if version(os.fstat(source)) != version(before):
            return None
        digest = hashlib.sha256()
        left = before.st_size
        with os.fdopen(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            while left:
                try:
                    data = os.read(source, min(left, 1024 * 1024))
                except OSError as error:
                    if error.errno in CHANGED:
                        return None
                    raise
                if not data:
                    return None
                out.write(data)
                digest.update(data)
                left -= len(data)
        try:
            after = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except OSError as error:
            if error.errno in CHANGED:
                return None
            raise
        if version(before) == version(os.fstat(source)) == version(after):
            return digest.hexdigest()
    finally:
        os.close(source)


def snapshot(home, folder):
    files = {cli: [] for cli in CLIS}
    lost = {cli: collections.Counter() for cli in CLIS}
    with (folder / "SHA256SUMS").open("x") as manifest:
        for cli, sources in SOURCES.items():
            for root, pattern in sources:
                for entry in logs(home, root, pattern):
                    if entry is None or entry is SYMLINK:
                        lost[cli][VANISHED if entry is None else SYMLINK_SKIPPED] += 1
                        continue
                    path, parent, info = entry
                    dest = folder / sha(os.fsencode(path))
                    digest = copy_log(parent, path.name, info, dest)
                    if digest is None:
                        dest.unlink(missing_ok=True)
                        lost[cli][VANISHED] += 1
                        continue
                    files[cli].append((path, dest, info.st_size, digest))
                    print(digest, dest.name, sep="  ", file=manifest)
    return files, lost


def obj(x):
    return x if isinstance(x, dict) else {}


def items(xs):
    return (obj(x) for x in xs) if isinstance(xs, list) else ()


def string(x):
    return x if isinstance(x, str) else ""


def shell_command(argv):
    if isinstance(argv, str):
        return argv
    if (isinstance(argv, list) and len(argv) == 3 and
            posixpath.basename(string(argv[0])) in ("sh", "bash", "zsh", "dash", "fish") and
            argv[1] in ("-lc", "-c")):
        return argv[2]
    return None


def args(value):
    if isinstance(value, str):
        try:
            value = parse(value)
        except (ValueError, Invalid):
            return None
    return value if isinstance(value, dict) else None


def malformed(cli, brain, first, last, site):
    # Only the fixed CLI, check and physical position may leave the reader.
    require(cli in CLIS, "unknown-cli")
    kind = "brain" if brain else "plain"
    position = "single" if first and last else "first" if first else "last" if last else "mid"
    raise Invalid(f"malformed-log cli={cli} kind={kind} site={site} position={position}") from None


def decode_row(raw, cli, path, first, last):
    brain = cli == "agy" and any(root in path.parents for root in AGY_BRAIN)
    has_bom = brain and raw.startswith(codecs.BOM_UTF8)
    if has_bom:
        raw = raw.removeprefix(codecs.BOM_UTF8)
    try:
        return parse(raw.decode("utf-8") if brain else raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        if not brain or not (first or last):
            malformed(cli, brain, first, last, "decode")
    except (Invalid, ValueError):
        malformed(cli, brain, first, last, "strict-json")
    # A window can start inside one code point and end partway through another.
    data = raw.rstrip(b"\r\n")
    try:
        text = (re.sub(rb"^[\x80-\xbf]{1,3}", b"", data) if first else data).decode("utf-8")
    except UnicodeDecodeError as error:
        if not last or error.reason != "unexpected end of data":
            malformed(cli, brain, first, last, "edge-utf8")
        text = error.object[:error.start].decode("utf-8")
    line = data.strip()
    # A BOM on the first row identifies the actual start, even before another BOM.
    clipped_start = not has_bom and not line.startswith((b"{", b"["))
    if first and last:
        if clipped_start:
            return SINGLE_CUT  # The window can lose its start or both ends.
        if not line.startswith(b"{") or line.endswith(b"}"):
            malformed(cli, brain, first, last, "single-shape")
    elif not ((first and clipped_start and line.endswith(b"}")) or (last and line.startswith(b"{"))):
        malformed(cli, brain, first, last, "edge-shape")
    if last:
        # A truncated code point cannot excuse a syntax error earlier in the row.
        try:
            json.loads(text.strip())
        except json.JSONDecodeError as error:
            if not error.msg.startswith("Unterminated string") and error.pos < len(error.doc):
                malformed(cli, brain, first, last, "last-syntax")
        else:
            malformed(cli, brain, first, last, "last-complete")
        if first:
            return SINGLE_CUT
    return FIRST_CUT if first else LAST_CUT


def candidate_ceiling(found):
    # Largest whole number of IDs at or below max(10, 0.01% of found).
    return max(10, found // 10_000)


def candidates_pass(info):
    return not info[UNMATCHED] and all(info[k] <= info[k + "-ceiling"] for k in CLAUDE_CLASSES)


class CandidateProof:
    """Match record IDs across all files of one CLI, independent of file order."""
    def __init__(self):
        self.yielded, self.other = set(), set()
        self.shell, self.hooks = collections.Counter(), collections.Counter()
        self.rejected, self.dataflow, self.outside_flow = set(), set(), set()
        self.claude_found = 0
        self.candidates = self.cut = self.all_cut = self.no_id = self.definitions = 0
        self.file_cut = self.file_intact = False

    def claude_result(self, message):
        if message.get("role", "user") != "user":
            return
        for block in items(message.get("content")):
            uid = string(block.get("tool_use_id"))
            if uid and block.get("type") == "tool_result" and block.get("is_error") is True:
                content = block.get("content")
                if isinstance(content, list) and len(content) == 1:
                    part = obj(content[0])
                    content = part.get("text") if part.get("type") == "text" else None
                if TOOL_NAME_ERROR.fullmatch(string(content).strip()):
                    self.rejected.add(uid)

    def observe(self, cli, row):
        if row is SINGLE_CUT:
            self.all_cut += 1
            return []
        if row is FIRST_CUT or row is LAST_CUT:
            self.cut += 1
            self.file_cut = (cli, True, row is FIRST_CUT, row is LAST_CUT)
            return []
        self.file_intact = True
        found = list(calls(cli, obj(row)))
        self.yielded.update(uid for uid, *_ in found if string(uid))
        flow = cli == "claude" and obj(row).get("type") == "data-flow-records"
        if cli == "claude":
            self.claude_found += len(found)
            if flow:
                for entry in items(row.get("records")):
                    uid = string(entry.get("tool_use_id"))
                    if TOOL_ID.fullmatch(uid) and SHELL_NAME.fullmatch(string(entry.get("tool_name"))):
                        self.dataflow.add(uid)
            elif obj(row).get("type") == "user":
                self.claude_result(obj(row.get("message")))
        hint = False
        pending = [(row, None)]
        while pending:
            record, parent_id = pending.pop()
            if isinstance(record, list):
                pending.extend((v, None) for v in record)
            elif isinstance(record, str):
                if cli == "claude" and not flow and TOOL_ID.fullmatch(record):
                    # Match exact string mentions in either file order without retaining text.
                    # A hash collision can only keep an ID unmatched.
                    self.outside_flow.add(hash(record))
                hint = hint or bool(SHELL_NAME.fullmatch(record))
            elif isinstance(record, dict):
                if flow and record.get("type") in ("tool_use", "call-started", "tool_result"):
                    self.outside_flow.update(hash(record[k]) for k in CALL_IDS
                                             if TOOL_ID.fullmatch(string(record.get(k))))
                hint = hint or any(COMMAND_FIELD.fullmatch(k) for k in record)
                # Grok stores the function name one level below its call ID.
                uid = next((record[k] for k in CALL_IDS if record.get(k) is not None), parent_id)
                pending.extend((v, uid if k == "function" else None) for k, v in record.items())
                names = (record.get("name"), record.get("tool_name"), record.get("toolName"),
                         record.get("tool"), record.get("type"))
                if any(isinstance(name, str) and SHELL_NAME.fullmatch(name) for name in names):
                    if uid is None or uid == "":
                        self.no_id += 1
                        self.definitions += any(k in record for k in ("input_schema", "parameters", "schema"))
                    else:
                        self.shell[string(uid)] += 1
                elif record.get("type") == "tool_use" and string(record.get("name")) and string(record.get("id")):
                    self.other.add(record["id"])
                # SessionStart and Stop also have toolUseID, but do not refer to tool calls.
                if "toolUseID" in record and record.get("hookEvent") in (
                        "PreToolUse", "PostToolUse", "PostToolUseFailure"):
                    self.hooks[string(record["toolUseID"])] += 1
        self.candidates += hint and not found
        return found

    def finish_file(self):
        if self.file_cut and not self.file_intact:
            malformed(*self.file_cut, "no-intact-row")
        self.file_cut = self.file_intact = False

    def counts(self, found=None):
        named, hooks = self.shell.total(), self.hooks.total()
        missing = self.shell.keys() - self.yielded
        unmatched = sum(self.shell[uid] for uid in missing)
        matched = named - unmatched
        rejected = missing & self.rejected
        flow = {uid for uid in missing & self.dataflow if uid not in rejected and hash(uid) not in self.outside_flow}
        limit = candidate_ceiling(self.claude_found if found is None else found)
        classes = {}
        for name, ids in ((REJECTED_TOOL_NAME, rejected), (DATAFLOW_ONLY, flow)):
            records = sum(self.shell[uid] for uid in ids)
            classes[name] = len(ids)
            classes[name + "-ceiling"] = limit
            classes[name + "-records"] = records
            unmatched -= records
        linked = sum(n for uid, n in self.hooks.items() if uid in self.yielded)
        other = sum(n for uid, n in self.hooks.items() if uid in self.other and uid not in self.yielded)
        # Even a fragment with no surviving tool name could have lost it at the cut.
        return {CUT_EDGE: self.cut, ALL_CUT: self.all_cut, UNOBSERVED_CANDIDATE: self.cut + self.all_cut,
                NO_ID: self.no_id, DEFINITION: self.definitions, OTHER: self.no_id - self.definitions,
                UNRECOGNIZED: self.candidates, "shell_records": named, "shell_yielded": matched,
                UNMATCHED: unmatched, **classes, "tool_hooks": hooks, "hook_yielded": linked,
                "hook_non_shell": other, UNOBSERVED: hooks - linked - other}


def calls(cli, row):
    """Yield id, arguments, cwd override, and source preference within copies."""
    if cli == "claude":
        if row.get("type") == "call-started" and row.get("name") == "Bash":
            # Yielding the ID alone would mark an unusable start as matched.
            a = args(row.get("input"))
            if string(obj(a).get("command")):
                yield row.get("toolUseId"), a, "", False
        m = obj(row.get("message"))
        if m.get("role") == "assistant" or row.get("type") == "assistant":
            for block in items(m.get("content")):
                if block.get("type") == "tool_use" and block.get("name") == "Bash":
                    yield block.get("id"), args(block.get("input")), "", row.get("type") == "assistant"
    elif cli == "codex":
        p = obj(row.get("payload"))
        t = p.get("type")
        if row.get("type") == "event_msg":
            i = obj(p.get("item"))
            if t == "item_completed" and i.get("type") in ("CommandExecution", "commandExecution"):
                yield i.get("call_id") or i.get("id"), {"command": shell_command(i.get("command"))}, i.get("cwd"), True
            elif t in ("exec_command_begin", "exec_command_end"):
                yield p.get("call_id"), {"command": shell_command(p.get("command"))}, p.get("cwd"), True
        elif row.get("type") == "response_item":
            name = string(p.get("name")).removeprefix("functions.")
            if t == "local_shell_call":
                a = obj(p.get("action"))
                yield p.get("call_id") or p.get("id"), {"command": shell_command(a.get("command"))}, a.get("working_directory"), True
            elif t in ("function_call", "custom_tool_call") and name in (
                    "exec_command", "shell_command", "shell", "Bash"):
                a = args(p.get("arguments", p.get("input")))
                command = obj(a).get("cmd", obj(a).get("command"))
                yield (p.get("call_id") or p.get("id"),
                       {"command": shell_command(command)} if a is not None else None,
                       obj(a).get("workdir"), False)
    elif cli == "kimi":
        ev = obj(row.get("event"))
        if row.get("type") == "context.append_loop_event" and ev.get("type") == "tool.call" and ev.get("name") == "Bash":
            yield ev.get("toolCallId"), args(ev.get("args")), ev.get("cwd"), True
        if row.get("type") == "context.append_message":
            for tc in items(obj(row.get("message")).get("toolCalls")):
                if tc.get("name") == "Bash":
                    yield tc.get("toolCallId") or tc.get("id"), args(tc.get("args")), "", False
    elif cli == "grok":
        m = obj(row.get("message")) or row
        assistant = m.get("role") == "assistant" or m.get("type") == "assistant"
        for tc in items(m.get("tool_calls", m.get("toolCalls"))):
            fn = obj(tc.get("function")) or tc
            if fn.get("name") == "run_terminal_command":
                a = args(fn.get("arguments", fn.get("args"))) if assistant else None
                yield tc.get("id") or tc.get("toolCallId"), a, "", True
    elif cli == "agy":
        planner = row.get("type") == "PLANNER_RESPONSE" and row.get("source") == "MODEL"
        for tc in items(row.get("tool_calls")):
            if tc.get("name") == "run_command":
                a = args(tc.get("args")) if planner else None
                yield (tc.get("id") or tc.get("tool_call_id"), a, obj(a).get("Cwd"), True)


def sample(row):
    """Pair only the command bytes from typed PreToolUse records by tool ID."""
    payload = obj(row.get("payload"))
    for p in (row, payload, obj(row.get("hook_input")), obj(payload.get("hook_input")),
              obj(row.get("hookInput")), obj(payload.get("item"))):
        if p.get("hook_event_name", p.get("hookEventName")) != "PreToolUse":
            continue
        tc = obj(p.get("toolCall"))
        if (p.get("tool_name") or p.get("toolName") or tc.get("name")) not in (
                "Bash", "run_terminal_command", "run_command"):
            continue
        uid = p.get("tool_use_id") or p.get("tool_call_id") or p.get("toolCallId") or tc.get("id")
        a = obj(p.get("tool_input") or p.get("toolInput") or tc.get("args"))
        cmd = a.get("command", a.get("CommandLine"))
        if isinstance(uid, str) and isinstance(cmd, str):
            yield uid, sha(cmd.encode())


def absolute(cwd, parent=""):
    cwd = string(cwd)
    if cwd.startswith("file:"):
        u = urlsplit(cwd)
        require(u.netloc in ("", "localhost") and u.path.startswith("/") and
                not u.query and not u.fragment, "invalid-cwd-uri")
        cwd = unquote(u.path, errors="strict")
    if cwd and not cwd.startswith("/") and parent:
        cwd = posixpath.join(parent, cwd)
    if not cwd.startswith("/") or "\0" in cwd:
        return ""
    return "/" + posixpath.normpath(cwd).lstrip("/")


def cd_copy(blob, command):
    if not command or not blob.endswith(command):
        return False
    prefix = blob[:-len(command)]
    if not (prefix.startswith("cd ") and prefix.endswith(" && ")):
        return False
    try:
        words = shlex.split(prefix)
    except ValueError:
        return False
    return len(words) == 3 and words[0] == "cd" and words[-1] == "&&"


def extract(home, recover=None, *, progress=False):
    # Raw snapshots never enter the checkout or a Colima bind mount.
    with tempfile.TemporaryDirectory(prefix=".stage7-logs-", dir="/tmp") as tmp:
        folder = Path(tmp)
        require(stat.S_IMODE(folder.stat().st_mode) == 0o700, "unsafe-snapshot")
        files, lost = snapshot(home, folder)
        if progress:
            print("snapshot files", sum(map(len, files.values())), VANISHED,
                  sum(c[VANISHED] for c in lost.values()), flush=True)
        return extract_snapshot(files, lost, recover)


def extract_snapshot(files, lost, recover):
    selected = {}
    stats = {}
    for cli, entries in files.items():
        excluded = dict.fromkeys(EXCLUSIONS, 0)
        stats[cli] = st = {"files": 0, "found": 0, "replayed": 0, "excluded": excluded,
                           VANISHED: lost[cli][VANISHED], SYMLINK_SKIPPED: lost[cli][SYMLINK_SKIPPED],
                           "snapshot": {f.name: digest for _, f, _, digest in entries},
                           "snapshot_bytes": {f.name: size for _, f, size, _ in entries},
                           "cwd_fallback": 0, "sidechain_calls": 0, "hook_pairs": 0,
                           "hook_command_equal": 0, "different_copies": 0, "opaque_exec": 0}
        last, samples, best = {}, {}, {}
        unknown, recognized = set(), set()
        proof = CandidateProof()
        code = CodeMode(st) if cli == "codex" else None
        blobs = []
        for path, dest, left, file_hash in entries:
            with os.fdopen(os.open(dest, READ), "rb") as stream:
                info = os.fstat(stream.fileno())
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == left,
                        "unsafe-snapshot-file")
                actual = hashlib.sha256()
                if code:
                    code.start_file()
                st["files"] += 1
                sid = turn = ""
                if cli == "kimi" and "agents" in path.parts:
                    sid = path.parts[path.parts.index("agents") - 1]
                elif cli == "grok":
                    sid = path.parent.name
                    last[sid] = absolute(unquote(path.parent.parent.name))
                elif cli == "agy":
                    sid = path.stem
                while left:
                    first = left == info.st_size
                    raw = stream.readline(left)
                    require(raw, "short-log")
                    actual.update(raw)
                    left -= len(raw)
                    if not raw.strip():
                        continue
                    row = decode_row(raw, cli, path, first, not left)
                    found = proof.observe(cli, row)
                    if not isinstance(row, dict):
                        continue
                    if cli == "codex" and row.get("type") == "session_meta":
                        sid = string(obj(row.get("payload")).get("id"))
                    elif cli != "codex":
                        sid = string(row.get("sessionId") or row.get("session_id") or
                                     row.get("conversationId")) or sid
                    p = obj(row.get("payload"))
                    if cli == "codex" and p.get("turn_id"):
                        turn = string(p["turn_id"])
                    if cli == "codex" and row.get("type") in ("turn_context", "session_meta"):
                        cwd = absolute(p.get("cwd"))
                    else:
                        cwd = absolute(row.get("cwd") or row.get("workingDirectory"))
                    if sid and cwd:
                        last[sid] = cwd
                    if code:
                        code.observe(row, p, sid, cwd or last.get(sid, ""), turn)
                    for uid, digest in sample(row):
                        samples.setdefault(uid, set()).add(digest)
                    for uid, a, override, primary in found:
                        if cli in ("kimi", "grok", "agy"):
                            if string(uid):
                                (unknown if a is None else recognized).add(uid)
                            elif a is None:
                                excluded[UNKNOWN_SHAPE] += 1
                            if a is None:
                                continue
                        st["found"] += 1
                        st["sidechain_calls"] += "subagents" in path.parts
                        if not valid_tool_id(cli, uid):
                            excluded["unparseable"] += 1
                            continue
                        cmd = obj(a).get("CommandLine" if cli == "agy" else "command")
                        if cli == "claude" and row.get("type") == "api-request-blob":
                            blobs.append((uid, string(cmd)))
                        current = absolute(override, cwd or last.get(sid, "")) or cwd
                        folder = current or last.get(sid, "")
                        error = ""
                        if a is None or not IDENT.fullmatch(sid):
                            error = "unparseable"
                        elif not string(cmd):
                            error = "no-command"
                        elif not folder:
                            error = "no-cwd"
                        rank = (not error, primary, bool(current))
                        if uid in best:
                            excluded["duplicate"] += 1
                            st["different_copies"] += best[uid][2] != cmd
                            if best[uid][0] >= rank:
                                continue
                        best[uid] = rank, error, cmd, folder, sid, not current, turn
                require(actual.hexdigest() == file_hash, "snapshot-drift")
                proof.finish_file()
                if code:
                    code.finish_file()
        if cli == "agy":
            st["allow_single_edge"] = True
            st["bom_marks_start"] = True
        # An unsupported echo can precede or follow the usable copy in another file.
        excluded[UNKNOWN_SHAPE] += len(unknown - recognized)
        st["found"] += excluded[UNKNOWN_SHAPE]
        if cli == "claude":
            st.update(api_request_copies=0, api_request_different=0, api_request_cd=0)
            for uid, blob in blobs:
                rank, error, cmd, *_ = best[uid]
                if not error and rank[1]:
                    st["api_request_copies"] += 1
                    st["api_request_different"] += blob != cmd
                    st["api_request_cd"] += cd_copy(blob, cmd)
        if code:
            st["found"] += st["blocked_outputs"]
            st["blocked_replay_ids"] = []
            pending = {}
            for uid, sid, parent, turn, reason, cmd, override in code.blocked(recover):
                if not TOOL_ID.fullmatch(uid) or not IDENT.fullmatch(sid) or uid in best:
                    continue
                folder = absolute(override, parent) if override else parent
                if not folder:
                    continue
                # Static extraction cannot establish the runtime state of earlier JS cells.
                # Keep a candidate provisional until the measured old verdict confirms it.
                paired = samples.pop(uid, None)
                pending[uid] = (reason, paired == {sha(cmd.encode())} if paired else None)
                best[uid] = (True, True, True), "", cmd, folder, sid, False, turn
            if pending:
                st["blocked_pending"] = pending
            excluded["blocked-unresolved"] = st["blocked_outputs"] - len(pending) - excluded[OVERSIZE]
            del code
        st.update(proof.counts(st["found"]))
        for uid, (_, error, cmd, cwd, sid, fallback, turn) in best.items():
            if error:
                excluded[error] += 1
                continue
            if uid in samples:
                st["hook_pairs"] += 1
                st["hook_command_equal"] += samples[uid] == {sha(cmd.encode())}
            st["cwd_fallback"] += fallback
            st["replayed"] += 1
            selected[cli, uid] = (cli, uid, sid, cwd, cmd, turn)
    require(selected, "empty-log-plan")
    denominator(stats, selected)
    return list(selected.values()), stats


def denominator(stats, keys):
    seen = set()
    counts = collections.Counter()
    for key in keys:
        require(key not in seen, "duplicate-record")
        seen.add(key)
        counts[key[0]] += 1
    require(set(stats) == set(CLIS) and set(counts) <= set(CLIS), "unknown-cli")
    for cli, st in stats.items():
        ex = st["excluded"]
        expected = LEGACY_EXCLUSIONS if "files" in st and "snapshot" not in st else EXCLUSIONS
        require(set(ex) == set(expected) and all(type(n) is int and n >= 0 for n in ex.values()) and
                st["replayed"] == counts[cli] and st["found"] == counts[cli] + sum(ex.values()),
                "denominator")
    require(seen, "empty-plan")
