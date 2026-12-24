#!/usr/bin/env python3
"""Offline Stage 7b. Execute from a clean, committed checkout with python3 -IB."""
import argparse
import collections
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import stat
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import replay_checkpoint
from evidence import CLIS, ID, Invalid, count, counters, encode, parse, plain_dir, require, sha
from replay_worker import PROBES, check_run, expectation, request, validate
from replay_report import report
from verify_outputs import checksums, verify
from sandbox import PROTO, REPO, NativeSandbox, Sandbox, StaticParser, git
from session_logs import (ALL_CUT, CLAUDE_CLASSES, CUT_EDGE, DEFINITION, OTHER, SOURCES, SYMLINK_SKIPPED,
                          UNMATCHED, UNOBSERVED, candidates_pass, extract)


def exchange(proc, value):
    proc.stdin.write(encode(value) + b"\n")
    proc.stdin.flush()
    if value is None:
        proc.stdin.close()
    result = proc.stdout.readline(65537)
    if not result:
        error = proc.stderr.read(512).strip()
        if re.fullmatch(rb"worker-errno-[0-9]{1,3}", error) or error in (
                     b"worker-failed", b"bad-exit", b"missing-request", b"source-drift",
                     b"invalid-verdict", b"wrong-protocol", b"missing-reason", b"bad-call",
                     b"explain", b"explain-answer", b"explain-kind", b"file-checks",
                     b"cleanup", b"control-baseline", b"unknown-rule", b"isolation",
                     b"worker-timeout", b"worker-os-error", b"worker-value-error"):
            raise Invalid(error.decode())
    require(result.endswith(b"\n") and len(result) <= 65536, "worker-stream")
    return parse(result)


def confirmed(row, reason, old_reason):
    return row["old"]["decision"] in ("deny", "refuse") and (reason is None or reason == old_reason)


def confirm_block(st, row, candidate, old_reason):
    """Only the old side decides eligibility. A new-side difference must remain visible."""
    reason, paired = candidate
    if not confirmed(row, reason, old_reason):
        st["replayed"] -= 1
        st["excluded"]["blocked-unresolved"] += 1
        return False
    st["blocked_recovered"] += 1
    st["blocked_replay_ids"].append(row["tool_use_id"])
    if paired is not None:
        st["hook_pairs"] += 1
        st["hook_command_equal"] += paired
    return True


def run_shards(box, calls, pending, workers, journal, progress):
    require(workers > 0 and calls, "worker-count")
    workers = min(workers, len(calls))
    proofs = replay_checkpoint.load(journal, calls)
    lock = threading.Lock()
    cancelled = threading.Event()
    last = [time.monotonic()] * workers
    totals = [0] * workers

    def shard(i, proc):
        start, stop = (len(calls) * j // workers for j in (i, i + 1))
        controls = rules = None
        sent = 0
        for seq in range(start, stop):
            if cancelled.is_set():
                return
            call = calls[seq]
            spec = expectation(seq, call, *request(call))
            cached = proofs[seq] is not None
            if controls is None:
                # A provisional first call can drop out. Rebind to the first retained one.
                reply = exchange(proc, {"controls": call, "cached": cached})
                ids = reply["rules"]
                require(isinstance(ids, list) and ids and all(ID.fullmatch(k) for k in ids)
                        and len(ids) == len(set(ids)) and (rules is None or rules == ids), "rules")
                rules = ids
                planted = dict.fromkeys(("stdout", "stderr", "exit"), list(spec[0]))
                require(reply["controls"] == {"planted": planted, "dropped": "rejected",
                                              "duplicated": "rejected"}, "controls")
                with lock:
                    print("controls OK shard", i + 1, flush=True)
                last[i] = time.monotonic()
            try:
                proof = proofs[seq] if cached else exchange(proc, [seq, call])
                row, _ = validate(spec, proof, rules)
            except Exception:
                if not cancelled.is_set():
                    print("invalid comparison", call[0], sha(call[1].encode()), spec[0][2], file=sys.stderr)
                raise
            candidate = pending.get(call[1]) if call[0] == "codex" else None
            keep = candidate is None or confirmed(row, candidate[0], proof[3])
            if keep and controls is None:
                controls = reply["controls"]
            proofs[seq] = spec[0], proof
            sent += not cached
            with lock:
                if journal is not None and not cached and (keep or row["match"] == "equal"):
                    replay_checkpoint.append(journal, seq, proof)
                if keep:
                    count(progress, collections.Counter(), call[0], row["new"]["decision"], (), row["match"])
                else:
                    progress[call[0]]["excluded"] += 1
                totals[i] += 1
                total = sum(totals)
                if totals[i] in (1, stop - start) or totals[i] % 500 == 0:
                    print("shard", i + 1, "replayed", totals[i], "/", stop - start, flush=True)
                if total in (1, len(calls)) or total % 500 == 0:
                    print("replayed", total, "/", len(calls), flush=True)
                last[i] = time.monotonic()
        done = exchange(proc, None)
        require(done == {"completed": sent, "tmp_deleted": True} and type(done["completed"]) is int
                and done["tmp_deleted"] is True and
                not proc.stdout.read(1) and proc.wait() == 0, "worker-exit")
        return rules, controls

    with ExitStack() as stack, ThreadPoolExecutor(max_workers=workers) as pool:
        procs, futures = [], []
        try:
            for i in range(workers):
                proc = stack.enter_context(box.worker())
                procs.append(proc)
                futures.append(pool.submit(shard, i, proc))
            active = set(futures)
            while active:
                finished, active = wait(active, timeout=1, return_when=FIRST_EXCEPTION)
                for future in finished:
                    future.result()
                # A control runs three pairs with three 10-second invocations each.
                require(all(time.monotonic() - last[i] < 120 for i, f in enumerate(futures) if f in active),
                        "worker-timeout")
        except BaseException:
            cancelled.set()
            for proc in procs:
                if proc.poll() is None:
                    proc.terminate()
            _, stuck = wait(futures, timeout=5)
            for proc, future in zip(procs, futures):
                if future in stuck and proc.poll() is None:
                    proc.kill()
            raise
    starts = [f.result() for f in futures]
    rules = starts[0][0]
    require(all(ids == rules for ids, _ in starts), "rule-drift")
    return proofs, rules, next((control for _, control in starts if control), None)


def replay(box, calls, stats, workers=1, journal=None, progress=None):
    expected, records = [], []
    fs = {cli: dict.fromkeys(("fs-dependent", *PROBES), 0) for cli in CLIS}
    per_cli = {cli: counters() for cli in CLIS}
    old_per_cli = {cli: counters() for cli in CLIS}
    pending = stats["codex"].pop("blocked_pending", {})
    blocked = {"codex": counters()}
    matches = {cli: collections.Counter() for cli in CLIS}
    chain = hashlib.sha256()
    if progress is None:
        progress = {cli: collections.Counter() for cli in CLIS}
    for cli, st in stats.items():
        progress[cli].update(found=st["found"], excluded=sum(st["excluded"].values()))
    proofs, rules, controls = run_shards(box, calls, pending, workers, journal, progress)
    hits = collections.Counter(dict.fromkeys(rules, 0))
    for identity, (row, flags, seal, reason) in proofs:
        cli, match = row["cli"], row["match"]
        if cli == "codex" and row["tool_use_id"] in pending:
            candidate = pending.pop(row["tool_use_id"])
            if not confirm_block(stats[cli], row, candidate, reason):
                require(match == "equal", "dropped-candidate-difference")
                continue
            count(blocked, collections.Counter(), cli, row["new"]["decision"], (), match)
        expected.append(identity)
        records.append(row)
        chain.update(bytes.fromhex(seal))
        matches[cli][match] += 1
        count(per_cli, hits, cli, row["new"]["decision"], row["rule_ids"], match)
        count(old_per_cli, collections.Counter(), cli, row["old"]["decision"], (), match)
        fs[cli]["fs-dependent"] += any(flags.values())
        for k in flags:
            fs[cli][k] += flags[k]
    require(not pending, "missing-block-candidate")
    failures = check_run(stats, expected, records)
    return records, {"per_cli": per_cli, "old_per_cli": old_per_cli, "classes": matches,
                     "rules": hits, "denominators": stats, "files": fs, "codex_blocked": blocked["codex"],
                     "unexplained": failures, "controls": controls,
                     "tmp_deleted": True, "bindings_sha256": chain.hexdigest()}


def check_tree(tree, dev):
    require(git("frozen-head", "-C", tree, "rev-parse", "HEAD") == dev and
            not git("frozen-status", "-C", tree, "status", "--porcelain", "--untracked-files=all"), "frozen-tree")


@contextmanager
def frozen_tree(scratch, dev):
    require(re.fullmatch("[a-f0-9]{40}", dev) and git("resolve-dev", "rev-parse", dev + "^{commit}") == dev,
            "dev-commit")
    # The runbook has already copied all objects into its private bare clone.
    # A direct invocation from a development checkout needs its own copy.
    common = Path(git("runner-common", "rev-parse", "--path-format=absolute", "--git-common-dir"))
    private, tree = REPO.parent / "repo.git", scratch / "frozen"
    if REPO.name != "runner" or common != private:
        private = scratch / "repo.git"
        git("frozen-clone", "clone", "--bare", "--no-hardlinks", "--dissociate", "--no-tags", REPO, private)
    require(private.parent.stat().st_mode & 0o777 == 0o700 and private.parent.stat().st_uid == os.getuid()
            and private.resolve() == private and not os.path.lexists(private / "objects/info/alternates")
            and git("private-bare", "-C", private, "rev-parse", "--is-bare-repository") == "true"
            and git("private-dir", "-C", private, "rev-parse", "--absolute-git-dir") == str(private),
            "private-clone")
    git("frozen-add", "-C", private, "worktree", "add", "--detach", tree, dev)
    try:
        check_tree(tree, dev)
        yield tree
        check_tree(tree, dev)
    finally:
        git("frozen-remove", "-C", private, "worktree", "remove", tree)


# Each lane fixes its executor and the platform it accepts. Nothing is inferred.
LANES = {"YL": ("darwin", "arm64"), "YD": ("darwin", "arm64"), "CH": ("linux", "x86_64")}
LOG_DIRS = (".claude", ".codex", ".kimi-code", ".kimi", ".grok", ".gemini", ".agy", ".local")


def check_lane(lane):
    require((sys.platform, platform.machine()) == LANES[lane], "lane-platform")


def lstat(path, code):
    try:
        return path.lstat()
    except OSError:
        raise Invalid(code) from None


def native_root(path, log_root):
    """A fresh root below a private directory under the live HOME. Kept logical: never resolved."""
    home, parent = Path.home(), path.parent
    require(path.is_absolute() and plain_dir(str(path)) and str(path) == os.path.normpath(path) and
            parent != home and parent.is_relative_to(home) and not os.path.lexists(path), "native-root")
    info = lstat(parent, "native-root")
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o777 == 0o700 and
            not any(p.is_symlink() for p in (parent, *parent.parents)) and
            not path.is_relative_to(REPO) and not REPO.is_relative_to(path) and
            not any(path.is_relative_to(root / p) for root in (home, log_root) for p in LOG_DIRS), "native-root")
    return path


def hook_path_file(path):
    """The PATH a live hook received, as the SessionStart probe wrote it: one line, no LF."""
    info = lstat(path, "hook-path-file")
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o777 == 0o600 and
            0 < info.st_size < 65536, "hook-path-file")
    try:
        value = path.read_bytes().decode("ascii")
    except (OSError, UnicodeDecodeError):
        raise Invalid("hook-path-file") from None
    require(all(plain_dir(d) for d in value.split(":")), "hook-path-file")
    return value


def check_checkout():
    if sys.platform != "linux":
        return
    require((REPO / ".git").is_file() and git("checkout", "rev-parse", "--abbrev-ref", "HEAD") == "HEAD",
            "detached-worktree-required")
    for dispatcher in (shutil.which("harness-hook"), Path.home() / ".local/bin/harness-hook"):
        if dispatcher:
            require(not Path(dispatcher).resolve().is_relative_to(REPO), "live-checkout")


@contextmanager
def replay_scratch():
    # Colima shares the checkout but not Darwin's private system temp directory.
    linux = sys.platform == "linux"
    with tempfile.TemporaryDirectory(prefix=".stage7-", dir="/tmp" if linux else REPO) as tmp:
        scratch = Path(tmp).resolve()
        require((scratch.stat().st_mode & 0o777) == 0o700 and
                (not linux or not scratch.is_relative_to(REPO)), "unsafe-scratch")
        yield scratch
    require(not scratch.exists(), "scratch-retained")


def save(out, records, real, gate, started):
    raw = b"".join(encode(r) + b"\n" for r in records)
    manifest = {"replay": real, "corpus": gate, "started_utc": started,
                "records_sha256": sha(raw), "paths": SOURCES,
                "pass": not real["unexplained"] and all(
                    candidates_pass(st) for st in real["denominators"].values()),
                "fixture_volume_deleted": True,
                "frozen_worktree_removed": True}
    files = {"records.jsonl": raw, "coverage.md": report(real, gate).encode(),
             "summary.json": encode(manifest) + b"\n"}
    files["SHA256SUMS"] = checksums(files)
    for name, value in files.items():
        path = out / name
        with path.open("xb") as stream:
            stream.write(value)
        require(path.read_bytes() == value, "output-write")
    digest = verify(out, sha(files["SHA256SUMS"]))
    print("verified SHA256SUMS", digest, flush=True)
    return manifest["pass"]


def count_only(home):
    with replay_scratch() as scratch:
        calls, stats = extract(home, lambda items: StaticParser(scratch).static_commands(items), progress=True)
    print("selected", len(calls))
    print("| CLI | found | excluded | selected |")
    print("|---|---:|---:|---:|")
    for cli in CLIS:
        st = stats[cli]
        print(f"| {cli} | {st['found']} | {sum(st['excluded'].values())} | {st['replayed']} |")
    # All other request fields are fixed by CLI or derived from the three IDs.
    print("distinct-input", len({(cli, cwd, cmd) for cli, _, _, cwd, cmd, _ in calls}))
    return 0


def run(args, output, progress):
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with ExitStack() as checkpoints:
        with replay_scratch() as scratch, frozen_tree(scratch, args.dev) as tree:
            if args.lane == "YD":
                box = NativeSandbox(tree, args.build.resolve(), args.dev, scratch, args.native_root, args.hook_path,
                                    args.pyyaml_wheel)
            else:
                box = Sandbox(tree, args.build.resolve(), args.dev, scratch)
                box.baseline["lane"] = args.lane
            print("snapshotting logs", flush=True)
            calls, stats = extract(args.log_root, box.static_commands, progress=True)
            fields = (CUT_EDGE, ALL_CUT, UNMATCHED, UNOBSERVED, DEFINITION, OTHER, SYMLINK_SKIPPED)
            print(*(f"{k} {sum(s[k] for s in stats.values())}" for k in fields), flush=True)
            for name in CLAUDE_CLASSES:
                print("claude", name, stats["claude"][name], "ceiling", stats["claude"][name + "-ceiling"], flush=True)
            print("selected", len(calls), flush=True)
            path = args.resume or output.with_name(output.name + ".scratch")
            journal = checkpoints.enter_context(replay_checkpoint.checkpoint(
                path, args.resume is not None, box.baseline, stats))
            records, real = replay(box, calls, stats, args.workers, journal, progress)
            del calls
            print("worker tmp deleted, replay complete", flush=True)
            gate = box.corpus(args.fixture)
            if args.lane == "YD":
                require(box.measure_userland() == box.userland, "userland-drift")
            require(box.baseline["head"] == git("runner-head", "rev-parse", "HEAD") and
                    not git("runner-status", "status", "--porcelain", "--", PROTO), "runner-changed")
        with tempfile.TemporaryDirectory(dir=output.parent) as staged:
            passed = save(Path(staged), records, real, gate, started)
            os.replace(staged, output)
    print("7a", gate["totals"]["comparisons"], "byte-equal", gate["totals"]["byte_equal"],
          "7b", len(records), "unexplained", len(real["unexplained"]), "scratch deleted")
    return 0 if passed else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", help="frozen dev commit, 40 hex digits")
    parser.add_argument("--build", type=Path, help="build.sh output")
    parser.add_argument("--fixture", type=Path, help="pinned synthetic #297 fixture")
    parser.add_argument("--log-root", type=Path, default=Path.home(), help="local home layout holding session logs")
    parser.add_argument("--out", type=Path, help="new directory outside the repository")
    parser.add_argument("--workers", type=int, default=1, metavar="P", help="parallel containers (default 1)")
    parser.add_argument("--lane", choices=sorted(LANES), help="YL or CH: container; YD: native Darwin")
    parser.add_argument("--native-root", type=Path, help="YD: new root below a private directory under HOME")
    parser.add_argument("--hook-path-file", type=Path, help="YD: the PATH a live hook received (0600 file)")
    parser.add_argument("--pyyaml-wheel", type=Path, help="YD: the pinned PyYAML wheel for the hook python (0600)")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--resume", type=Path, metavar="SCRATCH", help="reuse verified checkpoints")
    modes.add_argument("--count-only", action="store_true", help="count selected inputs without running guards")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    if not args.count_only and not all((args.dev, args.build, args.fixture, args.out, args.lane)):
        parser.error("replay requires --dev, --build, --fixture, --out and --lane")
    native = args.lane == "YD"
    yd_inputs = (args.native_root, args.hook_path_file, args.pyyaml_wheel)
    if any(v is not None for v in yd_inputs) != native or (
            native and None in yd_inputs):
        parser.error("--native-root, --hook-path-file and --pyyaml-wheel go together, with --lane YD only")
    if native and (args.resume is not None or args.workers != 1):
        # A journal row is a proof that skips both guards; one root holds one worker.
        parser.error("--lane YD refuses --resume and --workers other than 1")
    os.umask(0o077)
    check_checkout()
    require(args.log_root.is_absolute() and args.log_root.is_dir() and not args.log_root.is_symlink(), "log-root")
    require(not git("runner-status", "status", "--porcelain", "--", PROTO), "uncommitted-runner")
    if args.count_only:
        return count_only(args.log_root)
    check_lane(args.lane)
    if native:
        args.native_root = native_root(args.native_root, args.log_root)
        # The lane PATH: the per-run PyYAML venv below the root first, then the captured hook PATH.
        args.hook_path = f"{args.native_root}/venv/bin:" + hook_path_file(args.hook_path_file)
        # Read by the plan generator, the worker protocol and the expectations here.
        os.environ.update(STAGE7_ROOT=str(args.native_root), STAGE7_PATH=args.hook_path)
    home = Path.home()
    output = args.out.resolve()
    require(not output.is_relative_to(REPO) and not any(output.is_relative_to(root / p)
            for root in (home.resolve(), args.log_root.resolve())
            for p in LOG_DIRS),
            "unsafe-output")
    output.mkdir(mode=0o700)
    progress = {cli: collections.Counter() for cli in CLIS}
    try:
        return run(args, output, progress)
    except InterruptedError:
        with (output / "coverage.partial.md").open("x") as stream:
            print("# PARTIAL offline replay (interrupted, invalid)\n", file=stream)
            print("| CLI | found | replayed | excluded | remaining | allow | deny | refuse | timeout | differences |",
                  file=stream)
            print("|---|" + "---:|" * 9, file=stream)
            for cli, counts in progress.items():
                left = counts["found"] - counts["calls"] - counts["excluded"]
                print(f"| {cli} | {counts['found']} | {counts['calls']} | {counts['excluded']} | {left} | "
                      f"{counts['allow']} | {counts['deny']} | {counts['refuse']} | {counts['timeout']} | "
                      f"{counts['mismatches']} |",
                      file=stream)
        raise


if __name__ == "__main__":
    def stop(signum, frame):
        raise InterruptedError
    signal.signal(signal.SIGTERM, stop)
    try:
        sys.exit(main())
    except Exception as error:
        # Paths, transcript parse errors and process arguments stay private.
        print("replay failed", str(error) if isinstance(error, Invalid) else type(error).__name__,
              file=sys.stderr)
        sys.exit(2)
