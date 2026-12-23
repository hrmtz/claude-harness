"""Link code-mode block notices to source by rollout and call ID, never by proximity."""
import collections
import re

from evidence import require, sha

# Documents, test listings and source dumps also contain these substrings.
# Count those hits separately. A notice must start its own output chunk,
# optionally after the tool's short status line.
MARKERS = {"blocked_marker": "Command blocked by PreToolUse hook",
           "refuse_marker": "refusing tool execution", "deny_marker": "次これで行こう"}
NOTICE = re.compile(r"^(?:[A-Za-z _-]{1,48}:\r?\n)?" + re.escape(MARKERS["blocked_marker"]) + r"\b")


def chunks(output):
    if isinstance(output, str):
        yield output
    elif isinstance(output, list):
        for item in output:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                yield item["text"]


class CodeMode:
    def __init__(self, stats):
        self.stats = stats
        stats.update(dict.fromkeys((*MARKERS, "blocked_outputs", "blocked_recovered"), 0))
        self.batches = []

    def start_file(self):
        self.cells = []
        self.by_id = collections.defaultdict(list)
        self.notices = []
        self.other = set()
        self.active = set()
        self.executed = set()

    def observe(self, row, p, sid, cwd, turn):
        t, uid = p.get("type"), p.get("call_id")
        if row.get("type") == "event_msg":
            item = p.get("item")
            if (t in ("exec_command_begin", "exec_command_end") or
                    (t == "item_completed" and isinstance(item, dict) and
                     item.get("type") in ("CommandExecution", "commandExecution"))):
                self.executed.update(self.active)
            return
        if row.get("type") != "response_item":
            return
        uid = uid if isinstance(uid, str) else ""
        if t == "custom_tool_call" and p.get("name") in ("exec", "functions.exec"):
            self.stats["opaque_exec"] += 1
            self.by_id[uid].append((len(self.cells), sid, cwd, turn))
            self.cells.append([p.get("input") if isinstance(p.get("input"), str) else "", False])
            self.active.add(uid)
        elif t in ("custom_tool_call", "function_call"):
            self.other.add(uid)
        elif t in ("custom_tool_call_output", "function_call_output"):
            self.active.discard(uid)
            if uid in self.other or (uid not in self.by_id and t != "custom_tool_call_output"):
                return
            parts = list(chunks(p.get("output")))
            for label, marker in MARKERS.items():
                self.stats[label] += any(marker in part for part in parts)
            notices = [part[m.end():] for part in parts if (m := NOTICE.match(part))]
            if notices:
                # More than one notice in a cell cannot identify a single command.
                reason = notices[0].removeprefix(":").removeprefix(" ")
                self.notices.append((uid if len(notices) == 1 else "",
                                     sha(reason.encode()) if reason else None))

    def finish_file(self):
        if not self.notices:
            return
        counts = collections.Counter(uid for uid, _ in self.notices)
        targets = {}
        self.stats["blocked_outputs"] += len(self.notices)
        for uid, reason in self.notices:
            if not uid or counts[uid] != 1 or len(self.by_id[uid]) != 1 or uid in self.executed:
                continue
            i, sid, cwd, turn = self.by_id[uid][0]
            if self.cells[i][0]:
                self.cells[i][1] = True
                targets[i] = (uid, sid, cwd, turn, reason)
        if targets:
            self.batches.append((self.cells[:max(targets) + 1], [targets[i] for i in sorted(targets)]))

    def blocked(self, recover):
        if not self.batches:
            return
        require(recover is not None, "missing-static-parser")
        results = recover([cells for cells, _ in self.batches])
        require(isinstance(results, list) and len(results) == len(self.batches), "parser-batches")
        for group, (_, targets) in zip(results, self.batches):
            require(isinstance(group, list) and len(group) == len(targets), "parser-denominator")
            for pair, target in zip(group, targets):
                if pair is None:
                    continue
                require(isinstance(pair, list) and len(pair) == 2 and
                        all(isinstance(v, str) for v in pair), "parser-answer")
                try:
                    for v in pair:
                        v.encode("utf-8")
                except UnicodeError:
                    continue
                if pair[0]:
                    yield (*target, *pair)
