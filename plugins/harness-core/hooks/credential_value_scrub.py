"""Apply the hook's sed rules without replacing an active JSONL writer's inode.

PostToolUse hooks run before the CLI writes the tool result row, so one pass over
the transcript cannot see the value it was called for (#450). --pending exits 3
while that row is missing. The caller then starts --deferred, which waits for the row
outside the hook timeout, rewrites the transcript and records the outcome through
credential_leak_followup.sh.
"""

from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time


PENDING = 3
NOTIFICATION_SWEEP = os.environ.get("HARNESS_NOTIFICATION_SWEEP")
RESULT_TIMEOUT = 600  # a slower parallel tool call can hold back this row
RECHECK_DELAY = 5  # A parallel hook may run before the CLI finishes the same turn.
RECHECK_AGE = 86400  # one day after the ten-minute wait
SCAN_TIMEOUT = 7  # leave time to warn before the CLI's 10-second hook timeout
SCAN_LIMIT = 180  # bound the scanner and all of its grep/sed children
STATE_DIR = Path.home() / ".claude/state/credential_scrub/deferred"
HOOK_ID_FIELDS = ("tool_use_id", "toolUseId", "tool_call_id", "toolCallId")
CALL_ID_FIELDS = HOOK_ID_FIELDS + ("call_id",)  # Codex response items


def nodes(value):
    yield value
    for item in (value.values() if isinstance(value, dict)
                 else value if isinstance(value, list) else ()):
        yield from nodes(item)


def hook_call_id(payload):
    return next((payload[k] for k in HOOK_ID_FIELDS
                 if isinstance(payload.get(k), str) and payload[k]), "")


def result_parts(row, call_id):
    """Return the decoded parts of a row that belong to this call's result, or None.
    One row can carry the results of several calls."""
    results = [node for node in nodes(row) if isinstance(node, dict)
               and any(field in node for field in CALL_ID_FIELDS)
               and str(node.get("type")).endswith(("tool_result", "tool.result", "_output"))]
    own = [node for node in results
           if any(node.get(field) == call_id for field in CALL_ID_FIELDS)]
    if own and len(results) == 1 and isinstance(row, dict):
        own.append(row.get("toolUseResult"))  # Claude's structured copy names no call
    return own or None


@contextmanager
def regular_file(path, write=False, *, private=False):
    """Pin each directory below the transcript root before opening a saved result."""
    path = Path(path)
    with ExitStack() as stack:
        parent = None
        if private or path.parent.name == "tool-results":
            if private:
                parts = path.parent.relative_to(Path.home()).parts
                if ".." in parts:
                    raise ValueError("invalid session path")
                directories = (Path.home(), *parts)
            else:
                directories = (path.parent.parent, "tool-results")
            for directory in directories:
                parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                 dir_fd=parent)
                stack.callback(os.close, parent)
            path = path.name
        flags = (os.O_RDWR if write else os.O_RDONLY) | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path, flags, dir_fd=parent)
        stream = stack.enter_context(os.fdopen(fd, "r+b" if write else "rb"))
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or (parent is not None and info.st_nlink != 1)):
            raise ValueError("expected a private regular file")
        yield stream


def session_root(path):
    transcript = Path(path)
    if transcript.parent.name == "subagents":
        return transcript.parent.parent
    return transcript.with_suffix("")


def saved_output(path, session, parts, saved=None):
    """Only a structured path or the CLI's header can name this call's file."""
    refs = {saved} if saved else set()
    for part in parts:
        if isinstance(part, dict):
            for key in ("persistedOutputPath", "persisted_output_path"):
                if part.get(key):
                    refs.add(part[key])
    for text in nodes(parts):
        if isinstance(text, str) and text.startswith("<persisted-output>"):
            header = text.partition("\n")[2].partition("\n")[0]
            refs.add(header.partition("Full output saved to: ")[2].strip())
    if not refs:
        return None
    if len(refs) != 1:
        raise ValueError("conflicting saved output references")
    target = Path(refs.pop())
    root = session_root(path)
    if (not target.is_absolute() or ".." in target.parts or root.name != session
            or target.parent != root / "tool-results"):
        raise ValueError("invalid saved output reference")
    return str(target)


def hook_output(raw, path):
    """Include a file named by this call even if the preview contains no match."""
    if not path or not raw:
        return None, ""
    marker = b"persisted" if isinstance(raw, bytes) else "persisted"
    if marker not in raw and not (session_root(path) / "tool-results").is_dir():
        return None, ""
    payload = json.loads(raw)
    call = hook_call_id(payload)
    session = payload.get("session_id") or payload.get("sessionId") or payload.get("conversationId")
    try:
        parts = [payload.get(key) for key in ("tool_response", "tool_output", "toolResponse", "toolOutput")]
        saved = saved_output(path, session, parts)
        if saved and not call:
            raise ValueError("missing call ID for saved output")
        if not saved and call and session_root(path).name == session:
            saved = saved_output(path, session, find_result(path, call)[0] or [])
        if saved:
            try:
                with regular_file(saved) as stream:
                    return saved, stream.read().decode("utf-8")
            except FileNotFoundError:
                return saved, None  # The CLI may create the file after the hook.
    except (OSError, ValueError, TypeError):
        return "", ""  # Still scrub inline matches, but never claim success.
    return None, ""


def scrub_input(raw, path):
    """Read Kimi's structured error for both scanners. Other adapters keep their input."""
    failure = b"PostToolUseFailure" if isinstance(raw, bytes) else "PostToolUseFailure"
    if raw and failure in raw:
        event = json.loads(raw)
        error = event.get("error")
        if (event.get("hook_event_name") == "PostToolUseFailure"
                and isinstance(error, dict) and isinstance(error.get("message"), str)
                and ("tool_call_id" in event or "client_type" in event)
                and not {"toolCall", "conversationId", "tool_use_id", "sessionId"} & event.keys()
                and not os.getenv("ANTIGRAVITY_CONVERSATION_ID")):
            return None, error["message"], (event.get("session_id"), event.get("tool_call_id"))
    saved, text = hook_output(raw, path)
    return saved, text, None


def grok_updates(path):
    return (Path(path).name == "updates.jsonl" and
            (Path(path).is_relative_to(Path.home() / ".grok") or bool(os.getenv("GROK_SESSION_ID"))))


def grok_session(path, session, call):
    parts = Path(path).relative_to(Path.home() / ".grok/sessions").parts
    if (len(parts) != 3 or ".." in parts or parts[1:] != (session, "updates.jsonl")
            or not re.fullmatch(r"[A-Za-z0-9_-]+", session)
            or not re.fullmatch(r"[A-Za-z0-9_:-]+", call)):
        raise ValueError("invalid Grok session or call")
    return Path(path).parent


def grok_input(payload, path):
    """Unify Grok's two spellings before the existing multiline scan."""
    event = json.loads(payload)
    session = event.get("session_id") or event.get("sessionId")
    call = hook_call_id(event)
    grok_session(path, session, call)
    for keys, expected in ((HOOK_ID_FIELDS, call), (("session_id", "sessionId"), session),
                           (("transcript_path", "transcriptPath"), path)):
        if any(event[k] != expected for k in keys if k in event):
            raise ValueError("inconsistent Grok hook identity")
    if os.getenv("GROK_SESSION_ID", session) != session:
        raise ValueError("inconsistent Grok session")
    if event.get("hookEventName") == "post_tool_use_failure":
        event["hook_event_name"] = "PostToolUseFailure"
    if "toolResult" in event:
        result = event.pop("toolResult")
        if event.get("tool_response") is not None and event["tool_response"] != result:
            raise ValueError("inconsistent Grok tool result")
        event["tool_response"] = result
    result = event.get("tool_response")
    if isinstance(result, dict) and isinstance(result.get("output"), list):
        output = bytes(result["output"]).decode(errors="replace")
        if output and output not in (result.get("output_for_prompt") or ""):
            event["tool_output"] = [event.get("tool_output"), output]
    return json.dumps(event).encode()


def decode_result(row, call_id):
    if call_id.encode("utf-8", "replace") in row:
        try:
            return result_parts(json.loads(row), call_id)
        except ValueError:
            pass
    return None


def find_result(path, call_id, offset=0):
    """Return (result_parts or None, offset of the first row not read completely)."""
    with regular_file(path) as stream:
        if os.fstat(stream.fileno()).st_size < offset:
            offset = 0
        stream.seek(offset)
        for row in stream:
            if row.endswith(b"\n"):
                offset += len(row)
            parts = decode_result(row, call_id)
            if parts:
                return parts, offset
    return None, offset


def _codex_payload(row):
    try:
        payload = json.loads(row).get("payload")
    except (ValueError, AttributeError):
        return None
    return payload if isinstance(payload, dict) else None


def _codex_turn(payload):
    meta = payload.get("internal_chat_message_metadata_passthrough")
    return meta.get("turn_id") if isinstance(meta, dict) else None


def codex_outer_calls(path, inner_id):
    """Codex code mode (#578): the hook names the inner exec_command, whose id is only
    the item id of an event_msg item_completed row. The output lives in the
    custom_tool_call_output of the outer `exec` call of the same turn. Candidates are
    that turn's custom tool calls started before the item and not answered before it.
    Several candidates cannot be told apart, so all of them count as this result; the
    caller redacts the whole transcript, so every candidate output is covered. Return
    their result parts once every candidate has answered, else None (keep waiting).
    No item, no turn id or no candidate: None, so the caller's timeout reports FAILED.
    Returns {call id: result parts} once every candidate has answered."""
    turn, calls, answered, outputs = None, [], set(), {}
    with regular_file(path) as stream:
        for row in stream:
            if not row.endswith(b"\n"):
                break  # the last row is still being written
            if b"custom_tool_call" not in row and inner_id.encode("utf-8", "replace") not in row:
                continue
            payload = _codex_payload(row)
            if payload is None:
                continue
            kind, call = payload.get("type"), payload.get("call_id")
            if kind == "item_completed" and turn is None:
                item = payload.get("item")
                if isinstance(item, dict) and item.get("id") == inner_id:
                    turn = payload.get("turn_id")
                    if not isinstance(turn, str) or not turn:
                        return None
                    calls = [c for t, c in calls if t == turn and c not in answered]
            elif kind == "custom_tool_call" and isinstance(call, str) and turn is None:
                calls.append((_codex_turn(payload), call))
            elif kind == "custom_tool_call_output" and isinstance(call, str):
                if turn is None:
                    answered.add(call)
                elif call in calls:
                    outputs[call] = result_parts(json.loads(row), call)
    if turn is None or not calls or any(not outputs.get(call) for call in calls):
        return None
    return {call: outputs[call] for call in calls}


def codex_outer_result(path, inner_id):
    outputs = codex_outer_calls(path, inner_id)
    return [part for parts in outputs.values() for part in parts] if outputs else None


def lookup_result(path, call_id):
    """This call's result parts: its own row, else a Codex code-mode outer output."""
    return find_result(path, call_id)[0] or codex_outer_result(path, call_id)


def replace_field(text, field, before, after):
    """Edit one unambiguous JSON field without reformatting unrelated tokens."""
    start, = (m.end() for m in re.finditer(rf'"{field}"\s*:\s*(?="|\[)', text))
    value, end = json.JSONDecoder().raw_decode(text, start)
    if value != before or before == after:
        raise ValueError("inconsistent result field")
    clean = json.dumps(after, ensure_ascii=False, separators=(",", ":"))
    return text[:start] + clean + text[end:]


def scrub_kimi(path, ids, message, replacement):
    """A failed call already has a wire row. Never run a transcript-wide filter for it."""
    session, call = ids
    path = Path(path)
    root = Path(os.environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code") / "sessions"
    parts = path.relative_to(root).parts
    if (len(parts) != 5 or parts[1:] != (session, "agents", "main", "wire.jsonl")
            or not re.fullmatch(r"[A-Za-z0-9_-]+", session)
            or not isinstance(call, str) or not call or ".." in parts
            or any(p.is_symlink() for p in path.parents[:5])):
        raise ValueError("invalid Kimi session or call")
    if not isinstance(replacement, str) or message == replacement:
        raise ValueError("no Kimi redaction")

    with regular_file(path) as stream:
        info = os.fstat(stream.fileno())
        if info.st_nlink != 1:
            raise ValueError("expected a private Kimi wire file")
        for line in stream:
            if not decode_result(line, call):
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("type") != "context.append_loop_event":
                continue
            event = row.get("event")
            if (row.get("agentId") != "main" or not isinstance(event, dict)
                    or event.get("type") != "tool.result" or event.get("toolCallId") != call):
                continue
            result = event.get("result")
            if (not isinstance(result, dict) or result.get("isError") is not True
                    or not isinstance(result.get("output"), str)):
                continue
            if result["output"] not in (message, replacement):
                break
            original = line.removesuffix(b"\n")
            offset = stream.tell() - len(line)
            encoded = original
            if result["output"] == message:
                text = replace_field(original.decode(), "output", message, replacement)
                encoded = text.encode("utf-8", "backslashreplace")
                result["output"] = replacement
                if json.loads(encoded) != row:
                    break

            def replace(data, count):
                return [encoded if data == original else data]

            # Either scanner can finish first. Even on a no-op, verify the exact
            # replacement on the original descriptor, not just a redaction marker.
            only = (call, [info.st_dev, info.st_ino])
            changed = rewrite(path, replace, replace, "skip", only=only)
            actual = os.pread(stream.fileno(), len(original), offset)
            if (changed > 1 or not os.path.samestat(info, os.lstat(path))
                    or len(actual) != len(original) or actual.strip() != encoded.strip()):
                break
            return 1
    raise ValueError("Kimi failure redaction not confirmed")


def wait_for_result(path, call_id):
    deadline = time.monotonic() + RESULT_TIMEOUT
    offset = 0
    size = -1
    while True:
        row, offset = find_result(path, call_id, offset)
        if not row:
            # shortcut: rescans the whole transcript, only when it grew; index it if this gets slow.
            grown = os.stat(path).st_size
            if grown != size:
                size = grown
                row = codex_outer_result(path, call_id)
        if row or time.monotonic() >= deadline:
            return row
        time.sleep(0.25)


def state_file(path, call_id, source):
    """A deferred pass can be empty, 'queued', 'failed' or 'done'. A late scanner
    leaves a one-shot 'failed', 'confirmed' or 'clean' notice for the same transcript."""
    transcript, call = (hashlib.sha256(os.fsencode(str(value))).hexdigest()[:32]
                        for value in (path, call_id))
    return STATE_DIR / f"{transcript}.{call}.{source}"


def write_state(path, call_id, source, text):
    try:
        STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        if STATE_DIR.is_symlink():
            return False
        with tempfile.NamedTemporaryFile("w", dir=STATE_DIR, delete=False) as temp:
            try:
                temp.write(text)
                temp.flush()
                if source == "retry":
                    os.fsync(temp.fileno())
                os.replace(temp.name, state_file(path, call_id, source))
            finally:
                Path(temp.name).unlink(missing_ok=True)
        return True
    except OSError:
        return False  # The incident log must still get the outcome.


def mark_pending(path, call_id, source):
    """Record the job before detaching, so a killed pass cannot disappear."""
    write_state(path, call_id, source, "")


def queue_recheck(path, call, session, source, original, saved=None):
    # Only identity metadata survives. Both scrubbers share one request.
    job = dict(transcript=path, session_id=session, call_id=call,
               identity=[original.st_dev, original.st_ino])
    if saved:
        job["file"] = Path(saved).name
    if (not os.path.isabs(path) or not write_state(path, call, source, "queued")
            or not write_state(path, call, "retry", json.dumps(job))):
        write_state(path, call, source, "failed")
        raise OSError("unable to queue recheck")


def report_failures(path):
    """Consume notices for this transcript. Keep 'done' for the other scrubber."""
    failed = confirmed = clean = False
    own = state_file(path, "", "").name.split(".")[0]
    for state in STATE_DIR.glob("*.*.*"):
        try:
            if state.suffix in (".retry", ".checking"):
                continue
            text = state.read_text()
            stale = time.time() - state.stat().st_mtime > RESULT_TIMEOUT + 60
            if text == "queued" and (not stale or state.with_suffix(".retry").exists()
                                     or state.with_suffix(".checking").exists()):
                continue
            if text == "done":
                if stale:
                    state.unlink()
            elif state.name.startswith(own) and (text or stale):
                state.unlink()
                if text == "confirmed":
                    confirmed = True
                elif state.suffix == ".scan" and text == "clean":
                    clean = True
                else:
                    failed = True
        except OSError:
            pass
    if confirmed and not failed:
        print("An earlier credential scan finished and confirmed an in-place redaction. ")
    elif clean and not failed:
        print("An earlier credential scan finished and found no matches. ")
    return failed


def redacted_by_other(path, call_id, source):
    """Whether the other scrubber confirmed a redaction for this very call."""
    other = state_file(path, call_id, "hash" if source == "value" else "value")
    for _ in range(20):
        try:
            state = other.read_text()
        except OSError:
            return False
        if state:
            return state == "done"
        time.sleep(0.25)  # It holds the same result and may still be finishing.
    return False


def scan_rules(path, parts):
    """The sed rules a standalone scan of these result parts produces (empty: no match)."""
    text = "\n".join(node for node in nodes(parts) if isinstance(node, str))
    payload = json.dumps({"tool_response": parts, "tool_output": text}).encode()
    output = subprocess.check_output(
        ["bash", Path(__file__).with_suffix(".sh"), "--scan", path, "--rules"],
        input=payload, timeout=SCAN_LIMIT)
    return output.decode().rstrip("\0").split("\0") if output else []


def scan_and_redact_row(path, call, identity):
    """Redact one row with exactly the rules a standalone scan of that row gives,
    so an allow-listed example beside it stays as the plain path would leave it."""
    parts = find_result(path, call)[0]
    rules = scan_rules(path, parts) if parts else []
    return sed_rewrite(path, rules, "wait", (call, identity)) if rules else 0


def codex_item(path, inner_id):
    """The item_completed item for this inner id: it carries the output text too."""
    with regular_file(path) as stream:
        for row in stream:
            if inner_id.encode("utf-8", "replace") in row:
                payload = _codex_payload(row)
                item = payload.get("item") if payload else None
                if payload and payload.get("type") == "item_completed" and isinstance(item, dict) \
                        and item.get("id") == inner_id:
                    return item
    return None


# A literal must look like a credential: the secret part of a match only (never the
# user, host or scheme around it), at least 10 characters with at least 3 distinct ones.
# 10 is the length of the <REDACTED> marker: the rewrite is in place and a row cannot
# grow, so a shorter value could not be replaced in a bare copy (#698 r4).
# A shorter secret span is never replaced as a literal, and finding one blocks confirmation.
MIN_LITERAL = len("<REDACTED>")
MIN_DISTINCT = 3
SECRET_MARK = "\ue000"  # private use: cannot be part of a scanned value
OTHER_MARK = "\ue001"
TRAILING = ".,;:!?)]}'\""  # sentence punctuation a value class may admit


MARKER = r"<REDACTED(?:_[A-Z]+)?>"  # every redaction marker the rules write
# Fields that hold transcript structure, not content: never a literal (a "secret" equal
# to one would otherwise rewrite the row types and ids).
STRUCTURAL = {"type", "id", "call_id", "turn_id", "thread_id", "role", "name", "status",
              "source", "process_id", "tool_use_id", "uuid", "parentUuid", "sessionId"}


def literal_program(rules):
    """The rules with the last marker of each replacement (the secret: the password in
    user:password) as SECRET_MARK and any earlier one (a user name) as OTHER_MARK."""
    program = "\n".join(rules[0::2])
    program = re.sub(MARKER + r"(?=[^~\n]*" + MARKER + r"[^~\n]*~)", OTHER_MARK, program)
    return re.sub(MARKER, SECRET_MARK, program)


class Extracted:
    """Secret spans found so far: values long enough to replace as literals, shorter ones
    only to check for, and whether every text could be read exactly."""

    def __init__(self):
        self.values, self.short, self.complete = set(), set(), True


def matched_values(path, parts, rules=None, found=None):
    """The secret values these rules (default: a standalone scan) redact in the parts.

    The rules run once with marks in place of the redaction marker, so each value is
    the exact span between the unchanged text around a mark (linear, no diff). A text
    whose spans cannot be placed (a rule that rewrites the text around its value, such
    as a scheme separator) is skipped and marks the result incomplete: the caller still
    redacts by rule but does not confirm. Returns the Extracted collector."""
    found = found or Extracted()
    try:
        rules = scan_rules(path, parts) if rules is None else rules
    except (OSError, subprocess.SubprocessError):
        found.complete = False
        return found
    if not rules:
        return found
    program = literal_program(rules)
    for text in nodes(parts):
        if not isinstance(text, str):
            continue
        try:
            found_here = _spans(text, program)
        except (ValueError, OSError, subprocess.SubprocessError, UnicodeError):
            found.complete = False
            continue
        # A span can end in sentence punctuation its rule admits: the trimmed form is a
        # literal too, so a bare copy without it goes (#716 (5)). Add-only.
        for value in {form for span in found_here for form in (span, span.rstrip(TRAILING))}:
            if len(value) >= MIN_LITERAL and len(set(value)) >= MIN_DISTINCT:
                try:
                    value.encode("utf-8")
                except UnicodeError:  # a lone surrogate: skip it, keep the others (#716 (1))
                    found.complete = False
                    continue
                found.values.add(value)
            elif value:
                found.short.add(value)  # never replaced; its copies block confirmation
    return found


def _spans(text, program):
    if SECRET_MARK in text or OTHER_MARK in text:
        raise ValueError("mark in scanned text")
    quoted = json.dumps(text, ensure_ascii=False).encode("utf-8", "backslashreplace")
    pieces = re.split(f"({SECRET_MARK}|{OTHER_MARK})", json.loads(filter_rows(quoted, program, 1)[0]))
    if len(pieces) == 1:
        if pieces[0] != text:
            raise ValueError("rewrite without a secret span")  # #716 (3)
        return []
    segments, marks = pieces[0::2], pieces[1::2]
    if not text.startswith(segments[0]):
        raise ValueError("unexpected rewrite")
    pos, spans = len(segments[0]), []
    for index, (mark, segment) in enumerate(zip(marks, segments[1:]), 1):
        if index == len(marks):
            end = len(text) - len(segment)
            if end < pos or not text.endswith(segment):
                raise ValueError("unexpected rewrite")
        else:
            end = text.find(segment, pos) if segment else -1
            if end < 0:
                raise ValueError("adjacent or unplaced values")
        if mark == SECRET_MARK:
            spans.append(text[pos:end])
        pos = end + len(segment)
    if not any(spans):
        # A changed text with no secret span to trace: redact by rule, never confirm (#716 (3)).
        raise ValueError("rewrite without a secret span")
    return spans


def structural_values(path):
    """String values of structural fields anywhere in the transcript except inside tool
    content: a tool's JSON result or arguments cannot plant an exemption (#716 (4)), and
    any other nested position stays protected."""
    out = set()
    with regular_file(path) as stream:
        for row in stream:
            try:
                data = json.loads(row)
            except ValueError:
                continue
            for node in transcript_structure(data):
                out.update(v for k, v in node.items() if k in STRUCTURAL and isinstance(v, str))
    return out


TOOL_CONTENT = {"result", "structuredContent", "structured_content", "arguments", "input",
                "content_items", "tools", "_meta"}  # tool-provided JSON or definitions


def transcript_structure(value):
    """The dicts of a row, not descending into tool-provided JSON."""
    if isinstance(value, dict):
        yield value
        children = [v for k, v in value.items() if k not in TOOL_CONTENT]
    else:
        children = value if isinstance(value, list) else ()
    for child in children:
        yield from transcript_structure(child)


def redact_outer_rows(path, inner_id, outer, redact, row_redact, identity, own=None):
    """Code mode (#578, #698): rewrite the transcript with this call's rules as the plain
    path does, except the candidate rows. Each candidate row gets exactly the rules a
    standalone scan of it gives (none: left alone). The secret values this call redacts
    are then replaced as literals everywhere, so a bare copy without a label goes too.
    Confirm only when every value was read exactly and no candidate row and no
    item_completed item has a rule hit or a copy of a secret value (short ones too)."""
    # Values first: the redactions below remove the text they are taken from. own is
    # this call's output and rules, piped in by the hook; the candidate and item scans
    # add labelled copies. An allow-listed example matches no rule, so it is no value.
    item = codex_item(path, inner_id)
    found = Extracted()
    if own and own[0]:
        matched_values(path, [own[0]], own[1], found)
    for call in outer:
        matched_values(path, outer[call], None, found)
    if item is not None:
        matched_values(path, [item], None, found)
    structure = structural_values(path)
    # Inside a structural value: a replacement would corrupt it, so never replaced. Around
    # one: replacing it cannot touch the field, so it is replaced. Neither confirms (#716 (2)).
    inside = {v for v in found.values if any(v in s for s in structure)}
    blocked = inside | {v for v in found.values if any(s in v for s in structure if s)}
    literals = found.values - inside
    changed = redact(path, "wait", keep=tuple(outer))
    changed += sum(row_redact(path, call, identity) for call in outer)
    if literals:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)  # -I leaves the script directory off sys.path
        import credential_scrub as cs
        changed += cs.redact_jsonl(Path(path), [v.encode("utf-8") for v in literals], "wait")
    watch = found.values | found.short

    def left(parts):
        if not parts:
            return True  # a candidate row that cannot be found again is not confirmed
        texts = [t for t in nodes(parts) if isinstance(t, str)]
        return bool(scan_rules(path, parts)) or any(v in t for v in watch for t in texts)

    item = codex_item(path, inner_id)
    remaining = [call for call in outer if left(find_result(path, call)[0])]
    if item is not None and left([item]):
        remaining.append(inner_id)
    # A secret span under the literal floor cannot be traced to its bare copies: redact by
    # rule, never confirm (#698 r4). The floor is not lowered.
    confirmed = changed and found.complete and not found.short and not blocked and not remaining
    return changed if confirmed else 0


def redact_result(path, call_id, source, redact, session, saved=None, *, before=None,
                  deferred=False, rechecking=False, row_redact=None, own=None):
    """Count changes only if this result was redacted. A preview cannot prove it."""
    early = 0
    original = os.lstat(path)
    if deferred:
        if saved:
            try:
                early = redact(saved_output(path, session, [], saved), "redact")
            except (OSError, ValueError, subprocess.SubprocessError):
                pass  # Try again after the row arrives.
        before = wait_for_result(path, call_id)
        if before is None:
            return queue_recheck(path, call_id, session, source, original, saved)
    if row_redact and before and not find_result(path, call_id)[0]:
        outer = codex_outer_calls(path, call_id)
        if outer:
            return redact_outer_rows(path, call_id, outer, redact, row_redact,
                                     [original.st_dev, original.st_ino], own)
    try:
        changed = redact(path, "wait")
    finally:
        # Even an unfinished transcript tail must not prevent a safe file rewrite.
        target = saved_output(path, session, before, saved) if before and saved != "" else None
        if target:
            try:
                count = early + redact(target, "redact")
            except FileNotFoundError:
                if rechecking:
                    raise
                queue_recheck(path, call_id, session, source, original, target)
                count = None
    after = lookup_result(path, call_id)
    if not before or not after or saved == "":
        return 0
    if target:
        if count is None:
            return None
        if count:
            return changed + count
    elif after != before:
        return changed or 1
    return int(redacted_by_other(path, call_id, source))


def finish_deferred(path, call_id, source, confirmed, env=None):
    if source and confirmed is not None:  # A timed-out pass already published its request.
        write_state(path, call_id, source, "done" if confirmed else "failed")
    followup = Path(__file__).resolve().parent / "credential_leak_followup.sh"
    if followup.is_file():
        env = {**os.environ, **(env or {})}
        env["LEAK_REPLACED"] = "see-log" if confirmed else "unconfirmed"
        subprocess.run(["bash", str(followup)], env=env)


def kimi_reference(row):
    """Return the owner and name of a Kimi wire field only for its protocol value."""
    if not isinstance(row, dict):
        return None
    if row.get("type") == "context.append_loop_event":
        event = row.get("event")
        if isinstance(event, dict) and event.get("type") == "content.part":
            part = event.get("part")
            if (isinstance(part, dict) and part.get("type") == "think"
                    and part.get("reasoningKey") == "reasoning_content"):
                return part, "reasoningKey"
    if row.get("type") == "file_history.tracked":
        entry = row.get("entry")
        if (isinstance(entry, dict) and isinstance(entry.get("key"), str)
                and re.fullmatch(r"file-history/[0-9a-f]{64}@v[0-9]+", entry["key"])):
            return entry, "key"
    return None


def kimi_scan_input(value):
    """Hide only wire references in the scan copy, before jq duplicates multiline output."""
    if isinstance(value, str) and ("reasoningKey" in value or "file-history/" in value):
        lines = value.encode("utf-8", "surrogatepass").split(b"\n")
        return b"\n".join(map(protect_kimi, lines)).decode("utf-8", "surrogatepass")
    if isinstance(value, dict):
        if ref := kimi_reference(value):
            owner, key = ref
            owner[key] = ""
        return {k: kimi_scan_input(v) for k, v in value.items()}
    if isinstance(value, list):
        return [kimi_scan_input(v) for v in value]
    return value


def protect_kimi(row):
    """Hide just the separator from sed. A raw unit separator cannot occur in JSON."""
    if b'"reasoningKey"' not in row and b'file-history/' not in row:
        return row
    try:
        record = json.loads(row)
        if ref := kimi_reference(record):
            owner, key = ref
            value = owner[key].encode()
            owner[key] = None
            # A sibling can have the very same key and value. Verify the exact location.
            pattern = rb'"' + key.encode() + rb'"\s*(:)\s*("' + re.escape(value) + rb'")'
            for match in re.finditer(pattern, row):
                if json.loads(row[:match.start(2)] + b"null" + row[match.end(2):]) == record:
                    return row[:match.start(1)] + b"\x1f" + row[match.end(1):]
    except (ValueError, RecursionError):
        pass
    return row


def filter_rows(data, program, count):
    protected = []
    if b'"reasoningKey"' in data or b'file-history/' in data:
        lines = data.split(b"\n")
        for i, line in enumerate(lines):
            lines[i] = protect_kimi(line)
            if lines[i] != line:
                protected.append(i)
        data = b"\n".join(lines)
    # Always terminate sed input so GNU and BSD agree on an unterminated tail.
    result = subprocess.run(["sed", "-E", program], input=data + b"\n",
                            stdout=subprocess.PIPE, check=True)
    rows = result.stdout.split(b"\n")
    if rows.pop() or len(rows) != count:
        raise ValueError("unexpected row count from scrub filter")
    for i in protected:
        rows[i] = rows[i].replace(b"\x1f", b":")
    return rows


def notification_parts(row):
    # A Read result or a discussion of the markup is not a delivered event.
    if not isinstance(row, dict):
        return
    kind = row.get("type")
    if kind == "queue-operation":
        yield row.get("content")
    elif kind == "attachment" and isinstance(row.get("attachment"), dict):
        yield row["attachment"].get("prompt")
    elif isinstance(row.get("message"), dict):
        content = row["message"].get("content")
        if kind == "user":
            yield content
        elif kind == "api-request-blob" and isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    yield part.get("text")


def notification_texts(line):
    """Yield the delivered task notifications in one transcript row (#539)."""
    if b"task-notification" not in line:
        return
    try:
        row = json.loads(line)
    except ValueError:
        return
    for text in notification_parts(row):
        if not isinstance(text, str):
            continue
        start = text.find("<task-notification>")
        if start < 0 or (start and not text.startswith("<system-reminder>")):
            continue
        if "<event>" in text[start:]:
            yield text[start:].removesuffix("</system-reminder>").strip()


def tail_marker(path):
    """Where the rows not yet rechecked start, once a sweep has redacted a trigger.

    A sweep finds copies through the notification rows. After those are redacted,
    a row appended later (or left unchecked by an interrupted rewrite) can only be
    found by scanning it, so every later sweep feeds the rows after this offset to
    both detectors and then moves it to the end it checked (#593). The marker is
    never removed; it holds an offset, never a value.
    """
    digest = hashlib.sha256(os.fsencode(os.fspath(path))).hexdigest()
    return Path.home() / f".claude/state/credential_scrub/notifications/{digest}.tail"


def write_mark(marker, offset, info):
    # Offset, then the size and inode it was taken from, so a damaged marker shows.
    temporary = marker.with_name(f"{marker.name}.{os.getpid()}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    with os.fdopen(os.open(temporary, flags, 0o600), "w") as file:
        file.write(f"{offset} {info.st_size} {info.st_ino}")
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, marker)


def marked_offset(text, info):
    """The offset in a tail marker, or None if the marker does not fit this transcript."""
    parts = text.split()
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return None
    offset, size, inode = map(int, parts)
    return offset if inode == info.st_ino and offset <= size <= info.st_size else None


def mark_tail(path, offset, info):
    # Never move the marker forward: only a sweep that read the rows may do that.
    # An OSError keeps the triggers: the sweep reports a failure and retries later.
    marker = tail_marker(path)
    marker.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW), "r") as file:
            previous = marked_offset(file.read(), info)
        offset = min(offset, 0 if previous is None else previous)
    except FileNotFoundError:
        pass
    except ValueError:
        offset = 0  # unreadable: the next sweep rechecks every row
    write_mark(marker, offset, info)
    return marker


def is_json(row):
    try:
        json.loads(row)
    except ValueError:
        return False
    return True


def apply_filter(operation, data, rows, only, keep):
    """The rows of `data` after a filter (data, row count) -> rows."""
    if only is None:
        out = operation(data, len(rows))
        if keep:  # rows of these calls are handled on their own (#698)
            out = [row if any(decode_result(row, call) for call in keep) else new
                   for row, new in zip(rows, out)]
        return out
    return [operation(row, 1)[0] if decode_result(row, only[0]) else row for row in rows]


def rewrite_copy(path, normal, compact, only=None, keep=()):
    """An ended session's transcript (#583): never rewritten in place. Rewrite a
    private copy in the same folder, then, under the transcript lock and right before
    the rename, check that the original is still the same single-link file with the
    same size and mtime and that its session-start record did not change (no resume).
    Otherwise the copy is dropped and the original stays untouched."""
    owner_file = os.environ.pop("HARNESS_SWEEP_OWNER")
    owner = os.environ.pop("HARNESS_SWEEP_RECORD", None)
    try:
        def unchanged(fd, snapshot):
            info = os.fstat(fd)
            try:
                with open(owner_file) as record:
                    current = record.read()
            except OSError:
                current = None
            try:
                same_path = os.path.samestat(os.lstat(path), info)
            except OSError:
                same_path = False
            return (current == owner and same_path and info.st_nlink == 1
                    and info.st_ino == snapshot.st_ino and info.st_size == snapshot.st_size
                    and info.st_mtime_ns == snapshot.st_mtime_ns)

        with regular_file(path, write=True) as stream:
            fd = stream.fileno()
            fcntl.flock(fd, fcntl.LOCK_EX)
            snapshot = os.fstat(fd)
            if not unchanged(fd, snapshot):
                raise OSError("earlier transcript resumed or linked; left alone")
            if only and [snapshot.st_dev, snapshot.st_ino] != only[1]:
                raise OSError("transcript replaced before recheck")
            folder = os.path.dirname(os.fspath(path)) or "."
            copy_fd, copy = tempfile.mkstemp(prefix=".scrub-", suffix=".tmp", dir=folder)
            # Held while the copy exists: the next session start removes an unlocked one.
            fcntl.flock(copy_fd, fcntl.LOCK_EX)
            try:
                with os.fdopen(copy_fd, "wb") as target:
                    if not os.path.samestat(os.fstat(copy_fd), os.lstat(copy)):
                        raise OSError("private copy removed before it was written")
                    os.fchmod(copy_fd, stat.S_IMODE(snapshot.st_mode))
                    # Filter each chunk before it is written: the copy never holds the
                    # unredacted rows. The session has ended, so a cut last row is final
                    # and is redacted too. Rows keep their length, so offsets stay valid.
                    changed = 0
                    stream.seek(0)
                    while data := b"".join(stream.readlines(1 << 20)):
                        rows = data.split(b"\n")
                        filtered, shorter = apply_filter(normal, data, rows, only, keep), None
                        for index, before in enumerate(rows):
                            after = filtered[index]
                            if before == after:
                                continue
                            if len(after) > len(before):
                                if shorter is None:
                                    shorter = apply_filter(compact, data, rows, only, keep)
                                after = shorter[index]
                            if len(after) > len(before):
                                raise OSError("cannot safely update transcript row")
                            last = index == len(rows) - 1 or before.endswith(b"\r")
                            filtered[index] = after.rjust(len(before)) if last else after.ljust(len(before))
                            changed += 1
                        target.write(b"\n".join(filtered[:len(rows)]))
                    if not changed:
                        return 0
                    target.flush()
                    os.fsync(copy_fd)
                    if not unchanged(fd, snapshot):
                        raise OSError("earlier transcript resumed or linked; left alone")
                    os.rename(copy, path)
                    copy = None
                    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                    marker = tail_marker(path)
                    try:
                        with open(marker) as file:
                            offset = marked_offset(file.read(), snapshot)
                        if offset is not None:
                            write_mark(marker, offset, os.stat(path))  # same offset, new inode
                    except FileNotFoundError:
                        pass
                    return changed
            finally:
                if copy:
                    try:
                        os.unlink(copy)
                    except OSError:
                        pass
    finally:
        os.environ["HARNESS_SWEEP_OWNER"] = owner_file
        if owner is not None:
            os.environ["HARNESS_SWEEP_RECORD"] = owner


def rewrite(path, normal, compact, tail="redact", *, whole=False, only=None, keep=()):
    """Rewrite rows in place with filters (data, row count) -> rows. Return rows changed.

    Redacting the first half of a value hides the second half from every later pass,
    so tail="skip" leaves a match in an incomplete last row to a later pass, and
    tail="wait" gives that row a moment to finish, then raises.
    """
    if NOTIFICATION_SWEEP == os.fspath(path) and os.environ.get("HARNESS_SWEEP_OWNER") and not whole:
        return rewrite_copy(path, normal, compact, only=only, keep=keep)
    # A sweep finds copies through the notification row, so write that row last: an
    # interrupted rewrite then leaves the trigger for the next sweep (#593).
    last = {} if NOTIFICATION_SWEEP == os.fspath(path) else None
    if tail == "redact" and last is not None:
        tail = "skip"  # The notification cursor will revisit the partial row.
    changed = 0
    marker = None
    with regular_file(path, write=True) as stream:
        fd = stream.fileno()
        fcntl.flock(fd, fcntl.LOCK_EX)
        snapshot = os.fstat(fd)
        if only and [snapshot.st_dev, snapshot.st_ino] != only[1]:
            raise OSError("transcript replaced before recheck")
        end = snapshot.st_size
        rechecks = 0
        while stream.tell() < end:
            unfinished = False
            offset = stream.tell()
            data = stream.read(end - offset) if whole else b"".join(stream.readlines(1024 * 1024))[:end - offset]
            if not data:
                raise OSError("transcript truncated during scrub")
            rows = [data] if whole else data.split(b"\n")
            def apply(operation):
                return apply_filter(operation, data, rows, only, keep)

            filtered = apply(normal)
            shorter = None
            for index, (before, after) in enumerate(zip(rows, filtered)):
                start = offset
                offset += len(before) + 1
                if before == after:
                    continue
                # Do not redact just the prefix of a value that grew while sed read it.
                if index == len(rows) - 1 and (os.fstat(fd).st_size > end
                                               or tail != "redact" and not is_json(before)):
                    unfinished = tail == "wait"
                    break
                # Some short DSNs are smaller than the normal two-marker replacement.
                if len(after) > len(before):
                    if shorter is None:
                        shorter = apply(compact)
                    after = shorter[index]
                if len(after) > len(before) or os.pread(fd, len(before), start) != before:
                    raise OSError("cannot safely update transcript row")
                # Pad before an unfinished record so a split escape or UTF-8 sequence stays intact.
                if not whole and (index == len(rows) - 1 or before.endswith(b"\r")):
                    after = after.rjust(len(before))
                else:
                    after = after.ljust(len(before))
                if last is not None and any(notification_texts(before)):
                    last[start] = before, after
                    continue
                if os.pwrite(fd, after, start) != len(before):
                    raise OSError("short transcript write")
                changed += 1
            if last and stream.tell() >= end and not unfinished and os.fstat(fd).st_size == end:
                # Every row is scanned. A trigger is written only while no row is
                # unscanned, so a lost marker still leaves one to the next sweep;
                # rows appended meanwhile are scanned below before the rest.
                marker = marker or mark_tail(path, end, os.fstat(fd))
                for start in list(last):
                    if os.fstat(fd).st_size != end:
                        break
                    before, after = last.pop(start)
                    if os.pread(fd, len(before), start) != before or os.pwrite(fd, after, start) != len(before):
                        raise OSError("cannot safely update transcript row")
                    changed += 1
            if stream.tell() >= end and (unfinished or os.fstat(fd).st_size > end):
                # Revisit the unfinished row as well as new rows. Coalesce bursts
                # within 1.275s of total backoff under the 10s hook timeout.
                if rechecks >= 8:
                    raise OSError("transcript kept growing during scrub")
                stream.seek(end - len(rows[-1]))
                time.sleep(0.005 * 2**rechecks)
                rechecks += 1
                end = os.fstat(fd).st_size
        final = os.lstat(path)
        if not os.path.samestat(snapshot, final) or final.st_size != end:
            raise OSError("transcript changed during scrub")
    return changed


def sed_rewrite(path, rules, tail, only=None, keep=()):
    # BSD sed truncates long script lines when adjacent rules share a line.
    normal, compact = ("\n".join(rules[i::2]) for i in (0, 1))
    if Path(path).parent.name == "tool-results":
        # As in a transcript string, one match can span a whole PEM or a YAML line break.
        def stored(data, program):
            text = json.dumps(data.decode("utf-8"), ensure_ascii=False).encode()
            return [json.loads(filter_rows(text, program, 1)[0]).encode()]
        return rewrite(path, lambda data, _: stored(data, normal),
                       lambda data, _: stored(data, compact), whole=True)
    return rewrite(path, lambda data, count: filter_rows(data, normal, count),
                   lambda data, count: filter_rows(data, compact, count), tail, only=only, keep=keep)


def grok_write(stream, path, offset, before, after):
    """Keep Grok's append descriptors valid and confirm exactly what we changed."""
    fd = stream.fileno()
    info = os.fstat(fd)
    if (not after or len(after) > len(before) or info.st_nlink != 1
            or not os.path.samestat(info, path.lstat()) or os.pread(fd, len(before), offset) != before):
        raise ValueError("cannot safely update Grok result")
    if after == before:
        return  # An events-only recheck verifies the update and history without rewriting them.
    data = after.ljust(len(before))
    if os.pwrite(fd, data, offset) != len(data) or os.pread(fd, len(data), offset) != data:
        raise OSError("Grok result readback failed")
    final = path.lstat()
    if not os.path.samestat(info, final) or final.st_size < info.st_size or final.st_nlink != 1:
        raise OSError("Grok session file changed")


def grok_rows(stream, size, needle):
    while stream.tell() < size:
        offset = stream.tell()
        line = stream.readline(size - offset)
        if not line:
            raise ValueError("Grok session file truncated")
        if needle in line and line.endswith(b"\n"):
            row = json.loads(line)
            if isinstance(row, dict):
                yield offset, line[:-1], row


@contextmanager
def grok_record(path, key, matches, identity=None):
    """Only one fully parsed row may identify this copy of the result."""
    with regular_file(path, write=True, private=True) as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        info = os.fstat(stream.fileno())
        if identity and [info.st_dev, info.st_ino] != identity:
            raise ValueError("Grok session file changed")
        found = None
        for offset, original, row in grok_rows(stream, info.st_size, key.encode()):
            if not matches(row):
                continue
            if found:
                raise ValueError("ambiguous Grok result")
            found = offset, original, row
        if not found:
            raise FileNotFoundError("missing Grok result")
        offset, original, row = found
        text = original.decode()

        def change(obj, field, value):
            nonlocal text
            text = replace_field(text, field, obj[field], value)
            obj[field] = value

        yield row, change
        if json.loads(text) != row:
            raise ValueError("unexpected Grok row change")
        grok_write(stream, path, offset, original, text.encode())


def grok_update(row, session):
    params = row.get("params")
    if (row.get("method") == "session/update" and isinstance(params, dict)
            and params.get("sessionId") == session and isinstance(params.get("update"), dict)):
        return params["update"]
    return {}


def grok_changes(path, other, timeout):
    """Wait outside both locks. Only rescan a session when a writer makes progress."""
    deadline = time.monotonic() + timeout
    previous = None
    while True:
        try:
            stamp = tuple((s.st_ino, s.st_size, s.st_mtime_ns) for s in (os.lstat(path), other.lstat()))
        except FileNotFoundError:
            stamp = None
        if stamp and stamp != previous:
            previous = stamp
            yield
        if time.monotonic() >= deadline:
            return
        time.sleep(0.25)


def grok_clean(value, rules):
    data = json.dumps(value, ensure_ascii=False).encode()
    new = json.loads(filter_rows(data, "\n".join(rules[1::2]), 1)[0])
    if not isinstance(new, str) or new == value:
        raise ValueError("unconfirmed Grok redaction")
    return new


def grok_mcp_events(root, session, call, identity, name, message, replacement):
    """An MCP completion has a tool name, not a unique ID. Reconcile the entire group."""
    path = root / "updates.jsonl"
    events = root / "events.jsonl"
    prefix = replacement.partition("<REDACTED>")[0]
    suffix = replacement.rpartition("<REDACTED>")[2]
    checked = {}

    def matches(value):
        if not isinstance(value, str):
            return False
        if value in (message, replacement):
            return True
        if message is not None or not value.startswith(prefix) or not value.endswith(suffix):
            return False
        # Only the compact replacement survives a previous pass. Rebuild
        # filters in memory and require the entire error to redact to it.
        if value not in checked:
            rules = value_rules(path, {"tool_output": value})
            checked[value] = bool(rules) and grok_clean(value, rules) == replacement
        return checked[value]

    with (regular_file(path, private=True) as updates,
          regular_file(events, write=True, private=True) as log):
        fcntl.flock(updates.fileno(), fcntl.LOCK_SH)
        fcntl.flock(log.fileno(), fcntl.LOCK_EX)
        info, snapshot = os.fstat(updates.fileno()), os.fstat(log.fileno())
        if [info.st_dev, info.st_ino] != identity:
            return False
        calls, finished, failures = set(), set(), []
        for _, _, row in grok_rows(updates, info.st_size, b'"toolCallId"'):
            update = grok_update(row, session)
            ident = update.get("toolCallId")
            if not isinstance(ident, str):
                continue
            raw = update.get("rawInput")
            if isinstance(raw, dict) and raw.get("tool_name") == name:
                calls.add(ident)
            if (update.get("sessionUpdate") != "tool_call_update"
                    or update.get("status") not in ("completed", "failed") or "rawOutput" not in update):
                continue
            finished.add(ident)
            output = update["rawOutput"]
            if update["status"] == "failed" and isinstance(output, dict):
                failures.append((ident, output.get("message")))

        # A previous worker may have cleaned the update before its event arrived.
        expected = {ident for ident, error in failures if ident in calls and matches(error)}
        if call not in expected:
            return False
        count = 0
        for offset, original, event in grok_rows(log, snapshot.st_size, name.encode()):
            if (event.get("type") != "mcp_tool_call_completed" or event.get("success") is not False
                    or event.get("call_id") != name
                    or f"{event.get('server_name')}__{event.get('tool_name')}" != name
                    or not matches(event.get("error"))):
                continue
            if event["error"] != replacement:
                text = replace_field(original.decode(), "error", event["error"], replacement)
                if json.loads(text) != {**event, "error": replacement}:
                    return False
                grok_write(log, events, offset, original, text.encode())
            count += 1
        for stream, file, before in ((updates, path, info), (log, events, snapshot)):
            final = file.lstat()
            if not os.path.samestat(before, final) or final.st_nlink != 1:
                return False
            if (final.st_size != before.st_size or not final.st_size
                    or os.pread(stream.fileno(), 1, final.st_size - 1) != b"\n"):
                return None
        if calls - finished or count < len(expected):
            return None  # A later event can still belong to another call.
        return count == len(expected)


def scrub_grok(path, call, session, identity, rules, *, event_wait=0):
    """Bind the update and history by call ID. Verify the third copy independently."""
    root = grok_session(path, session, call)
    names = set()

    def result(row):
        update = grok_update(row, session)
        if update.get("toolCallId") != call:
            return False
        raw = update.get("rawInput")
        if isinstance(raw, dict) and isinstance(raw.get("tool_name"), str):
            names.add(raw["tool_name"])
        return (update.get("sessionUpdate") == "tool_call_update"
                and update.get("status") in ("completed", "failed") and "rawOutput" in update)

    def history(row):
        return row.get("type") == "tool_result" and row.get("tool_call_id") == call

    with (grok_record(Path(path), call, result, identity) as (record, edit),
          grok_record(root / "chat_history.jsonl", call, history) as (row, save)):
        update = record["params"]["update"]
        raw = update["rawOutput"]
        part, = update["content"]
        content = part["content"]
        text = content["text"]
        if part["type"] != "content" or content["type"] != "text" or not isinstance(text, str):
            raise ValueError("unknown Grok content")
        events_only = False
        if rules is None:
            rules = value_rules(path, {"tool_output": text})
            events_only = not rules and "output" not in raw and "<REDACTED>" in raw.get("message", "")
        if not events_only:
            edit(content, "text", grok_clean(text, rules))
        if "output" in raw:
            if not isinstance(raw["output"], list) or any(type(b) is not int for b in raw["output"]):
                raise ValueError("invalid Grok byte array")
            data = bytes(raw["output"])
            prompt = raw["output_for_prompt"]
            if (raw.get("truncated") is not False or data.decode() != text or not isinstance(prompt, str)
                    or text not in prompt or row["content"] != prompt):
                raise ValueError("inconsistent Grok terminal output")
            edit(raw, "output", list(content["text"].encode()))
            edit(raw, "output_for_prompt", grok_clean(prompt, rules))
            save(row, "content", raw["output_for_prompt"])
            log = root / "terminal" / (call + ".log")
            try:
                if raw.get("output_file") != str(log):
                    return False
                with regular_file(log, write=True, private=True) as stream:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                    if os.fstat(stream.fileno()).st_size != len(data):
                        return False
                    grok_write(stream, log, 0, data, bytes(raw["output"]))
                    return os.fstat(stream.fileno()).st_size == len(data)
            except (OSError, ValueError):
                return False

        message = raw["message"]
        if update["status"] != "failed" or message not in text or row["content"] != text:
            raise ValueError("inconsistent Grok MCP result")
        if events_only:
            message = None
        else:
            save(row, "content", content["text"])
            edit(raw, "message", grok_clean(message, rules))
        if len(names) != 1:
            return False
        name, = names

    # Release both locks before waiting. A retry has the compact replacement
    # in the update and never needs a copy of the message in its request.
    for _ in grok_changes(path, root / "events.jsonl", event_wait):
        try:
            confirmed = grok_mcp_events(root, session, call, identity, name, message, raw["message"])
            if confirmed is not None:
                return confirmed
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            return False
    return None  # The update and history are clean but a completion may still arrive.


def deferred_grok(path, call, session, rules):
    root = grok_session(path, session, call)
    info = os.lstat(path)
    for _ in grok_changes(path, root / "chat_history.jsonl", RESULT_TIMEOUT):
        try:
            confirmed = scrub_grok(path, call, session, [info.st_dev, info.st_ino], rules,
                                   event_wait=RECHECK_DELAY)
            if confirmed is None:
                # Keep the existing timeout warning visible while the retry is queued.
                if not write_state(path, call, "events", "failed"):
                    return False
                break
            return confirmed
        except FileNotFoundError:
            pass  # Grok appends both result rows after its hook returns.
    return queue_recheck(path, call, session, "value", info)


def value_rules(path, fields):
    output = subprocess.check_output(
        ["bash", Path(__file__).with_suffix(".sh"), "--scan", path, "--rules"],
        input=json.dumps(fields).encode(), timeout=SCAN_LIMIT)
    return output.decode().rstrip("\0").split("\0") if output else []


def masked_output(parts):
    """Look for a marker in this call's output, never in its ID or other metadata."""
    for part in parts:
        if isinstance(part, dict) and part.get("type") == "tool.result":
            part = part.get("result")
        if isinstance(part, dict):
            for field in ("output", "content"):
                if any(isinstance(text, str) and re.search(MARKER, text)
                       for text in nodes(part.get(field))):
                    return True
    return False


def recheck_result(path, call, session, source, identity, name):
    """Rebuild the filters from this result alone. Never replay a hook or rotate."""
    info = os.lstat(path)
    if [info.st_dev, info.st_ino] != identity:
        return False
    if grok_updates(path):
        return source == "value" and not name and bool(scrub_grok(path, call, session, identity, None))
    before = find_result(path, call)[0]
    saved = str(session_root(path) / "tool-results" / name) if name else None
    target = saved_output(path, session, before or [], saved)
    if not before and not target:
        return False
    parts = list(before or [])
    if target:
        with regular_file(target) as stream:
            parts.append(stream.read().decode("utf-8"))
    text = "\n".join(node for node in nodes(parts) if isinstance(node, str))
    if source == "hash":
        import credential_scrub as cs
        if (Path.home() / ".claude/hooks/credential_scrub.disabled").is_file():
            return False
        registry = cs.load_registry({"detached": True})
        if not registry:
            return False
        hits, complete = cs.scan_output(text.encode("utf-8", "surrogatepass"), *registry)
        if not hits:
            return complete and redacted_by_other(path, call, source)
        literals = [literal for literal, _ in hits]

        def redact(p, tail):
            return cs.redact_jsonl(Path(p), literals, tail, (call, identity) if p == path else None)
    else:
        rules = value_rules(path, {"tool_response": parts, "tool_output": text})
        if not rules:
            # An earlier value pass may have cleaned this row without a hash hit.
            if not before or not os.path.samestat(info, os.lstat(path)):
                return False
            return (not target and masked_output(before)) or redacted_by_other(path, call, source)
        complete = True

        def redact(p, tail):
            return sed_rewrite(p, rules, tail, (call, identity) if p == path else None)

    if not before:
        redact(target, "redact")
        return False  # The file is scrubbed but the row is still missing.
    changed = redact_result(path, call, source, redact, session, saved, before=before, rechecking=True)
    return complete and bool(changed)


def recheck(request):
    with regular_file(request) as stream:
        fd = stream.fileno()
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(fd)
        if not os.path.samestat(info, request.lstat()):
            return
        # A second hook cannot claim a running check. A crashed one is terminal.
        interrupted = request.suffix == ".checking"
        age = time.time() - info.st_mtime
        if not interrupted and 0 <= age < RECHECK_DELAY:
            return
        if not interrupted:
            request = request.rename(request.with_suffix(".checking"))
        path = call = session = "unknown"
        sources = []
        detail = "FAILED"
        try:
            job = json.load(stream)
            path, call, session = job["transcript"], job["call_id"], job["session_id"]
            if (not all(isinstance(value, str) and "\0" not in value for value in (path, call, session))
                    or request != state_file(path, call, "checking") or info.st_mode & 0o077):
                path = call = session = "unknown"
                raise ValueError("invalid request")
            for source in ("hash", "value"):
                try:
                    with regular_file(state_file(path, call, source)) as status:
                        if status.read() == b"queued":
                            sources.append(source)
                except FileNotFoundError:
                    pass
            if interrupted:
                detail = "FAILED (interrupted)"
            elif not 0 <= age <= RECHECK_AGE:
                detail = "FAILED (expired)"
            elif sources:
                ok = True
                for source in sources:
                    try:
                        confirmed = recheck_result(path, call, session, source,
                                                   job["identity"], job.get("file"))
                    except Exception:
                        confirmed = False  # The other scanner must still get its turn.
                    if confirmed:
                        write_state(path, call, source, "done")
                    ok &= confirmed
                if ok:
                    detail = "confirmed"
        except Exception as error:
            detail = f"FAILED ({type(error).__name__})"
        confirmed = detail == "confirmed"
        for source in sources:
            write_state(path, call, source, "done" if confirmed else "failed")
        if confirmed and grok_updates(path):
            state_file(path, call, "events").unlink(missing_ok=True)
        finish_deferred(path, call, None, confirmed, {
            "LEAK_SOURCE": "credential_recheck", "LEAK_DETAIL": "one-shot recheck " + detail,
            "LEAK_SESSION_ID": session, "LEAK_TRANSCRIPT": path})
        request.unlink()


def recheck_requests():
    if not STATE_DIR.is_symlink():
        for suffix in ("retry", "checking"):
            yield from STATE_DIR.glob("*.*." + suffix)


def start_rechecks(path="", raw=None):
    if any(recheck_requests()):
        # The other scrubber can run on this event before the CLI writes the file.
        skip = state_file(path, hook_call_id(json.loads(raw)), "").name if raw else ""
        subprocess.Popen([sys.executable, "-I", __file__, "--recheck", skip], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def finish_slow_scan(worker, transcript, *, full_output):
    """Retain the worker's pipes and process group until it finishes or expires."""
    try:
        output, errors = worker.communicate(timeout=SCAN_LIMIT - SCAN_TIMEOUT)
        if worker.returncode == 0 and not output:
            if full_output and not errors:
                write_state(transcript, str(time.time_ns()), "scan", "clean")
            return
        state = output.partition(b"\n")[0]
    except subprocess.TimeoutExpired:
        try:
            os.killpg(worker.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        worker.wait()
        state = b"expired"
    if not worker.returncode and state == b"pending":
        return  # The existing deferred pass owns the result.
    confirmed = not worker.returncode and state == b"done"
    write_state(transcript, str(time.time_ns()), "scan", "confirmed" if confirmed else "failed")
    if not confirmed and state != b"failed":  # The worker logs normal rewrite failures.
        try:
            path = Path.home() / ".claude/state/hook_logs/hooks.log"
            fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "a") as log:
                print("[credential_value_scrub] in-place rewrite FAILED: background scan stopped", file=log)
        except OSError:
            pass


def supervise(shell, hook, transcript):
    """A detached parent reaps the scanner even after the hook has replied."""
    payload = sys.stdin.buffer.read()
    start_rechecks(transcript, payload)
    os.environ.pop("LEAK_SAVED_OUTPUT", None)
    if grok_updates(transcript):
        try:
            payload = grok_input(payload, transcript)
        except (ValueError, TypeError, OverflowError):
            return 1  # Report a scan failure without echoing untrusted fields.
        saved, text, kimi = None, "", None
    else:
        saved, text, kimi = scrub_input(payload, transcript)
    if not transcript:
        return int(bool(kimi and text))
    if saved is not None:
        os.environ["LEAK_SAVED_OUTPUT"] = saved
    args = [shell, hook, "--scan", transcript]
    if kimi:
        args.append("--kimi")
    if text:
        event = json.loads(payload)
        previous = event.get("tool_output")
        if kimi and (previous is None or isinstance(previous, str)):
            # Preserve both fields for the plain-string and multiline scans.
            event["tool_output"] = previous + "\n" + text if previous else text
        else:
            event["tool_output"] = [previous, text]
        payload = json.dumps(event).encode()
    reader, writer = os.pipe()
    if os.fork():
        os.close(writer)
        with os.fdopen(reader, "rb") as status:
            return 0 if status.read(1) else 124
    os.close(reader)
    os.setsid()
    worker = subprocess.Popen(args, start_new_session=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        reply, errors = worker.communicate(payload, timeout=SCAN_TIMEOUT)
    except subprocess.TimeoutExpired:
        # Release every pipe to the caller before waiting for the late result.
        with open(os.devnull, "wb") as null:
            os.dup2(null.fileno(), 1)
            os.dup2(null.fileno(), 2)
        os.close(writer)
        # A clean preview says nothing about an invalid or missing saved file.
        finish_slow_scan(worker, transcript, full_output=saved != "" and text is not None)
        return 0
    sys.stderr.buffer.write(errors)
    if not worker.returncode and not reply and text is None:
        event = json.loads(payload)
        session = event.get("session_id") or event.get("sessionId") or event.get("conversationId")
        queue_recheck(transcript, hook_call_id(event), session, "value", os.lstat(transcript), saved)
        return 1
    if worker.returncode == 0 and (reply or saved != ""):
        sys.stdout.buffer.write(reply.partition(b"\n")[2])
        sys.stdout.buffer.flush()
        os.write(writer, b"1")
    return worker.returncode


def main(argv):
    mode = call_id = None
    if argv[0] == "--kimi-input":
        print(json.dumps(kimi_scan_input(json.load(sys.stdin))))
        return 0
    if argv[0] == "--recheck":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        for request in recheck_requests():
            if argv[1] and request.name.startswith(argv[1]):
                continue
            try:
                recheck(request)
            except (FileNotFoundError, BlockingIOError):
                pass  # Claimed by a concurrent hook.
        return 0
    if argv[0] == "--supervise":
        return supervise(*argv[1:])
    if argv[0] == "--report":
        if not argv[1]:
            start_rechecks()
        return int(report_failures(argv[1]))
    if argv[0] in ("--pending", "--now", "--result", "--deferred", "--kimi"):
        mode, call_id, *argv = argv
    path, *rules = argv
    # The hook pipes this call's own output to the deferred pass (#698). Read it first:
    # the launcher's write blocks until it is read.
    own = sys.stdin.buffer.read().decode("utf-8", "replace") if mode == "--deferred" else ""
    if mode == "--pending":
        if not grok_updates(path) and find_result(path, call_id)[0]:
            return 0
        mark_pending(path, call_id, "value")
        return PENDING
    confirmed, error = False, "no confirmed redactions"
    try:
        if grok_updates(path):
            # A broad --now pass would rewrite other calls before we can
            # correlate this one. Only the deferred worker owns these rows.
            if mode != "--deferred":
                return 1
            confirmed = deferred_grok(path, call_id, os.environ["LEAK_SESSION_ID"], rules)
        elif mode == "--kimi":
            _, text, ids = scrub_input(sys.stdin.buffer.read(), path)
            if not ids or ids[1] != call_id:
                raise ValueError("inconsistent Kimi call ID")
            quoted = json.dumps(text, ensure_ascii=False).encode()
            compact = "\n".join(rules[1::2])
            clean = json.loads(filter_rows(quoted, compact, 1)[0])
            confirmed = scrub_kimi(path, ids, text, clean)
        elif mode == "--now":
            confirmed = sed_rewrite(path, rules, "skip") > 0
        elif mode:
            confirmed = redact_result(
                path, call_id, "value", lambda p, tail, keep=(): sed_rewrite(p, rules, tail, keep=keep),
                os.getenv("LEAK_SESSION_ID"), os.getenv("LEAK_SAVED_OUTPUT"),
                before=find_result(path, call_id)[0] if mode == "--result" else None,
                deferred=mode == "--deferred", row_redact=scan_and_redact_row,
                own=(own, rules))
        else:
            confirmed = sed_rewrite(path, rules, "redact") > 0
    except Exception as failure:
        error = type(failure).__name__
    if mode == "--deferred":
        finish_deferred(path, call_id, "value", confirmed)
        return 0
    if not confirmed and mode != "--kimi":
        print(f"Transcript scrub failed ({error})", file=sys.stderr)
    return int(not confirmed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
