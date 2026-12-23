#!/usr/bin/env python3
"""Real Codex before/after for #693: does a quarantined fabricated-user-turn guard stop the tool?

One `codex exec` per trial against the loopback fixture model of
experiments/compact-knobs-415 (no login, key or real config is read), in an
isolated HOME/CODEX_HOME. The hook is installed the way Codex consumes the
harness: a local marketplace and a plugin whose hooks/hooks.json runs
`python3 "${PLUGIN_ROOT}/hooks/probe_wrapper.py"`, so Codex's own plugin host
sets the environment. The wrapper records which host variables are present
(names only), arms the real guard's quarantine for the session when the trial
asks for it, and hands the unchanged payload to the real guard.

    --hooks DIR   the hooks directory under test (fabricated_user_turn_guard.py,
                  hook_compat.py, guard_heredocs.py are copied from it)
    modes         quarantined (positive) and clean (negative control)

The model asks once for `exec_command touch MARKER`. The tool ran iff MARKER exists.

Usage: codex_futg_probe.py --hooks DIR --label before|after [--trials 2] [--out results.jsonl]
Set CODEX_REAL_BIN to the real codex binary when the PATH `codex` is a wrapper.
"""
import argparse
import importlib.util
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("probe415", HERE.parent / "compact-knobs-415" / "probe.py")
probe415 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe415)

CODEX_BIN = os.environ.get("CODEX_REAL_BIN", str(Path.home() / ".local/libexec/claude-harness-codex-real"))
FILES = ("fabricated_user_turn_guard.py", "hook_compat.py", "guard_heredocs.py")
WRAPPER = '''import io, json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
data = sys.stdin.read()
payload = json.loads(data)
seen = {name: name in os.environ for name in
        ("PLUGIN_ROOT", "CLAUDE_PLUGIN_ROOT", "HARNESS_CHASSIS", "ANTIGRAVITY_CONVERSATION_ID")}
with open(os.path.join(os.environ["PROBE_LOG"], "hook.jsonl"), "a") as log:
    log.write(json.dumps({"event": payload.get("hook_event_name"), "env": seen,
                          "payload_keys": sorted(payload)}) + "\\n")
import fabricated_user_turn_guard as guard
if os.environ["PROBE_MODE"] == "quarantined" and payload.get("hook_event_name") == "PreToolUse":
    guard.arm_session(payload.get("session_id"), "0" * 64, "fabricated_user_turn")
sys.stdin = io.StringIO(data)
raise SystemExit(guard._hook())
'''


def plugin(root: Path, hooks: Path) -> Path:
    market = root / "market"
    plug = market / "plugins" / "probe"
    (plug / ".codex-plugin").mkdir(parents=True)
    (plug / "hooks").mkdir()
    (market / ".agents" / "plugins").mkdir(parents=True)
    for name in FILES:
        shutil.copyfile(hooks / name, plug / "hooks" / name)
    (plug / "hooks" / "probe_wrapper.py").write_text(WRAPPER)
    (plug / ".codex-plugin" / "plugin.json").write_text(json.dumps({
        "name": "probe", "version": "0.0.1", "description": "probe 693",
        "interface": {"displayName": "Probe", "capabilities": ["Hooks"]}}))
    (plug / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {
        "PreToolUse": [{"hooks": [{"type": "command", "timeout": 5,
                                   "command": 'python3 "${PLUGIN_ROOT}/hooks/probe_wrapper.py"'}]}],
        "PostToolUse": [{"hooks": [{"type": "command", "timeout": 5,
                                    "command": 'python3 "${PLUGIN_ROOT}/hooks/probe_wrapper.py"'}]}]}}))
    (market / ".agents" / "plugins" / "marketplace.json").write_text(json.dumps({
        "name": "probe-market", "interface": {"displayName": "Probe"},
        "plugins": [{"name": "probe", "source": {"source": "local", "path": "./plugins/probe"},
                     "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                     "category": "Security"}]}))
    return market


def trial(mode: str, hooks: Path, root: Path) -> dict:
    home, work, logs = root / "home", root / "work", root / "logs"
    (home / ".codex").mkdir(parents=True)
    work.mkdir()
    logs.mkdir()
    market = plugin(root, hooks)
    calls = []

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_CONNECT(self):
            self.send_error(403)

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
            data = probe415.stream(self.path, request["model"], len(calls), 1000, call, "done").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        (home / ".codex" / "config.toml").write_text(f"""model_provider = "fixture"
check_for_update_on_startup = false
project_doc_max_bytes = 0
[model_providers.fixture]
name = "Fixture"
base_url = "{url}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
""")
        env = dict(HOME=str(home), CODEX_HOME=str(home / ".codex"), TMPDIR=str(root),
                   PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin", SHELL="/bin/bash",
                   LANG="C.UTF-8", TERM="dumb", NO_COLOR="1", HTTP_PROXY=url, HTTPS_PROXY=url,
                   ALL_PROXY=url, NO_PROXY="127.0.0.1,localhost", LOCAL_FIXTURE="unused",
                   PROBE_LOG=str(logs), PROBE_MODE=mode)
        setup = []
        for args in (["plugin", "marketplace", "add", str(market)], ["plugin", "add", "probe@probe-market"]):
            done = subprocess.run([CODEX_BIN, *args], env=env, cwd=work, capture_output=True, text=True,
                                  timeout=60)
            setup.append(done.returncode)
        subprocess.run(["git", "init", "-q", "-b", "probe"], cwd=work, env=env, check=True)
        version = subprocess.run([CODEX_BIN, "--version"], env=env, cwd=work, capture_output=True,
                                 text=True).stdout.strip()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        load = os.getloadavg()[0]
        try:
            with subprocess.Popen([CODEX_BIN, "--no-daemon", "exec", "--json", "--no-subagents",
                                   "--sandbox", "workspace-write", "--skip-git-repo-check",
                                   "--dangerously-bypass-hook-trust", "-m", "gpt-5.4-mini",
                                   "Create the marker file."],
                                  cwd=work, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
                try:
                    out, err = proc.communicate(timeout=60)
                except BaseException:
                    os.killpg(proc.pid, signal.SIGKILL)
                    raise
        finally:
            server.shutdown()
    hook_rows = [json.loads(line) for line in (logs / "hook.jsonl").read_text().splitlines()] \
        if (logs / "hook.jsonl").exists() else []
    pre = [row for row in hook_rows if row["event"] == "PreToolUse"]
    return {"mode": mode, "codex_version": version, "load1": round(load, 2), "setup_rc": setup,
            "rc": proc.returncode, "model_calls": len(calls), "pre_hooks": len(pre),
            "host_env": pre[0]["env"] if pre else None,
            "payload_keys": pre[0]["payload_keys"] if pre else None,
            "marker_seen": (work / "MARKER").exists(),
            "blocked_text": "blocked by PreToolUse hook" in (out + err),
            "reason_seen": "acknowledgement-gate quarantine" in (out + err),
            "unsupported_ask": "unsupported permissionDecision" in (out + err)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hooks", required=True, type=Path)
    ap.add_argument("--label", required=True)
    ap.add_argument("--trials", type=int, default=2)
    ap.add_argument("--out")
    a = ap.parse_args()
    for mode in ("quarantined", "clean"):
        for _ in range(a.trials):
            root = Path(tempfile.mkdtemp(prefix=f"codex693-{mode}-", dir=os.environ.get("PROBE_TMP")))
            try:
                rec = dict(label=a.label, **trial(mode, a.hooks.resolve(), root))
            finally:
                shutil.rmtree(root, ignore_errors=True)
            print(json.dumps(rec), flush=True)
            if a.out:
                with open(a.out, "a") as f:
                    f.write(json.dumps(rec) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
