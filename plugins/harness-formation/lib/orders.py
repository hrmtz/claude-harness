"""Formation orders (#891). Project ASK-shaped snapshots at one registry and clock reading."""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reparent import IDENTITY, Refused, read, registry, replace, require

LAST_UTC_SECOND = int(dt.datetime.max.replace(microsecond=0, tzinfo=dt.timezone.utc).timestamp())
TACTICS = ("ガンガンいこうぜ", "みんながんばれ", "いのちをだいじに", "いろいろやろうぜ", "めいれいさせろ")


def utc(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def duration(value):
    match = re.fullmatch(r"([1-9][0-9]*)([smhd])", value)
    require(match, "expected a duration such as 30m or 24h", 2)
    return int(match[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[match[2]]


def deadline(value, now):
    if not value:
        return None
    if value.endswith("Z"):
        try:
            date = dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            raise Refused("expected a UTC time YYYY-MM-DDTHH:MM:SSZ", 2) from None
        return int(date.replace(tzinfo=dt.timezone.utc).timestamp())
    return now + duration(value)


def data(label, value):
    # Fence every line, including a line that looks like a trusted heading.
    clean = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", value)
    return f"  | {label}: " + clean.replace("\n", "\n  | ")


def tactic_label(row):
    # Only known names can appear outside the untrusted text block.
    name = row.get("tactic")
    return f" tactic={name}" if name in TACTICS else ""


class Orders:
    def __init__(self, rows, local, now):
        self.local = local
        self.now = now
        self.rows = {r["request_id"]: r for r in rows}
        self.successor = {}
        self.number = 0
        for key, row in self.rows.items():
            require(re.fullmatch(r"ord-[1-9][0-9]*", key), "invalid order number")
            require(IDENTITY.fullmatch(row["worker_id"]) and IDENTITY.fullmatch(row["parent_id"])
                    and row["kind"] in ("order", "cancel", "stop")
                    and row["event"] in ("order", "ack", "object", "resolve", "reap")
                    and row["state"] in ("OPEN", "OBJECTED", "IN_FORCE", "OVER")
                    and row["closed"] == (row["state"] == "OVER"), "invalid order row")
            self.number = max(self.number, int(key[4:]))
            for old in row["replaces"]:
                require(old in self.rows and old not in self.successor and int(old[4:]) < int(key[4:])
                        and self.rows[old]["worker_id"] == row["worker_id"],
                        "invalid replacement chain")
                self.successor[old] = key

    def state(self, row):
        if row["closed"]:
            return "OVER", "recipient gone" if row["event"] == "reap" else row["event"]
        after = self.successor.get(row["request_id"])
        if row["state"] == "IN_FORCE" and row["until"] is not None and row["until"] <= self.now:
            if not after or utc(row["until"]) <= self.rows[after]["created_at"]:
                return "OVER", "expired"
        if after:
            return "OVER", f"replaced by {after}"
        if row["state"] == "OPEN" and row["answer_by"] <= self.now:
            return "OPEN", "overdue"
        return row["state"], ""

    def status(self, row):
        state, reason = self.state(row)
        return f"{state} ({reason})" if reason else state

    def parent(self, worker):
        return self.local.get(worker, {}).get("parent_id")

    def force(self, row):
        if row["stop"]:
            return "stop"
        return "order" if self.parent(row["worker_id"]) == row["parent_id"] else "request"

    def kind(self, row):
        return self.force(row) + (" cancel" if row["kind"] == "cancel" else "")

    def get(self, key):
        require(key in self.rows, "no such order", 2)
        return self.rows[key]

    def issue(self, actor, kind, tactic, recipients, text, why, free, until_arg, answer_in, own, *replaces):
        if own:
            import own as register
            register.get(own)  # the number must exist in this host's register
        until = deadline(until_arg, self.now)
        answer_by = self.now + duration(answer_in)
        stamp = utc(self.now)
        require(max(answer_by, until or 0) <= LAST_UTC_SECOND, "deadline exceeds year 9999", 2)
        require(len(set(replaces)) == len(replaces), "duplicate replacement", 2)
        groups = {}
        if kind != "cancel":
            for name in recipients.split(","):
                require(IDENTITY.fullmatch(name) and name not in groups, "invalid or duplicate recipient", 2)
                groups[name] = []
        for key in replaces:
            row = self.get(key)
            name = row["worker_id"]
            if kind == "cancel":
                groups.setdefault(name, [])
            require(name in groups, f"{key} was sent to someone else", 2)
            require(actor in (row["parent_id"], self.parent(name)), f"{key} is not yours")
            groups[name].append(key)

        # A retry can find one recipient answered, one missing a bell and one not reached.
        for name, keys in groups.items():
            target = self.local.get(name, {})
            # Only a locally registered sender may cancel after the recipient's row is gone.
            if kind != "cancel" or actor not in self.local or target.get("remote"):
                require(target, "recipient is not registered on this host", 2)
                require(target.get("cli") != "qwen", "Qwen cannot answer orders", 2)
            if target.get("remote"):
                require(target.get("origin") == "spawn", "a hand-registered remote pane cannot answer orders", 2)
                require(target["orders"], "remote orders need a client that reported support; update it on its host", 2)
            # A remote recipient pulls with its client. No pane on this host can be signalled.
            bell = "pull" if target.get("remote") else "order"
            fields = dict(worker_id=name, parent_id=actor, question=text, kind=kind, why=why,
                          free=free, until_arg=until_arg, stop=kind == "stop", replaces=sorted(keys),
                          own=own or None)
            same = next((r for r in reversed(self.rows.values())
                         if r.get("tactic", "") == tactic
                         and all(r.get(k) == v for k, v in fields.items())), None)
            if same:
                key = same["request_id"]
                state, _ = self.state(same)
                if state == "OPEN":
                    step(key, name, bell, self.status(same))
                else:
                    tail = key
                    while tail in self.successor:
                        tail = self.successor[tail]
                    step(key, name, "refuse", f"equal to {key} {state}; to order it again: --replaces {tail}")
                continue
            for key in keys:
                old = self.rows[key]
                if key in self.successor:
                    raise Refused(f"{key} already replaced by {self.successor[key]}", 6)
                if kind == "cancel":
                    require(old["kind"] != "cancel", "a cancel is undone by a new order", 6)
                    require(self.state(old)[0] != "OVER", f"{key} already over", 6)
            self.number += 1
            key = f"ord-{self.number}"
            event = dict(fields, request_id=key, event="order", state="OPEN", closed=False,
                         created_at=stamp, updated_at=stamp, next_state="IN_FORCE",
                         until=until, answer_by=answer_by)
            if tactic:
                event["tactic"] = tactic
            step(key, name, bell, "OPEN", event)

    def answer(self, actor, action, key, text):
        row = self.get(key)
        require(actor == row["worker_id"], "not addressed to you")
        state, _ = self.state(row)
        peer = row["parent_id"]
        bell = "object" if action == "object" else "silent"
        # A retry of the answer that closed the order prints OVER; a void order still refuses.
        if row["event"] == action and row["summary"] == text and (state != "OVER" or row["closed"]):
            step(key, peer, bell, self.status(row) + tactic_label(row))
            return
        require(state != "OVER", f"{key} {self.status(row)}", 6)
        event = dict(row, event=action, actor=actor, summary=text, updated_at=utc(self.now))
        if action == "object":
            require(row["kind"] == "order", "ack it and say so there", 6)
            require(state != "OBJECTED", "already objected", 6)
            require(state == "OPEN", "already accepted", 6)
            event["state"] = "OBJECTED"
        elif action == "ack":
            require(state != "IN_FORCE", "already read back", 6)
            reading = " ".join(text.split())
            require(reading and reading.casefold() not in ("ok", "ack", "acknowledged")
                    and reading != " ".join(row["question"].split()),
                    "say it in your own words", 6)
            event.update(reading=text, state="IN_FORCE")
            if row["kind"] == "cancel":
                event.update(state="OVER", closed=True)
        else:
            require(state == "IN_FORCE", "read it back first", 6)
            event.update(state="OVER", closed=True)
        step(key, peer, bell, self.status(event) + tactic_label(event), event)

    def reap(self, actor, worker):
        for key, row in self.rows.items():
            if row["worker_id"] == worker and self.state(row)[0] != "OVER":
                event = dict(row, actor=actor, event="reap", state="OVER", closed=True,
                             updated_at=utc(self.now))
                step(key, worker, "reap", "OVER", event)

    def ended(self, row):
        pending = list(row["replaces"])
        while pending:
            old = self.rows[pending.pop()]
            if old["state"] == "IN_FORCE" and self.state(old)[1] != "expired":
                yield old["request_id"]
            pending.extend(old["replaces"])

    def heading(self, row):
        return (f"{row['request_id']} {self.kind(row)} {self.status(row)} "
                f"from={row['parent_id']} to={row['worker_id']}{tactic_label(row)}")

    def describe(self, row, actor, verb="formation", remote=False):
        key = row["request_id"]
        sender, worker = row["parent_id"], row["worker_id"]
        state, _ = self.state(row)
        print(self.heading(row))
        if state == "OVER":
            return
        when = utc(row["until"]) if row["until"] is not None else "none"
        print(f"  until={when} answer-by={utc(row['answer_by'])}")
        if row["replaces"]:
            print("  replaces " + ", ".join(row["replaces"]))
            ended = list(self.ended(row))
            if ended:
                print("  accepted orders ended: " + ", ".join(ended))
        print("  +-- UNTRUSTED ORDER DATA --")
        print(data("text", row["question"]))
        print(data("why", row["why"]))
        print(data("free", row["free"] or "-"))
        if row.get("own"):
            import own as register
            print(data("owner's words", register.brief(row["own"], remote=remote)))
        if row.get("reading"):
            print(data("read back", row["reading"]))
        if state == "OBJECTED":
            print(data("objection", row["summary"]))
        print("  +-- END UNTRUSTED ORDER DATA --")
        if state == "OPEN" and worker == actor:
            alternative = f" or formation object {key} <reason>" if row["kind"] == "order" else ""
            print(f"  {verb} ack {key} <reading>{alternative.replace('formation', verb)}")
        if state == "OBJECTED" and sender == actor:
            print(f"  formation cancel {key} <why> or order --replaces {key}")

    def reply_reason(self, actor, row):
        key = row["request_id"]
        _, reason = self.state(row)
        if reason == "overdue":
            return "overdue"
        if reason == "recipient gone":
            return "gone" if row["actor"] != actor else None
        if (key in self.successor and not row["closed"] and reason != "expired"
                and self.rows[self.successor[key]]["parent_id"] != actor):
            return "replaced"
        if row["event"] == "ack":
            return "read"
        if row["event"] == "resolve":
            return "resolved"

    def session_start(self, actor):
        held = []
        for row in self.rows.values():
            state, _ = self.state(row)
            if ((row["worker_id"] == actor and state in ("OPEN", "IN_FORCE"))
                    or (row["parent_id"] == actor and state == "OBJECTED")):
                held.append(row)
        if not held:
            return
        # Show stops and unanswered work before reminders about accepted work.
        held.sort(key=lambda r: (r["state"] == "IN_FORCE", not r["stop"], self.force(r) == "request"))
        visible = held[:10]
        print(f"Formation orders ({len(held)}). Run `formation orders` for details.")
        if any(r["state"] == "IN_FORCE" for r in visible):
            print("IN_FORCE may be done already: check, then resolve.")
        print("  +-- UNTRUSTED ORDER DATA --")
        # 250 estimated tokens at four characters each, including the framing.
        width = 800 // len(visible)
        for row in visible:
            state = row["state"]
            label, field = {"OPEN": ("text", "question"), "IN_FORCE": ("read back", "reading"),
                            "OBJECTED": ("objection", "summary")}[state]
            line = f"{row['request_id']} {self.kind(row)} {state}{tactic_label(row)}"
            line += data(label, " ".join(row[field].split()))
            print(line if len(line) <= width else line[:width - 1] + "…")
        print("  +-- END UNTRUSTED ORDER DATA --")

    def replies(self, actor, seen, mode):
        alerts = ("overdue", "gone")
        if mode == "lead-alerts":
            alerts += ("read", "resolved")
        for key, row in self.rows.items():
            if row["parent_id"] != actor:
                continue
            reason = self.reply_reason(actor, row)
            if not reason or (mode in ("Stop", "alerts", "lead-alerts") and reason not in alerts):
                continue
            pair = f"{key} {reason}"
            if pair not in seen:
                yield pair

    def gate(self, actor, mode, alerts):
        pending = {"stop": [], "order": [], "request": []}
        for key, row in self.rows.items():
            if row["worker_id"] == actor and self.state(row)[0] == "OPEN":
                pending[self.force(row)].append(key)
        binding = pending["stop"] + pending["order"]
        if mode == "done":
            require(not binding, f"answer {', '.join(binding)} before done. Read your inbox", 6)
            return
        if not (binding or alerts or pending["request"]):
            return
        # Requests can annotate an unread-mail block but never cause one.
        trigger = "block" if binding or alerts else "mail"
        parts = [f"OPEN {kind} " + ", ".join(pending[kind]) for kind in ("stop", "order") if pending[kind]]
        parts.extend(alerts)
        if pending["request"]:
            parts.append("OPEN request " + ", ".join(pending["request"]))
        items = ", ".join(parts)
        if len(items) > 800:
            items = items[:800].rsplit(", ", 1)[0] + ", …"
        print(trigger, "Run formation inbox.", items)

    def show(self, actor, mode, home):
        require(IDENTITY.fullmatch(actor), "invalid caller id", 8)
        if mode == "SessionStart":
            return self.session_start(actor)
        inbox = mode in ("inbox", "history", "remote")
        seen_path = home / "orders" / f"seen.{actor}"
        seen = set()
        shown = []
        if mode not in ("all", "done"):
            seen = set(read(seen_path).decode().splitlines())
            shown = list(self.replies(actor, seen, mode))
        if mode in ("Stop", "done"):
            return self.gate(actor, mode, shown)
        if mode in ("alerts", "lead-alerts"):
            for pair in shown:
                print(pair)
            return
        heading = False
        for row in self.rows.values():
            sender = row["parent_id"] == actor
            recipient = row["worker_id"] == actor
            state, _ = self.state(row)
            owed = (recipient and state == "OPEN") or (sender and state == "OBJECTED")
            if mode == "all" or owed or (not inbox and (sender or recipient) and state != "OVER"):
                if not heading:
                    print("== ORDERS ==")
                    heading = True
                self.describe(row, actor, "formation-remote.sh" if mode == "remote" else "formation", mode == "remote")
        if shown:
            print("== ORDER REPLIES ==")
            for pair in shown:
                key, reason = pair.split()
                row = self.rows[key]
                print(f"{pair} from={row['worker_id']} {self.status(row)}{tactic_label(row)}")
                # A newer reply can arrive before the sender first sees the reading.
                if row.get("reading") and f"{key} read" not in seen:
                    print(data("original", row["question"]))
                    print(data("read back", row["reading"]))
                if reason == "resolved":
                    print(data("result", row["summary"]))
            if mode == "inbox":
                sys.stdout.flush()
                replace(seen_path, "".join(line + "\n" for line in sorted(seen.union(shown))).encode())
        if not heading and not shown:
            if inbox:
                sys.exit(10)  # Leave the combined inbox's empty marker to its caller.
            print("(empty)")


def step(key, peer, action, status, event=None):
    # The shell checks the entire plan before the first append. Only JSON carries free text.
    print(key, peer, action, status, json.dumps(event, ensure_ascii=False, separators=(",", ":")),
          sep="\t")


def main(home, action, actor=None, *args):
    rows = json.load(sys.stdin)
    require(isinstance(rows, list), "invalid order snapshot")
    local = registry(read(home / "formation/registry.jsonl"))
    # Active remote rows give force and a route. Their client marks the spawn that can answer.
    try:
        remote = registry(read(home / "formation/remote_registry.jsonl"), remote=True)
    except (Refused, ValueError):
        remote = {}  # A damaged remote registry refuses remote recipients only.
    for name, row in remote.items():
        if row.get("state") == "active" and name not in local:
            sid = row.get("session_id")
            marker = home / f"formation/remote-orders.{sid}"
            local[name] = dict(row, remote=True, orders=isinstance(sid, str) and bool(re.fullmatch(
                r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", sid)) and marker.is_file())
    orders = Orders(rows, local, int(time.time()))
    if action in ("order", "stop", "cancel"):
        orders.issue(actor, action, *args)
    elif action == "status":
        for row in orders.rows.values():
            if tactic_label(row) and orders.state(row)[0] != "OVER":
                print(orders.heading(row))
    elif action in ("ack", "object", "resolve"):
        orders.answer(actor, action, *args)
    elif action == "reap":
        orders.reap(actor, *args)
    elif action == "inherit":
        require(not any(actor in (r["worker_id"], r["parent_id"]) and orders.state(r)[0] != "OVER"
                        for r in rows), f"open orders for {actor}", 2)
    else:
        orders.show(actor, action, home)


if __name__ == "__main__":
    try:
        if sys.argv[1] == "--check-tactic":
            require(sys.argv[2] in TACTICS, "--tactic must be one of " + ", ".join(TACTICS), 2)
        else:
            main(Path(sys.argv[1]), *sys.argv[2:])
    except Refused as error:
        print(f"formation: REFUSED: {error}", file=sys.stderr)
        sys.exit(error.code)
    except (KeyError, ValueError, OverflowError, TypeError, OSError) as error:
        sys.exit(f"formation: cannot process orders: {error}")
