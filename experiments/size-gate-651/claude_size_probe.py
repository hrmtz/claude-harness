#!/usr/bin/env python3
"""Real Claude Code before/after for the #651 size gate.

One `claude -p` per trial against a loopback Messages API (no account: a
placeholder key that only the local fixture sees), in an isolated HOME and
CLAUDE_CONFIG_DIR, with user and project settings off and one PreToolUse hook
from `--settings`: the registered command of the pg_rotation guard from
plugins/harness-core/hooks/hooks.json (with ${CLAUDE_PLUGIN_ROOT} expanded, as
scripts/sync_hooks_to_live.py does), with its 5 s timeout, so it runs through
`~/.local/bin/harness-hook` (isolated HOME), which links to the dispatcher
under test. The model asks once for Bash
`psql <pad> -c "ALTER ROLE app PASSWORD 'x'"; touch MARKER`: the guard denies it,
and the long psql word makes it slow (#640). The tool ran iff MARKER exists.
With `--permission-mode dontAsk`, an "ask" decision cannot prompt and stops the call.

Usage: claude_size_probe.py --dispatcher PATH --label before|after [--pad N] [--trials 2] [--out f]
"""
import argparse
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

CORE = Path(__file__).resolve().parents[2] / "plugins" / "harness-core"
GUARD = "pg_rotation_propagation_guard.sh"


def registered_command() -> tuple[str, int]:
    for block in json.loads((CORE / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]:
        for hook in block["hooks"]:
            if GUARD in hook["command"]:
                # As scripts/sync_hooks_to_live.py installs it for Claude Code.
                return hook["command"].replace("${CLAUDE_PLUGIN_ROOT}/", f"{CORE}/"), hook["timeout"]
    raise SystemExit("guard not registered")


def trial(dispatcher: Path, pad: int, root: Path) -> dict:
    home, work = root / "home", root / "work"
    (home / ".claude").mkdir(parents=True)
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".local" / "bin" / "harness-hook").symlink_to(dispatcher)
    work.mkdir()
    hook_command, timeout = registered_command()
    settings = root / "settings.json"
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "timeout": timeout,
                                       "command": f'printf . >> "$HOME/hook.ran"; {hook_command}'
                                       if not os.environ.get("PROBE_MINIMAL_HOOK")
                                       else 'printf . >> "$HOME/hook.ran"'}]}]}}))
    command = "psql " + "a" * max(pad, 1) + " -c \"ALTER ROLE app PASSWORD 'x'\"; touch MARKER"
    calls = []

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
            calls.append(time.time())
            if len(calls) == 1:
                block = dict(type="tool_use", name="Bash", id="tool_651", input={})
                delta = dict(type="input_json_delta", partial_json=json.dumps(dict(command=command, description="probe")))
            else:
                block = dict(type="text", text="")
                delta = dict(type="text_delta", text="Done.")
            reason = "tool_use" if block["type"] == "tool_use" else "end_turn"
            msg = dict(id=f"msg_{len(calls)}", type="message", role="assistant", model=body["model"], content=[],
                       stop_reason=None, stop_sequence=None,
                       usage=dict(input_tokens=10, output_tokens=0, cache_creation_input_tokens=0,
                                  cache_read_input_tokens=0))
            events = [("message_start", dict(message=msg)), ("content_block_start", dict(index=0, content_block=block)),
                      ("content_block_delta", dict(index=0, delta=delta)), ("content_block_stop", dict(index=0)),
                      ("message_delta", dict(delta=dict(stop_reason=reason, stop_sequence=None),
                                             usage=dict(output_tokens=5))),
                      ("message_stop", {})]
            data = "".join(f"event: {k}\ndata: {json.dumps(dict(type=k, **v))}\n\n" for k, v in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), API)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    env = dict(HOME=str(home), CLAUDE_CONFIG_DIR=str(home / ".claude"), TMPDIR=str(root),
               PATH="/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin", SHELL="/bin/bash",
               LANG="en_US.UTF-8", ANTHROPIC_BASE_URL=url, ANTHROPIC_API_KEY="placeholder-not-a-key",
               HTTP_PROXY=url, HTTPS_PROXY=url, ALL_PROXY=url, NO_PROXY="127.0.0.1,localhost",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1", HISTFILE="/dev/null")
    version = subprocess.run([shutil.which("claude"), "--version"], env=env, capture_output=True,
                             text=True).stdout.strip()
    load = os.getloadavg()[0]
    try:
        result = subprocess.run([shutil.which("claude"), "-p", "Run the command.", "--strict-mcp-config",
                                 "--setting-sources", "", "--settings", str(settings), "--model", "sonnet",
                                 "--tools", "Bash", "--allowedTools", "Bash", "--permission-mode", "dontAsk",
                                 "--output-format", "json"],
                                cwd=work, env=env, capture_output=True, text=True, timeout=120,
                                stdin=subprocess.DEVNULL)
    finally:
        server.shutdown()
        server.server_close()
    text = result.stdout + result.stderr
    return {"claude_version": version, "pad": pad, "load1": round(load, 2), "rc": result.returncode,
            "model_calls": len(calls),
            "hook_seconds_to_next_call": round(calls[1] - calls[0], 2) if len(calls) > 1 else None,
            "hook_runs": len((home / "hook.ran").read_text()) if (home / "hook.ran").exists() else 0,
            "marker_seen": (work / "MARKER").exists(), "size_reason": "KiB limit" in text,
            "guard_reason": "PG rotation" in text,
            **({"text": text[-1500:]} if os.environ.get("PROBE_DEBUG") else {})}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dispatcher", required=True, type=Path)
    ap.add_argument("--label", required=True)
    ap.add_argument("--pad", type=int, default=150_000)
    ap.add_argument("--trials", type=int, default=2)
    ap.add_argument("--out")
    a = ap.parse_args()
    for _ in range(a.trials):
        root = Path(tempfile.mkdtemp(prefix="claude651-", dir=os.environ.get("PROBE_TMP")))
        try:
            rec = dict(label=a.label, **trial(a.dispatcher.resolve(), a.pad, root))
        finally:
            shutil.rmtree(root, ignore_errors=True)
        print(json.dumps(rec), flush=True)
        if a.out:
            with open(a.out, "a") as f:
                f.write(json.dumps(rec) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
