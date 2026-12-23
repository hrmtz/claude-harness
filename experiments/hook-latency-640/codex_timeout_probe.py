#!/usr/bin/env python3
"""Does Codex run a tool call when its PreToolUse hook exceeds the timeout? (#640)

One `codex exec` per trial against a loopback model (the compact-knobs-415
fixture's response stream). The model asks once for `exec_command touch
MARKER`; a PreToolUse hook (timeout 2 s) in an isolated HOME/CODEX_HOME decides:

    slow   sleeps 6 s, then prints a deny  -> measures the timeout behaviour
    deny   prints a deny at once            -> positive control (must block)
    none   prints nothing                   -> negative control (must run)

The tool ran iff MARKER exists afterwards. The hook is our own toy script, so
`--dangerously-bypass-hook-trust` applies to this invocation only and nothing
is persisted outside the scratch root. No real config, login or key is read:
the fixture provider needs no auth ("unused" placeholder env).

Usage: codex_timeout_probe.py [--trials 2]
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

HOOK_TIMEOUT = 2
HOOKS = {
    "slow": "import time, json; time.sleep(6); print(json.dumps(DENY))",
    "deny": "import json; print(json.dumps(DENY))",
    "none": "pass",
}
DENY_DEF = ('DENY = {"hookSpecificOutput": {"hookEventName": "PreToolUse", '
            '"permissionDecision": "deny", "permissionDecisionReason": "probe 640"}}\n')


# The real binary behind the harness PATH wrapper (which looks for it under HOME).
CODEX_BIN = os.environ.get("CODEX_REAL_BIN", str(Path.home() / ".local/libexec/claude-harness-codex-real"))


def trial(kind: str, root: Path) -> dict:
    home, work = root / "home", root / "work"
    (home / ".codex").mkdir(parents=True)
    work.mkdir()
    hook = root / "hook.py"
    log = root / "hook.log"
    hook.write_text("import sys, time\nsys.stdin.read()\n"
                    f"open({str(log)!r}, 'a').write('start %f\\n' % time.time())\n"
                    + DENY_DEF + HOOKS[kind] + "\n"
                    f"open({str(log)!r}, 'a').write('end %f\\n' % time.time())\n")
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

[[hooks.PreToolUse]]

[[hooks.PreToolUse.hooks]]
type = "command"
command = "python3 {hook}"
timeout = {HOOK_TIMEOUT}
""")
        env = dict(HOME=str(home), CODEX_HOME=str(home / ".codex"), TMPDIR=str(root),
                   PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin", SHELL="/bin/bash",
                   LANG="C.UTF-8", TERM="dumb", NO_COLOR="1", HTTP_PROXY=url, HTTPS_PROXY=url,
                   ALL_PROXY=url, NO_PROXY="127.0.0.1,localhost", LOCAL_FIXTURE="unused")
        subprocess.run(["git", "init", "-q", "-b", "probe"], cwd=work, env=env, check=True)
        args = [CODEX_BIN, "--no-daemon", "exec", "--json", "--no-subagents",
                "--sandbox", "workspace-write", "--skip-git-repo-check",
                "--dangerously-bypass-hook-trust", "-m", "gpt-5.4-mini", "Create the marker file."]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        t0 = time.time()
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
    marks = log.read_text().split() if log.exists() else []
    started = float(marks[1]) if len(marks) >= 2 else None
    ended = float(marks[3]) if len(marks) >= 4 else None
    hook_events = [l for l in out.splitlines() if "hook" in l.lower()]
    return {
        "kind": kind, "tool_ran": (work / "MARKER").exists(), "rc": proc.returncode,
        "model_calls": len(calls), "hook_started": started is not None,
        "hook_finished": ended is not None,
        "next_model_call_after_hook_start_s": round(calls[1] - started, 2) if started and len(calls) > 1 else None,
        "wall_s": round(time.time() - t0, 2), "hook_event_lines": len(hook_events),
        "blocked_text": "blocked by PreToolUse hook" in (out + err),
        "stderr_tail": err.strip().splitlines()[-3:] if proc.returncode else [],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=2)
    a = ap.parse_args()
    version = subprocess.run([CODEX_BIN, "--version"], capture_output=True, text=True).stdout.strip()
    print(json.dumps({"codex": version, "hook_timeout_s": HOOK_TIMEOUT, "load1": os.getloadavg()[0]}))
    expect = {"deny": False, "none": True}
    ok = n = 0
    for kind in ("deny", "none", "slow"):
        for _ in range(a.trials):
            root = Path(tempfile.mkdtemp(prefix=f"codex640-{kind}-", dir=os.environ.get("PROBE_TMP")))
            try:
                rec = trial(kind, root)
            finally:
                shutil.rmtree(root, ignore_errors=True)
            if kind in expect:
                n += 1
                ok += rec["tool_ran"] == expect[kind]
            print(json.dumps(rec), flush=True)
    print(f"controls ok {ok}/{n}")
    return 0 if ok == n else 3


if __name__ == "__main__":
    sys.exit(main())
