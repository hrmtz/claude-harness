#!/usr/bin/env python3
"""Compare native CLI compaction against a loopback model with fixed usage."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CLIS = ("codex", "grok", "kimi", "agy")
PROMPT = "Read note1.txt through note4.txt in order and summarize the directions."
# Grok rejects very short summaries. The marker never occurs in the input.
SUMMARY = """<summary>NOTE_REPORT_415
The user wants the directions in four numbered notes, read in order. The first
two notes describe movement north. Both contain repeated copies of the same
direction on a single line. No count of words was requested. The later notes
use west instead. The files are plain text in the working directory and their
numbers specify the order. Each file should be read exactly once, without
changing its contents. There are no pending edits, external lookups or
additional files to create. Report the directions for the four notes in
sequence. The repeated words do not represent additional files.</summary>"""


def launch(cli, low, home, url, env):
    def config(directory, text):
        (home / directory).mkdir()
        (home / directory / "config.toml").write_text(text)

    if cli == "codex":
        config(".codex", f"""model_provider = "fixture"
model_context_window = 200000
project_doc_max_bytes = 0
check_for_update_on_startup = false
[model_providers.fixture]
name = "Fixture"
base_url = "{url}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
""")
        args = ["--no-daemon", "exec", "--json", "--no-subagents", "--sandbox", "read-only",
                "--skip-git-repo-check", "-m", "gpt-5.4-mini"]
        if low:
            args += ["-c", "model_auto_compact_token_limit=100000"]
        return args + [PROMPT]
    if cli == "grok":
        env.update(GROK_REMOTE_FETCH="0", GROK_DISABLE_AUTOUPDATER="1")
        if low:
            env["GROK_AUTO_COMPACT_THRESHOLD_PERCENT"] = "50"
        config(".grok", f"""[features]
codebase_indexing = false
managed_config = false
remote_fetch = false
[model.fixture]
model = "fixture"
name = "Fixture"
env_key = "LOCAL_FIXTURE"
base_url = "{url}/v1"
context_window = 200000
compaction_at_tokens = 10000
""")
        return ["--no-leader", "--no-memory", "--no-subagents", "--max-turns", "8",
                "--tools", "read_file", "--output-format", "streaming-json",
                "-m", "fixture", "-p", PROMPT]
    if cli == "kimi":
        env.update(KIMI_CODE_HOME=str(home / ".kimi-code"), KIMI_DISABLE_TELEMETRY="1",
                   KIMI_CODE_NO_AUTO_UPDATE="1")
        config(".kimi-code", f"""default_model = "fixture"
[providers.local]
type = "openai"
api_key_env = "LOCAL_FIXTURE"
base_url = "{url}/v1"
[models.fixture]
model = "fixture"
provider = "local"
max_context_size = 200000
capabilities = ["tool_use"]
[loop_control]
max_attempts_per_step = 1
max_steps_per_turn = 8
compaction_max_attempts = 1
""" + ("compaction_trigger_ratio = 0.5\n" if low else ""))
        return ["--output-format", "stream-json", "-m", "fixture", "-p", PROMPT]

    model = "gemini-3.8-flash"
    env.update(AGY_LLM_GATEWAY_URL=url, AGY_LLM_GATEWAY_MODELS=model,
               AGY_LLM_GATEWAY_WIRE_PROTOCOL="openai")
    if low:
        env["AGY_CLI_AUTO_COMPACT_OVERRIDE"] = "100000"
    return ["--no-server", "--model", model, "--output-format", "stream-json",
            "--print-timeout", "18s", "-p", PROMPT]


def stream(path, model, n, tokens, call, answer):
    rid = f"resp_{n}"
    if path == "/v1/responses":
        item = (dict(type="function_call", call_id=f"call_{n}", **call) if call else
                dict(type="message", role="assistant", id=f"msg_{n}",
                     content=[dict(type="output_text", text=answer)]))
        usage = dict(input_tokens=tokens, output_tokens=1, total_tokens=tokens + 1)
        events = [dict(type="response.created", response=dict(id=rid)),
                  dict(type="response.output_item.done", item=item),
                  dict(type="response.completed", response=dict(id=rid, usage=usage))]
        return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)

    message = dict(role="assistant")
    if call:
        message["tool_calls"] = [dict(index=0, type="function", id=f"call_{n}", function=call)]
    else:
        message["content"] = answer
    usage = dict(prompt_tokens=tokens, completion_tokens=1, total_tokens=tokens + 1)

    def chunk(delta, finish_reason=None, **extra):
        data = dict(id=rid, model=model, object="chat.completion.chunk", created=1700000000,
                    choices=[dict(index=0, delta=delta, finish_reason=finish_reason)], **extra)
        return f"data: {json.dumps(data)}\n\n"

    return chunk(message) + chunk({}, "tool_calls" if call else "stop", usage=usage) + "data: [DONE]\n\n"


def evidence(cli, home, output):
    if cli == "codex":
        path, = (home / ".codex/sessions").rglob("rollout-*.jsonl")
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        return [row["type"] for row in rows if row["type"] == "compacted"]
    if cli == "kimi":
        path, = (home / ".kimi-code/sessions").glob("*/*/agents/main/wire.jsonl")
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        return [r["type"] + ("/" + r["source"] if "source" in r else "")
                for r in rows if r["type"].startswith("full_compaction.")
                or r["type"] == "context.apply_compaction"]
    rows = [json.loads(line) for line in output.splitlines()]
    if cli == "grok":
        return [r["type"] for r in rows if r["type"].startswith("auto_compact_")]
    return ["checkpoint/DONE" for r in rows if r.get("step_update", {}).get("step_type") == "checkpoint"
            and r["step_update"]["state"] == "DONE"]


def probe(cli, low, root):
    home, work = root / "home", root / "work"
    home.mkdir()
    work.mkdir()
    for i in range(1, 5):
        (work / f"note{i}.txt").write_text(f"EMERALD{i} " + (" north" * 400 if i < 3 else "west") + "\n")
    history = []
    headers = []

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_CONNECT(self):
            self.send_error(403)

        def do_POST(self):
            if self.path not in ("/v1/chat/completions", "/v1/responses") or len(history) >= 10:
                self.send_error(400)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            # Exclude Grok's title and suggestion calls from the four tool steps.
            auxiliary = cli == "grok" and not any(
                t["function"]["name"] == "read_file" for t in request.get("tools", []))
            if not auxiliary:
                history.append(json.dumps(request.get("input", request.get("messages"))))
                headers.append(self.headers.get("x-compaction-at"))
            n = len(history)
            call, tokens = None, 2000
            if not auxiliary and n <= 4:
                path = str(work / f"note{n}.txt")
                name, args = {
                    "codex": ("exec_command", dict(cmd=f"cat note{n}.txt", shell="/bin/bash", login=False)),
                    "grok": ("read_file", dict(target_file=path)),
                    "kimi": ("Read", dict(path=path)),
                    "agy": ("read_file", dict(Path=path)),
                }[cli]
                call = dict(name=name, arguments=json.dumps(args))
                tokens = 120000 if n == 4 else n * 2000
            answer = "Notes" if auxiliary else SUMMARY
            data = stream(self.path, request["model"], n, tokens, call, answer).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        # Fresh allowlist. "unused" satisfies local provider checks and grants no access.
        env = dict(HOME=str(home), TMPDIR=str(root), PATH="/usr/local/bin:/usr/bin:/bin",
                   SHELL="/bin/bash", LANG="C.UTF-8", TERM="dumb", NO_COLOR="1",
                   HTTP_PROXY=url, HTTPS_PROXY=url, ALL_PROXY=url, NO_PROXY="127.0.0.1,localhost",
                   LOCAL_FIXTURE="unused")
        subprocess.run(["git", "init", "-q", "-b", "probe"], cwd=work, env=env, check=True)
        args = launch(cli, low, home, url, env)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with subprocess.Popen([shutil.which(cli), *args], cwd=work, env=env, start_new_session=True,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) as process:
                try:
                    output, _ = process.communicate(timeout=25)
                except BaseException:
                    os.killpg(process.pid, signal.SIGKILL)
                    raise
        finally:
            server.shutdown()

    events = evidence(cli, home, output)
    resumed = bool(history and "NOTE_REPORT_415" in history[-1])
    transcript = "".join(history) + output
    reads = sum(f"EMERALD{i}" in transcript for i in range(1, 5))
    print(cli, "low" if low else "default", "rc", process.returncode, "reads", reads,
          "requests", len(history), "events", events, "summary in next request", resumed,
          "x-compaction-at", sorted(set(headers), key=str) if cli == "grok" else "-", flush=True)
    expected = {"codex": ["compacted"], "grok": ["auto_compact_started", "auto_compact_completed"],
                "kimi": ["full_compaction.begin/auto", "context.apply_compaction", "full_compaction.complete"],
                "agy": ["checkpoint/DONE"]}
    if process.returncode or reads != 4 or "NOTE_REPORT_415" not in output:
        raise AssertionError(f"{cli} failed to complete the four reads and answer")
    if events != (expected[cli] if low else []) or resumed != low:
        raise AssertionError(f"{cli} compaction events or summary carryover differ from expected")
    if cli == "grok" and set(headers) != {"10000"}:
        raise AssertionError("Grok changed x-compaction-at during the comparison")


if __name__ == "__main__":
    for name in sys.argv[1:] or CLIS:
        if name not in CLIS or not shutil.which(name):
            sys.exit(f"Unknown or missing CLI: {name}")
        for low in (False, True):
            with tempfile.TemporaryDirectory(prefix="compact-415-") as tmp:
                probe(name, low, Path(tmp))
