#!/usr/bin/env python3
"""Run ten real Claude launches using the operator's login. Never run in CI."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time


ROOT = Path(__file__).resolve().parents[3]
BIN = ROOT / "plugins/harness-formation/bin"
FORMATION = BIN / "formation"
QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
START_TIMEOUT = 90


def evidence(worker, row, live, screen):
    """Return only fixed labels. A shell echo or a draft alone is not a submission."""
    if live != f"0|{worker}|claude":
        return None
    text = " ".join(screen.split())
    if re.search(r"folder isn['’]t trusted|trust (?:the files in )?this folder|"
                 r"trust the contents of this directory|yes, I trust this", text, re.I):
        return "trust-dialog"
    # The registry has no RUNNING field. Require the live locked pane and its ready relay.
    if row.get("relay_state") != "READY" or not row.get("session_id"):
        return None
    seed = f"Formation bootstrap. Your Formation identity is '{worker}'"
    before, found, after = text.partition(seed)
    if found and re.search(r"[❯›>]\s*$", before) and re.search(
            r"[❯›]|│\s*>|esc to interrupt|⏺", after, re.I):
        return "started"
    return None


def summary(outcomes):
    counts = dict.fromkeys(("started", "trust_dialog", "spawn_exit", "pane_closed",
                            "no_start_evidence", "interrupted"), 0)
    for outcome in outcomes:
        key = "spawn_exit" if outcome.startswith("spawn-exit-") else outcome.replace("-", "_")
        counts[key] += 1
    counts["unattempted"] = 10 - len(outcomes)
    return " ".join(f"{key}={count}/10" for key, count in counts.items())


def probe(directory, cwd):
    mux = shutil.which("tmux")
    socket = directory / "socket"
    state = directory / "state"
    registry = state / "formation/registry.jsonl"
    briefing = directory / "brief.md"
    briefing.write_text("# Local launch probe\nAfter acknowledgement, wait. No edits or other actions.\n")
    # Only the driver needs a tmux client outside a pane. Bind it to the same private server.
    client = directory / "tmux"
    client.write_text('#!/bin/bash\nif [[ "$1" == -S ]]; then [[ "$2" == "$PROBE_SOCKET" ]] || exit 99; shift 2; fi\n'
                      'exec "$PROBE_TMUX" -S "$PROBE_SOCKET" "$@"\n')
    client.chmod(0o700)
    env = dict(HOME=os.environ["HOME"], SHELL="/bin/bash", LANG=os.environ.get("LANG", "C.UTF-8"),
               PATH=f"{BIN}:{os.environ['PATH']}", TMUX_TMPDIR=str(directory),
               PROBE_TMUX=mux, PROBE_SOCKET=str(socket),
               FORMATION_TEST_FIXTURE="1", FORMATION_HOME=str(state),
               FORMATION_RELAY_LOG_DIR=str(directory), FORMATION_BIN=str(FORMATION),
               HARNESS_CROSS_CLI_GUARD=str(ROOT / "plugins/harness-core/bin/harness-cross-cli"))
    driver = dict(env, PATH=f"{directory}:{env['PATH']}",
                  FORMATION_TEST_OPERATOR="1", FORMATION_SELF="probe-owner")
    assert {k for k in env if k.startswith("TMUX")} == {"TMUX_TMPDIR"}
    assert Path(env["TMUX_TMPDIR"]) == socket.parent

    def tmux(*args):
        return subprocess.check_output([mux, "-S", socket, *args], cwd=cwd, env=env,
                                       stderr=subprocess.DEVNULL, timeout=5).decode(errors="replace").strip()

    def lookup(worker):
        if registry.exists():
            for line in registry.read_text().splitlines():
                row = json.loads(line)
                if row["id"] == worker and row["cli"] == "claude" and row["parent_id"] == "probe-owner":
                    return row
        return None

    interrupted = 0

    def stop(signum, _frame):
        nonlocal interrupted
        interrupted = signum

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)

    def launch(worker, placement):
        # Normal approval mode avoids installing the bypass theme in the operator's home.
        process = subprocess.Popen([FORMATION, "spawn", "--cli", "claude", "--sandbox",
                                    placement, briefing, worker], cwd=cwd, env=driver, **QUIET)
        try:
            deadline = time.monotonic() + START_TIMEOUT
            while not interrupted and time.monotonic() < deadline:
                rc = process.poll()
                row = lookup(worker)
                if row:
                    pane = row["pane_id"]
                    try:
                        live = tmux("display-message", "-p", "-t", pane,
                                    "#{pane_dead}|#{@formation_identity_locked}|#{@formation_cli}")
                        screen = tmux("capture-pane", "-p", "-J", "-t", pane)
                    except subprocess.CalledProcessError:
                        return "pane-closed"
                    result = evidence(worker, row, live, screen)
                    if result == "trust-dialog" or (rc == 0 and result == "started"):
                        return result
                if rc:
                    return f"spawn-exit-{rc}"
                time.sleep(0.25)
            return "interrupted" if interrupted else "no-start-evidence"
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            if lookup(worker):
                subprocess.run([FORMATION, "reap", "--force", worker], cwd=cwd, env=driver,
                               check=True, timeout=10, **QUIET)

    outcomes = []
    print(f"probe_socket={socket}", flush=True)
    try:
        owner = tmux("-f", "/dev/null", "new-session", "-dP", "-F", "#{pane_id}", "-c", cwd,
                     "-x", "220", "-y", "80", "/bin/sleep", str(10 * (START_TIMEOUT + 30)))
        driver["TMUX"] = tmux("display-message", "-p", "#{socket_path},#{pid},0")
        for number in range(1, 11):
            if interrupted:
                break
            placement = "--new-window" if number % 2 else "--split"
            worker = f"probe-claude-{number}"
            outcome = launch(worker, placement)
            deadline = time.monotonic() + 5
            while tmux("list-panes", "-a", "-F", "#{pane_id}") != owner and time.monotonic() < deadline:
                time.sleep(0.1)
            if lookup(worker) or tmux("list-panes", "-a", "-F", "#{pane_id}") != owner:
                raise SystemExit("Private worker cleanup failed")
            outcomes.append(outcome)
            print(f"{number}/10 {placement} {outcome}", flush=True)
    finally:
        subprocess.run([mux, "-S", socket, "kill-server"], env=env, timeout=5, **QUIET)
        print(summary(outcomes), flush=True)
    return 128 + interrupted if interrupted else int(outcomes.count("started") != 10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""Allow up to {START_TIMEOUT} seconds per spawn, including the 30-second prompt wait.
Real Claude writes ~/.claude.json and transcripts and runs the operator's global hooks.
Login shell startup files may change PATH for commands inside the worker.
After SIGKILL, use only the printed probe_socket from /tmp/formation-claude.*/socket
and stop that private server with tmux -S "$probe_socket" kill-server.""")
    parser.add_argument("--cwd", type=Path, default=ROOT,
                        help="Directory already trusted in Claude Code (default: this worktree root).")
    args = parser.parse_args()
    if not args.cwd.is_dir() or not all(shutil.which(tool) for tool in ("tmux", "jq", "claude")):
        parser.error("a trusted directory and tmux, jq and claude on PATH are required")
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="formation-claude.") as tmp:
        raise SystemExit(probe(Path(tmp), args.cwd.resolve()))
