"""Read the evidence for a Claude input without storing transcript text (#891)."""
import json
import os
import re

from typing_record import HOOKS, ID, PANE, SERVER, digest, open_record, record_path

GRACE_NS = 3_000_000_000  # tmux run-shell -b may append after UserPromptSubmit.

NUDGE = re.compile(
    r"\[FORMATION-NUDGE from=([A-Za-z0-9._-]+) seq=([0-9]+)\] "
    r"(?:read formation inbox|(?:\[mailbox seq=\2 from=\1\]|ASK reply ready for request=req-[A-Za-z0-9-]+;)"
    r" pull with formation inbox \(receipt unconfirmed\))"
)

# Match the whole local or remote seed from bin/formation, including the closing instructions.
BOOTSTRAP = re.compile(
    r"Formation bootstrap\. Your Formation identity is '([A-Za-z0-9._-]+)' "
    r"\(routing id and self-reference; introduce yourself as '\1'\)\. Parent routing id is '[A-Za-z0-9._-]+'\.\n"
    r"(?:Briefing: [^\r\n]+\n"
    + re.escape("""Read it, then run 'formation report "<1-line status>"' to acknowledge receipt before starting work. """
                "If it exits 4, the row is already durable; do not resend it automatically. "
                "Subagents return results only to you. Tell them to skip all Formation commands, including this acknowledgement. "
                "Memory MCP is shared with parent. Credentials go through SOPS only; the mailbox/msg paths hard-refuse credential-shaped bodies.")
    + r"|Host label: [a-z0-9][a-z0-9-]{0,62}\nBriefing copy on host 2: /[A-Za-z0-9._/@+-]{1,1023}\n"
    r"""Read it, then run '(/[A-Za-z0-9._/@+-]{1,1023}) report "<status>"' to acknowledge receipt before starting work\. """
    r"Read mail with '\2 inbox' after each report and while waiting\. In Monitor use only '\2 inbox --follow' for metadata\. "
    r"Pull bodies outside Monitor with inbox\. Re-read from a sequence with '\2 inbox --from <seq>' without moving the cursor\. "
    r"""Message a peer on this host with '\2 msg <id> "<text>"'\. Ask your parent with '\2 ask "<question>"' """
    r"""and wait for ACK or RESOLVE in your inbox\. """
    # Seeds before #891 slice 4 lack the answer sentence.
    r"""(?:Answer an order shown in your inbox with '\2 ack\|object\|resolve ord-N "<text>"'\. )?"""
    r"""Finish with '\2 done "<summary>"'\. """
    r"For sends, Exit 4 means the row is durable\. Exit 75 means outcome unknown\. In either case do not resend\. "
    r"Retrying inbox is safe\. Subagents return results only to you and skip Formation commands\. Keep credentials out of messages\.)"
)


def _text(row):
    if row["type"] == "user" and row["message"]["role"] == "user":
        value = row["message"]["content"]
    elif row["type"] == "attachment" and row["attachment"]["type"] == "queued_command":
        value = row["attachment"]["prompt"]
    else:
        return ""
    if isinstance(value, list) and len(value) == 1 and value[0]["type"] == "text":
        value = value[0]["text"]
    return value if isinstance(value, str) else ""


def _key(row, text):
    origin = row["origin"]
    if isinstance(origin, dict):
        origin = origin.get("kind")
    if (not text or row["type"] != "user" or origin != "human" or row.get("isMeta")
            or row.get("isSidechain") or row["promptSource"] != "typed"
            or not ID.fullmatch(row["sessionId"]) or not ID.fullmatch(row["promptId"])):
        raise ValueError("not a terminal input")
    return row["sessionId"], row["promptId"], digest(text)


def facts(stream):
    """Validate the same complete, contiguous record for labeling and export."""
    offset = last = 0
    for line in iter(lambda: stream.readline(4096), b""):
        row = json.loads(line)
        if (not line.endswith(b"\n") or type(row["offset"]) is not int or row["offset"] != offset
                or type(row["time"]) is not int or row["time"] <= last
                or not SERVER.fullmatch(row["server"]) or not PANE.fullmatch(row["pane"])):
            raise ValueError("invalid typing record")
        last = row["time"]
        offset += len(line)
        if row["kind"] in HOOKS:
            flags = row["flags"]
            if not isinstance(flags, str) or any(f not in HOOKS[row["kind"]] for f in flags):
                raise ValueError("invalid typing flags")
        elif (row["kind"] != "witness" or not ID.fullmatch(row["session"])
              or not ID.fullmatch(row["prompt_id"]) or not re.fullmatch(r"[0-9a-f]{64}", row["digest"])
              or any(type(row[field]) is not bool for field in ("hooks", "pipe", "sync", "argv"))):
            raise ValueError("invalid typing witness")
        yield row


def _covered(stream, previous, current):
    pane = end = None
    for row in facts(stream):
        last = row["time"]
        target = row["server"], row["pane"]
        if row["kind"] in HOOKS:
            if row["kind"] == "send-keys" and ("X" in row["flags"] or "M" in row["flags"]):
                continue
            if target == pane and (end is None or last <= end):
                return False
            continue
        key = row["session"], row["prompt_id"], row["digest"]
        if key in (previous, current):
            if not row["hooks"] or row["pipe"] or row["sync"] or row["argv"]:
                return False
            if key == previous and pane is None:
                pane = target
            elif key == current and pane == target and end is None:
                end = last + GRACE_NS
            else:
                return False  # missing, out of order or ambiguous
        elif target == pane and end is None:
            return False  # an intervening witness cannot silently reset the window
    return end is not None and last > end


def label(cli, row, previous=None, path=None):
    """Pass the raw transcript row and the preceding input, including queued ones but not task notifications."""
    if cli != "claude":
        return "unknown"
    try:
        text = _text(row)
        if NUDGE.fullmatch(text) or BOOTSTRAP.fullmatch(text):
            return "agent"
        if (not text.strip() or text.lstrip().startswith("/") or "[FORMATION-NUDGE" in text
                or "Formation bootstrap." in text or re.search(r"</?pasted_content\b", text)):
            return "unknown"
        current = _key(row, text)
        prior = _key(previous, _text(previous))
        if prior[0] != current[0] or prior == current:
            return "unknown"
        with open_record(path or record_path(), os.O_RDONLY) as stream:
            if _covered(stream, prior, current):
                return "typed"
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    return "unknown"
