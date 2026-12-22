#!/usr/bin/env python3
"""Count how often each advisory hook injected text, from Claude transcripts.

Reads ~/.claude/projects/**/*.jsonl (subagent transcripts included) read-only.
An injection is a transcript entry of type "attachment" whose attachment type is
"hook_additional_context"; each element of its content is attributed to a hook
by the fixed text the hook emits. Plain stdout of a SessionStart or
UserPromptSubmit hook is injected too; it appears only as a "hook_success"
attachment whose content is that stdout, and is counted from there. Entries
are de-duplicated by uuid, because a resumed or forked session copies earlier
entries into its new file, and kept only if their timestamp is inside the
window (not before it, not in the future; a timestamp without a zone is UTC).

check_early_check_timer.sh prints plain stdout on PreToolUse, which Claude Code
does not inject; its output is counted separately as "stdout only" from the
hook_success attachments.

Older Claude Code builds may record an injection only as message text of the
form "<Event>[:<matcher>] hook additional context: <text>". Such entries are
attributed the same way and reported in a separate "text form" column, since a
transcript may hold both forms of one injection.

Usage: count_advisory_injections.py [--days 30] [--root DIR] [--json]
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADMISSION = ROOT / "plugins/harness-core/hooks/admission_reminder.sh"

# Text each hook starts its additionalContext with (see the hook sources).
PREFIXES = {
    "code_review_suggest.sh": ("変更がある場合は /code-review を実行して",),
    "long_task_advisor.sh": ("⏱ long-task pattern detected",),
    "self_check_reminder.sh": ("⏱ long-running bg Bash kicked",),
    "negative_claim_advisor.sh": ("📉 negative-claim advisory",),
    "fat_output_advisor.sh": ("📏 fat-output advisory",),
    "mailbox_unread_advisor.sh": ("📬 formation inbox",),
}
EXACT = {"formation_suggest.sh": ("formation skill",)}
STDOUT_ONLY = {"check_early_check_timer.sh": ("polling loop in",)}
PLAIN_STDOUT_EVENTS = ("SessionStart", "UserPromptSubmit")
TEXT_FORM = re.compile(r"^\w+(?::\S+)? hook additional context: (.*)", re.S)
HOOKS = ("code_review_suggest.sh", "formation_suggest.sh", "admission_reminder.sh",
         "long_task_advisor.sh", "self_check_reminder.sh", "check_early_check_timer.sh",
         "negative_claim_advisor.sh", "fat_output_advisor.sh", "mailbox_unread_advisor.sh")


def admission_texts() -> tuple[str, ...]:
    """The first line of each reminder admission_reminder.sh can emit."""
    source = ADMISSION.read_text()
    found = re.findall(r"add_reminder '(?:[^']|'\\'')*' \\\n\s*'([^\n']+)", source)
    if not found:
        sys.exit("count_advisory_injections: no reminders parsed from admission_reminder.sh")
    return tuple(found)


def attribute(text: str, admission: tuple[str, ...]) -> str | None:
    for hook, prefixes in PREFIXES.items():
        if text.startswith(prefixes):
            return hook
    for hook, values in EXACT.items():
        if text.strip() in values:
            return hook
    if text.startswith(admission):
        return "admission_reminder.sh"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--root", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    admission = admission_texts()
    now = dt.datetime.now(dt.timezone.utc)
    since = now - dt.timedelta(days=args.days)
    counts = {h: 0 for h in HOOKS}
    sessions = {h: set() for h in HOOKS}
    stdout_only = {h: 0 for h in STDOUT_ONLY}
    text_form = {h: 0 for h in HOOKS}
    first = None
    seen: set[str] = set()
    files = scanned = other = 0
    for path in glob.glob(os.path.join(args.root, "**", "*.jsonl"), recursive=True):
        if os.path.getmtime(path) < since.timestamp():
            continue
        files += 1
        with open(path, errors="replace") as handle:
            for line in handle:
                is_attachment = '"attachment"' in line and '"hook_' in line
                if not is_attachment and "hook additional context: " not in line:
                    continue
                try:
                    entry = json.loads(line)
                    stamp = dt.datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=dt.timezone.utc)
                attachment = entry.get("attachment")
                if not isinstance(attachment, dict):
                    attachment = {}
                uuid = entry.get("uuid")
                if stamp < since or stamp > now or not uuid or uuid in seen:
                    continue
                seen.add(uuid)
                first = min(first or stamp, stamp)
                if entry.get("type") != "attachment":
                    is_attachment = False
                if not is_attachment:
                    if entry.get("type") not in ("user", "system"):
                        continue  # e.g. api-request-blob copies, tool output quoting
                    content = (entry.get("message") or {}).get("content")
                    blocks = [content] if isinstance(content, str) else [
                        b.get("text", "") for b in content or [] if isinstance(b, dict)]
                    for block in blocks:
                        match = TEXT_FORM.match(str(block))
                        hook = match and attribute(match.group(1), admission)
                        if hook:
                            text_form[hook] += 1
                    continue
                kind = attachment.get("type")
                if kind == "hook_success":
                    content = attachment.get("content")
                    if attachment.get("hookEvent") in PLAIN_STDOUT_EVENTS and isinstance(content, str) and content:
                        scanned += 1
                        hook = attribute(content, admission)
                        if hook:
                            counts[hook] += 1
                            sessions[hook].add(entry.get("sessionId"))
                        else:
                            other += 1
                    stdout = str(attachment.get("stdout") or "")
                    for hook, marks in STDOUT_ONLY.items():
                        if any(m in stdout for m in marks):
                            stdout_only[hook] += 1
                    continue
                if kind != "hook_additional_context":
                    continue
                for text in attachment.get("content") or []:
                    scanned += 1
                    hook = attribute(str(text), admission)
                    if hook:
                        counts[hook] += 1
                        sessions[hook].add(entry.get("sessionId"))
                    else:
                        other += 1
    result = {
        "host": os.uname().nodename.split(".")[0], "days": args.days,
        "since": since.isoformat(timespec="seconds"), "transcripts": files,
        "first_entry_counted": first.isoformat(timespec="seconds") if first else None,
        "injections_scanned": scanned, "not_advisory": other,
        "per_hook": {h: {"injections": counts[h], "sessions": len(sessions[h]),
                         "text_form": text_form[h]} for h in HOOKS},
        "stdout_only": stdout_only,
    }
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        print(f'host={result["host"]} since={result["since"]} transcripts={files} '
              f'hook_contexts={scanned} not_advisory={other} first_entry={result["first_entry_counted"]}')
        for hook in HOOKS:
            row = result["per_hook"][hook]
            extra = f'  stdout only: {stdout_only[hook]}' if hook in stdout_only else ""
            print(f'  {row["injections"]:6} injections  {row["sessions"]:4} sessions  '
                  f'{row["text_form"]:5} text form  {hook}{extra}')
    return 0


if __name__ == "__main__":
    sys.exit(main())
