#!/bin/bash
# Kimi needs the full TOML parser even when an older python3 shadows it.
IFS=: read -r -a dirs <<< "$PATH"
for dir in "${dirs[@]}"; do
    [[ $dir == /* ]] || continue
    for python in "$dir/python3" "$dir"/python3.[1-9][0-9]; do
        [[ -f "$python" && -x "$python" ]] || continue
        if "$python" -I -S -c 'import tomllib' >/dev/null 2>&1; then
            exec "$python" -E -S -B "$@"
        fi
    done
done
echo "error: Kimi hooks require Python 3.11+ with tomllib on PATH." >&2
exit 2
