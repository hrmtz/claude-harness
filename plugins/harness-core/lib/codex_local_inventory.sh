#!/bin/bash
# One deadline covers discovery and every configured marketplace in this pass.
set -euo pipefail

seconds="${CODEX_CACHE_SAFE_TIMEOUT_SECONDS-30}"
[[ "$seconds" =~ ^[1-9][0-9]{0,3}$ && "$seconds" -le 3600 ]] || exit 64
timeout_bin="$(command -v timeout || command -v gtimeout)"
exec "$timeout_bin" -k 2s "${seconds}s" python3 -I - "$1" <<'PY'
import json
import signal
import subprocess
import sys
import tempfile

# Keep waiting for a TERM-resistant child until timeout kills the entire group.
signal.signal(signal.SIGTERM, lambda *_: None)

def query(*args):
    # A detached helper inheriting stdout must not keep a pipe open.
    with tempfile.TemporaryFile() as output:
        subprocess.run([sys.argv[1], "plugin", *args], check=True,
                       stdin=subprocess.DEVNULL, stdout=output)
        output.seek(0)
        return json.load(output)

markets = query("marketplace", "list", "--json")["marketplaces"]
if not isinstance(markets, list):
    raise ValueError("invalid marketplace list")
installed = []
seen = set()
for market in markets:
    name = market["name"]
    if not isinstance(name, str) or not name.strip() or name.startswith("-"):
        raise ValueError("invalid marketplace name")
    if name in seen or name in ("openai-curated", "openai-curated-remote"):
        continue
    seen.add(name)
    # An unscoped list waits for the remote catalog even for local plugins.
    rows = query("list", "--json", "--marketplace", name)["installed"]
    local = market.get("marketplaceSource", {}).get("sourceType") == "local"
    if not isinstance(rows, list) or any(
        row["marketplaceName"] != name
        or (local and row["marketplaceSource"]["sourceType"] != "local")
        or type(row["installed"]) is not bool
        or type(row["enabled"]) is not bool for row in rows
    ):
        raise ValueError("invalid scoped inventory")
    installed.extend(rows)
json.dump({"installed": installed}, sys.stdout)
PY
