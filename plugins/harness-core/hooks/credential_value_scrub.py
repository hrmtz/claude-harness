"""PostToolUse shape scanner. Only counts, kind names and PG roles leave this process."""
import json
import re
import sys
from pathlib import Path

from credential_scrub import patch_transcript_records, rewrite_json_strings
from credential_shapes import iter_hits, scrub_text


# Earlier shell hooks used recognizable markers for these kinds.
_PREFIXES = {
    "anthropic-key": "sk-ant-", "openrouter-key": "sk-or-",
    "cloudflare-user": "cfut_", "cloudflare-api": "cfat_", "clinic-mcp": "cmcp_",
    "tailscale": "tskey-",
}
# Preserve explicit legacy fixtures, scoped to the individual matched value.
_LEGACY_FIXTURE_PREFIX = {
    "cloudflare-api": "cfat_example",
    "github-pat": "ghp_changeme",
    "jwt": "eyJexample",
}


_RESULT_FIELDS = {"content", "output", "stdout", "stderr", "text", "toolUseResult", "tool_result"}
_METADATA = {"type", "role", "id", "name", "tool_use_id", "call_id", "session_id", "timestamp"}
_RESULT_TYPES = {"tool_result", "tool.result", "function_call_output", "custom_tool_call_output"}


def output_leaves(node, key=None):
    if isinstance(node, str):
        yield key, node
    elif isinstance(node, dict):
        for name, child in node.items():
            yield from output_leaves(child, name)
    elif isinstance(node, list):
        for child in node:
            yield from output_leaves(child, key)


def marker_for(hit, text, roles):
    kind = hit.kind
    value = text[hit.value_start:hit.value_end]
    if kind in {"url-creds", "url-creds-path"}:
        full = text[hit.start:hit.end]
        scheme = re.match(r"[a-zA-Z+]+", full)[0]
        separator = "://" if kind == "url-creds" else "::"
        if kind == "url-creds" and scheme.lower() in {"postgres", "postgresql"}:
            role = full.split("://", 1)[1].split(":", 1)[0]
            if role != value and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,62}", role) and not any(iter_hits(role)):
                roles.add((role, value))
        return hit.start, hit.end, scheme + separator + "<REDACTED>:<REDACTED>@"
    marker = "<REDACTED>"
    if kind in _PREFIXES:
        marker = _PREFIXES[kind] + marker
    elif kind in {"aws-akid", "github-pat"}:
        marker = value[:4] + marker
    elif kind == "stripe":
        marker = value[:8] + marker
    elif kind == "jwt":
        marker = "<REDACTED_JWT>"
    elif kind == "supabase":
        marker = "sb-<REDACTED>-auth-token"
    return hit.value_start, hit.value_end, marker


def result_regions(record, call_id, grok, containers):
    """Only tool result subtrees are eligible. Without an ID require exact event data."""
    regions = {}

    def reference(node):
        return (node.get("tool_use_id") or node.get("call_id") or node.get("tool_call_id")
                or node.get("toolCallId") or node.get("toolUseId"))

    def result(path, node):
        ref = reference(node)
        if call_id and ref and ref != call_id:
            return
        mode = "bound" if call_id and ref == call_id else "exact"
        for name in _RESULT_FIELDS & node.keys():
            regions[path + (name,)] = mode

    if not isinstance(record, dict):
        return {(): "exact"}
    if record.get("type") in {"response_item", "context.append_loop_event"}:
        name = "payload" if record["type"] == "response_item" else "event"
        node = record.get(name)
        if isinstance(node, dict) and node.get("type") in _RESULT_TYPES:
            result((name,), node)
        return regions
    if record.get("type") in _RESULT_TYPES or record.get("role") == "tool":
        result((), record)
        return regions

    message = record.get("message", record)
    parent = ("message",) if "message" in record else ()
    if isinstance(message, dict) and message.get("role") == "tool":
        result(parent, message)
        return regions
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        all_current = bool(call_id)
        for index, block in enumerate(content):
            if isinstance(block, dict) and block.get("type") == "tool_result":
                result(parent + ("content", index), block)
                all_current = all_current and reference(block) == call_id
        if regions and "toolUseResult" in record:
            # Claude persists this copy without a call ID. Formatting may differ
            # when there is one owner. Mixed/unknown owners require exact data.
            regions[("toolUseResult",)] = "bound" if all_current else "exact"
    if regions or parent or record.get("role") in {"user", "assistant", "system"}:
        return regions
    if record.get("type") in {"assistant", "user", "turn.prompt", "context.append_message"}:
        # Grok's history can store the exact rendered tool result as flat assistant content.
        if grok and record.get("type") == "assistant" and isinstance(content, str):
            regions[("content",)] = "exact"
        return regions
    # Older adapters can persist an unwrapped response or a flat output field.
    if any(record == value for value in containers):
        return {(): "exact"}
    return {(key,): "exact" for key in record.keys() & _RESULT_FIELDS}


def scrub_event(event, transcript):
    fields = {}
    containers = []
    output_text = set()
    matches = {}
    roles = set()
    kinds = set()
    values = set()
    confirmed = set()
    unresolved_copy = False
    for name in ("tool_response", "tool_output", "toolResponse", "toolOutput"):
        response = event.get(name)
        if isinstance(response, (list, dict)):
            containers.append(response)
        for key, text in output_leaves(response):
            output_text.add(text)
            if key is not None:
                pair = json.dumps({key: text}, ensure_ascii=False)
                for hit in iter_hits(pair):
                    if hit.kind.endswith("-assign") and hit.start == 2:
                        fields[key, text] = "<REDACTED>"
                        matches[hit.kind, pair[hit.value_start:hit.value_end]] = "<REDACTED>", text
                        kinds.add(hit.kind)
                        values.add(text)
            for hit in iter_hits(text):
                value = text[hit.value_start:hit.value_end]
                if hit.kind in _LEGACY_FIXTURE_PREFIX and value.startswith(_LEGACY_FIXTURE_PREFIX[hit.kind]):
                    continue
                start, end, marker = marker_for(hit, text, roles)
                matches[hit.kind, text[start:end]] = marker, value
                kinds.add(hit.kind)
                values.add(value)
    if not matches:
        return None
    call_id = (event.get("tool_use_id") or event.get("toolUseId") or event.get("call_id")
               or event.get("tool_call_id") or event.get("toolCallId"))
    grok = "toolResponse" in event or "toolOutput" in event
    # Raw prefilter only. A positive must still pass result binding, contextual
    # shape recognition and exact decoded-value comparison below.
    needles = re.compile("|".join(map(re.escape, sorted(values, key=len, reverse=True))))

    def edit_text(text, short):
        chunks = []
        pos = count = 0
        for hit in iter_hits(text):
            if hit.kind in {"url-creds", "url-creds-path"}:
                start, end = hit.start, hit.end
            else:
                start, end = hit.value_start, hit.value_end
            candidate = matches.get((hit.kind, text[start:end]))
            if candidate is not None:
                marker, source = candidate
                confirmed.add(source)
                chunks.extend((text[pos:start], "*" if short else marker))
                pos = end
                count += 1
        return ("".join(chunks) + text[pos:], count) if count else (text, 0)

    def edit_line(line, short):
        if line.endswith("\n") and "\\" not in line and not needles.search(line):
            return line, 0
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            if not line.endswith("\n"):
                raise ValueError("incomplete trailing transcript record")
            raw = line.rstrip("\r\n")
            return edit_text(line, short) if raw in output_text else (line, 0)
        regions = result_regions(record, call_id, grok, containers)
        if not regions:
            return line, 0

        def exact_output(text):
            if text in output_text:
                return True
            if not containers or not text.lstrip().startswith(("{", "[")):
                return False
            try:
                decoded = json.loads(text)
            except (ValueError, RecursionError):
                return False
            return any(decoded == value for value in containers)

        def plan(node, path=(), key=None, mode=None):
            nonlocal unresolved_copy
            mode = regions.get(path, mode)
            if isinstance(node, dict):
                for name, child in node.items():
                    yield from plan(child, path + (name,), name, mode)
            elif isinstance(node, list):
                for index, child in enumerate(node):
                    yield from plan(child, path + (index,), key, mode)
            elif isinstance(node, str):
                cleaned, count = node, 0
                if mode and (key, node) in fields:
                    confirmed.add(node)
                    cleaned, count = "*" if short else fields[key, node], 1
                elif mode and key not in _METADATA and (mode == "bound" or exact_output(node)):
                    cleaned, count = edit_text(node, short)
                if mode and path[:1] == ("toolUseResult",) and needles.search(cleaned):
                    # A match in message.content cannot vouch for a separate
                    # result copy that still contains a source value.
                    unresolved_copy = True
                yield node, cleaned, count

        edits = iter(plan(record))

        def next_string(value):
            original, cleaned, count = next(edits)
            if original != value:
                raise ValueError("ambiguous JSON string positions")
            return cleaned, count

        return rewrite_json_strings(line, next_string)

    count = patch_transcript_records(transcript, edit_line)
    label = str(transcript)
    label = "<redacted path>" if needles.search(label) else scrub_text(label)
    return {"replaced": count, "kinds": sorted(kinds), "complete": values <= confirmed and not unresolved_copy,
            "roles": sorted({role for role, value in roles if value in confirmed and role not in values}),
            "transcript": label}


if __name__ == "__main__":
    try:
        result = scrub_event(json.load(sys.stdin), Path(sys.argv[1]))
        if result:
            print(json.dumps(result))
    except Exception:
        # Input, paths and exceptions can contain secrets. The wrapper reports
        # a generic incomplete-scan warning on this status.
        sys.exit(1)
