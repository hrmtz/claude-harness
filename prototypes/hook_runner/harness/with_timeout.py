#!/usr/bin/env python3
"""with_timeout.py SECONDS CMD...: run CMD, exit 124 if it outlives SECONDS
(a portable stand-in for GNU timeout in the capture stage)."""
import subprocess
import sys

try:
    sys.exit(subprocess.run(sys.argv[2:], timeout=float(sys.argv[1])).returncode)
except subprocess.TimeoutExpired:
    sys.exit(124)
