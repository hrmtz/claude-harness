"""Link code-mode block notices to source by rollout and call ID, never by proximity."""
import collections
import re

from evidence import encode, parse, require, sha

BATCH_BYTES = 4 * 1024 * 1024
BATCH_ITEMS = 256
OVERSIZE = "parser-item-too-large"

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


def parse_batches(items, probe, invoke):
    """Bound actual JSON bytes including the probe and any cross-batch bindings."""
    results = {}

    def submit(rows, state):
        data = encode([probe, state, rows])
        require(0 < len(rows) <= BATCH_ITEMS and len(data) <= BATCH_BYTES, "parser-cap")
        response = parse(invoke(data))
        require(isinstance(response, list) and len(response) == 3, "parser-response")
        checks, answers, bindings = response
        require(checks == [["a\nb", "/dir"], [r"a\nb", ""], None, None, None], "static-controls")
        require(isinstance(answers, list) and isinstance(bindings, list), "parser-response")
        pending = {row[0] for row in rows}
        for answer in answers:
            require(isinstance(answer, list) and len(answer) == 2 and
                    isinstance(answer[0], str) and answer[0] in pending, "parser-id")
            key, pair = answer
            pending.remove(key)
            require(pair is None or (items[key][1] and isinstance(pair, list) and len(pair) == 2
                    and all(isinstance(v, str) for v in pair)), "parser-answer")
            results[key] = pair
        require(not pending, "parser-denominator")
        return bindings

    empty = len(encode([probe, [], []]))
    size, rows, state, reset = empty, [], [], False
    for key, (src, wanted, first) in items.items():
        row = [key, src, wanted, first or reset]
        length = len(encode(row)) if len(src) <= BATCH_BYTES else BATCH_BYTES
        if rows and (len(rows) == BATCH_ITEMS or size + 1 + length > BATCH_BYTES):
            saved = submit(rows, state)
            rows, state = [], [] if row[3] else saved
            size = len(encode([probe, state, []]))
        if size + length > BATCH_BYTES:
            # Omitted context must not leave a stale helper in scope.
            state, size = [], empty
        if size + length > BATCH_BYTES:
            results[key] = OVERSIZE
            reset = True
            continue
        size += length + bool(rows)
        rows.append(row)
        reset = False
    if rows:
        submit(rows, state)
    require(results.keys() == items.keys(), "parser-denominator")
    return results


class CodeMode:
    def __init__(self, stats):
        self.stats = stats
        stats.update(dict.fromkeys((*MARKERS, "blocked_outputs", "blocked_recovered"), 0))
        self.stats["oversize_context"] = 0
        self.items = {}
        self.targets = {}
        self.rollout = 0

    def start_file(self):
        self.rollout += 1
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
            self.cells.append((uid, p.get("input") if isinstance(p.get("input"), str) else ""))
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
            if self.cells[i][1]:
                targets[i] = (uid, sid, cwd, turn, reason)
        if targets:
            for i, (uid, src) in enumerate(self.cells[:max(targets) + 1]):
                # Call IDs are local to a rollout. Non-target IDs may repeat or be missing.
                key = f"{self.rollout}:{uid}" if i in targets else f"{self.rollout}@{i}:{uid}"
                self.items[key] = (src, i in targets, i == 0)
                if i in targets:
                    self.targets[key] = targets[i]

    def blocked(self, recover):
        if not self.items:
            return
        require(recover is not None, "missing-static-parser")
        results = recover(self.items)
        require(isinstance(results, dict) and results.keys() == self.items.keys(), "parser-denominator")
        for key in self.items:
            pair = results[key]
            if pair == OVERSIZE:
                if key in self.targets:
                    self.stats["excluded"][OVERSIZE] += 1
                else:
                    self.stats["oversize_context"] += 1
                continue
            if pair is None:
                continue
            require(key in self.targets and isinstance(pair, list) and len(pair) == 2 and
                    all(isinstance(v, str) for v in pair), "parser-answer")
            try:
                for v in pair:
                    v.encode("utf-8")
            except UnicodeError:
                continue
            if pair[0]:
                yield (*self.targets[key], *pair)
