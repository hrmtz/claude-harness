#!/bin/bash
# File-level baseline from origin/dev at 8175d60. Remove entries as files migrate.
set -eu
cd "$(dirname "$0")/.."
python3 -I - <<'PY'
import os
from pathlib import Path
import re
import subprocess
import sys

allowed = set(Path("scripts/portable_idioms.allowlist").read_text().splitlines())
helpers = {f"plugins/harness-{name}/lib/portable.sh" for name in ("core", "formation", "rails")}
raw = re.compile(r"""(?<![\w.-])(?:
    (?:flock|setsid|inotifywait)(?=\s|$)
  | sha256sum(?=\s|[|;&)<>]|$)
  | g?timeout(?=\s+[-+0-9.$"']|\s*[|;&<>]|$)
  | readlink\s+-[enqsvz]*f
  | stat\s+-(?:[Lf]*c|-format\b)
  | date\s+(?:-u\s+)?-(?:u?d|-date\b)
  | sed\s+(?:-[Enr]+\s+)*-(?:[Enr]*i|-in-place\b)
  | xargs\s+[^|;&\n]*?(?<!\S)-(?:[a-zA-Z0-9]*r|-no-run-if-empty\b)
  | find\s+[^|;&\n]*?(?<!\S)-printf\b
)""", re.VERBOSE)

files = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others",
                                 "--exclude-standard", "--", "*.sh"])
failed = False
for name in os.fsdecode(files).split("\0"):
    if not name or name in helpers or name in allowed or name == "scripts/check_portable_idioms.sh":
        continue
    path = Path(name)
    if path.is_symlink() or not path.exists():
        continue
    for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
        if not line.lstrip().startswith("#") and raw.search(line):
            print(f"{name}:{number}: use the portable helpers", file=sys.stderr)
            failed = True
            break
sys.exit(failed)
PY
