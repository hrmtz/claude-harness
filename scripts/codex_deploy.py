#!/usr/bin/env python3
"""Manual, restartable Codex deployment. See docs/runbooks/codex-deploy.md."""

import argparse
from contextlib import ExitStack, redirect_stderr
from datetime import datetime, timezone
import fcntl
import io
import json
import os
from pathlib import Path
import platform
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in (
    "scripts/lib", "plugins/harness-core/lib", "plugins/harness-formation/lib")]

import codex_cache_safe as cache
import codex_deploy_controls as controls
import codex_deploy_host as host
import codex_deploy_release as release
from codex_deploy_release import Hold, require


PHASES = ("inventory", "announce", "quiet", "switch", "probe", "reopen", "report")
PROBE_SPAWN = ('CODEX_HOME="${PROFILE:?home required}" formation spawn --cli codex '
               '--model gpt-6.3-astra --effort low "${BRIEF:?probe briefing required}"')


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("phase", choices=PHASES)
    parser.add_argument("--repo", type=Path, required=True, help="registered checkout")
    parser.add_argument("--run", help="unique local run ID, required after inventory")
    parser.add_argument("--commit", help="reviewed full Git commit ID, required after inventory")
    parser.add_argument("--fleet", action="append", default=[], help="additional FORMATION_HOME")
    parser.add_argument("--socket", action="append", default=[], help="additional tmux server socket")
    parser.add_argument("--home", action="append", default=[], help="additional CODEX_HOME")
    parser.add_argument("--at", help="announced UTC switch time, YYYY-MM-DDTHH:MM:SSZ")
    parser.add_argument("--owner", help="local parent of the deploy probe (default fm-orch)")
    parser.add_argument("--exception", action="append", help="thread UUID that must stay alive, repeatable")
    parser.add_argument("--carry", metavar="RUN", help="announce with the roster from a held switch")
    parser.add_argument("--retire", nargs=2, action="append", metavar=("THREAD", "REASON"),
                        help="ask the parent to retire a carried thread with a reason code, repeatable")
    parser.add_argument("--retry", action="store_true", help="ask only parents who declined")
    args = parser.parse_args(argv)
    args.repo = args.repo.resolve()
    if args.phase != "inventory" and (not host.ID.fullmatch(args.run or "") or not args.commit):
        parser.error("provide --run and --commit")
    if args.retry and args.phase not in ("announce", "reopen"):
        parser.error("--retry requires announce or reopen")
    if args.carry is not None and (args.phase != "announce" or not host.ID.fullmatch(args.carry)
                                   or args.carry == args.run):
        parser.error("--carry requires announce and a different local run ID")
    if args.retire:
        retired = dict(args.retire)
        if not args.carry or len(retired) != len(args.retire) or not all(
                re.fullmatch(r"[a-z][a-z0-9-]{0,47}", reason) for reason in retired.values()):
            parser.error("--retire requires --carry, distinct threads and short reason codes")
        args.retire = retired
    return args


def identity(row):
    return row["fleet"], row["worker"], row["parent"], row["home"]


def carry(root, args, claim):
    path = cache.plain(root / (args.carry + ".json"))
    require(path.is_file(), "carry-run-not-found")
    require(not claim.exists() or json.loads(claim.read_bytes()) == args.run, "carry-run-consumed")
    previous = json.loads(path.read_bytes())
    require(previous["host"] == platform.node(), "carry-host-mismatch")
    require(previous["repo"] == str(args.repo), "carry-repo-mismatch")
    require(previous.get("quiet") is True and previous.get("held") is True
            and "moving" not in previous and "published" not in previous, "carry-run-not-held")
    require(previous["before"], "carry-empty-roster")
    return previous


def announce(args, state, rows, homes, carried):
    require(args.at and host.ID.fullmatch(args.owner or "fm-orch"), "time-and-owner-required")
    deadline = datetime.strptime(args.at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    require(deadline.timestamp() >= time.time(), "announce-future-time")
    names = set(args.exception or ())
    exceptions = [r for r in rows if r["thread"] in names]
    require(len(exceptions) == len(names), "unknown-exception")
    threads = [row["thread"] for row in carried]
    require(not set(threads).intersection(row["thread"] for row in rows), "carried-thread-live")
    rows = rows + carried
    stops = [identity(r) for r in rows if r not in exceptions]
    # One fresh worker cannot prove two separate old threads. Consolidate
    # extra threads before announcing, or name the entire process as an exception.
    require(len(set(stops)) == len(stops) and not set(stops).intersection(map(identity, exceptions)),
            "ambiguous-restart")
    head, branch = release.checkout(args.repo, args.commit)
    release.links(args.repo)
    if args.carry:
        require(set(args.retire or ()) <= set(threads), "unknown-retirement")
        state.update(carry=args.carry, carried=threads, retired=args.retire or {})
    state.update(id=uuid.uuid4().hex, host=platform.node(), repo=str(args.repo), commit=args.commit,
                 head=head, branch=branch, before=rows, exceptions=exceptions, owner=args.owner or "fm-orch",
                 at=args.at, deadline=deadline.timestamp(), generations=release.generations(args.repo, homes))


def instructions(state):
    for home, worker in state["probe_ids"].items():
        print(f"probe={worker} parent={state['owner']} home={host.fingerprint(home)}")
        print(PROBE_SPAWN, shlex.quote(worker))
    for thread, nonce in state["challenges"].items():
        print(f"exception={thread} challenge={nonce}")


def check_quiet(state, rows):
    exceptions = state["exceptions"]
    stopped = sum(row not in rows for row in state["before"] if row not in exceptions)
    print(f"quiet stopped={stopped}/{len(state['before'])-len(exceptions)} "
          f"exceptions={sum(row in rows for row in exceptions)}/{len(exceptions)} live={len(rows)}")
    require(rows == exceptions, "not-quiet")
    require(controls.ask(state, "announce"), "pause-unconfirmed")


def check_probe(state, rows):
    ids = state["probe_ids"]
    probes = [row for row in rows if row not in state["exceptions"]]
    require(len(probes) == len(ids) and {row["home"] for row in probes} == set(ids)
            and all(row["worker"] == ids[row["home"]] and row["parent"] == state["owner"]
                    for row in probes), "expected-owner-probe")
    passed = controls.verify(probes, state["published_at"], state["runtime"]["sha256"])
    print(f"probe passed={passed}/{len(ids)}")
    require(passed == len(ids), "probe-unverified")
    return probes


def report(state, rows):
    exceptions = state["exceptions"]
    before = state["before"]
    retired = state.get("retired", {})
    stops = {}
    for row in before:
        if row["thread"] in retired:
            print(f"worker={row['worker']} retired_by={row['parent']} "
                  f"reason={retired[row['thread']]} prior={row['thread']}")
        elif row not in exceptions:
            stops[identity(row)] = row
    original = before + state["probes"]
    fresh = []
    for row in rows:
        if row["error"] or row in exceptions:
            continue
        prior = stops.get(identity(row))
        if prior is not None and all(row["thread"] != old["thread"] and row["spawn"] != old["spawn"]
                and (row["pid"], row["start"]) != (old["pid"], old["start"]) for old in original):
            del stops[identity(row)]
            print(f"worker={row['worker']} prior={prior['thread']} replacement={row['thread']}")
            fresh.append(row)
    digest = state["runtime"]["sha256"]
    passed = controls.verify(fresh, state["reopened_at"], digest)
    live_exceptions = [row for row in exceptions if row in rows]
    kept = controls.verify(live_exceptions, state["published_at"], digest, state["challenges"])
    unknown = len(rows) - len(fresh) - len(live_exceptions)
    print(f"respawned={passed}/{len(before)} exceptions={kept}/{len(exceptions)} "
          f"retired={len(retired)}/{len(before)} "
          f"missing={len(stops)} failed={len(fresh)+len(live_exceptions)-passed-kept} "
          f"unknown={unknown} live={passed+kept}/{len(rows)}")
    return not stops and not unknown and passed + kept == len(before) - len(retired) == len(rows)


def hold_readers(locks, rows, switching):
    # Block independent publication and concurrent parent handoff during a decision.
    def shared(path, flags):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | flags, 0o600)
        locks.callback(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)

    if not switching:
        shared(cache.DEPLOY, os.O_CREAT)
    for fleet in sorted({row["fleet"] for row in rows if "fleet" in row}):
        shared(Path(fleet) / "formation", os.O_DIRECTORY)


def perform(args, state, save, scan, homes, locks, previous):
    phase, repo, commit = args.phase, args.repo, args.commit
    rows = scan()
    if phase == "report":
        require(state.get("reopened_at") and report(state, rows), "unverified-respawns")
    require(not any(row["error"] for row in rows), "inventory-gap")
    carried = previous.get("before", [])
    hold_readers(locks, state.get("before", carried) + rows, phase == "switch")
    require(scan() == rows, "roster-changed")
    if previous:
        controls.switch_hold(previous, args.carry)
        require(controls.ask(previous, "announce"), "carry-announce-unconfirmed")
        # Only an unchanged live exception is already counted in the new inventory.
        carried = [r for r in carried if r not in previous["exceptions"] or r not in rows]
    homes = sorted(set(homes) | {row["home"] for row in rows + carried})
    runtime = release.runtime(repo)
    if not state:
        announce(args, state, rows, homes, carried)
        state["runtime"] = runtime
        save()
    require(runtime == state.get("runtime"), "native-binary-changed")
    print(f"codex-cli={runtime['version']} native_sha256={runtime['sha256']}")
    require((state["host"], state["repo"], state["commit"]) ==
            (platform.node(), str(repo), commit) and set(homes) <= set(state["generations"]),
            "run-binding-changed")
    require((args.at is None or args.at == state["at"]) and
            (args.owner is None or args.owner == state["owner"]) and
            (args.carry is None or args.carry == state.get("carry")) and
            (args.retire is None or args.retire == state.get("retired")) and
            (args.exception is None or set(args.exception) == {r["thread"] for r in state["exceptions"]}),
            "announcement-changed")
    exceptions = state["exceptions"]
    require(all(row in rows for row in exceptions), "exception-changed")
    if not state.get("published"):
        require(phase in ("announce", "quiet", "switch"), "switch-required")
        if phase == "switch":
            require(state.get("quiet") and time.time() >= state["deadline"], "wait-for-quiet-and-window")
            check_quiet(state, rows)
            state.pop("held", None)
            try:
                release.switch(state, lambda: check_quiet(state, scan()), save)
            except Hold:
                if not state.get("moving"):
                    controls.switch_hold(state, args.run, record=True)
                    state["held"] = True
                    save()
                raise
            require(scan() == exceptions, "roster-changed-after-publish")
        else:
            require(not state.get("moving"), "resume-switch")
            require(release.checkout(repo, commit) == (state["head"], state["branch"]), "checkout-changed")
            require(release.generations(repo, state["generations"]) == state["generations"],
                    "generation-changed")
            if phase == "announce":
                require(all(row in state["before"] for row in rows), "unplanned-arrival")
                controls.ask(state, "announce", create=True, retry=args.retry)
                state["announced"] = True
            else:
                require(state.get("announced"), "announcement-required")
                check_quiet(state, rows)
                state["quiet"] = True
            save()
            return

    release.links(repo)
    require(release.checkout(repo, commit) == (commit, state["branch"]), "checkout-changed")
    require(release.generations(repo, state["published"], verify=True) == state["published"],
            "generation-changed")
    if phase == "switch":
        if "published_at" not in state:
            require(rows == exceptions, "unexpected-start")
            state["published_at"] = time.time()
            state["probe_ids"] = {home: "probe-" + uuid.uuid4().hex[:16] for home in state["published"]}
            state["challenges"] = {row["thread"]: str(uuid.uuid4()) for row in exceptions}
            save()
        instructions(state)
        print("switch published, stay paused for probe")
        return
    require("published_at" in state, "resume-switch")
    if phase == "probe":
        if state.get("probes"):
            print("probe already verified")
            return
        probes = check_probe(state, rows)
        require(scan() == rows, "probe-changed")
        state["probes"] = probes
        save()
        return
    require(phase in ("reopen", "report") and state.get("probes"), "verified-probe-required")
    if phase == "reopen":
        if "reopened_at" not in state:
            check_quiet(state, rows)  # The owner must retire the probe first.
            kept = controls.verify(exceptions, state["published_at"], state["runtime"]["sha256"],
                                   state["challenges"])
            require(kept == len(exceptions), "exception-control-required")
            require(scan() == rows, "roster-changed")
            state["reopened_at"] = time.time()
            save()
        controls.ask(state, "reopen", create=True, retry=args.retry)
        save()
        print("reopen for gated starts only, await report")
        return
    require(controls.ask(state, "reopen") and scan() == rows, "restarts-unconfirmed")
    print("verified, deploy owner decides when to release work")


def execute(args):
    fleets = {str(Path(p).resolve()) for p in args.fleet}
    fleets.add(str((cache.HOME / ".formation").resolve()))
    if os.environ.get("FORMATION_HOME"):
        fleets.add(str(Path(os.environ["FORMATION_HOME"]).resolve()))
    sockets = set(args.socket)
    if os.environ.get("TMUX"):
        sockets.add(os.environ["TMUX"].rsplit(",", 2)[0])
    homes = {str(Path(p).resolve()) for p in args.home} | {str(cache.CODEX.resolve())}

    def scan():
        return host.scan(fleets, sockets)

    if args.phase == "inventory":
        rows = scan()
        homes.update(row["home"] for row in rows if row.get("home"))
        generations = {}
        for home in sorted(homes):
            try:
                generations.update(release.generations(args.repo, [home]))
            except (OSError, ValueError, TypeError, KeyError, AttributeError, SystemExit,
                    subprocess.SubprocessError, Hold):
                for row in rows:
                    if row.get("home") == home and not row["error"]:
                        row["error"] = "unknown-generation"
        host.display(rows, generations)
        for home, versions in sorted(generations.items()):
            print(f"home={host.fingerprint(home)} selectable_generation={json.dumps(versions, sort_keys=True)}")
        print(f"homes={len(generations)}/{len(homes)}")
        require(len(generations) == len(homes), "generation-gap")
        require(not any(row["error"] for row in rows), "inventory-gap")
        return
    require((controls.LIB / "codex_gate.py").is_file(), "startup-gate-required")
    release.verify_kit(args.repo, args.commit)
    root = cache.plain(cache.STATE / "codex-deploy")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(root.stat().st_uid == os.getuid() and root.stat().st_mode & 0o077 == 0,
            "private-state-required")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = cache.plain(root / (args.run + ".json"))
        require(not cache.plain(root / (args.run + ".carried")).exists(), "run-consumed")
        require(path.exists() or args.phase == "announce", "announcement-required")
        state = json.loads(path.read_bytes()) if path.exists() else {}
        previous = {}
        if args.carry and not state:
            claim = cache.plain(root / (args.carry + ".carried"))
            previous = carry(root, args, claim)

        def persist(destination, value):
            with tempfile.NamedTemporaryFile(dir=root, delete=False, mode="w") as output:
                json.dump(value, output, sort_keys=True)
                output.flush()
                os.fsync(output.fileno())
            os.replace(output.name, destination)

        def save():
            # Freeze the source first. Only this recovery can resume an interrupted claim.
            if previous and not claim.exists():
                persist(claim, args.run)
            persist(path, state)

        with ExitStack() as locks:
            perform(args, state, save, scan, homes, locks, previous)
    finally:
        os.close(fd)


def main(argv):
    args = arguments(argv)
    os.umask(0o077)
    try:
        with redirect_stderr(io.StringIO()) as errors:
            if args.phase == "switch" and "CODEX_DEPLOY_LOCK_FD" not in os.environ:
                cache.deploy([sys.executable, "-IB", str(Path(__file__).resolve()), *argv])
            execute(args)
    except Hold as exc:
        print(f"HOLD {exc}", file=sys.stderr)
        return 3
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, ImportError,
            subprocess.SubprocessError, tarfile.TarError, SystemExit) as exc:
        # Never forward a transcript, process buffer, request, or failing command.
        reasons = ("different bytes", "test residue", "symlink refused", "missing generation",
                   "lock already held", "lock held", "local inventory snapshot missing",
                   "generation already exists", "deploy lock", "real Codex binary not found")
        reason = next((text for text in reasons if text in errors.getvalue()), type(exc).__name__)
        print(f"HOLD {args.phase} validation failed ({reason})", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
