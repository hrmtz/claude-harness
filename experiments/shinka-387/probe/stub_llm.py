"""Zero-cost OpenAI-compatible stub for wiring probes. Returns a fixed full rewrite."""
import json, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer

REPLY = """<NAME>
cubic_taylor
</NAME>
<DESCRIPTION>
Stub mutation: third-order Taylor term.
</DESCRIPTION>
<CODE>
```python
# EVOLVE-BLOCK-START
def approximate(x: float) -> float:
    return x - x * x * x / 6.0


# EVOLVE-BLOCK-END
```
</CODE>
"""
CALLS = 0


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        global CALLS
        CALLS += 1
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = json.dumps({
            "id": f"stub-{CALLS}", "object": "chat.completion", "created": int(time.time()),
            "model": "stub",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": REPLY}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        sys.stderr.write(f"stub call {CALLS} {self.path}\n")

    def do_GET(self):  # /v1/models probes
        body = json.dumps({"object": "list", "data": [{"id": "stub", "object": "model"}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)


if len(sys.argv) > 2:  # optional canned reply file
    REPLY = open(sys.argv[2]).read()
HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
