#!/usr/bin/env python3
"""Offline boundary test for the installed Linux Claude Code binary. No host home or network."""

import os
import shutil
import subprocess

# Run the recorder and CLI inside the same disposable network namespace.
RECORDER = r"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json, os, subprocess, threading

class Recorder(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        for msg in data.get("messages", []):
            for part in msg.get("content", []):
                if isinstance(part, dict) and "> BEGINTEST" in part.get("text", ""):
                    self.server.body = part["text"]
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"type":"error","error":{"type":"invalid_request_error","message":"test"}}')

with HTTPServer(("127.0.0.1", 0), Recorder) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{server.server_port}"
    os.environ["ANTHROPIC_API_KEY"] = "offline-placeholder"
    os.environ["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    subprocess.run(["/claude", "-p", "--no-session-persistence", "--system-prompt-snapshot", "off",
                    "--setting-sources", "", "--strict-mcp-config", "--tools", "",
                    "--model", "claude-opus-5-5", "sample"],
                   capture_output=True, timeout=15)
    if not hasattr(server, "body"):
        raise SystemExit("Claude did not include the synthetic index")
    body, warning, _ = server.body.partition("WARNING: MEMORY.md")
    print(int("\n> ENDTEST" in body), int(bool(warning)))
"""


def probe(sample, expected):
    with os.fdopen(os.memfd_create("synthetic"), "wb+") as f:
        f.write(sample.encode())
        f.seek(0)
        cmd = [
            "bwrap", "--unshare-all", "--die-with-parent", "--clearenv",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/bin", "/bin",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home",
            "--dir", "/task", "--chdir", "/task", "--setenv", "HOME", "/home/probe",
            "--setenv", "LANG", "C.UTF-8", "--setenv", "PATH", "/usr/bin:/bin",
            "--ro-bind", shutil.which("claude"), "/claude", "--ro-bind-data", str(f.fileno()),
            "/home/probe/.claude/projects/-task/memory/MEMORY.md",
            "--", "/usr/bin/python3", "-",
        ]
        result = subprocess.check_output(cmd, input=RECORDER, pass_fds=(f.fileno(),), timeout=20, text=True)
    print(len(sample.encode()), len(sample.encode("utf-16-le")) // 2, len(sample.splitlines()), result.strip())
    assert result.strip() == expected


if __name__ == "__main__":
    print("raw_UTF8_bytes raw_UTF16_units raw_lines end_present warning")
    for extra, expected in [(0, "1 0"), (1, "0 1")]:
        for char in ("a", "界", "🚋"):
            n = 24_982 if char != "🚋" else 12_491
            probe("BEGINTEST\n" + char * n + "x" * extra + "\nENDTEST", expected)
        probe("BEGINTEST\r\n" + "界" * (24_980 + extra) + "\r\nENDTEST", expected)
        probe("BEGINTEST\n" + "界\n" * (198 + extra) + "ENDTEST\n", expected)
    probe("\nBEGINTEST\n" + "界" * 24_982 + "\nENDTEST\n", "1 0")
