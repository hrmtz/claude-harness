"""Prepare all destinations, fast-forward once, then publish under the #601 lock."""

from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

import codex_cache_safe as cache


# Bind the gate's tested CLI version to the reviewed archive, not the current checkout.
CLI_PIN = Path(__file__).with_name("codex_deploy_cli.version")
KIT = ("scripts/codex_deploy.py", "scripts/lib/codex_deploy_host.py",
       "scripts/lib/codex_deploy_release.py", "scripts/lib/codex_deploy_controls.py",
       f"scripts/lib/{CLI_PIN.name}",
       "plugins/harness-core/lib/codex_cache_safe.py", "plugins/harness-core/lib/codex_local_inventory.sh",
       "plugins/harness-formation/lib/codex_gate.py", "plugins/harness-formation/lib/darwin_process.py",
       "plugins/harness-formation/lib/requests.sh", "plugins/harness-formation/lib/mailbox.sh",
       "plugins/harness-formation/lib/portable.sh", "plugins/harness-formation/lib/redact.sh")


class Hold(Exception):
    """Only fixed diagnostic codes go to the console."""


def require(condition, code):
    if not condition:
        raise Hold(code)


def git(repo, *args, stdout=subprocess.PIPE):
    result = subprocess.run(["git", "--no-replace-objects", "--no-optional-locks", "-C", repo,
                             *args], stdout=stdout, stderr=subprocess.DEVNULL, check=True)
    return os.fsdecode(result.stdout or b"").rstrip("\n")


def verify_kit(repo, commit):
    require(re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", commit), "full-commit-required")
    require(git(repo, "cat-file", "-t", commit) == "commit", "commit-required")
    root = Path(__file__).resolve().parents[2]
    for name in KIT:
        reviewed = subprocess.check_output(["git", "--no-replace-objects", "-C", repo, "cat-file",
                                            "blob", f"{commit}:{name}"], stderr=subprocess.DEVNULL)
        require(reviewed == (root / name).read_bytes(), "wrong-release-kit")


def checkout(repo, commit):
    require(Path(git(repo, "rev-parse", "--show-toplevel")).resolve() == repo, "wrong-checkout")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "merge-base", "--is-ancestor", head, commit)
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    require(branch != "main", "wrong-branch")
    require(not git(repo, "status", "--porcelain", "--untracked-files=all"), "dirty-checkout")
    return head, branch


def sources(repo):
    registered = {}
    for market, name, source in cache.snapshot().values():
        if market != "claude-harness":
            continue
        require(source.resolve() == repo / "plugins" / name and source.is_dir(),
                "unregistered-source")
        registered[name] = source
    require({"harness-core", "harness-formation"} <= registered.keys(), "missing-plugin")
    return registered


def native_binary(repo):
    native = Path(cache.native_binary())
    require(native.is_absolute() and native.resolve() != repo / "plugins/harness-core/bin/codex-cache-safe",
            "native-binary-required")
    return native


def binary_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def runtime(repo):
    pin = CLI_PIN.read_text(encoding="ascii").removesuffix("\n")
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", pin), "invalid-cli-pin")
    native = native_binary(repo).resolve(strict=True)
    version = subprocess.check_output([native, "--version"], stdin=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, timeout=10)
    require(version.strip() == f"codex-cli {pin}".encode(), f"codex-cli-{pin}-required")
    return dict(version=pin, sha256=binary_digest(native))


def selected(repo, pending=(), verify=False):
    registered = sources(repo)
    result = {}
    native = native_binary(repo)
    # #601 lets the native selector choose between empty version directories
    # in a disposable home. No launcher, plugin install or shared cache writes.
    for market, name, source, version in cache.inventory(str(native), "read", pending):
        if verify:
            cache.verify(market, name, source, version)
        if market == "claude-harness":
            require(name not in result and name in registered and
                    registered[name].resolve() == source.resolve(), "inventory-disagreement")
            directory, _ = cache.locations(market, name, version)
            require(directory.is_dir() or (market, name, version) in pending, "missing-generation")
            result[name] = version
    require(result.keys() == registered.keys(), "selection-incomplete")
    return result


def generations(repo, homes, verify=False):
    result = {}
    for home in sorted(homes):
        cache.select_home(home)
        result[home] = selected(repo, verify=verify)
    return result


def links(repo):
    core = repo / "plugins/harness-core/bin"
    for name in ("harness-hook", "codex-cache-safe"):
        path = cache.HOME / ".local/bin" / name
        require(path.resolve() == core / name and os.access(path, os.X_OK), "dispatcher-mismatch")


def backup(repo, head):
    root = cache.HOME / "sanada_backup_persistent"
    root.mkdir(mode=0o700, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix=time.strftime("codex-deploy_%Y%m%d_%H%M%S_"), dir=root))
    with (path / (head + ".tar")).open("xb") as stream:
        git(repo, "archive", "--format=tar", head, stdout=stream)


def stage(repo, home, commit, stack):
    cache.select_home(home)
    cache.lock_cache()
    directory = Path(stack.enter_context(tempfile.TemporaryDirectory(
        prefix=".codex-deploy-", dir=cache.PLUGINS)))
    targets = {}
    pending = []
    for name, source in sources(repo).items():
        bundle = directory / name
        bundle.mkdir()
        checksum = cache.archive_bundle(source, commit, bundle)
        version = cache.version(bundle, name)
        market = "claude-harness"
        if version == cache.version(source, name):
            require(not git(repo, "diff", "--name-only", "HEAD", commit, "--", "plugins/" + name),
                    "version-reuse")
        cache.check_destination(market, name, version, checksum)
        pending.append((market, name, version))
        targets[name] = (source, bundle, version, checksum)
    wanted = {name: version for _, name, version in pending}
    require(selected(repo, pending) == wanted, "target-not-selectable")
    return targets


def switch(state, recheck, save):
    cache.require_deploy_lock()
    repo, commit = Path(state["repo"]), state["commit"]
    links(repo)
    head, branch = checkout(repo, commit)
    require(branch == state["branch"] and (head == state["head"] or
            (state.get("moving") and head == commit)), "checkout-changed")
    before = state["generations"]
    with ExitStack() as stack:
        staged = {home: stage(repo, home, commit, stack) for home in sorted(before)}
        plan = {home: {name: [version, checksum] for name, (_, _, version, checksum) in items.items()}
                for home, items in staged.items()}
        current = generations(repo, before)
        if state.get("moving"):
            require(state["moving"] == plan, "release-changed")
            for home, plugins in current.items():
                for name, version in plugins.items():
                    require(version in (before[home][name], plan[home][name][0]), "unexpected-generation")
        else:
            require(current == before, "generation-changed")
            backup(repo, head)
        recheck()
        require(runtime(repo) == state["runtime"], "native-binary-changed")
        state["moving"] = plan
        save()
        require(checkout(repo, commit) == (head, branch), "checkout-changed")
        if head != commit:
            git(repo, "merge", "--ff-only", "--no-overwrite-ignore", "--no-autostash", commit)
        require(checkout(repo, commit) == (commit, branch), "checkout-not-at-target")
        links(repo)
        # The working tree is a check, never a publication source. Ignored
        # interpreter output is normal on a host with running hooks.
        for items in staged.values():
            for source, _, _, checksum in items.values():
                paths = cache.launch_paths(source)
                require(paths and cache.digest(cache.tree_entries(source, source=True, paths=paths))
                        == checksum, "source-differs-from-archive")
        for home, items in staged.items():
            cache.select_home(home)
            for name, (_, bundle, version, checksum) in items.items():
                destination, _ = cache.check_destination("claude-harness", name, version, checksum)
                if destination.exists():
                    print(f"verified {name} {version} sha256={checksum}")
                else:
                    cache.install_bundle("claude-harness", name, bundle, checksum, commit)
        state["published"] = generations(repo, before, verify=True)
        save()
