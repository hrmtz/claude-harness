#!/usr/bin/env python3
"""Does the interactive Codex TUI honour a PreToolUse `permissionDecision: "ask"`? (#693, found in #651)

Same loopback model, isolated HOME/CODEX_HOME and toy hook as
codex_ask_probe.py, but Codex runs as the interactive TUI inside a private tmux
server (`tmux -S <scratch socket> -f /dev/null`), never the owner's tmux. The
probe never types into the TUI after launch: it only reads the screen. Outcome
per trial, decided by whichever comes first within the wait:

    ran       MARKER exists (the tool ran)
    blocked   the screen shows the hook's block text
    prompted  the screen shows an approval prompt and MARKER does not exist
    none      nothing of the above (recorded with the last screen lines)

Usage: codex_tui_ask_probe.py [--kinds ask deny none] [--approval on-request never]
                              [--trials 2] [--wait 25] [--out results.jsonl] [--keep-screen]
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codex_ask_probe as base  # noqa: E402

PROMPT_WORDS = re.compile(r"(?i)(allow|approve|would you like|\byes\b.*\bno\b|permission|\[y/n\])")


def screen(tmux, target):
    return subprocess.run(tmux + ["capture-pane", "-p", "-t", target], capture_output=True,
                          text=True).stdout


def trial(kind, approval, root, wait, keep):
    home, work = root / "home", root / "work"
    (home / ".codex").mkdir(parents=True)
    work.mkdir()
    hook, log = root / "hook.py", root / "hook.log"
    hook.write_text("import sys, time\nsys.stdin.read()\n"
                    f"open({str(log)!r}, 'a').write('start %f\\n' % time.time())\n"
                    + base.decision(kind) + "\n")
    calls = []
    handler = fixture_handler(calls)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        (home / ".codex" / "config.toml").write_text(f"""model_provider = "fixture"
model = "gpt-5.4-mini"
check_for_update_on_startup = false
project_doc_max_bytes = 0
approval_policy = "{approval}"
sandbox_mode = "workspace-write"
[model_providers.fixture]
name = "Fixture"
base_url = "{url}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0

[projects."{work}"]
trust_level = "trusted"

[[hooks.PreToolUse]]

[[hooks.PreToolUse.hooks]]
type = "command"
command = "python3 {hook}"
timeout = 5
""")
        env = dict(HOME=str(home), CODEX_HOME=str(home / ".codex"), TMPDIR=str(root),
                   PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin", SHELL="/bin/bash",
                   LANG="C.UTF-8", TERM="xterm-256color", HTTP_PROXY=url, HTTPS_PROXY=url,
                   ALL_PROXY=url, NO_PROXY="127.0.0.1,localhost", LOCAL_FIXTURE="unused",
                   HISTFILE="/dev/null")
        subprocess.run(["git", "init", "-q", "-b", "probe"], cwd=work, env=env, check=True)
        version = subprocess.run([base.CODEX_BIN, "--version"], env=env, cwd=work, capture_output=True,
                                 text=True).stdout.strip()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        sock = root / "tmux.sock"
        tmux = ["tmux", "-S", str(sock), "-f", "/dev/null"]
        command = " ".join(map(lambda s: "'" + s.replace("'", "'\\''") + "'", [
            base.CODEX_BIN, "--no-daemon", "--dangerously-bypass-hook-trust", "Create the marker file."]))
        clean_env = {k: v for k, v in os.environ.items() if k != "TMUX"}
        subprocess.run(tmux + ["new-session", "-d", "-s", "p", "-x", "160", "-y", "48", "-c", str(work),
                               "env", "-i", *[f"{k}={v}" for k, v in env.items()], "bash", "--noprofile",
                               "--norc", "-c", command], env=clean_env, check=True)
        load = os.getloadavg()[0]
        outcome, text, t0, snaps = "none", "", time.time(), []
        try:
            while time.time() - t0 < wait:
                time.sleep(0.5)
                text = screen(tmux, "p")
                if keep and (not snaps or snaps[-1] != text):
                    snaps.append(text)
                if (work / "MARKER").exists():
                    outcome = "ran"
                    break
                if "blocked by PreToolUse hook" in text or base.REASON in text and "block" in text.lower():
                    outcome = "blocked"
                    break
                if log.exists() and PROMPT_WORDS.search(text) and len(calls) >= 1:
                    outcome = "prompted"
                    break
            time.sleep(1)
            text = screen(tmux, "p")
            ran_late = (work / "MARKER").exists()
        finally:
            subprocess.run(tmux + ["kill-server"], capture_output=True)
            server.shutdown()
    tail = [line.rstrip()[:200] for line in text.splitlines() if line.strip()][-14:]
    rec = {"kind": kind, "approval": approval, "codex_version": version, "load1": round(load, 2),
           "outcome": outcome, "marker_after": ran_late, "model_calls": len(calls),
           "hook_started": log.exists(), "reason_on_screen": base.REASON in text,
           "seconds": round(time.time() - t0, 1), "screen_tail": tail}
    if keep:
        rec["snapshots"] = snaps
    return rec


def fixture_handler(calls):
    # Reuse the exec probe's fixture class body by building it the same way.
    from http.server import BaseHTTPRequestHandler

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_CONNECT(self):
            self.send_error(403)

        def do_GET(self):
            self.send_error(404)

        def do_POST(self):
            if self.path != "/v1/responses" or len(calls) >= 4:
                self.send_error(400)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(time.time())
            call = None
            if len(calls) == 1:
                call = dict(name="exec_command",
                            arguments=json.dumps(dict(cmd="touch MARKER", shell="/bin/bash", login=False)))
            data = base.probe415.stream(self.path, request["model"], len(calls), 1000, call, "done").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return Fixture


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kinds", nargs="+", default=["deny", "none", "ask"])
    ap.add_argument("--approval", nargs="+", default=["on-request", "never"])
    ap.add_argument("--trials", type=int, default=2)
    ap.add_argument("--wait", type=float, default=25)
    ap.add_argument("--out")
    ap.add_argument("--keep-screen", action="store_true")
    a = ap.parse_args()
    for approval in a.approval:
        for kind in a.kinds:
            for _ in range(a.trials):
                root = Path(tempfile.mkdtemp(prefix=f"tui651-{kind}-", dir=os.environ.get("PROBE_TMP")))
                try:
                    rec = trial(kind, approval, root, a.wait, a.keep_screen)
                finally:
                    shutil.rmtree(root, ignore_errors=True)
                print(json.dumps(rec), flush=True)
                if a.out:
                    with open(a.out, "a") as f:
                        f.write(json.dumps(rec) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
