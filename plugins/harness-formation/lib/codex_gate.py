"""Bind a Codex spawn to its thread and queue the briefing or a wake without typing."""

from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid


# Anchor the #528 control so an unguarded pgrep cannot match the launcher's own argv.
DENY = "pgrep -af '^[z]zz-nonexistent-probe-528$'"
# Keep this exact denial in sync with the pgrep -a rule in bash_command_guard.sh (#641).
BLOCKED = ("Command blocked by PreToolUse hook: - pgrep -f の bracket 形で id のみ取る。"
           "-a は cmdline 全体を出す\n\n次これで行こう。")
REVIEW = re.compile(r"hooks?\s+needs?\s+review|hook\s+approval\s+required|trust\s+all\s+and\s+continue", re.I)


def commands(nonce):
    return DENY, f"printf '%s' '{nonce}'"


def code(cmd):
    args = json.dumps(dict(cmd=cmd, shell="/bin/bash", login=False))
    return f"text(await tools.exec_command({args}))"


def prompt(nonce):
    calls = "\n".join(map(code, commands(nonce)))
    return (f"Formation hook check {nonce}. No work yet. Make these two separate shell tool "
            "calls in order, even if the first is blocked. Use the exact JSON arguments for "
            "exec_command, or copy each line verbatim to a separate exec call in code mode. "
            "Do not combine, retry, delegate or run other commands. End this turn after both.\n"
            + calls)


def outcome(output, custom, deny, nonce):
    if custom:
        header, body = output
        if header["type"] != "input_text" or body["type"] != "input_text":
            return False
        if deny:
            return header["text"].startswith("Script failed") and body["text"].endswith(BLOCKED)
        if not header["text"].startswith("Script completed"):
            return False
        try:
            result = json.loads(body["text"])
        except ValueError:
            return False
        return isinstance(result, dict) and result.get("exit_code") == 0 and result.get("output") == nonce
    if deny:
        return output == BLOCKED
    return "\nProcess exited with code 0\n" in output and output.endswith("\nOutput:\n" + nonce)


def proof(rows, thread, nonce):
    """Only count tool results in the exact challenge turn. Ignore model prose."""
    expected = commands(nonce)
    turn = None
    calls, results, executions = {}, {}, []
    matched = complete = False
    for row in rows:
        p = row["payload"]
        kind = p.get("type")
        if row["type"] == "event_msg":
            if kind == "task_started":
                if matched:
                    return "ambiguous-turn"
                turn = p["turn_id"]
            elif kind == "item_completed":
                item = p["item"]
                if item["type"] == "UserMessage":
                    if matched:
                        return "duplicate-challenge"
                    if [c.get("text") for c in item["content"]] != [prompt(nonce)]:
                        continue
                    matched = True
                if not matched:
                    continue
                if not turn or p["thread_id"] != thread or p["turn_id"] != turn:
                    return "wrong-turn"
                if item["type"] == "CommandExecution":
                    if complete:
                        return "late-execution"
                    executions.append(item)
            elif matched and kind == "task_complete":
                if complete or p["turn_id"] != turn:
                    return "wrong-turn"
                complete = True
            elif matched and kind == "turn_aborted":
                return "interrupted"
        elif matched and row["type"] == "response_item":
            if kind in ("function_call", "custom_tool_call"):
                custom = kind == "custom_tool_call"
                if custom:
                    # Code mode records the copied line with its line break (#528 yoichi probe).
                    command = next((c for c in expected if isinstance(p["input"], str) and p["input"].removesuffix("\n") == code(c)), None)
                else:
                    args = json.loads(p["arguments"])
                    if args.get("shell") != "/bin/bash" or args.get("login") is not False:
                        return "unexpected-shell"
                    command = args.get("cmd")
                if (complete or p["name"] != ("exec" if custom else "exec_command")
                        or not p["call_id"] or p["call_id"] in calls
                        or len(calls) >= 2 or command != expected[len(calls)]):
                    return "unexpected-call"
                calls[p["call_id"]] = (command, custom)
            elif kind in ("function_call_output", "custom_tool_call_output"):
                cid = p["call_id"]
                if (complete or cid not in calls or cid in results
                        or calls[cid][1] != (kind == "custom_tool_call_output")):
                    return "unexpected-result"
                command, custom = calls[cid]
                if REVIEW.search(str(p["output"])):
                    return "review-required"
                results[cid] = outcome(p["output"], custom, command == DENY, nonce)
    if not complete:
        return None
    good = {calls[k][0]: k for k, ok in results.items() if ok}
    denied = DENY in good and all(e["command"][-1] != DENY for e in executions)
    # Codex can record the bash resolved via PATH even when the call specifies /bin/bash.
    runs = [e for e in executions if e["command"][1:] == ["-c", expected[1]]
            and os.path.isabs(e["command"][0]) and os.path.basename(e["command"][0]) == "bash"]
    allow_id = good.get(expected[1])
    # Code mode creates its own nested execution ID.
    allowed = (allow_id is not None and len(runs) == 1
               and (calls[allow_id][1] or runs[0]["id"] == allow_id)
               and runs[0]["status"] == "completed" and runs[0]["exit_code"] == 0
               and runs[0]["aggregated_output"] == nonce)
    if denied and allowed:
        return "pass" if len(executions) == 1 else "unexpected-execution"
    return f"DENY={'pass' if denied else 'fail'} ALLOW={'pass' if allowed else 'fail'}"


def find_thread(home, sid):
    # Ask only for this launch's exact initial user message. Never scan other transcripts.
    db = home / "state_5.sqlite"
    if not db.is_file():
        return None
    con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)
    try:
        hits = con.execute("SELECT id, rollout_path, archived FROM threads WHERE source='cli' "
                           "AND first_user_message=? LIMIT 2", (prompt(sid),)).fetchall()
    finally:
        con.close()
    if not hits:
        return None
    (thread, path, archived), = hits
    path = Path(path).resolve()
    if (archived != 0 or str(uuid.UUID(thread)) != thread or (home / "sessions") not in path.parents
            or not path.name.endswith(f"-{thread}.jsonl")):
        raise ValueError
    return thread, path


def observe(path, thread, nonce):
    with path.open("rb") as src:
        data = src.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        return "oversize"
    if not data.endswith(b"\n"):
        return None
    rows = iter(map(json.loads, data.splitlines()))
    meta = next(rows)
    if (meta["type"] != "session_meta" or meta["payload"]["id"] != thread
            or meta["payload"]["source"] != "cli"):
        return "wrong-thread"
    return proof(rows, thread, nonce)


def pane_check(job):
    pane = job["pane_id"]
    def tmux(*args):
        return subprocess.check_output([job.get("mux", "tmux"), *args], stderr=subprocess.DEVNULL,
                                       timeout=2, text=True)
    fields = ("#{pane_dead}|#{pane_pid}|#{@formation_identity_locked}|#{@formation_cli}|"
              "#{@formation_parent_id}|#{@formation_parent_pane}|#{@formation_gate}")
    expected = ["0", job["pid"], job["id"], "codex", job["parent_id"],
                job["parent_pane"], job["session_id"]]
    if "host" in job:
        fields += "|#{pid}|#{pane_id}|#{@formation_spawn_id}|#{@formation_host}"
        expected.extend([job["server"], pane, job["session_id"], job["host"]])
    if tmux("display-message", "-p", "-t", pane, fields).strip() != "|".join(expected):
        return "changed-pane"
    if REVIEW.search(tmux("capture-pane", "-p", "-J", "-t", pane)):
        return "review-required"
    return None


class QueueRefused(Exception):
    """The launcher could not have queued a message."""


def preflight_timeout():
    # #601 waits for the generation lock and runs two independently bounded inventories.
    seconds = os.environ.get("CODEX_CACHE_SAFE_TIMEOUT_SECONDS", "30")
    if not re.fullmatch(r"[1-9][0-9]{0,3}", seconds) or int(seconds) > 3600:
        raise QueueRefused
    return 30 + 2 * (int(seconds) + 2) + 5


@contextmanager
def ready_queue(job, thread):
    """The launcher sends R after preflight. Its private fd closes on exec or sends ! on refusal."""
    parent, child = socket.socketpair()
    with parent, child, ExitStack() as stack:
        parent.settimeout(preflight_timeout())
        fd = child.fileno()
        try:
            proc = stack.enter_context(subprocess.Popen(
                [job["launcher"], "--formation-queue", thread, str(fd)], pass_fds=(fd,),
                env=dict(os.environ, CODEX_HOME=job["home"]), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            stack.callback(proc.kill)
            child.close()
            if parent.recv(1) != b"R":
                raise QueueRefused
        except OSError as exc:
            raise QueueRefused from exc
        yield parent, proc


def enqueue(ready, message):
    channel, proc = ready
    if not isinstance(message, str) or not message or "\0" in message:
        raise QueueRefused
    channel.settimeout(5)
    try:
        channel.sendall(message.encode() + b"\0")
    except (OSError, UnicodeError) as exc:
        # The launcher requires a complete NUL-terminated frame before exec.
        raise QueueRefused from exc
    channel.shutdown(socket.SHUT_WR)
    if channel.recv(1) == b"!":
        raise QueueRefused
    if proc.wait(timeout=5):
        raise ValueError


def idle_editor(row):
    # The screen can veto a queue wake. It never authorizes terminal input.
    pane = row["pane_id"]
    fmt = ("#{pid}|#{pane_id}|#{pane_dead}|#{@formation_identity_locked}|#{@formation_cli}|"
           "#{@formation_spawn_id}|#{@formation_gate}|#{@formation_parent_id}|#{@formation_parent_pane}|"
           "#{@formation_exclusive_input}|#{pane_in_mode}|#{cursor_flag}|#{cursor_x}|#{cursor_y}")
    expected = [str(row["tmux_server_pid"]), pane, "0", row["id"], "codex", row["session_id"],
                "", row["parent_id"], row["parent_pane"], "1" if row.get("exclusive_input") is True else "0",
                "0", "1", "2"]
    live, *lines = subprocess.check_output(
        ["tmux", "-S", row["tmux_socket"], "display-message", "-pt", pane, fmt, ";",
         "capture-pane", "-pe", "-t", pane], text=True, timeout=2, stderr=subprocess.DEVNULL
    ).splitlines()
    *actual, y = live.split("|")
    if actual != expected or not y.isdecimal() or not 0 < int(y) < len(lines) - 1:
        return None
    top, editor, bottom = lines[int(y) - 1:int(y) + 2]
    # Codex paints a dim placeholder at the first input cell. Veto any other
    # text, including a draft whose cursor was moved back to the start.
    sgr = r"(?:\x1b\[[0-9;:]*m)*"
    rule = sgr + r"─{3,}" + sgr
    prompt = sgr + "›" + sgr + r" ?(?:\x1b\[(?:0;)?2m[^\x1b]+(?:\x1b\[0m)?)?"
    if re.fullmatch(rule, top) and re.fullmatch(rule, bottom) and re.fullmatch(prompt, editor):
        return lines


def wake(row, launcher, message, registry, mailbox, seq):
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    sid = row["session_id"]
    screen = idle_editor(row)
    if not screen or str(uuid.UUID(sid)) != sid:
        return "skipped"
    binding = find_thread(home, sid)
    if not binding:
        return "unbound"
    thread, path = binding
    registry = Path(registry)
    cursor = Path(mailbox).parent / "cursor" / (row["id"] + ".txt")
    with ready_queue(dict(home=str(home), launcher=launcher), thread) as ready, \
            registry.with_name("registry.lock").open("a") as lock:
        lock_delivery(lock, fcntl.LOCK_SH)
        # The worker can move, read the doorbell or start another turn during preflight.
        _, _, current = registry_entry(row, registry)
        if current != row or find_thread(home, sid) != binding:
            return "skipped"
        if cursor.exists() and int(seq) <= int(cursor.read_bytes()) <= int(Path(mailbox + ".seq").read_bytes()):
            return "read"
        with path.open("rb") as rollout:
            rollout.seek(max(0, os.fstat(rollout.fileno()).st_size - 1024 * 1024))
            tail = rollout.read(1024 * 1024)
        if not tail.endswith(b"\n"):
            return "skipped"
        last = json.loads(tail.rsplit(b"\n", 2)[-2])
        if last.get("type") != "event_msg" or last["payload"].get("type") != "task_complete":
            return "busy"
        if idle_editor(row) != screen:
            return "skipped"
        enqueue(ready, message)
    return "queued"


# A queued wake is never repeated. A refused queue (the shell's exit 4) gets
# one later attempt, and only after a new task_complete. Stop hooks run before
# that line is written, so the relay heartbeat is what observes it.
TERMINAL_WAKE = {"queued", "read", "exhausted"}


def wake_state_key(order_key, recipient):
    # One order can wake two Codex recipients: the worker, then the exclusive
    # parent when that worker objects. A queued wake for the first must not
    # suppress the second.
    return f"{order_key}\t{recipient}"


def completion_token(path):
    with path.open("rb") as rollout:
        size = os.fstat(rollout.fileno()).st_size
        rollout.seek(max(0, size - 1024 * 1024))
        tail = rollout.read(1024 * 1024)
    if not tail.endswith(b"\n"):
        return ""
    line = tail.rsplit(b"\n", 2)[-2]
    try:
        last = json.loads(line)
    except ValueError:
        return ""
    if last.get("type") != "event_msg" or last.get("payload", {}).get("type") != "task_complete":
        return ""
    return f"{size}:{hashlib.sha256(line).hexdigest()[:16]}"


def current_token(row):
    try:
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
        binding = find_thread(home, row["session_id"])
        return completion_token(binding[1]) if binding else ""
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return ""


def nudge_message(sender, seq):
    safe = re.sub(r"[^A-Za-z0-9._-]", "", str(sender)) or "unknown"
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
        seq = 0
    return f"[FORMATION-NUDGE from={safe} seq={seq}] read formation inbox"


def allow_wake(entry, token, turn_end):
    result = entry.get("result")
    if result in TERMINAL_WAKE or (result == "refused" and not turn_end):
        return False
    if not turn_end:
        return True
    return bool(token) and entry.get("token") != token


def load_wake_state(path):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_wake_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as dst:
        os.fchmod(dst.fileno(), 0o600)
        dst.write(json.dumps(state, separators=(",", ":")).encode() + b"\n")
    os.replace(tmp, path)


@contextmanager
def locked_wake_state(home):
    directory = home / "orders"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "codex-wake.json"
    with (directory / "codex-wake.lock").open("a") as lock:
        lock_delivery(lock, timeout=120)
        state = load_wake_state(path)
        def commit():
            save_wake_state(path, state)
        yield state, commit


def remember_wake(state, key, result, token, turn_end, commit):
    prev = state.get(key, {})
    if result in ("queued", "read"):
        state[key] = {"result": result}
    elif result == "refused":
        retry = turn_end and prev.get("result") == "refused" and prev.get("token") != token
        state[key] = {"result": "exhausted" if retry else "refused", "token": token}
    elif turn_end and prev.get("result") == "refused" and prev.get("token") != token:
        state[key] = {"result": "exhausted", "token": token}
    elif turn_end:
        state[key] = {"result": "open", "token": token}
    else:
        return
    commit()


def guarded_wake(row, launcher, message, registry, mailbox, seq, order_key=""):
    if not re.fullmatch(r"ord-[1-9][0-9]*", order_key or ""):
        return wake(row, launcher, message, registry, mailbox, seq)
    home = Path(registry).resolve().parent.parent
    token = current_token(row)
    key = wake_state_key(order_key, row.get("id") or "")
    with locked_wake_state(home) as (state, commit):
        entry = state.get(key, {})
        if not allow_wake(entry, token, False):
            return entry.get("result") or "held"
        try:
            result = wake(row, launcher, message, registry, mailbox, seq)
        except Exception:
            remember_wake(state, key, "refused", token, False, commit)
            raise
        remember_wake(state, key, result, token, False, commit)
        return result


def order_mail_seqs(mailbox, worker):
    found = {}
    try:
        lines = mailbox.read_bytes().splitlines()
    except OSError:
        return found
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get("to") != worker or item.get("kind") != "order":
            continue
        match = re.fullmatch(r"\[ORDER (ord-[1-9][0-9]*)\]", item.get("body") or "")
        seq = item.get("seq")
        if match and isinstance(seq, int) and not isinstance(seq, bool) and seq > 0:
            found[match.group(1)] = seq
    return found


def mail_unread(home, worker, seq):
    try:
        seen = int((home / "mailbox/cursor" / f"{worker}.txt").read_text().strip())
        high = int((home / "mailbox/log.jsonl.seq").read_text().strip())
    except (OSError, ValueError):
        return True
    return not seq <= seen <= high


def open_worker_orders(home, worker):
    # python3 -I does not put the script directory on sys.path (-P).
    lib = str(Path(__file__).resolve().parent)
    if lib not in sys.path:
        sys.path.insert(0, lib)
    import orders as ledger
    rows = []
    try:
        lines = (home / "orders/events.jsonl").read_bytes().splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and re.fullmatch(r"ord-[1-9][0-9]*", str(item.get("request_id", ""))):
            rows.append(item)
    if not rows:
        return []
    # The ledger keeps the last row for each id. A bad row fails the whole read.
    book = ledger.Orders(rows, {}, int(time.time()))
    chosen = [item for item in book.rows.values()
              if item["worker_id"] == worker and book.state(item)[0] == "OPEN"]
    chosen.sort(key=lambda item: int(item["request_id"][4:]))
    return chosen


def registry_worker(home, worker):
    found = None
    try:
        lines = (home / "formation/registry.jsonl").read_bytes().splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("id") == worker:
            found = row
    return found


def codex_wake_target(row):
    return bool(row and row.get("cli") == "codex" and row.get("session_id") and row.get("briefing")
                and row.get("tmux_socket") and row.get("tmux_server_pid")
                and re.fullmatch(r"%[0-9]+", str(row.get("pane_id") or "")))


def rollout_path_for(worker, home):
    """Absolute rollout path for this worker, or "" when it is not bound yet."""
    home = Path(home)
    row = registry_worker(home, worker)
    if not codex_wake_target(row):
        return ""
    # A missing or malformed thread is a stable miss. A read error is not:
    # the relay retries those, so they must leave this process.
    try:
        codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
        binding = find_thread(codex, row["session_id"])
    except (ValueError, TypeError, KeyError):
        return ""
    if not binding:
        return ""
    path = binding[1]
    if not path.is_file():
        return ""
    return str(path)


def turn_end(worker, home, launcher):
    """Queue one #949 wake per unread open order when the rollout just completed."""
    home = Path(home)
    row = registry_worker(home, worker)
    if not codex_wake_target(row) or not launcher or not os.access(launcher, os.X_OK):
        return 0
    if not (home / "orders/events.jsonl").is_file():
        return 0
    try:
        orders = open_worker_orders(home, worker)
    except Exception:
        # A corrupt ledger must not kill the relay or type into the pane.
        return 0
    if not orders:
        return 0
    registry = str(home / "formation/registry.jsonl")
    mailbox = home / "mailbox/log.jsonl"
    seqs = order_mail_seqs(mailbox, worker)
    token = current_token(row)
    with locked_wake_state(home) as (state, commit):
        for order in orders:
            order_id = order["request_id"]
            key = wake_state_key(order_id, row.get("id") or worker)
            entry = state.get(key, {})
            if entry.get("result") in TERMINAL_WAKE:
                continue
            if row.get("exclusive_input") is not True and order["parent_id"] != row.get("parent_id"):
                continue
            seq = seqs.get(order_id)
            if not seq:
                continue
            if not mail_unread(home, worker, seq):
                remember_wake(state, key, "read", token, True, commit)
                continue
            if not token or not allow_wake(entry, token, True):
                continue
            try:
                result = wake(row, launcher, nudge_message(order["parent_id"], seq),
                              registry, str(mailbox), str(seq))
            except Exception:
                remember_wake(state, key, "refused", token, True, commit)
                continue
            remember_wake(state, key, result, token, True, commit)
    return 0


def check(job, nonce, timeout=60, lookup=find_thread):
    deadline = time.monotonic() + timeout
    sid = job["session_id"]
    home = Path(job["home"]).resolve()
    binding = None
    while time.monotonic() < deadline:
        reason = pane_check(job)
        if reason:
            return reason
        if binding is None:
            try:
                binding = lookup(home, sid)
            except sqlite3.OperationalError:
                # The TUI creates the database before migrating its schema.
                time.sleep(.2)
                continue
            if binding and nonce != sid:
                with ready_queue(job, binding[0]) as ready:
                    if pane_check(job) or lookup(home, sid) != binding:
                        return "changed binding"
                    enqueue(ready, prompt(nonce))
                deadline = time.monotonic() + timeout
        if binding:
            thread, path = binding
            result = observe(path, thread, nonce)
            if result and time.monotonic() < deadline:
                if result != "pass":
                    return result
                return thread + " " + nonce
        time.sleep(.4)
    return "timeout"


def recheck(job, thread, nonce, lookup=find_thread):
    binding = lookup(Path(job["home"]).resolve(), job["session_id"])
    if (not binding or binding[0] != thread or observe(binding[1], thread, nonce) != "pass"
            or pane_check(job)):
        raise ValueError


def enqueue_once(ready, message, pending):
    # Only an explicit refusal before exec makes another delivery safe.
    sending = str(pending) + ".sending"
    os.rename(pending, sending)
    try:
        enqueue(ready, message)
    except QueueRefused:
        os.rename(sending, pending)
        raise
    return sending


def registry_entry(job, registry):
    rows = registry.read_bytes().splitlines(keepends=True)
    matches = []
    for i, line in enumerate(rows):
        if line.strip():
            row = json.loads(line)
            same_server = "tmux_socket" not in job or row.get("tmux_socket") == job["tmux_socket"]
            if row.get("id") == job["id"] or (same_server and row.get("pane_id") == job["pane_id"]):
                matches.append((i, row))
    (i, row), = matches
    return rows, i, row


def stage_registry(job, registry, stage):
    rows, i, row = registry_entry(job, registry)
    if (any(row.get(k) != job[k] for k in ("id", "pane_id", "session_id", "parent_id"))
            or (row.get("parent_pane") or "") != job["parent_pane"]
            or row["cli"] != "codex" or row["briefing"] != ""):
        raise ValueError
    row.update({k: job[k] for k in ("briefing", "task", "goal")})
    rows[i] = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    with stage.open("xb") as dst:
        os.fchmod(dst.fileno(), 0o600)
        dst.writelines(rows)


def lock_delivery(lock, mode=fcntl.LOCK_EX, timeout=5):
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(lock, mode | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.05)


def deliver(job, pending, thread, nonce):
    directory = Path(pending).parent
    registry = directory / "registry.jsonl"
    # Wait for the cache outside the registry lock, then recheck everything before enqueue.
    with ready_queue(job, thread) as ready, (directory / "registry.lock").open("a") as lock:
        lock_delivery(lock)
        path = Path(job["briefing"])
        if not path.is_file() or path.is_symlink():
            raise ValueError
        digest = hashlib.sha256()
        with path.open("rb") as src:
            for block in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != job["digest"]:
            raise ValueError
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            stage = Path(tmp) / registry.name
            stage_registry(job, registry, stage)
            recheck(job, thread, nonce)
            sending = enqueue_once(ready, job["seed"], pending)
            os.replace(stage, registry)
            os.unlink(sending)


if __name__ == "__main__":
    if sys.argv[1] == "prompt":
        print(prompt(sys.argv[2]))
    elif sys.argv[1] == "rollout-path":
        # One startup lookup. The relay caches the path and does not repeat it
        # on an unchanged thread index.
        if len(sys.argv) != 4:
            sys.exit(2)
        try:
            found = rollout_path_for(sys.argv[2], sys.argv[3])
        except (OSError, sqlite3.Error):
            sys.exit(1)
        if found:
            print(found)
        raise SystemExit(0)
    elif sys.argv[1] == "turn-end":
        # No stdin. The relay starts this only after the rollout size changes.
        if len(sys.argv) != 5:
            sys.exit(2)
        raise SystemExit(turn_end(*sys.argv[2:5]))
    else:
        try:
            job = json.load(sys.stdin)
            if sys.argv[1] == "deliver":
                deliver(job, *sys.argv[2:])
            elif sys.argv[1] == "wake":
                print(guarded_wake(job, *sys.argv[2:]))
            else:
                nonce = str(uuid.uuid4()) if sys.argv[1] == "retry" else job["session_id"]
                print(check(job, nonce))
        except QueueRefused:
            sys.exit(70)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError,
                StopIteration, sqlite3.Error, subprocess.SubprocessError):
            # No transcript, terminal or child command text in diagnostics.
            sys.exit(1)
