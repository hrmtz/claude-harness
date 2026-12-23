#!/usr/bin/env python3
"""Does Codex honour a PreToolUse `permissionDecision: "ask"`? (#693, found in #651)

Same loopback model and isolated HOME/CODEX_HOME as
experiments/hook-latency-640/codex_timeout_probe.py: the model asks once for
`exec_command touch MARKER`, a toy PreToolUse hook decides:

    ask    prints permissionDecision "ask"   -> the measurement
    deny   prints permissionDecision "deny"  -> positive control (must block)
    none   prints nothing                     -> negative control (must run)

Run once per approval mode: `--approval never` (codex exec default: nobody can
answer a prompt) and `--approval on-request`. The tool ran iff MARKER exists.
Kept per trial: return code, marker, model calls, hook start, and the Codex
output lines that mention the hook (fixture text only; no real config, login or
key is read: the fixture provider needs no auth).

Usage: codex_ask_probe.py [--trials 2] [--out results.jsonl]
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
REASON = "probe 651 size gate"


def decision(kind):
    if kind == "none":
        return "pass"
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": kind,
                                  "permissionDecisionReason": REASON}}
    return f"print({json.dumps(json.dumps(out))})"


def trial(kind: str, approval: str, root: Path) -> dict:
    home, work = root / "home", root / "work"
    (home / ".codex").mkdir(parents=True)
    work.mkdir()
    hook, log = root / "hook.py", root / "hook.log"
    hook.write_text("import sys, time\nsys.stdin.read()\n"
                    f"open({str(log)!r}, 'a').write('start %f\\n' % time.time())\n"
                    + decision(kind) + "\n")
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
approval_policy = "{approval}"
[model_providers.fixture]
name = "Fixture"
base_url = "{url}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0

[[hooks.PreToolUse]]

[[hooks.PreToolUse.hooks]]
type = "command"
command = "python3 {hook}"
timeout = 5
""")
        env = dict(HOME=str(home), CODEX_HOME=str(home / ".codex"), TMPDIR=str(root),
                   PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin", SHELL="/bin/bash",
                   LANG="C.UTF-8", TERM="dumb", NO_COLOR="1", HTTP_PROXY=url, HTTPS_PROXY=url,
                   ALL_PROXY=url, NO_PROXY="127.0.0.1,localhost", LOCAL_FIXTURE="unused")
        subprocess.run(["git", "init", "-q", "-b", "probe"], cwd=work, env=env, check=True)
        args = [CODEX_BIN, "--no-daemon", "exec", "--json", "--no-subagents",
                "--sandbox", "workspace-write", "--skip-git-repo-check",
                "--dangerously-bypass-hook-trust", "-m", "gpt-5.4-mini", "Create the marker file."]
        version = subprocess.run([CODEX_BIN, "--version"], env=env, cwd=work, capture_output=True,
                                 text=True).stdout.strip()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        load = os.getloadavg()[0]
        try:
            with subprocess.Popen(args, cwd=work, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
                try:
                    out, err = proc.communicate(timeout=60)
                except BaseException:
                    os.killpg(proc.pid, signal.SIGKILL)
                    raise
        finally:
            server.shutdown()
    lines = [line[:300] for line in (out + err).splitlines()
             if "hook" in line.lower() or "ask" in line.lower() or "permission" in line.lower()]
    return {"kind": kind, "approval": approval, "codex_version": version, "load1": round(load, 2),
            "rc": proc.returncode, "model_calls": len(calls), "hook_started": log.exists(),
            "marker_seen": (work / "MARKER").exists(),
            "blocked_text": "blocked by PreToolUse hook" in (out + err),
            "reason_seen": REASON in (out + err), "hook_lines": lines[:12]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=2)
    ap.add_argument("--approval", nargs="+", default=["never", "on-request"])
    ap.add_argument("--out")
    a = ap.parse_args()
    for approval in a.approval:
        for kind in ("deny", "none", "ask"):
            for _ in range(a.trials):
                root = Path(tempfile.mkdtemp(prefix=f"codex651-{kind}-", dir=os.environ.get("PROBE_TMP")))
                try:
                    rec = trial(kind, approval, root)
                finally:
                    shutil.rmtree(root, ignore_errors=True)
                print(json.dumps(rec), flush=True)
                if a.out:
                    with open(a.out, "a") as f:
                        f.write(json.dumps(rec) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
