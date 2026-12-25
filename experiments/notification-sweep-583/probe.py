#!/usr/bin/env python3
"""Pending Monitor transcript rows after interrupted sessions and during long turns (#583).

Real Claude Code (`claude -p`) against a loopback Messages API (a placeholder key
only the local fixture sees), an isolated HOME / CLAUDE_CONFIG_DIR, user and project
settings off, and the registered Stop and SessionEnd command of
credential_notification_scrub.py from plugins/harness-core/hooks/hooks.json
(${CLAUDE_PLUGIN_ROOT} expanded as scripts/sync_hooks_to_live.py does), reaching the
checkout's dispatcher through ~/.local/bin/harness-hook in the isolated HOME.

The model starts Monitor on a fixture that prints a synthetic canary after 0.55 s,
then runs a 1.6 s Bash wait; once the canary has been delivered it answers.
The canary is shaped like an assignment because the pattern detector needs that
shape; it matches no real key. Only counts and times are recorded.

Cases:
    normal        the turn ends and Stop/SessionEnd run
    killed        the CLI is SIGKILLed after the canary reaches the transcript
    killed_same   killed, then a fresh session in the same project and config
    killed_other  killed, then a fresh session in another project (control)
    live_same     while the first session still runs (its reply held), a second session
                  starts in the same project: it must leave the first one's file alone
    long          the reply to the canary-bearing request waits --delay s
    clean         the fixture prints no canary (control)

Usage: probe.py [--cases ...] [--trials 3] [--delay 8] [--out results.jsonl]
"""
import argparse
import http.server
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
CORE = ROOT / "plugins" / "harness-core"
CANARY = "SERVICE_" + "TOKEN=" + "aB2" * 12  # synthetic; built in two parts on purpose
VALUE = CANARY.split("=", 1)[1]
CLEAN = "job finished ok"


def registered(event: str) -> tuple[str, int]:
    for block in json.loads((CORE / "hooks" / "hooks.json").read_text())["hooks"][event]:
        for hook in block["hooks"]:
            if "credential_notification_scrub.py" in hook["command"]:
                return hook["command"].replace("${CLAUDE_PLUGIN_ROOT}/", f"{CORE}/"), hook["timeout"]
    raise SystemExit(f"not registered for {event}")


class Fixture:
    """Loopback Messages API: Monitor, then Bash wait until the canary is seen, then text."""

    def __init__(self, marker: str, delay: float, hold: threading.Event | None):
        self.marker, self.delay, self.hold = marker, delay, hold
        self.calls, self.seen_at = [], None
        self.reached = threading.Event()
        fixture = self

        class API(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_CONNECT(self):
                self.send_error(403)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.split("?")[0] != "/v1/messages":
                    self.send_error(404)
                    return
                seen = fixture.marker in json.dumps(body.get("messages", []))
                fixture.calls.append(seen)
                index = len(fixture.calls)
                if seen and fixture.seen_at is None:
                    fixture.seen_at = time.monotonic()
                    fixture.reached.set()
                    if fixture.hold is not None:
                        fixture.hold.wait(60)  # the probe kills the CLI meanwhile
                    time.sleep(fixture.delay)
                if index == 1:
                    block = dict(type="tool_use", name="Monitor", id="tool_mon", input={})
                    delta = dict(type="input_json_delta", partial_json=json.dumps(dict(
                        command="/bin/bash ./fixture.sh", description="Observe fixture", timeout_ms=5000)))
                elif not seen and index < 6:
                    block = dict(type="tool_use", name="Bash", id=f"tool_wait_{index}", input={})
                    delta = dict(type="input_json_delta", partial_json=json.dumps(dict(
                        command="/bin/bash ./wait.sh", description="Wait")))
                else:
                    block = dict(type="text", text="")
                    delta = dict(type="text_delta", text="Fixture complete.")
                reason = "tool_use" if block["type"] == "tool_use" else "end_turn"
                msg = dict(id=f"msg_{index}", type="message", role="assistant", model=body["model"], content=[],
                           stop_reason=None, stop_sequence=None,
                           usage=dict(input_tokens=10, output_tokens=0, cache_creation_input_tokens=0,
                                      cache_read_input_tokens=0))
                events = [("message_start", dict(message=msg)),
                          ("content_block_start", dict(index=0, content_block=block)),
                          ("content_block_delta", dict(index=0, delta=delta)),
                          ("content_block_stop", dict(index=0)),
                          ("message_delta", dict(delta=dict(stop_reason=reason, stop_sequence=None),
                                                 usage=dict(output_tokens=5))),
                          ("message_stop", {})]
                data = "".join(f"event: {k}\ndata: {json.dumps(dict(type=k, **v))}\n\n"
                               for k, v in events).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # the CLI was killed

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), API)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def environment(home: Path, url: str) -> dict:
    return dict(HOME=str(home), CLAUDE_CONFIG_DIR=str(home / ".claude"), TMPDIR=str(home / "tmp"),
                PATH="/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin", SHELL="/bin/bash",
                LANG="en_US.UTF-8", HISTFILE="/dev/null", ANTHROPIC_BASE_URL=url,
                ANTHROPIC_API_KEY="placeholder", HTTP_PROXY=url, HTTPS_PROXY=url, ALL_PROXY=url,
                NO_PROXY="127.0.0.1,localhost", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                DISABLE_AUTOUPDATER="1")


def argv(settings: Path, session: str) -> list[str]:
    return [shutil.which("claude"), "-p", "Run the fixture once.", "--session-id", session,
            "--strict-mcp-config", "--setting-sources", "", "--settings", str(settings), "--model", "sonnet",
            "--tools", "Bash,Monitor", "--allowedTools", "Bash(/bin/bash ./fixture.sh)",
            "Bash(/bin/bash ./wait.sh)", "Monitor", "--permission-mode", "dontAsk", "--output-format", "json"]


def count(path: Path | None) -> int:
    return path.read_bytes().count(VALUE.encode()) if path and path.exists() else 0


def transcript(home: Path, session: str) -> Path | None:
    found = list((home / ".claude" / "projects").rglob(session + ".jsonl"))
    return found[0] if found else None


def fresh_session(home: Path, settings: Path, cwd: Path) -> tuple[int, float]:
    fixture = Fixture("never-seen-marker", 0, None)
    env = environment(home, fixture.url)
    (cwd / "fixture.sh").write_text("printf '%s\\n' " + repr(CLEAN) + "\n")
    (cwd / "wait.sh").write_text("sleep 0.2\n")
    start = time.monotonic()
    try:
        result = subprocess.run(argv(settings, str(uuid.uuid4())), cwd=cwd, env=env, capture_output=True,
                                timeout=120, stdin=subprocess.DEVNULL)
    finally:
        fixture.close()
    return result.returncode, round(time.monotonic() - start, 2)


def trial(case: str, root: Path, delay: float) -> dict:
    home = root / "home"
    (home / ".claude").mkdir(parents=True)
    (home / "tmp").mkdir()
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".local" / "bin" / "harness-hook").symlink_to(CORE / "bin" / "harness-hook")
    settings = root / "settings.json"
    hooks = {}
    for event in ("Stop", "SessionEnd", "SessionStart"):
        try:
            command, timeout = registered(event)
        except (SystemExit, KeyError):
            continue  # SessionStart is registered only from #583 on
        hooks[event] = [{"hooks": [{"type": "command", "command": command, "timeout": timeout}]}]
    settings.write_text(json.dumps({"hooks": hooks}))
    work = root / "project"
    work.mkdir()
    text = CLEAN if case == "clean" else CANARY
    (work / "fixture.sh").write_text("sleep 0.55\nprintf '%s\\n' " + repr(text) + "\n")
    (work / "wait.sh").write_text("sleep 1.6\n")
    hold = threading.Event() if case.startswith(("killed", "live")) else None
    fixture = Fixture(VALUE if case != "clean" else CLEAN, delay if case == "long" else 0, hold)
    session = str(uuid.uuid4())
    env = environment(home, fixture.url)
    load = os.getloadavg()[0]
    record = {"case": case, "load1": round(load, 2)}
    proc = subprocess.Popen(argv(settings, session), cwd=work, env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
    start = time.monotonic()
    first_plain = redacted_at = None
    path = None
    try:
        if case == "live_same":
            fixture.reached.wait(60)
            time.sleep(0.3)
            path = transcript(home, session)
            record["before_second"] = count(path)
            record["fresh_rc"], record["fresh_s"] = fresh_session(home, settings, work)
            time.sleep(1)  # let a background sweep, if any, finish
            record["after_second"] = count(path)
            hold.set()  # the first session goes on and ends normally
            proc.wait(60)
            deadline = time.monotonic() + 30
            while count(path) and time.monotonic() < deadline:
                time.sleep(0.1)
            record["rc"] = proc.returncode
        elif hold is not None:
            fixture.reached.wait(60)
            time.sleep(0.3)  # let the CLI write the rows it holds
            path = transcript(home, session)
            record["before_kill"] = count(path)
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(10)
            hold.set()
            record["after_kill"] = count(path)
        else:
            while proc.poll() is None and time.monotonic() - start < 120:
                path = path or transcript(home, session)
                present = count(path) > 0
                now = time.monotonic() - start
                if present and first_plain is None:
                    first_plain = now
                if first_plain is not None and not present and redacted_at is None:
                    redacted_at = now
                time.sleep(0.025)
            proc.wait(10)
            deadline = time.monotonic() + 60  # the sweep may finish in the background
            while count(path) and time.monotonic() < deadline:
                time.sleep(0.1)
            if first_plain is not None and redacted_at is None and not count(path):
                redacted_at = time.monotonic() - start
            record.update(rc=proc.returncode, plaintext_s=round(redacted_at - first_plain, 3)
                          if first_plain is not None and redacted_at is not None else None)
        if case == "killed_same":
            record["fresh_rc"], record["fresh_s"] = fresh_session(home, settings, work)
        elif case == "killed_other":
            other = root / "other"
            other.mkdir()
            record["fresh_rc"], record["fresh_s"] = fresh_session(home, settings, other)
        if case.startswith("killed_"):
            record["hooks"] = sorted(hooks)
            time.sleep(1)
            deadline = time.monotonic() + 30
            while count(path) and time.monotonic() < deadline and case == "killed_same":
                time.sleep(0.1)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
        fixture.close()
    path = path or transcript(home, session)
    rows = path.read_bytes().splitlines() if path else []
    valid = 0
    for row in rows:
        try:
            json.loads(row)
            valid += 1
        except ValueError:
            pass
    record.update(final=count(path), redacted_markers=sum(row.count(b"<REDACTED>") for row in rows),
                  rows=len(rows), valid_rows=valid, model_calls=len(fixture.calls),
                  canary_delivered=fixture.seen_at is not None)
    return record


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", nargs="+",
                    default=["normal", "killed", "killed_same", "killed_other", "live_same", "long", "clean"])
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--delay", type=float, default=8.0)
    ap.add_argument("--out")
    a = ap.parse_args()
    print(json.dumps({"claude": subprocess.run([shutil.which("claude"), "--version"], capture_output=True,
                                               text=True).stdout.strip()}), flush=True)
    for case in a.cases:
        for _ in range(a.trials):
            root = Path(tempfile.mkdtemp(prefix=f"n583-{case}-", dir=os.environ.get("PROBE_TMP")))
            try:
                rec = trial(case, root, a.delay)
            finally:
                shutil.rmtree(root, ignore_errors=True)
            print(json.dumps(rec), flush=True)
            if a.out:
                with open(a.out, "a") as f:
                    f.write(json.dumps(rec) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
