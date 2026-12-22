#!/usr/bin/env python3
"""Process IDs, wall time and memory of today's guard against harness-check,
run alternately in the same period inside the (privileged) container.

Per call:
  pids     process IDs the call allocates: the call runs as the child of PID 1
           in a fresh PID namespace (unshare --pid --fork --mount-proc); the
           namespace's last PID from /proc/loadavg minus that PID 1
  mem_kib  cgroup v2 memory.peak of a cgroup holding only the call: the peak
           of the summed memory of every process of the call (page cache it
           faults in included), minus the same wrapper running `true`
  wall_ms  wall time of the bare call (no wrapper), as the CLI waits for it
Parallel wait: N copies started at once, time until the last exits.

usage: measure.py --cases cases.jsonl --repo /repo --bin harness-check --out measure.json [--rounds 30]
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_diff import BASE_ENV, payload_bytes  # noqa: E402

CG = "/sys/fs/cgroup"


def setup_cgroups():
    os.makedirs(f"{CG}/harness-init", exist_ok=True)
    for pid in open(f"{CG}/cgroup.procs").read().split():
        try:
            with open(f"{CG}/harness-init/cgroup.procs", "w") as f:
                f.write(pid)
        except OSError:
            pass  # kernel threads or already gone
    with open(f"{CG}/cgroup.subtree_control", "w") as f:
        f.write("+memory +pids")


def wrapped(argv, case, data, n):
    """Run argv in its own cgroup and PID namespace; return (pids, peak bytes)."""
    cg = f"{CG}/call-{os.getpid()}-{n}"
    os.makedirs(cg)
    inp = f"/work/m_in_{n}"
    with open(inp, "wb") as f:
        f.write(data)
    script = 'exec 3>&1; "$@" <"$IN" >/dev/null 2>&1; read -r _ _ _ _ last </proc/loadavg; echo "$last" >&3'

    def enter():
        with open(f"{cg}/cgroup.procs", "w") as f:
            f.write(str(os.getpid()))

    env = dict(BASE_ENV, **case["env"], IN=inp)
    cwd = case["cwd"] if os.path.isdir(case["cwd"]) else "/work"
    out = subprocess.run(["unshare", "--pid", "--fork", "--mount-proc", "/bin/bash", "-c", script, "_", *argv],
                         preexec_fn=enter, env=env, cwd=cwd, capture_output=True, timeout=60)
    peak = int(open(f"{cg}/memory.peak").read())
    os.rmdir(cg)
    os.unlink(inp)
    return int(out.stdout.decode().strip()) - 1, peak


def bare(argv, case, data):
    env = dict(BASE_ENV, **case["env"])
    cwd = case["cwd"] if os.path.isdir(case["cwd"]) else "/work"
    start = time.perf_counter()
    subprocess.run(argv, input=data, capture_output=True, env=env, cwd=cwd, timeout=60)
    return (time.perf_counter() - start) * 1000


def parallel(argv, case, data, copies):
    env = dict(BASE_ENV, **case["env"])
    start = time.perf_counter()
    procs = [subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              env=env, cwd=case["cwd"]) for _ in range(copies)]
    for p in procs:
        p.stdin.write(data)
        p.stdin.close()
    for p in procs:
        p.wait()
    return (time.perf_counter() - start) * 1000


def stats(xs):
    xs = sorted(xs)
    return {"n": len(xs), "median": round(statistics.median(xs), 2), "p10": round(xs[len(xs) // 10], 2),
            "p90": round(xs[int(len(xs) * 0.9)], 2), "min": round(xs[0], 2), "max": round(xs[-1], 2)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--bin", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--rounds", type=int, default=30)
    args = ap.parse_args()
    setup_cgroups()
    variants = {"old": ["/bin/bash", os.path.join(args.repo, "plugins/harness-core/hooks/bash_command_guard.sh")],
                "new": [args.bin, "bash-guard"]}
    # Cost of a call on a working machine: cases with stand-in tools are left out.
    cases = [c for c in map(json.loads, open(args.cases)) if not c.get("stubs")]
    fx = "/work/fx"

    def mk(cmd):
        return {"env": {}, "cwd": "/work/wd", "payload": json.dumps(
            {"session_id": "s", "cwd": "/work/wd", "hook_event_name": "PreToolUse", "tool_name": "Bash",
             "tool_input": {"command": cmd}})}
    samples = {
        "baseline_allow": mk("git status --short && git log --oneline -3"),
        "denied_credential_read": mk("cat /work/wd/.env"),
        "heredoc": mk("cat <<'EOF' > /tmp/notes.md\nline one\nline two\nEOF"),
        "command_8kib": mk("echo " + "a" * 8187),
        "sops_exec_env": mk(f"sops exec-env {fx}/flat.enc.yaml './scripts/check.sh'"),
        "body_file": mk(f"gh pr create --title t --body-file {fx}/body_clean.md"),
    }
    baseline = {}
    n = 0
    for name, case in samples.items():
        data = payload_bytes(case)
        _, base_mem = wrapped(["true"], case, data, n)
        baseline[name] = base_mem
    result = {"samples": {}, "all_cases": {}, "parallel": {}, "wrapper_baseline_kib": {k: v // 1024 for k, v in baseline.items()}}
    for name, case in samples.items():
        data = payload_bytes(case)
        rec = {v: {"pids": [], "mem_kib": [], "wall_ms": []} for v in variants}
        for r in range(args.rounds):
            for v in (["old", "new"] if r % 2 == 0 else ["new", "old"]):
                n += 1
                pids, peak = wrapped(variants[v], case, data, n)
                rec[v]["pids"].append(pids)
                rec[v]["mem_kib"].append((peak - baseline[name]) / 1024)
                rec[v]["wall_ms"].append(bare(variants[v], case, data))
        result["samples"][name] = {v: {k: stats(x) for k, x in rec[v].items()} for v in variants}
        print(name, {v: (result["samples"][name][v]["wall_ms"]["median"], result["samples"][name][v]["pids"]["median"],
                         result["samples"][name][v]["mem_kib"]["median"]) for v in variants}, flush=True)
    for copies in (4, 8, 19):
        case = samples["baseline_allow"]
        data = payload_bytes(case)
        rec = {v: [] for v in variants}
        for r in range(10):
            for v in (["old", "new"] if r % 2 == 0 else ["new", "old"]):
                rec[v].append(parallel(variants[v], case, data, copies))
        result["parallel"][f"{copies}_at_once"] = {v: stats(x) for v, x in rec.items()}
    # Every gate input once per variant, alternating: distribution of PIDs and memory.
    rec = {v: {"pids": [], "mem_kib": []} for v in variants}
    base_case = samples["baseline_allow"]
    for i, case in enumerate(cases):
        data = payload_bytes(case)
        for v in (["old", "new"] if i % 2 == 0 else ["new", "old"]):
            n += 1
            pids, peak = wrapped(variants[v], case, data, n)
            rec[v]["pids"].append(pids)
            rec[v]["mem_kib"].append((peak - baseline["baseline_allow"]) / 1024)
        if i % 250 == 0:
            print(f"all {i}/{len(cases)}", flush=True)
    result["all_cases"] = {v: {k: stats(x) for k, x in rec[v].items()} for v in variants}
    result["all_cases"]["n"] = len(cases)
    with open(args.out, "w") as f:
        json.dump(result, f, indent=1)


if __name__ == "__main__":
    main()
