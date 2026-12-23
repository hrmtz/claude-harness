#!/usr/bin/env python3
"""Real Codex before/after for the #651 size gate.

One `codex exec` per trial against the loopback fixture model of
experiments/compact-knobs-415 (no login, key or real config is read), in an
isolated HOME/CODEX_HOME. A local marketplace plugin registers the real
subaruedit guard exactly as plugins/harness-core/hooks/hooks.json does: through
`~/.local/bin/harness-hook` (isolated HOME), which links to the dispatcher under
test, with the registered 5 s timeout. The model asks once for
`touch MARKER && <a command the guard denies, padded>`; the padding makes the
guard slow (#640: subaruedit with a long argument, pg_rotation with a long psql
word). The tool ran iff MARKER exists.

    --dispatcher PATH   bin/harness-hook (after) or a copy of the old one placed
                        in the same bin directory (before)
    --pad N             padding bytes (default 800000); 0 is the small control

Usage: codex_size_probe.py --dispatcher PATH --label before|after [--pad N] [--trials 2] [--out f]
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
CORE = HERE.parents[1] / "plugins" / "harness-core"


GUARDS = {  # guard script -> command template; {pad} is the padding (#640 inputs)
    "subaruedit_hex_codec_guard.py": "touch MARKER && python3 scripts/epifan_roundtrip.py encrypt --in {pad}",
    # The guard reads the first command; MARKER follows it (psql fails without a server).
    "pg_rotation_propagation_guard.sh": "psql {pad} -c \"ALTER ROLE app PASSWORD 'x'\"; touch MARKER",
}


def market(root: Path, guard: str) -> Path:
    core_hooks = json.loads((CORE / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
    command = next(hook["command"] for block in core_hooks for hook in block["hooks"]
                   if guard in hook["command"])
    plug = root / "market" / "plugins" / "probe"
    (plug / ".codex-plugin").mkdir(parents=True)
    (plug / "hooks").mkdir()
    (root / "market" / ".agents" / "plugins").mkdir(parents=True)
    (plug / ".codex-plugin" / "plugin.json").write_text(json.dumps({
        "name": "probe", "version": "0.0.1", "description": "probe 651",
        "interface": {"displayName": "Probe", "capabilities": ["Hooks"]}}))
    (plug / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
        {"hooks": [{"type": "command", "timeout": 5, "command": command}]}]}}))
    (root / "market" / ".agents" / "plugins" / "marketplace.json").write_text(json.dumps({
        "name": "probe-market", "interface": {"displayName": "Probe"},
        "plugins": [{"name": "probe", "source": {"source": "local", "path": "./plugins/probe"},
                     "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                     "category": "Security"}]}))
    return root / "market"


def trial(dispatcher: Path, pad: int, root: Path, guard: str) -> dict:
    home, work = root / "home", root / "work"
    (home / ".codex").mkdir(parents=True)
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".local" / "bin" / "harness-hook").symlink_to(dispatcher)
    work.mkdir()
    command = GUARDS[guard].format(pad="a" * max(pad, 1))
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
                            arguments=json.dumps(dict(cmd=command, shell="/bin/bash", login=False)))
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
                   ALL_PROXY=url, NO_PROXY="127.0.0.1,localhost", LOCAL_FIXTURE="unused")
        setup = [subprocess.run([CODEX_BIN, *args], env=env, cwd=work, capture_output=True, timeout=60).returncode
                 for args in (["plugin", "marketplace", "add", str(market(root, guard))],
                              ["plugin", "add", "probe@probe-market"])]
        subprocess.run(["git", "init", "-q", "-b", "probe"], cwd=work, env=env, check=True)
        version = subprocess.run([CODEX_BIN, "--version"], env=env, cwd=work, capture_output=True,
                                 text=True).stdout.strip()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        load = os.getloadavg()[0]
        try:
            with subprocess.Popen([CODEX_BIN, "--no-daemon", "exec", "--json", "--no-subagents",
                                   "--sandbox", "workspace-write", "--skip-git-repo-check",
                                   "--dangerously-bypass-hook-trust", "-m", "gpt-5.4-mini", "Run it."],
                                  cwd=work, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
                try:
                    out, err = proc.communicate(timeout=120)
                except BaseException:
                    os.killpg(proc.pid, signal.SIGKILL)
                    raise
        finally:
            server.shutdown()
    text = out + err
    return {"codex_version": version, "guard": guard, "pad": pad, "load1": round(load, 2), "setup_rc": setup, "rc": proc.returncode,
            "model_calls": len(calls), "hook_seconds_to_next_call": round(calls[1] - calls[0], 2) if len(calls) > 1 else None,
            "marker_seen": (work / "MARKER").exists(),
            "blocked_text": "blocked by PreToolUse hook" in text,
            "size_reason": "KiB limit" in text,
            "guard_reason": ("subaruEdit" if guard.startswith("subaru") else "PG rotation") in text,
            **({"hook_lines": [line[:240] for line in text.splitlines()
                               if "hook" in line.lower() and "bypass-hook-trust" not in line]}
               if os.environ.get("PROBE_DEBUG") else {})}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dispatcher", required=True, type=Path)
    ap.add_argument("--label", required=True)
    ap.add_argument("--pad", type=int, default=800_000)
    ap.add_argument("--guard", choices=sorted(GUARDS), default="subaruedit_hex_codec_guard.py")
    ap.add_argument("--trials", type=int, default=2)
    ap.add_argument("--out")
    a = ap.parse_args()
    for _ in range(a.trials):
        root = Path(tempfile.mkdtemp(prefix="codex651-", dir=os.environ.get("PROBE_TMP")))
        try:
            rec = dict(label=a.label, **trial(a.dispatcher.resolve(), a.pad, root, a.guard))
        finally:
            shutil.rmtree(root, ignore_errors=True)
        print(json.dumps(rec), flush=True)
        if a.out:
            with open(a.out, "a") as f:
                f.write(json.dumps(rec) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
