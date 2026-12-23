#!/bin/bash
# timeit.sh GUARD 'command' N -> median wall ms of N runs (after 1 warmup)
G=$1; C=$2; N=${3:-11}
W=$(mktemp -d) || exit 1
mkdir "$W/home" || exit 1
python3 -c 'import json,sys; print(json.dumps({"tool_name":"Bash","tool_input":{"command":sys.argv[1]},"hook_event_name":"PreToolUse","cwd":"/"}))' "$C" > "$W/p"
python3 - "$G" "$W" "$N" <<'EOF' || { rm -rf "$W"; exit 1; }
import subprocess, sys, time, os, statistics
g, w, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
env = dict(os.environ, HOME=w + "/home")
ts = []
for i in range(n + 1):
    t = time.perf_counter()
    p = subprocess.run(["bash", g], stdin=open(w + "/p"), capture_output=True, env=env)
    if p.returncode != 0 or p.stdout:  # time only runs that allowed the command
        sys.exit(f"run {i} did not allow (exit {p.returncode})")
    if i:
        ts.append((time.perf_counter() - t) * 1000)
print(f"median_ms={statistics.median(ts):.1f}")
EOF
rm -rf "$W"
