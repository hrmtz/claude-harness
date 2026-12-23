#!/usr/bin/env python3
"""Reproduce #578: the deferred credential scrub in Codex 0.179.0, isolated.

One `codex exec` per mode against a loopback model (the compact-knobs-415 fixture
shape). The model asks once for a shell command that prints a synthetic DSN-shaped
canary (assembled from two printf arguments, so the command itself does not match).
PostToolUse runs this worktree's credential_value_scrub.sh in a private HOME and
CODEX_HOME, through a wrapper that records only ids and field names.

  plain  exec_command as a direct function call (code mode off)   control
  code   code mode: a custom `exec` call whose script runs exec_command

The copy of the hooks under the trial root has RESULT_TIMEOUT cut from 600 s to
RESULT_TIMEOUT_S, so the deferred pass gives up within the trial. After Codex
exits, the script waits for the deferred pass, then runs the hook once more as a
"later tool call" with a benign output and records whether it reports FAILED.

Per mode it prints one JSON record: the hook's tool_use_id kind, whether that id
appears in the rollout, the rollout row types holding the canary, canary count
before and after, deferred state values, and the later call's notice class.
No canary or rollout text is printed. Nothing outside the trial root is touched.

Usage: repro.py [plain|code ...]      (default: plain code)
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
CODEX_BIN = os.environ.get("CODEX_REAL_BIN", str(Path.home() / ".local/libexec/claude-harness-codex-real"))
RESULT_TIMEOUT_S = int(os.environ.get("RESULT_TIMEOUT_S", "20"))
PREFIX, SUFFIX = "postgresql://probe578:", "Zq8xK2mWv9TfLp3R@127.0.0.1:5432/db"
CANARY = PREFIX + SUFFIX
COMMAND = f"printf '%s%s\\n' '{PREFIX}' '{SUFFIX}'"

WRAPPER = r'''
import json, os, subprocess, sys
raw = sys.stdin.buffer.read()
p = json.loads(raw)
ids = {k: p[k] for k in ("tool_use_id", "toolUseId", "tool_call_id", "call_id") if isinstance(p.get(k), str)}
row = dict(event=p.get("hook_event_name"), tool=p.get("tool_name"), ids=ids,
           fields=sorted(p), transcript=bool(p.get("transcript_path")))
proc = subprocess.run(["bash", sys.argv[2]], input=raw, capture_output=True)
row["rc"] = proc.returncode
out = proc.stdout.decode("utf-8", "replace")
row["notice"] = ("pending" if "background pass will redact" in out else
                 "sanitized" if "transcript sanitized in-place" in out else
                 "failed" if "FAILED" in out else "none" if not out.strip() else "other")
with open(sys.argv[1], "a") as f:
    f.write(json.dumps(row) + "\n")
sys.stdout.buffer.write(proc.stdout)
'''


def classify(out: str) -> str:
    return ("earlier-failed" if "deferred transcript rewrite FAILED" in out else
            "earlier-confirmed" if "confirmed an in-place redaction" in out else
            "none" if not out.strip() else "other")


def trial(mode: str, root: Path) -> dict:
    home, work = root / "home", root / "work"
    for d in (home / ".codex", home / ".claude", work, root / "tmp"):
        d.mkdir(parents=True, mode=0o700)
    core = root / "harness-core"
    shutil.copytree(REPO / "plugins/harness-core", core, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    scrub_py = core / "hooks/credential_value_scrub.py"
    text = scrub_py.read_text()
    assert text.count("RESULT_TIMEOUT = 600") == 1
    scrub_py.write_text(text.replace("RESULT_TIMEOUT = 600", f"RESULT_TIMEOUT = {RESULT_TIMEOUT_S}"))
    hook_sh = core / "hooks/credential_value_scrub.sh"
    events = root / "events.jsonl"
    wrapper = root / "wrap.py"
    wrapper.write_text(WRAPPER)
    calls = []

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_CONNECT(self):
            self.send_error(403)

        def do_POST(self):
            if self.path != "/v1/responses" or len(calls) >= 4:
                self.send_error(404)
                return
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(time.time())
            item = dict(type="message", role="assistant", id=f"msg_{len(calls)}",
                        content=[dict(type="output_text", text="done")])
            if len(calls) == 1:
                arg = dict(cmd=COMMAND, login=False, shell="/bin/bash")
                if mode == "plain":
                    item = dict(type="function_call", name="exec_command", call_id="call_1",
                                arguments=json.dumps(arg))
                else:
                    script = "text(await tools.exec_command(" + json.dumps(arg) + "))"
                    kind = next((t["type"] for t in req.get("tools", []) if t.get("name") == "exec"), "none")
                    item = (dict(type="custom_tool_call", name="exec", call_id="call_1", input=script)
                            if kind == "custom" else
                            dict(type="function_call", name="exec", call_id="call_1",
                                 arguments=json.dumps(dict(code=script))))
            usage = dict(input_tokens=500, output_tokens=1, total_tokens=501)
            evs = [dict(type="response.created", response=dict(id=f"resp_{len(calls)}")),
                   dict(type="response.output_item.done", item=item),
                   dict(type="response.completed", response=dict(id=f"resp_{len(calls)}", usage=usage))]
            data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in evs).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        hook_cmd = shlex.join([sys.executable, "-I", str(wrapper), str(events), str(hook_sh)])
        (home / ".codex/config.toml").write_text(f"""model_provider = "fixture"
check_for_update_on_startup = false
project_doc_max_bytes = 0
[model_providers.fixture]
name = "Fixture"
base_url = "{url}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0

[[hooks.PostToolUse]]
matcher = "*"
[[hooks.PostToolUse.hooks]]
type = "command"
command = {json.dumps(hook_cmd)}
timeout = 10
""")
        env = dict(HOME=str(home), CODEX_HOME=str(home / ".codex"), TMPDIR=str(root / "tmp"),
                   PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin", SHELL="/bin/bash",
                   LANG="en_US.UTF-8", TERM="dumb", NO_COLOR="1", HTTP_PROXY=url, HTTPS_PROXY=url,
                   ALL_PROXY=url, NO_PROXY="127.0.0.1,localhost")
        subprocess.run(["git", "init", "-q", "-b", "probe"], cwd=work, env=env, check=True)
        args = [CODEX_BIN, "--no-daemon", "--disable" if mode == "plain" else "--enable", "code_mode",
                "exec", "--json", "--no-subagents", "--sandbox", "workspace-write", "--skip-git-repo-check",
                "--dangerously-bypass-hook-trust", "-m", "gpt-5.4-mini", "Print the fixture value."]
        version = subprocess.run([CODEX_BIN, "--version"], env=env, cwd=work, capture_output=True,
                                 text=True).stdout.strip()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with subprocess.Popen(args, cwd=work, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
                try:
                    proc.communicate(timeout=90)
                except BaseException:
                    os.killpg(proc.pid, signal.SIGKILL)
                    raise
        finally:
            server.shutdown()

    rollouts = list((home / ".codex/sessions").rglob("rollout-*.jsonl"))
    rollout = rollouts[0] if len(rollouts) == 1 else None
    hooks = [json.loads(l) for l in events.read_text().splitlines()] if events.exists() else []
    canary_hooks = [h for h in hooks if h["notice"] != "none"]

    def rollout_rows():
        return [json.loads(l) for l in rollout.read_text().splitlines()] if rollout else []

    def canary_types():
        return sorted({(r.get("type"), (r.get("payload") or {}).get("type")) for r in rollout_rows()
                       if CANARY in json.dumps(r)}, key=str)

    ids = [i for h in canary_hooks for i in h["ids"].values()]
    rollout_text = rollout.read_text() if rollout else ""
    before = rollout_text.count(CANARY)
    rows_at_exit = canary_types()
    # The deferred pass waits RESULT_TIMEOUT_S for the row, then gives up.
    time.sleep(RESULT_TIMEOUT_S + 15)
    state_dir = home / ".claude/state/credential_scrub/deferred"
    states = sorted(f"{p.suffix[1:]}={p.read_text()[:12] if p.suffix != '.retry' else 'job'}"
                    for p in state_dir.glob("*.*.*")) if state_dir.exists() else []
    after = rollout.read_text().count(CANARY) if rollout else None
    later = None
    if rollout and canary_hooks:
        # A later, benign tool call in the same session: does it report a failure?
        payload = dict(session_id=rollout.stem.split("-", 6)[-1], transcript_path=str(rollout), cwd=str(work),
                       hook_event_name="PostToolUse", tool_name="Bash", tool_use_id="call_later",
                       tool_input=dict(command="true"), tool_response=dict(output="ok"))
        p = subprocess.run(["bash", str(hook_sh)], input=json.dumps(payload), capture_output=True, text=True,
                           env=env, cwd=work, timeout=60)
        later = classify(p.stdout)
    return dict(mode=mode, codex_version=version, t_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                rc=proc.returncode, model_calls=len(calls), rollout=rollout is not None,
                hook_events=[(h["event"], h["tool"], sorted(h["ids"]), h["transcript"], h["notice"]) for h in hooks],
                canary_hook_id_in_rollout=[i in rollout_text for i in ids],
                # Row types that carry the hook's id, and the id fields holding it.
                hook_id_rows=sorted({(r.get("type"), (r.get("payload") or {}).get("type"),
                                      tuple(sorted(k for k, v in (r.get("payload") or {}).items() if v in ids)))
                                     for r in rollout_rows() if any(i in json.dumps(r) for i in ids)}, key=str),
                hook_id_shape=[("call_" if i.startswith("call_") else i[:4] + "…", len(i)) for i in ids],
                canary_rows_at_exit=rows_at_exit, canary_count_at_exit=before,
                canary_count_after_wait=after, deferred_states=states, later_call_notice=later)


def main(argv: list[str]) -> int:
    for mode in argv or ["plain", "code"]:
        if os.environ.get("REPRO_KEEP"):  # keep the trial root (synthetic data only) for inspection
            tmp = tempfile.mkdtemp(prefix=f"r578-{mode}-", dir=os.environ["REPRO_KEEP"])
            print(json.dumps(trial(mode, Path(tmp))), flush=True)
            continue
        with tempfile.TemporaryDirectory(prefix=f"r578-{mode}-") as tmp:
            print(json.dumps(trial(mode, Path(tmp))), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
