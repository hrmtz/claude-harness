#!/usr/bin/env python3
"""Start-up time and peak RSS of the tiny guards, run alternately.

usage: bench_tiny.py ROUNDS BINARY...
Each round runs every binary once on an allowed and once on a denied input.
Peak RSS comes from wait4's rusage (bytes on macOS, KiB on Linux).
"""
import json
import os
import statistics
import subprocess
import sys
import time

ALLOW = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status --short"}}).encode()
DENY = json.dumps({"tool_name": "Bash", "tool_input": {"command": "printenv HOME"}}).encode()
KIB = 1 if sys.platform != "darwin" else 1024


def run_wait4(binary, payload):
    read_fd, write_fd = os.pipe()
    out_r, out_w = os.pipe()
    start = time.perf_counter()
    # posix_spawn (vfork) so the child's peak RSS is not the forked parent's.
    pid = os.posix_spawn(binary, [binary], os.environ, file_actions=[
        (os.POSIX_SPAWN_DUP2, read_fd, 0), (os.POSIX_SPAWN_DUP2, out_w, 1),
        (os.POSIX_SPAWN_CLOSE, write_fd), (os.POSIX_SPAWN_CLOSE, out_r)])
    os.close(read_fd)
    os.close(out_w)
    os.write(write_fd, payload)
    os.close(write_fd)
    out = b""
    while chunk := os.read(out_r, 65536):
        out += chunk
    os.close(out_r)
    _, status, usage = os.wait4(pid, 0)
    wall = time.perf_counter() - start
    return wall, usage.ru_maxrss // KIB, out


def main():
    rounds = int(sys.argv[1])
    binaries = sys.argv[2:]
    walls = {b: [] for b in binaries}
    rss = {b: [] for b in binaries}
    for _ in range(rounds):
        for binary in binaries:
            for payload in (ALLOW, DENY):
                wall, kib, out = run_wait4(binary, payload)
                assert (b"deny" in out) == (payload is DENY), (binary, out)
                walls[binary].append(wall * 1000)
                rss[binary].append(kib)
    print("binary\tsize_bytes\tmedian_ms\tp90_ms\tpeak_rss_kib_median")
    for binary in binaries:
        w = sorted(walls[binary])
        print(f"{os.path.basename(binary)}\t{os.path.getsize(binary)}\t"
              f"{statistics.median(w):.2f}\t{w[int(len(w) * 0.9)]:.2f}\t"
              f"{int(statistics.median(rss[binary]))}")


if __name__ == "__main__":
    main()
