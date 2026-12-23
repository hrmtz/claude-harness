#!/bin/bash
# timeit.sh GUARD 'command' N -> median wall ms of N runs (after 1 warmup)
G=$1; C=$2; N=${3:-11}
W=$(mktemp -d) || exit 1
mkdir "$W/home" || exit 1
python3 -c 'import json,sys; print(json.dumps({"tool_name":"Bash","tool_input":{"command":sys.argv[1]},"hook_event_name":"PreToolUse","cwd":"/"}))' "$C" > "$W/p"
python3 - "$G" "$W" "$N" <<'EOF'
import subprocess, sys, time, os, statistics
g, w, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
env = dict(os.environ, HOME=w + "/home")
ts = []
for i in range(n + 1):
    t = time.perf_counter()
    subprocess.run(["bash", g], stdin=open(w + "/p"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    if i:
        ts.append((time.perf_counter() - t) * 1000)
print(f"median_ms={statistics.median(ts):.1f}")
EOF
rm -rf "$W"
