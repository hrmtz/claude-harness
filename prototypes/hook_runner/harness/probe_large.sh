#!/bin/bash
# Large-but-legal commands (container only): wall time and answer of old guard
# vs harness-check, for sizes up to just under the 4 MiB input limit.
guard=/repo/plugins/harness-core/hooks/bash_command_guard.sh
mkdir -p /work/home /work/wd
cd /work/wd
for kib in 64 256 1024 2048 3900; do
    for shape in line heredoc lines; do
        python3 - "$kib" "$shape" >/work/large.json <<'PY'
import json, sys
kib, shape = int(sys.argv[1]), sys.argv[2]
n = kib * 1024
if shape == "line":
    cmd = "echo " + "a" * n
elif shape == "heredoc":
    cmd = "cat <<'EOF' > /tmp/big.txt\n" + ("lorem ipsum dolor sit amet\n" * (n // 27)) + "EOF"
else:
    cmd = "\n".join("echo line %d" % i for i in range(n // 12))
print(json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}}))
PY
        for side in old new; do
            start=$(date +%s%N)
            if [ $side = old ]; then
                HOME=/work/home bash "$guard" </work/large.json >/work/o 2>/work/e; rc=$?
            else
                HOME=/work/home /work/bin/harness-check bash-guard </work/large.json >/work/o 2>/work/e; rc=$?
            fi
            end=$(date +%s%N)
            printf '%5s KiB %-8s %s rc=%s %6s ms out=%s err=%s\n' "$kib" "$shape" "$side" "$rc" \
                $(((end - start) / 1000000)) "$(head -c 40 /work/o | tr '\n' ' ')" "$(tail -c 90 /work/e | tr '\n' ' ')"
        done
    done
done
