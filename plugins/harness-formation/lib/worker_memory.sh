#!/bin/bash
# Only the worker command and its descendants belong in the scope (#344).
set -euo pipefail
[[ ${1:-} =~ ^[1-9][0-9]{0,8}$ && $# -ge 2 ]] || exit 2
mib="$1"
shift
if [[ "$OSTYPE" == darwin* ]]; then
  lib="$(cd "$(dirname "$0")" && pwd -P)"
  # shellcheck source=/dev/null
  source "$lib/darwin_tools.sh"
  exec python3 -I "$lib/darwin_process.py" supervise "$mib" "$@"
fi
if [[ "$1" == --scoped ]]; then
  shift
  # A user manager can accept MemoryMax even with no delegated controller.
  path="$(sed -n 's/^0:://p' /proc/self/cgroup)"
  file="/sys/fs/cgroup$path/memory.max"
  if [[ "$path" == /* && -r "$file" ]] && read -r max <"$file" &&
     [[ "$max" =~ ^[0-9]+$ ]] && (( max > 0 && max <= mib * 1024 * 1024 )); then
    exec "$@"
  fi
elif [[ -r /sys/fs/cgroup/cgroup.controllers ]] && command -v systemd-run >/dev/null; then
  scope=(systemd-run --user --scope --quiet --expand-environment=no -p "MemoryMax=${mib}M" --)
  # Probe with a no-op. Retrying a worker after a nonzero exit would run it twice.
  if timeout -k 1s 3s "${scope[@]}" /bin/true >/dev/null 2>&1; then
    exec "${scope[@]}" /bin/bash "$0" "$mib" --scoped "$@"
  fi
fi

# Per-process fallback. Never relax an inherited soft or hard limit.
kib=$((mib * 1024))
soft="$(ulimit -Sv)"
if [[ "$soft" =~ ^[0-9]+$ ]] && (( soft < kib )); then kib="$soft"; fi
ulimit -v "$kib"
[[ "$(ulimit -Sv)" == "$kib" && "$(ulimit -Hv)" == "$kib" ]] || {
  echo "formation: could not enforce worker address space limit" >&2
  exit 70
}
echo "formation: using per-process RLIMIT_AS=$kib KiB (no usable user memory scope)" >&2
exec "$@"
