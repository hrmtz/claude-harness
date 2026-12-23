"""Stop the real spawner at a deterministic point before tmux releases its pane."""

import json
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time


FORMATION = Path(__file__).resolve().parents[1] / "bin/formation"
TMUX = shutil.which("tmux")


def until(check, seconds=5):
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def exercise(home):
    socket = home / "socket"
    registry = home / "state/formation/registry.jsonl"
    brief = home / "brief.md"
    brief.write_text("# Offline worker\n")
    env = dict(HOME=str(home), SHELL="/bin/bash", PATH=f"{home}:/usr/bin:/bin:/usr/sbin:/sbin",
               FORMATION_SELF="owner", FORMATION_HOME=str(home / "state"),
               FORMATION_TEST_FIXTURE="1", FORMATION_TEST_OPERATOR="1",
               FORMATION_RELAY_LOG_DIR=str(home), TMUX_TMPDIR=str(home), FIXTURE_TMUX=TMUX)
    assert {k for k in env if k.startswith("TMUX")} == {"TMUX_TMPDIR"}
    assert Path(env["TMUX_TMPDIR"]) == socket.parent

    def mux(*args):
        return subprocess.check_output([TMUX, "-S", socket, *args], env=env, text=True).strip()

    def panes():
        return mux("list-panes", "-a", "-F", "#{pane_id}").splitlines()

    def rows():
        return [json.loads(line) for line in registry.read_text().splitlines()]

    # Pause setup in the spawner or delay the real wait-for client's reply in the pane.
    (home / "tmux").write_text(r"""#!/bin/bash
if [[ "$1" == -S ]]; then [[ "$2" == "$HOME/socket" ]] || exit 99; shift 2; fi
if [[ "$1" == wait-for && "$2" != -S ]]; then
  echo "$$" > "$HOME/client"
fi
if [[ "$1" == wait-for && "$2" != -S && -e "$HOME/slow" ]]; then
  "$FIXTURE_TMUX" -S "$HOME/socket" "$@" || exit 1
  touch "$HOME/woken"
  # Keep the successful reply from reaching the pane until after the spawner exits.
  for i in {1..750}; do
    [[ -e "$HOME/slow" ]] || exit 0
    sleep 0.02
  done
  exit 1
fi
case "$PAUSE:$1:$2:$5" in
  create:new-window:*) "$FIXTURE_TMUX" -S "$HOME/socket" "$@" >/dev/null || exit 1 ;;
  client-*:wait-for:-S:*)
    for i in {1..500}; do [[ -s "$HOME/client" ]] && break; sleep 0.02; done
    client="$(<"$HOME/client")"
    kill -STOP "$client" || exit 1
    if [[ "$PAUSE" == client-after ]]; then
      "$FIXTURE_TMUX" -S "$HOME/socket" "$@" || exit 1
    fi
    kill -KILL "$client" || exit 1 ;;
  release:wait-for:-S:*|setup:set-option:-p:@harness_chassis) ;;
  *) exec "$FIXTURE_TMUX" -S "$HOME/socket" "$@" ;;
esac
touch "$HOME/paused"
for i in {1..500}; do
  [[ -e "$HOME/resume" ]] && exit "$PAUSE_RC"
  sleep 0.02
done
exit 1
""")
    (home / "grok").write_text('#!/bin/bash\ntouch "$HOME/started"\nexec sleep 90\n')
    for tool in ("grok", "tmux"):
        (home / tool).chmod(0o700)
    owner = mux("-f", "/dev/null", "new-session", "-dP", "-F", "#{pane_id}", "sleep 120")
    env["TMUX"] = mux("display-message", "-p", "#{socket_path},#{pid},0")
    command = [FORMATION, "spawn", "--cli", "grok", brief, "probe"]
    paused, resume = home / "paused", home / "resume"
    try:
        mux("set-option", "-g", "remain-on-exit", "on")
        mux("set-environment", "-g", "FORMATION_HOME", str(home / "stale"))
        cases = [(sig, phase) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGKILL)
                 for phase in ("release", "replacement")]
        cases.extend([(signal.SIGKILL, "create"), (signal.SIGKILL, "setup"), (None, "setup")])
        passed = 0
        for sig, phase in cases:
            paused.unlink(missing_ok=True)
            resume.unlink(missing_ok=True)
            pause = "release" if phase == "replacement" else phase
            fault = dict(env, PAUSE=pause, PAUSE_RC="0" if sig else "22")
            with subprocess.Popen(command, env=fault) as process:
                try:
                    assert until(paused.exists, 10), f"never reached {pause}"
                    [pane] = [p for p in panes() if p != owner]
                    expected = []
                    if pause != "release":
                        assert not rows()
                    else:
                        [row] = rows()
                        assert row["pane_id"] == pane and row["relay_state"] == "STARTING"
                        if phase == "replacement":
                            replacement = dict(row, pane_id=owner, session_id="replacement")
                            registry.write_text(json.dumps(replacement) + "\n")
                            mux("set-option", "-pt", pane, "@formation_released_session", "replacement")
                            expected = [replacement]
                    if sig:
                        process.send_signal(sig)
                finally:
                    resume.touch()
                rc = process.wait(timeout=10)
            terminated = rc in (-sig, 128 + sig) if sig else rc == 22
            ok = (terminated and until(lambda: panes() == [owner] and rows() == expected)
                  and not (home / "started").exists())
            print(f"{sig.name if sig else 'EXIT'} {phase}: {'PASS' if ok else 'FAIL'} (rc={rc})", flush=True)
            passed += ok
            # Isolate failures on the old launcher so all cases still run.
            if pause == "release" and (registry.parent / "probe.relay_pid").exists():
                registry.write_text(json.dumps(row) + "\n")
                subprocess.run([FORMATION, "reap", "probe"], env=env, check=True, timeout=10)
            if pane in panes():
                mux("kill-pane", "-t", pane)
            registry.write_text("")
        print(f"Interrupted spawns cleaned up: {passed}/{len(cases)}", flush=True)
        client_passed = 0
        for when in ("before", "after"):
            for path in (paused, resume, home / "client"):
                path.unlink(missing_ok=True)
            fault = dict(env, PAUSE=f"client-{when}", PAUSE_RC="0")
            with subprocess.Popen(command, env=fault) as process:
                try:
                    assert until(paused.exists, 10)
                    # Keep the spawner alive until the client failure alone decides the outcome.
                    if when == "before":
                        ok = until(lambda: panes() == [owner] and not rows()) and not (home / "started").exists()
                    else:
                        ok = until((home / "started").exists) and rows()[0]["pane_id"] in panes()
                    ok = ok and process.poll() is None
                    print(f"Wait-for client killed {when} release: {int(ok)}/1", flush=True)
                    client_passed += ok
                finally:
                    process.terminate()
                    resume.touch()
                assert process.wait(timeout=10) == 143
            if rows():
                subprocess.run([FORMATION, "reap", "probe"], env=env, check=True, timeout=10)
            assert panes() == [owner] and not rows()
        print(f"Wait-for client killed before and after release: {client_passed}/2", flush=True)
        assert client_passed == 2
        for delayed in (False, True):
            (home / "started").unlink(missing_ok=True)
            if delayed:
                (home / "slow").touch()
            subprocess.run(command, env=env, check=True, timeout=15)
            [row] = rows()
            try:
                if delayed:
                    assert until((home / "woken").exists)
                    time.sleep(3)  # Beyond the old one-second check plus one-second grace.
                    (home / "slow").unlink()
                ok = (until((home / "started").exists) and rows() == [row]
                      and row["pane_id"] in panes() and row["relay_state"] == "READY")
                label = "Slow wake" if delayed else "Released spawn"
                print(f"{label} survived until reap: {int(ok)}/1", flush=True)
                assert ok
            finally:
                if not rows():  # The old rollback dropped the row while its relay was still running.
                    registry.write_text(json.dumps(row) + "\n")
                subprocess.run([FORMATION, "reap", "probe"], env=env, check=True, timeout=10)
            assert panes() == [owner] and not rows()
        assert passed == len(cases)
    finally:
        mux("kill-server")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="formation-interrupt.") as directory:
        exercise(Path(directory))
