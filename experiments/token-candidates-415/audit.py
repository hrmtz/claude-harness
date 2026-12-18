#!/usr/bin/env python3
"""#415. Read local Claude data in place. Print only project sizes and aggregates."""

import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

import tiktoken

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "plugins/harness-core/hooks"))
sys.path.insert(0, str(ROOT / "experiments/lean-415"))
from japanese_reply_gate import MIN_LETTERS, THRESHOLD, ja_ratio
from measure import cost, tokens

PROJECTS = Path.home() / ".claude/projects"
END = datetime.fromisoformat("2026-12-18T23:25:00+00:00")
START = END - timedelta(days=7)
ENC = tiktoken.get_encoding("o200k_base")
MAIL, JA = "mailbox_unread_stop_gate", "japanese_reply_gate"
# shortcut: recognize direct shell calls, revisit if workers start using wrapper commands.
PULL = re.compile(r"(?:^|[\n;&|(])\s*(?:[\w~./-]+/)?formation\s+inbox(?=\s*(?:$|[;|)<>&\n]|\d>))")


def prefix(text, limit, encoding):
    """Fit complete lines in a byte budget, splitting only an overlong first line."""
    raw = text.encode(encoding)
    if len(raw) <= limit:
        return text
    head = raw[:limit].decode(encoding, errors="ignore")
    if text[len(head)] != "\n" and "\n" in head:
        head = head.rsplit("\n", 1)[0]
    return head.rstrip()


def estimate(text):
    # The CLI quotes each retained line. Exclude framing and any warning.
    def count(s):
        return len(ENC.encode_ordinary("> " + s.replace("\n", "\n> ")))

    trimmed = text.strip()
    lines = trimmed.split("\n")
    # CR counts at the limit, then the rendered lines use LF.
    body = prefix("\n".join(lines[:200]), 50_000, "utf-16-le").replace("\r\n", "\n").removesuffix("\r")
    size = count(body)
    return Counter(
        body=size,
        lines=len(lines),
        shown=len(body.split("\n")),
        over25=len(text.encode()) > 25_000,
        units=len(trimmed.encode("utf-16-le")) // 2,
        save25=size - count(prefix(body, 25_000, "utf-8")),
        save10=size - count(prefix(body, 10_000, "utf-8")),
    )


def inventory():
    files = sorted(PROJECTS.glob("*/memory/MEMORY.md"))
    print("indexes", len(files))
    targets = {}
    for path in files:
        raw = path.read_bytes()
        text = raw.decode()
        if len(raw) <= 25_000 and len(text.strip().split("\n")) <= 200:
            continue
        project = path.parents[1].name.removeprefix(str(Path.home() / "projects").replace("/", "-") + "-")
        targets[str(path)] = project
        counts = estimate(text)
        counts.update(bytes=len(raw), raw=len(ENC.encode_ordinary(text)))
        print("index", project, dict(counts))
    return targets


def hook(error):
    cmd, reason = error["command"], error["blockingError"]
    if MAIL in cmd or ("formation inbox" in reason and "claude-harness#273" in reason):
        return MAIL
    if JA in cmd or ("日本語比率" in reason and "同じ内容を日本語" in reason):
        return JA
    return "unknown"


def usage(message):
    u = message["usage"]
    ttl = u["cache_creation"]
    return tokens(
        u["input_tokens"],
        u["cache_creation_input_tokens"],
        u["cache_read_input_tokens"],
        u["output_tokens"],
        ttl["ephemeral_5m_input_tokens"],
        ttl["ephemeral_1h_input_tokens"],
    )


@dataclass
class Episode:
    hooks: tuple
    when: datetime
    advised: bool
    calls: list = field(default_factory=list)
    pulls: set = field(default_factory=set)
    pulled: bool = False
    log: bool = False
    tool: bool = False
    queued: bool = False
    human: bool = False
    rewritten: bool = False

    def inspect(self, part):
        if part["type"] == "tool_use":
            self.tool = True
            if part["name"] not in ("Bash", "Monitor"):
                return
            cmd = part["input"].get("command", "")
            if part["name"] == "Bash" and PULL.search(cmd):
                self.pulls.add(part["id"])
            if ".formation/mailbox/log.jsonl" in cmd:
                self.log = True
        elif part["type"] == "tool_result" and part["tool_use_id"] in self.pulls:
            self.pulled |= not part.get("is_error", False)

    def action(self):
        if self.pulled:
            return "pull"
        if self.log:
            return "log"
        return "other tool" if self.tool else "text only"


def rows(path, stats):
    counted = False
    with path.open("rb") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                stats["malformed"] += 1
                continue
            if row.get("type") not in {"user", "assistant", "system", "attachment"}:
                continue
            if row.get("isSidechain") or not row.get("timestamp"):
                continue
            when = datetime.fromisoformat(row["timestamp"])
            if when < END:
                if not counted and when >= START:
                    counted = True
                    stats["files"] += 1
                yield when, row


def scan(records, session, targets, starts, stops, responses, stats):
    """Tie Stop attachments to their summary, then observe the continuation up to the next Stop."""
    pending = defaultdict(list)
    episode = last_key = initial = None
    first = True
    advised = False
    text = []
    for when, row in records:
        kind = row["type"]
        message = row.get("message", {})
        parts = message.get("content", [])
        if kind == "assistant" and message["model"] != "<synthetic>":
            key = message["id"], row["requestId"]
            if not all(key):
                raise ValueError("Missing response ID")
            if first and initial and when >= START:
                project, sizes = initial
                starts[project].append((sizes, key))
            first = False
            if when < START:
                continue
            if key != last_key:
                text = []
                if episode:
                    if not episode.calls:
                        stats["first within 30s"] += 0 <= (when - episode.when).total_seconds() < 30
                    episode.calls.append(key)
            last_key = key
            text.extend(p["text"] for p in parts if p["type"] == "text")
            responses[key] = responses.get(key, Counter()) | usage(message)
            if episode:
                for part in parts:
                    episode.inspect(part)
        elif when < START:
            continue
        elif kind == "attachment":
            x = row["attachment"]
            if x["type"] == "hook_additional_context":
                advised |= any("claude-harness#232" in s for s in x["content"])
            elif x["type"] == "instructions" and first and not initial and row["sessionId"] == session:
                for f in x["files"]:
                    if f["path"] in targets:
                        initial = targets[f["path"]], estimate(f["content"])
            elif x["type"] == "hook_blocking_error" and x["hookEvent"] == "Stop":
                error = x["blockingError"]
                name = hook(error)
                stats["by command" if name in error["command"] else "by reason"] += 1
                pending[x["toolUseID"]].append(name)
            elif x["type"] == "queued_command" and episode:
                stats["queued before first"] += not episode.calls
                episode.queued = True
                episode.human |= bool(x.get("humanTurn"))
                stats["queued items"] += 1
        elif kind == "user" and episode:
            if isinstance(parts, list) and any(p["type"] == "tool_result" for p in parts):
                for part in parts:
                    episode.inspect(part)
            elif not row.get("isMeta") and not row.get("isCompactSummary"):
                stats["interrupted"] += 1
                episode = None
        elif row.get("subtype") == "stop_hook_summary":
            stop = row["toolUseID"]
            if stop in stops:
                stats["duplicate stops"] += 1
                pending.pop(stop, None)
                continue
            stops.add(stop)
            stats["invocations"] += row["hookCount"]
            if episode:
                if JA in episode.hooks:
                    ratio, letters = ja_ratio("\n".join(text))
                    episode.rewritten = letters >= MIN_LETTERS and ratio >= THRESHOLD
                yield episode
            names = tuple(sorted(pending.pop(stop, ())))
            if len(names) != len(row["hookErrors"]):
                stats["summary mismatches"] += 1
            episode = Episode(names, when, advised) if names else None
            advised = False
            if JA in names:
                ratio, letters = ja_ratio("\n".join(text))
                stats["initial JA fail"] += letters >= MIN_LETTERS and ratio < THRESHOLD
        elif episode and row.get("subtype") == "turn_duration":
            stats["interrupted"] += 1
            episode = None
    stats["orphan blocks"] += sum(map(len, pending.values()))
    stats["open"] += episode is not None


def report():
    targets = inventory()
    stats, starts = Counter(), defaultdict(list)
    stops, responses = set(), {}
    groups = defaultdict(list)
    for path in sorted(PROJECTS.glob("*/*.jsonl")):
        if path.stat().st_mtime < START.timestamp():
            continue
        actions = set()
        kept = None
        for e in scan(rows(path, stats), path.stem, targets, starts, stops, responses, stats):
            groups[" + ".join(e.hooks)].append(e)
            groups["all"].append(e)
            if not e.calls:
                stats["no response"] += 1
                continue
            stats["queued"] += e.queued
            stats["human"] += e.human
            stats["JA corrected"] += e.rewritten
            if MAIL in e.hooks:
                action = e.action()
                actions.add(action)
                groups[action].append(e)
                if e.advised and action == "text only":
                    groups["advised text only"].append(e)
                if kept and e.when - kept < timedelta(minutes=10):
                    if len(e.hooks) == 1:
                        groups["cooldown"].append(e)
                else:
                    kept = e.when
        stats.update(f"{action} sessions" for action in sorted(actions))

    print("window", START, END, "stops", len(stops), "responses", len(responses), dict(stats))
    for project, entries in starts.items():
        sizes = [s for s, _ in entries]
        totals = sum(sizes, Counter())
        cache = Counter((bool(responses[k]["write"]), bool(responses[k]["read"])) for _, k in entries)
        print("start", project, len(entries), "median", median(s["body"] for s in sizes))
        print({k: totals[k] for k in ("over25", "body", "save25", "save10")}, "write/read", dict(cache))

    def show(label, keys):
        u = Counter()
        for key in keys:
            u.update(responses[key])
        print(label, len(keys), dict(u), "Opus 5.5 equiv", round(cost(u), 6))

    show("all requests", responses)
    for label, episodes in groups.items():
        keys = [k for e in episodes for k in e.calls]
        if len(set(keys)) != len(keys):
            raise ValueError("Request assigned twice")
        actions = Counter(e.action() for e in episodes if MAIL in e.hooks)
        print(label, len(episodes), "queued", sum(e.queued for e in episodes), "actions", dict(actions))
        show("first", [e.calls[0] for e in episodes if e.calls])
        show("through stop", keys)


def selftest():
    assert estimate("界" * 24998 + "🚋")["units"] == 25_000
    assert estimate("A\r\n" + "界" * 24998)["shown"] == 1
    assert prefix("A\nB🚋", 8, "utf-16-le") == "A"
    assert estimate("A\n" * 201)["shown"] == 200
    assert estimate("界" * 9000)["save25"] > 0
    for arg in ("--count", "--history", "--follow"):
        assert not PULL.search(f"formation inbox {arg}")
    assert not PULL.search("echo formation inbox")
    assert PULL.search("formation inbox 2>&1")

    def assistant(key, part, output):
        u = {
            "input_tokens": 1,
            "cache_read_input_tokens": 2,
            "output_tokens": output,
            "cache_creation_input_tokens": 3,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 3},
        }
        return {
            "type": "assistant",
            "requestId": key,
            "message": {"id": key, "model": "test", "content": [part], "usage": u},
        }

    def block(name):
        return {
            "type": "attachment",
            "attachment": {
                "type": "hook_blocking_error",
                "hookEvent": "Stop",
                "toolUseID": "a",
                "blockingError": {"command": name, "blockingError": ""},
            },
        }

    def stop(key, n):
        return {
            "type": "system",
            "subtype": "stop_hook_summary",
            "toolUseID": key,
            "hookErrors": [""] * n,
            "hookCount": 2,
        }

    events = [
        assistant("before", {"type": "text", "text": "Test complete."}, 5),
        block(MAIL),
        block(JA),
        stop("a", 2),
        assistant("r", {"type": "thinking"}, 1),
        assistant(
            "r", {"type": "tool_use", "name": "Bash", "id": "t", "input": {"command": "formation inbox"}}, 3
        ),
        assistant("r", {"type": "thinking"}, 2),
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t"}]}},
        assistant("s", {"type": "text", "text": "確認作業が完了しました。"}, 4),
        stop("b", 0),
        stop("b", 0),
    ]
    responses, stats = {}, Counter()
    (episode,) = scan(((START, r) for r in events), "test", {}, {}, set(), responses, stats)
    assert len(episode.calls) == 2 and responses["r", "r"]["output"] == 3
    assert episode.action() == "pull" and episode.rewritten and stats["duplicate stops"] == 1


if __name__ == "__main__":
    if sys.argv[1:] == ["selftest"]:
        selftest()
    elif sys.argv[1:] == ["report"]:
        report()
    else:
        sys.exit("usage: audit.py selftest | report")
