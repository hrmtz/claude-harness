#!/bin/bash
# Probe the container's grep/sed/jq/echo behaviour that the port must mirror.
# Prints one line per probe; run inside the container.
grep --version | head -1
sed --version | head -1
jq --version
perl -e 'print "perl $^V\n"'
python3 --version
bash --version | head -1

# 1. How GNU grep -E reads "\n" (the bare-set rule uses ($|;|\n)).
for s in 'set' 'setn' 'set;' 'set n' 'x'; do
    echo "$s" | grep -qE 'set[[:space:]]*($|;|\n)' 2>/dev/null
    echo "backslash-n [$s] rc=$?"
done

# 2. Which code points grep's [[:space:]] / [[:blank:]] accept in this locale.
python3 - <<'PY'
import subprocess
cands = [0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x85, 0xa0,
         0x1680, 0x180e] + list(range(0x2000, 0x200c)) + [0x2028, 0x2029, 0x202f,
         0x205f, 0x3000, 0xfeff]
for cls in ("space", "blank"):
    hit = []
    for cp in cands:
        if cp == 0x0a:
            continue
        r = subprocess.run(["grep", "-qE", f"^a[[:{cls}:]]b$"],
                           input=("a" + chr(cp) + "b\n").encode())
        if r.returncode == 0:
            hit.append(f"{cp:04x}")
    print(cls, " ".join(hit))
PY

# 3. jq on a lone surrogate escape and on two concatenated objects.
printf '%s' '{"a":"\ud800"}' | jq -e -s 'length == 1 and (.[0] | type == "object")' >/dev/null 2>&1
echo "lone-surrogate rc=$?"
printf '%s' '{"a":1}{"b":2}' | jq -e -s 'length == 1 and (.[0] | type == "object")' >/dev/null 2>&1
echo "two-objects rc=$?"
printf '%s' '{"tool_input":{"command":"a\u0000b"}}' | jq -r '.tool_input.command' | od -c | head -2
