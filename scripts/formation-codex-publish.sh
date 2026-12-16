#!/usr/bin/env bash
set -euo pipefail

# Publish workers need write access to .git and network access for push.
# Formation refuses a conflicting --sandbox request before launch (#370).
exec formation spawn --cli codex --bypass-sandbox "$@"
