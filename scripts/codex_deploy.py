#!/usr/bin/env python3
"""Manual, restartable Codex deployment. See docs/runbooks/codex-deploy.md."""

import argparse
from contextlib import ExitStack, redirect_stderr
import fcntl
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
import tempfile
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


PHASES = ("inventory", "baseline", "announce", "pause", "switch", "repair", "report")


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("phase", choices=PHASES)
    parser.add_argument("--repo", type=Path, required=True, help="registered checkout")
    parser.add_argument("--run", help="unique local run ID, required after inventory")
    parser.add_argument("--commit", help="reviewed full Git commit ID, required after inventory")
    parser.add_argument("--fleet", action="append", default=[], help="additional FORMATION_HOME")
    parser.add_argument("--socket", action="append", default=[], help="additional tmux server socket")
    parser.add_argument("--home", action="append", default=[], help="additional CODEX_HOME")
    parser.add_argument("--retry", action="store_true", help="request fresh consent for failed checks")
    args = parser.parse_args(argv)
    args.repo = args.repo.resolve()
    if args.phase != "inventory" and (not host.ID.fullmatch(args.run or "") or not args.commit):
        parser.error("provide --run and --commit")
    if args.retry and args.phase not in ("baseline", "announce", "repair"):
        parser.error("--retry requires baseline, announce or repair")
    return args


def status(state, rows):
    before = state["before"]
    survivors = [row for row in before if row in rows]
    arrivals = [row for row in rows if row not in before]
    replaced = 0
    for old in before:
        if old not in survivors:
            matches = [row for row in arrivals if row.get("worker") == old["worker"]
                       and row.get("fleet") == old["fleet"]]
            replaced += bool(matches)
            new = ",".join(row.get("thread", "unknown") for row in matches)
            print(f"departed={old['thread']} replacement={new or '-'}")
    baseline = controls.counts(state, "baseline", before)
    passed = controls.counts(state, "repair", rows)
    retained = sum(state.get("repair", {}).get(host.fingerprint(row), [{}])[-1].get("result")
                   == "pass" for row in survivors)
    print(f"before passed={baseline}/{len(before)} after passed={retained}/{len(before)} "
          f"departed={len(before)-len(survivors)} replaced={replaced} "
          f"arrivals={passed-retained}/{len(arrivals)} live={passed}/{len(rows)}")
    return (baseline == len(before) and passed == len(rows) and state.get("repaired") == rows)


def hold_readers(locks, rows, switching):
    # The queue targets existing threads directly, since the legacy launcher
    # can publish. Exclude a low-level #601 publish and a concurrent reparent.
    def shared(path, flags):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | flags, 0o600)
        locks.callback(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)

    if not switching:
        shared(cache.DEPLOY, os.O_CREAT)
    for fleet in sorted({row["fleet"] for row in rows if "fleet" in row}):
        shared(Path(fleet) / "formation", os.O_DIRECTORY)


def perform(args, state, save, scan, homes, locks):
    phase, repo, commit = args.phase, args.repo, args.commit
    rows = scan()
    if phase == "report":
        complete = status(state, rows)
        require(complete, "unverified-rows")
    require(not any(row["error"] for row in rows), "inventory-gap")
    hold_readers(locks, state.get("before", []) + rows, phase == "switch")
    require(scan() == rows, "roster-changed")
    homes = sorted(set(homes) | {row["home"] for row in rows})
    if not state:
        head, branch = release.checkout(repo, commit)
        release.links(repo)
        state.update(id=uuid.uuid4().hex, host=platform.node(), repo=str(repo), commit=commit,
                     head=head, branch=branch, before=rows, generations=release.generations(repo, homes))
        save()
    require((state["host"], state["repo"], state["commit"]) ==
            (platform.node(), str(repo), commit), "run-binding-changed")
    before = state["before"]

    def unchanged():
        require(scan() == before, "roster-changed")

    def passed_baseline():
        require(state.get("baseline_complete") and
                controls.counts(state, "baseline", before) == len(before), "baseline-incomplete")
        require(controls.ask(state, "baseline", before), "baseline-unconfirmed")

    def paused():
        passed_baseline()
        require(state.get("paused") and controls.ask(state, "pause", before), "pause-unconfirmed")
        unchanged()

    if state.get("published"):
        require(phase in ("switch", "repair", "report"), "already-switched")
        require(set(homes) <= set(state["published"]), "new-home")
        release.links(repo)
        require(release.checkout(repo, commit) == (commit, state["branch"]), "checkout-changed")
        require(release.generations(repo, state["published"], verify=True) == state["published"],
                "generation-changed")
        if phase == "switch":
            print("switch already published")
            return
        confirmed = controls.ask(state, "repair", rows, create=phase == "repair", retry=args.retry)
        if phase == "report":
            require(confirmed and scan() == rows, "unverified-rows")
            print("verified; deploy owner decides when to reopen")
            return
        require(controls.ask(state, "pause", before), "pause-unconfirmed")
    else:
        require(phase in ("baseline", "announce", "pause", "switch"), "switch-required")
        require(rows == before and set(homes) == set(state["generations"]), "roster-changed")
        if phase == "switch":
            paused()
            release.switch(state, paused, save)
            require(scan() == rows, "roster-changed-after-publish")
            print("switch published; stay paused for repair")
            return
        require(not state.get("moving"), "resume-switch")
        require(release.checkout(repo, commit) == (state["head"], state["branch"]), "checkout-changed")
        require(release.generations(repo, homes) == state["generations"], "generation-changed")
        if phase != "baseline":
            passed_baseline()
            require(phase == "announce" or state.get("announced"), "announcement-required")
            confirmed = controls.ask(state, "pause", before, create=phase == "announce",
                                     retry=args.retry)
            state["announced"] = True
            state["paused"] = confirmed and (phase == "pause" or state.get("paused", False))
            save()
            require(confirmed, "pause-unconfirmed")
            return
        confirmed = controls.ask(state, phase, rows, create=True, retry=args.retry)

    if args.retry:
        state["retry"] = phase
    save()
    if not confirmed:
        controls.counts(state, phase, rows)
        raise Hold("parent-agreement-required")
    require(scan() == rows, "roster-changed")
    controls.prove(state, phase, rows, save, retry=state.get("retry") == phase)
    state.pop("retry", None)
    passed = controls.counts(state, phase, rows)
    if passed == len(rows) and scan() == rows:
        if phase == "baseline":
            state["baseline_complete"] = True
        else:
            state["repaired"] = rows
        save()
    else:
        save()
        raise Hold("paired-control-incomplete")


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
        require(path.exists() or args.phase == "baseline", "baseline-required")
        state = json.loads(path.read_bytes()) if path.exists() else {}

        def save():
            with tempfile.NamedTemporaryFile(dir=root, delete=False, mode="w") as output:
                json.dump(state, output, sort_keys=True)
                output.flush()
                os.fsync(output.fileno())
            os.replace(output.name, path)

        with ExitStack() as locks:
            perform(args, state, save, scan, homes, locks)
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
