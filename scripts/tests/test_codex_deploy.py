"""Step 1 with disposable Git, two fleets, real ASK/mailbox stores and synthetic rollouts."""

from contextlib import ExitStack
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import uuid


HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]
LIB = ROOT / "plugins/harness-formation/lib"
GUARD = ROOT / "plugins/harness-core/lib/codex_cache_safe.py"
PIN = Path("scripts/lib/codex_deploy_cli.version")
OTHER_CLI = "99.8.7"
NAMES = ("harness-core", "harness-formation")
MARKET = "claude-harness"
OLD = "0.1.0+codex.20261201000000"
NEW = "0.1.0+codex.20261202000000"
HIDDEN = "SYNTHETIC-DO-NOT-PRINT"


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data) + "\n")


def native():
    # The deployer may use only the native selector. No queues or pane input.
    home = Path(os.environ["CODEX_HOME"])
    config = json.loads((Path.home() / "fixture.json").read_text())
    args = sys.argv[2:]
    source = dict(sourceType="local")
    if args == ["--version"]:
        print("codex-cli", config.get("cli_version", (ROOT / PIN).read_text().strip()))
    elif args == ["plugin", "marketplace", "list", "--json"]:
        print(json.dumps(dict(marketplaces=[dict(name=MARKET, marketplaceSource=source)])))
    elif args == ["plugin", "list", "--json", "--marketplace", MARKET]:
        rows = []
        for name in NAMES:
            directory = home / "plugins/cache" / MARKET / name
            version = max(path.name for path in directory.iterdir() if path.is_dir())
            rows.append(dict(pluginId=name + "@" + MARKET, name=name, marketplaceName=MARKET,
                             marketplaceSource=source, installed=True, enabled=True,
                             source=dict(path=str(Path.home() / "repo/plugins" / name)), version=version))
        print(json.dumps(dict(installed=rows)))
    else:
        raise AssertionError("no launcher or queue allowed")


def driver():
    assert os.environ["FORMATION_TEST_FIXTURE"] == "1" and "TMUX" not in os.environ
    sys.path.insert(0, str(ROOT / "scripts"))
    import codex_deploy as app
    data = json.loads((Path.home() / "fixture.json").read_text())
    if data.get("missing_gate"):
        app.controls.LIB = Path.home() / "absent"
    app.time = mock.Mock()
    app.time.time.return_value = data["now"]
    jobs = data["jobs"]
    parents = {job["pid"]: job["pid"] - 1 for job in jobs}
    parents.update({job["pid"] - 1: 100 for job in jobs})

    def listing(*args, **kwargs):
        assert args[3:5] == ("list-panes", "-a")
        assert "pane_current_command" not in args[-1] and "capture" not in args[-1]
        return "\n".join(data["panes"])

    def executable(row):
        if data.get("other_image") == row["worker"]:
            return Path.home() / "other-native"
        return Path.home() / ".local/libexec/claude-harness-codex-real"

    if data.get("stop_after_publish"):
        install = app.cache.install_bundle

        def interrupted(*args):
            install(*args)
            raise OSError

        app.cache.install_bundle = interrupted

    with mock.patch.object(app.host, "processes", return_value=(parents, jobs)), \
            mock.patch.object(app.controls, "executable", executable), \
            mock.patch.object(app.host, "run", listing):
        sys.exit(app.main(sys.argv[2:]))


class Deploy(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.driver = HERE
        self.run_id = "fixture"
        self.repo = self.home / "repo"
        self.repo.mkdir()
        self.store = self.home / ".local/state/harness"
        self.profile = self.home / "codex"
        self.cache = self.profile / "plugins/cache" / MARKET
        self.fleets = [self.home / "east", self.home / "west"]
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.home), CODEX_HOME=str(self.profile),
                        HISTFILE="/dev/null",
                        FORMATION_TEST_FIXTURE="1", FORMATION_HOME=str(self.fleets[0]),
                        GIT_CONFIG_NOSYSTEM="1", PYTHONDONTWRITEBYTECODE="1")
        self.git("-c", "init.defaultBranch=dev", "init")
        write(self.repo / ".gitignore", "__pycache__/\n*.pyc\n")
        for name in ("harness-hook", "codex-cache-safe"):
            binary = self.repo / "plugins/harness-core/bin" / name
            write(binary, "#!/bin/bash\nexit 99\n")
            binary.chmod(0o755)
            link = self.home / ".local/bin" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(binary)
        fake = self.home / ".local/libexec/claude-harness-codex-real"
        import shlex
        write(fake, "#!/bin/bash\nexec " + shlex.join([sys.executable, "-IB", str(HERE), "native"]) +
              ' "$@"\n')
        fake.chmod(0o755)
        inventory = []
        for name in NAMES:
            source = self.repo / "plugins" / name
            inventory.append(dict(plugin_name=name, plugin_id=name + "@" + MARKET,
                                  marketplace=MARKET, source_path=str(source)))
            write(source / ".codex-plugin/plugin.json", dict(name=name, version=OLD))
            write(source / "hook", "old")
            shutil.copytree(source, self.cache / name / OLD)
        write(self.profile / "plugins/harness-local-inventory.json", inventory)
        self.original = self.commit("original")
        for folder in ("scripts/lib", "plugins/harness-core/lib", "plugins/harness-formation/lib"):
            shutil.copytree(ROOT / folder, self.repo / folder,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
        shutil.copy2(ROOT / "scripts/codex_deploy.py", self.repo / "scripts")
        for name in NAMES:
            source = self.repo / "plugins" / name
            write(source / ".codex-plugin/plugin.json", dict(name=name, version=NEW))
            write(source / "hook", "new")
        self.target = self.commit("reviewed")
        self.git("checkout", "--detach", self.original)
        write(self.repo / "plugins/harness-core/__pycache__/live.pyc", "ignored")
        self.data = dict(jobs=[], panes=[], now=1800000000)
        self.when = self.data["now"] + 1
        self.counter = 0
        self.fleets += [self.home / "probes-a", self.home / "probes-b"]
        self.add_worker(0)
        self.add_worker(1)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.repo, "-c", "user.name=fixture",
            "-c", "user.email=fixture@example.invalid", *args], env=self.env,
            stderr=subprocess.DEVNULL, text=True).strip()

    def commit(self, label):
        self.git("add", ".")
        self.git("commit", "-m", label)
        return self.git("rev-parse", "HEAD")

    def add_worker(self, i, probe=None, profile=None, failed=None):
        fleet = self.fleets[i]
        profile = profile or self.profile
        worker, parent = (probe, "fm-orch") if probe else (f"worker-{i}", f"parent-{i}")
        pane, route, pid = f"%{i + 10}", f"%{i + 20}", 301 + 10 * i
        spawn, thread = str(uuid.uuid4()), str(uuid.uuid4())
        path = profile / "sessions" / f"rollout-fixture-{thread}.jsonl"
        write(path, dict(type="session_meta", payload=dict(id=thread, source="cli", prompt=HIDDEN)))
        write(fleet / "formation/registry.jsonl", dict(id=worker, session_id=spawn, pane_id=pane,
              cli="codex", parent_id=parent, parent_pane=route, session_name="demo", briefing=HIDDEN))
        self.data["panes"] += [f"100|{pane}|{pid-1}|0|{worker}|codex|{parent}|{route}|",
                               f"100|{route}|{pid+1}|0|{parent}|claude|||"]
        self.counter += 1
        self.data["jobs"].append(dict(pid=pid, binary="claude-harness-codex-real",
            start=pid * 100 + self.counter, home=str(profile), fleet=str(fleet), socket="/private/fixture",
            mode="embedded", files=[str(path)], error=""))
        if probe or self.counter > 2:
            self.receipt(i, spawn, failed)

    def stop(self, *indices):
        for i in indices:
            self.data["jobs"] = [j for j in self.data["jobs"] if j["pid"] != 301 + 10 * i]
            self.data["panes"] = [p for p in self.data["panes"] if p.split("|")[1]
                                  not in (f"%{i+10}", f"%{i+20}")]
            write(self.fleets[i] / "formation/registry.jsonl", "")

    def receipt(self, i, nonce, failed=None):
        sys.path.insert(0, str(LIB.parent / "tests"))
        import test_codex_gate as fixture
        job = next(j for j in self.data["jobs"] if j["pid"] == 301 + 10 * i)
        path = Path(job["files"][0])
        thread = path.stem[-36:]
        rows = fixture.pair(thread, nonce)
        if i % 2:
            rows[5]["payload"]["item"]["command"][0] = "/opt/homebrew/bin/bash"
        if failed in ("deny", "allow"):
            rows[3 if failed == "deny" else 6]["payload"]["output"] = HIDDEN
        if failed == "thread":
            rows[1]["payload"]["thread_id"] = str(uuid.uuid4())
        ts = self.data["now"] - 100 if failed == "stale" else self.data["now"] + 1
        with path.open("a") as stream:
            for row in rows:
                row["timestamp"] = datetime.fromtimestamp(ts, timezone.utc).isoformat()
                stream.write(json.dumps(row) + "\n")

    def state(self):
        return json.loads((self.store / "codex-deploy" / (self.run_id + ".json")).read_text())

    def phase(self, phase, expected=0, *options):
        if phase == "announce":
            at = datetime.fromtimestamp(self.when, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            options = ("--at", at, *options)
        write(self.home / "fixture.json", self.data)
        command = [sys.executable, "-IB", self.driver, "driver", phase, "--repo", self.repo,
                   "--run", self.run_id, "--commit", self.target, *options]
        if phase == "switch":
            command = [sys.executable, "-IB", GUARD, "launch", "--with-deploy-lock", *command]
        call = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, env=self.env, timeout=40, cwd=self.home)
        self.assertNotIn(HIDDEN, call.stdout)
        self.assertNotIn(str(self.home), call.stdout)
        self.assertEqual(call.returncode, expected, (phase, call.stdout))
        return call.stdout

    def resolve(self, indices=(0, 1), *, action="resolve", wrong=False):
        for i in indices:
            fleet = self.fleets[i]
            event = json.loads((fleet / "requests/events.jsonl").read_text().splitlines()[-1])
            expected = event["question"].split()[-1]
            subprocess.run(["/bin/bash", "-euc", 'source "$1/requests.sh"; request_transition "$2" "$3" "$4" "$5"',
                            "fixture", LIB, event["request_id"], action, event["parent_id"],
                            "rejected" if wrong else expected], check=True, stdout=subprocess.DEVNULL,
                           env=dict(self.env, FORMATION_HOME=str(fleet)))

    def quiet(self, exceptions=()):
        options = []
        for i in exceptions:
            options.extend(("--exception", Path(self.data["jobs"][i]["files"][0]).stem[-36:]))
        self.phase("announce", 0, *options)
        self.resolve()
        stops = {0, 1} - set(exceptions)
        self.stop(*stops)
        self.data["now"] += 3
        self.assertIn(f"stopped={len(stops)}/{len(stops)}", self.phase("quiet"))

    def probe(self):
        ids = self.state()["probe_ids"]
        for i, (home, worker) in enumerate(ids.items(), 2):
            self.add_worker(i, worker, Path(home))
        self.assertIn(f"probe passed={len(ids)}/{len(ids)}", self.phase("probe"))
        self.stop(*range(2, 2 + len(ids)))

    def reopen(self):
        self.probe()
        self.phase("reopen")
        self.add_worker(0)
        self.add_worker(1)
        self.resolve()
        self.assertIn("respawned=2/2", self.phase("report"))

    def test_inventory(self):
        self.assertIn("covered=2/2", self.phase("inventory"))
        self.data["missing_gate"] = True
        self.assertIn("startup-gate-required", self.phase("announce", 3))
        self.data["missing_gate"] = False
        self.assertFalse(self.store.exists())
        self.assertFalse((self.fleets[0] / "requests").exists())
        self.data["jobs"].append(dict(pid=700, binary="codex", error="unreadable-process", files=[]))
        self.assertIn("covered=2/3", self.phase("inventory", 3))
        self.assertIn("inventory-gap", self.phase("announce", 3))
        self.data["jobs"].pop()
        self.data["jobs"][1]["mode"] = "shared"
        self.assertIn("shared-server-unverified", self.phase("inventory", 3))
        self.data["jobs"][1]["mode"] = "embedded"
        write(self.profile / "plugins/harness-local-inventory.json", [])
        self.assertIn("covered=0/2 unknown=2", self.phase("inventory", 3))
        print("inventory 2/2, unowned and shared held 2/2, missing gate 1/1, missing generation 2/2, read-only 2/2")

    def test_cli_pin(self):
        pin = (ROOT / PIN).read_text().strip()
        self.data["cli_version"] = OTHER_CLI
        self.assertIn(f"codex-cli-{pin}-required", self.phase("announce", 3))
        self.assertFalse((self.fleets[0] / "requests").exists())
        self.data["cli_version"] = pin
        self.quiet()
        self.assertEqual(self.state()["runtime"]["version"], pin)
        self.data["cli_version"] = OTHER_CLI
        self.assertIn(f"codex-cli-{pin}-required", self.phase("switch", 3))
        self.data["cli_version"] = pin
        native = self.home / ".local/libexec/claude-harness-codex-real"
        original = native.read_bytes()
        native.write_bytes(original + b"\n")
        self.assertIn("native-binary-changed", self.phase("switch", 3))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.original)
        self.assertFalse((self.cache / NAMES[0] / NEW).exists())
        native.write_bytes(original)
        self.assertIn(f"codex-cli={pin} native_sha256=", self.phase("switch"))
        self.data["cli_version"] = OTHER_CLI
        self.assertIn(f"codex-cli-{pin}-required", self.phase("probe", 3))
        self.data["cli_version"] = pin
        self.reopen()
        print("wrong CLI held before ASK, switch and probe 3/3, binary drift held 1/1, recovery 2/2")

    def test_release_record(self):
        self.git("checkout", "--detach", self.target)
        write(self.repo / PIN, OTHER_CLI + "\n")
        self.target = self.commit("reviewed new CLI pin")
        kit = self.home / "next-kit"
        shutil.copytree(self.repo, kit, ignore=shutil.ignore_patterns(".git"))
        self.git("checkout", "--detach", self.original)
        self.assertIn("wrong-release-kit", self.phase("announce", 3))
        self.driver = kit / "scripts/tests" / HERE.name
        self.driver.parent.mkdir()
        shutil.copy2(HERE, self.driver)
        self.assertIn(f"codex-cli-{OTHER_CLI}-required", self.phase("announce", 3))
        self.data["cli_version"] = OTHER_CLI
        self.phase("announce")
        self.assertEqual(self.state()["runtime"]["version"], OTHER_CLI)
        print("stale release kit and old CLI held 2/2, reviewed version change accepted 1/1")

    def second_home(self):
        second = self.home / "other-profile"
        shutil.copytree(self.profile, second)
        job = self.data["jobs"][1]
        job.update(home=str(second), files=[str(second / "sessions" / Path(job["files"][0]).name)])
        return second

    def test_two_homes(self):
        second = self.second_home()
        self.assertIn("homes=2/2", self.phase("inventory"))
        self.quiet()
        output = self.phase("switch")
        self.assertEqual(output.count("published harness-"), 4)
        runbook = (ROOT / "docs/runbooks/codex-deploy.md").read_text()
        spawn = next(line.strip() for line in runbook.splitlines()
                     if "formation spawn" in line and "${PROBE:?" in line)
        self.assertRegex(spawn, r'formation spawn --cli codex --model [\w.-]+ --effort \w+ ')
        self.assertEqual(output.count("formation spawn "), 2)
        lines = output.splitlines()
        for worker in self.state()["probe_ids"].values():
            index = next(i for i, line in enumerate(lines) if line.startswith(f"probe={worker} "))
            self.assertEqual(lines[index + 1], spawn.replace('"${PROBE:?printed probe ID required}"', worker))
        self.probe()
        self.phase("reopen")
        self.add_worker(0)
        self.add_worker(1, profile=second)
        self.resolve()
        self.assertIn("respawned=2/2", self.phase("report"))
        print("homes 2/2, shared ledger, publications 4/4, owner probes 2/2, fresh starts 2/2")

    def test_kit_and_version(self):
        self.git("checkout", "--detach", self.target)
        write(self.repo / "scripts/codex_deploy.py", "old tool")
        self.target = self.commit("wrong tool")
        self.git("checkout", "--detach", self.original)
        self.assertIn("wrong-release-kit", self.phase("announce", 3))
        self.assertFalse((self.fleets[0] / "requests").exists())
        self.target = self.git("rev-parse", self.target + "^")
        self.held_switch()
        print("unreviewed kit refused before ASK 1/1, reused source version refused before move 1/1")

    def held_switch(self, exceptions=()):
        reviewed = self.target
        self.git("checkout", "--detach", reviewed)
        write(self.repo / "plugins/harness-core/.codex-plugin/plugin.json", dict(name=NAMES[0], version=OLD))
        self.target = self.commit("changed bytes under existing version")
        self.git("checkout", "--detach", self.original)
        self.quiet(exceptions)
        self.assertIn("version-reuse", self.phase("switch", 3))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.original)
        roster = {row["worker"]: row for row in self.state()["before"]}
        self.target, self.run_id, self.when = reviewed, "recovery", self.data["now"] + 1
        return roster

    def recover(self, *options):
        self.assertIn("inventory covered=0/0", self.phase("inventory"))
        self.assertIn("parents=0/2", self.phase("announce", 0, "--carry", "fixture", *options))
        self.resolve()
        self.data["now"] += 3
        self.assertIn("stopped=2/2", self.phase("quiet"))
        self.phase("switch")
        self.probe()
        self.phase("reopen")

    def test_carry(self):
        second = self.second_home()
        old = self.held_switch()["worker-0"]
        self.recover()
        self.resolve()
        self.assertIn("respawned=0/2", self.phase("report", 3))
        self.add_worker(0)
        self.add_worker(1, profile=second)
        job = self.data["jobs"][0]
        fresh = job.copy()
        job["start"] = old["start"]
        self.assertIn("missing=1 failed=0 unknown=1 live=1/2", self.phase("report", 3))
        job.update(fresh)
        job["files"] = [old["path"]]
        spawn = json.loads((self.fleets[0] / "formation/registry.jsonl").read_text())["session_id"]
        self.receipt(0, spawn)
        self.assertIn("missing=1 failed=0 unknown=1 live=1/2", self.phase("report", 3))
        job.update(fresh)
        self.assertIn("respawned=2/2", self.phase("report"))
        print("carry stopped 2/2 from inventory 0/0, missing, old process and resumed thread held 3/3, "
              "homes 2/2, fresh 2/2")

    def test_carry_departed_exception(self):
        self.held_switch((0,))
        self.stop(0)
        self.recover()
        self.resolve()
        self.add_worker(1)
        self.assertIn("respawned=1/2 exceptions=0/0 retired=0/2 missing=1", self.phase("report", 3))
        self.add_worker(0)
        self.assertIn("respawned=2/2", self.phase("report"))
        print("departed exception missing 1/2 held, fresh 2/2")

    def test_carry_all_exceptions(self):
        self.held_switch((0, 1))
        self.stop(0, 1)
        self.recover()
        self.resolve()
        self.assertIn("respawned=0/2 exceptions=0/0 retired=0/2 missing=2", self.phase("report", 3))
        self.add_worker(0)
        self.add_worker(1)
        self.assertIn("respawned=2/2", self.phase("report"))
        print("departed exceptions 2/2, zero live held 1/1, fresh 2/2")

    def test_carry_live_exception(self):
        old = self.held_switch((0,))
        thread = old["worker-0"]["thread"]
        options = ("--carry", "fixture", "--exception", thread)
        self.data["jobs"][0]["start"] += 1
        self.assertIn("carried-thread-live", self.phase("announce", 3, *options))
        self.data["jobs"][0]["start"] -= 1
        self.assertIn("parents=0/2", self.phase("announce", 0, *options))
        self.resolve()
        self.data["now"] += 3
        self.assertIn("stopped=1/1 exceptions=1/1", self.phase("quiet"))
        self.phase("switch")
        self.probe()
        self.assertIn("exception-control-required", self.phase("reopen", 3))
        self.receipt(0, self.state()["challenges"][thread])
        self.phase("reopen")
        self.resolve()
        self.add_worker(1)
        self.assertIn("respawned=1/2 exceptions=1/1 retired=0/2", self.phase("report"))
        print("changed exception and missing challenge held 2/2, kept 1/2 plus fresh 1/2")

    def test_carry_retirement(self):
        old = self.held_switch((1,))["worker-1"]
        self.stop(1)
        options = ("--carry", "fixture", "--retire")
        self.assertIn("unknown-retirement", self.phase("announce", 3, *options, str(uuid.uuid4()), "done"))
        self.phase("announce", 2, *options, old["thread"], "")
        self.phase("announce", 2, *options, old["thread"], "done", "--retire", old["thread"], "other")
        self.recover("--retire", old["thread"], "no-open-items")
        events = (self.fleets[1] / "requests/events.jsonl").read_text().splitlines()
        disposition = f"retire=worker-1@{old['pane']}/{old['thread']} reason=no-open-items"
        self.assertEqual(sum(disposition in row["question"] for row in map(json.loads, events)
                             if row["event"] == "ask"), 2)
        self.resolve((0,))
        self.add_worker(0)
        self.assertIn("restarts-unconfirmed", self.phase("report", 3))
        self.resolve((1,))
        result = self.phase("report")
        self.assertIn("respawned=1/2", result)
        self.assertIn("retired=1/2", result)
        self.assertIn("worker=worker-1 retired_by=parent-1 reason=no-open-items", result)
        self.assertIn("missing=0 failed=0 unknown=0 live=1/1", result)
        self.add_worker(1)
        self.assertIn("unknown=1", self.phase("report", 3))
        print("carry respawned 1/2, parent-retired 1/2, live 1/1, bound ASKs 2/2, invalid retirements refused 3/3, "
              "missing parent confirmation and unexpected return held 2/2")

    def test_refuse_carry(self):
        self.quiet()
        self.run_id, self.when = "recovery", self.data["now"] + 1
        self.phase("announce", 2, "--carry", "../fixture")
        self.assertIn("carry-run-not-found", self.phase("announce", 3, "--carry", "absent"))
        self.assertIn("carry-run-not-held", self.phase("announce", 3, "--carry", "fixture"))
        folder = self.store / "codex-deploy"
        old = json.loads((folder / "fixture.json").read_text())
        write(folder / "elsewhere.json", dict(old, host="elsewhere", held=True))
        self.assertIn("carry-host-mismatch", self.phase("announce", 3, "--carry", "elsewhere"))
        write(folder / "fixture.json", dict(old, held=True))
        self.assertIn("carry-hold-unverified", self.phase("announce", 3, "--carry", "fixture"))
        self.assertFalse((folder / "recovery.json").exists())
        print("invalid ID, missing, quiet-only, other-host and edited held flag refused 5/5, new states 0/5")

    def test_carry_evidence(self):
        self.held_switch()
        folder = self.store / "codex-deploy"
        path = folder / "fixture.json"
        source = json.loads(path.read_bytes())
        before = source["before"]
        for change, reason in (
                (dict(moving={}), "carry-run-not-held"),
                (dict(published={}), "carry-run-not-held"),
                (dict(repo=str(self.home)), "carry-repo-mismatch"),
                (dict(exceptions=before), "carry-hold-unverified"),
                (dict(before=[]), "carry-empty-roster"),
                (dict(before=before[:1]), "carry-hold-unverified"),
                (dict(before=[dict(row, start=7) for row in before]), "carry-hold-unverified")):
            write(path, dict(source, **change))
            self.assertIn(reason, self.phase("announce", 3, "--carry", "fixture"))
        write(path, source)
        mailbox = self.fleets[1] / "mailbox/log.jsonl"
        parked = mailbox.rename(mailbox.with_name("offline"))
        self.assertIn("carry-hold-unverified", self.phase("announce", 3, "--carry", "fixture"))
        parked.rename(mailbox)
        events = self.fleets[0] / "requests/events.jsonl"
        lines = events.read_text().splitlines(keepends=True)
        write(events, lines[0])
        self.assertIn("carry-announce-unconfirmed", self.phase("announce", 3, "--carry", "fixture"))
        self.assertFalse((folder / "recovery.json").exists())
        self.assertFalse((folder / "fixture.carried").exists())
        write(events, "".join(lines))
        self.assertIn("parents=0/2", self.phase("announce", 0, "--carry", "fixture"))
        print("moving, published and other checkout refused 3/3, roster edits refused 4/4, "
              "missing HOLD or unconfirmed source refused 2/2, restored approvals 2/2")

    def test_carry_consumes_source(self):
        self.quiet()
        path = self.store / "codex-deploy/fixture.json"
        source = self.state()
        for rows, reason in (([], "approval-roster-empty"), (source["before"][:1], "approval-not-requested")):
            write(path, dict(source, before=rows))
            self.assertIn(reason, self.phase("switch", 3))
        write(path, source)
        link = self.home / ".local/bin/harness-hook"
        parked = link.rename(link.with_name("offline"))
        self.assertIn("dispatcher-mismatch", self.phase("switch", 3))
        parked.rename(link)
        self.run_id, self.when = "recovery", self.data["now"] + 1
        for _ in range(2):
            self.assertIn("parents=0/2", self.phase("announce", 0, "--carry", "fixture"))
        self.run_id = "other-recovery"
        self.assertIn("carry-run-consumed", self.phase("announce", 3, "--carry", "fixture"))
        self.run_id = "fixture"
        self.assertIn("run-consumed", self.phase("switch", 3))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.original)
        print("source roster truncations refused 2/2, same recovery announced 2/2, "
              "second carry and source switch refused 2/2, moves 0/1")

    def test_conflicting_locks(self):
        self.phase("announce")
        self.resolve()
        self.stop(0, 1)
        for path in (self.store / "codex-deploy.lock", self.fleets[0] / "formation"):
            fd = os.open(path, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.phase("quiet", 2)
                self.assertFalse(self.state().get("quiet"))
            finally:
                os.close(fd)
        self.phase("quiet")
        print("publisher and parent handoff conflicts held 2/2, quiet after lock release 1/1")

    def test_protocol(self):
        self.phase("quiet", 3)
        self.phase("announce")
        self.phase("announce")
        self.assertEqual(len((self.fleets[0] / "mailbox/log.jsonl").read_text().splitlines()), 1)
        self.resolve((0,))
        self.stop(0)
        self.assertIn("not-quiet", self.phase("quiet", 3))
        self.stop(1)
        self.assertIn("parents=1/2", self.phase("quiet", 3))
        self.phase("switch", 3)
        self.resolve((1,))
        self.phase("quiet")
        self.assertIn("wait-for-quiet-and-window", self.phase("switch", 3))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.original)
        self.data["now"] += 2
        self.phase("probe", 3)
        self.assertEqual(self.phase("switch").count("published harness-"), 2)
        self.assertNotIn("published harness-", self.phase("switch"))
        for name in NAMES:
            self.assertTrue((self.cache / name / OLD).exists())
            self.assertEqual((self.cache / name / NEW / "hook").read_text(), "new")
            self.assertFalse((self.cache / name / NEW / "__pycache__").exists())
        self.phase("reopen", 3)
        self.probe()
        self.phase("probe")
        self.phase("reopen")
        self.phase("reopen")
        self.assertIn("respawned=0/2", self.phase("report", 3))
        self.add_worker(0)
        self.resolve((0,))
        self.assertIn("respawned=1/2", self.phase("report", 3))
        self.add_worker(1)
        self.assertIn("restarts-unconfirmed", self.phase("report", 3))
        self.resolve((1,))
        self.assertIn("respawned=2/2 exceptions=0/0", self.phase("report"))
        self.assertEqual(len((self.fleets[0] / "mailbox/log.jsonl").read_text().splitlines()), 2)
        print("announced 2/2, quiet 2/2, archive-only publish 2/2, owner probe 1/1, respawned 2/2, duplicates 0/4")

    def test_declined(self):
        self.phase("announce")
        self.resolve((0,), action="ack")
        self.resolve((1,))
        self.stop(0, 1)
        self.assertIn("parents=1/2", self.phase("quiet", 3))
        self.phase("announce", 0, "--retry")
        self.resolve((0,), wrong=True)
        self.phase("quiet", 3)
        self.phase("announce", 0, "--retry")
        self.resolve((0,))
        self.phase("quiet")
        self.assertEqual(len((self.fleets[1] / "mailbox/log.jsonl").read_text().splitlines()), 1)
        print("ACK and wrong consent held 2/2, unchanged parent not re-asked 1/1")

    def test_arrival(self):
        self.quiet()
        self.add_worker(0)
        self.assertIn("not-quiet", self.phase("switch", 3))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.original)
        self.data["panes"][0] = self.data["panes"][0].replace("parent-0", "other")
        self.assertIn("owner-mismatch", self.phase("inventory", 3))
        self.data["panes"][0] = self.data["panes"][0].replace("other", "parent-0") + str(uuid.uuid4())
        self.assertIn("startup-gate-held", self.phase("inventory", 3))
        print("early arrival, changed parent, held startup rejected 3/3")

    def test_probe_and_retry(self):
        self.quiet()
        self.phase("switch")
        self.phase("probe", 3)
        self.add_worker(2, "other-probe")
        self.phase("probe", 3)
        self.stop(2)
        self.add_worker(2, self.state()["probe_ids"][str(self.profile)], failed="deny")
        self.assertIn("passed=0/1", self.phase("probe", 3))
        self.phase("reopen", 3)
        self.receipt(2, str(uuid.uuid4()))
        self.data["other_image"] = self.state()["probe_ids"][str(self.profile)]
        write(self.home / "other-native", "different executable")
        self.assertIn("passed=0/1", self.phase("probe", 3))
        del self.data["other_image"]
        self.phase("probe")
        self.phase("reopen", 3)
        self.stop(2)
        self.phase("reopen")
        print("missing, wrong, failed and different-binary probes held 4/4, gate retry 1/1, live probe held 1/1")

    def test_failed_restart(self):
        old_spawn = json.loads((self.fleets[0] / "formation/registry.jsonl").read_text())["session_id"]
        self.quiet()
        self.phase("switch")
        self.probe()
        self.phase("reopen")
        self.resolve()
        self.add_worker(0, failed="allow")
        self.add_worker(1, failed="thread")
        self.assertIn("respawned=0/2", self.phase("report", 3))
        self.stop(0, 1)
        self.add_worker(0, failed="stale")
        self.add_worker(1)
        self.assertIn("respawned=1/2", self.phase("report", 3))
        self.stop(0)
        self.add_worker(0)
        registry = self.fleets[0] / "formation/registry.jsonl"
        row = json.loads(registry.read_text())
        write(registry, dict(row, session_id=old_spawn))
        self.assertIn("missing=1 failed=0 unknown=1", self.phase("report", 3))
        write(registry, row)
        self.data["other_image"] = "worker-0"
        self.assertIn("native_sha256=unknown pair=unverified", self.phase("report", 3))
        write(self.home / "other-native", "different executable")
        self.assertIn("respawned=1/2", self.phase("report", 3))
        del self.data["other_image"]
        self.phase("report")
        self.add_worker(2, "extra")
        self.assertIn("unknown=1", self.phase("report", 3))
        print("failed ALLOW, wrong thread, stale proof, reused ID and extra worker held 5/5, live verified 2/2")
        print("unreadable and mismatched worker images held 2/2")

    def test_exception(self):
        thread = Path(self.data["jobs"][0]["files"][0]).stem[-36:]
        self.phase("announce", 3, "--exception", str(uuid.uuid4()))
        self.phase("announce", 0, "--exception", thread)
        self.resolve()
        self.stop(1)
        self.data["jobs"][0]["start"] += 1
        self.assertIn("exception-changed", self.phase("quiet", 3))
        self.data["jobs"][0]["start"] -= 1
        self.phase("quiet")
        self.data["now"] += 2
        self.phase("switch")
        self.probe()
        self.assertIn("exception-control-required", self.phase("reopen", 3))
        # The tail window begins partway through an old record, less than 1 MiB into the log.
        with Path(self.data["jobs"][0]["files"][0]).open("a") as stream:
            stream.write(json.dumps({"type": "response_item", "payload": {"text": "x" * (8 * 1024 * 1024)}}) + "\n")
        self.receipt(0, self.state()["challenges"][thread])
        self.data["other_image"] = "worker-0"
        write(self.home / "other-native", "different executable")
        self.assertIn("exception-control-required", self.phase("reopen", 3))
        del self.data["other_image"]
        self.phase("reopen")
        self.add_worker(1)
        self.resolve()
        self.assertIn("respawned=1/2 exceptions=1/1", self.phase("report"))
        print("unnamed, changed and different-binary exceptions held 3/3, missing pair held 1/1, "
              "restarted 1/2 plus proved exception 1/1")

    def test_conflict(self):
        self.quiet()
        # A mismatch on the last plugin must block the first rename and checkout move.
        record = self.store / "codex-generations" / MARKET / NAMES[1] / (NEW + ".sha256")
        write(record, "f" * 64)
        self.assertIn("different bytes", self.phase("switch", 2))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.original)
        self.assertFalse((self.cache / NAMES[0] / NEW).exists())
        self.assertEqual(record.read_text(), "f" * 64)
        print("conflicting ledger held 1/1, checkout unchanged 1/1, accidental publication 0/2")

    def test_interrupted_publication(self):
        self.quiet()
        self.data["stop_after_publish"] = True
        self.phase("switch", 2)
        first = self.cache / NAMES[0] / NEW
        inode = first.stat().st_ino
        self.assertFalse((self.cache / NAMES[1] / NEW).exists())
        self.phase("probe", 3)
        self.data["stop_after_publish"] = False
        self.assertEqual(self.phase("switch").count("published harness-"), 1)
        self.assertEqual(first.stat().st_ino, inode)
        self.assertTrue((self.cache / NAMES[1] / NEW).is_dir())
        print("partial publication retained 1/1, only missing generation resumed 1/1")

    def test_forward_recovery(self):
        self.quiet()
        self.phase("switch")
        self.reopen()
        superseding = "0.1.0+codex.20261203000000"
        broken = self.target
        for name in NAMES:
            source = self.repo / "plugins" / name
            write(source / "hook", "old")
            write(source / ".codex-plugin/plugin.json", dict(name=name, version=superseding))
        self.target = self.commit("reviewed forward repair")
        self.git("checkout", "--detach", broken)
        self.run_id = "recovery"
        self.when = self.data["now"] + 1
        self.quiet()
        self.phase("switch")
        self.assertIn(superseding, self.phase("inventory"))
        for name in NAMES:
            generations = self.cache / name
            self.assertEqual([(generations / version / "hook").read_text()
                              for version in (OLD, NEW, superseding)], ["old", "new", "old"])
        self.reopen()
        print("forward recovery selected 2/2, earlier bundles retained 4/4, fresh starts 2/2")


class Discovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path[:0] = [str(ROOT / "scripts/lib"), str(LIB)]
        import codex_deploy_host
        cls.host = codex_deploy_host

    def test_worker_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(HOME=tmp, HISTFILE="/dev/null", FORMATION_TEST_FIXTURE="1", FORMATION_HOME=tmp + "/formation")
            with subprocess.Popen(["/bin/bash", "-c", "echo ready; read -r -t 30"], env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
                self.assertEqual(child.stdout.readline(), b"ready\n")
                row = dict(pid=child.pid, start=self.host.start(child.pid))
                self.assertTrue(self.host.executable(row).samefile("/bin/bash"))
                row["start"] += 1
                with self.assertRaises(ValueError):
                    self.host.executable(row)
        print("running executable identified 1/1, reused PID held 1/1")

    def test_process_table(self):
        table = (b"31 30 501 S /opt/claude-harness-codex-real\n32 1 501 S /bin/codex\n"
                 b"33 1 501 S /bin/codex\n34 1 502 S /bin/codex\n35 1 501 S /bin/codex-code-mode-host")
        data = {31: [b"codex", b"--no-daemon", HIDDEN.encode()],
                32: [b"codex", b"app-server", b"daemon", b"pid-update-loop"],
                33: [b"codex", b"app-server", b"--listen", HIDDEN.encode()]}

        def args(pid):
            return len(data[pid]), b"\0".join(data[pid] + [
                b"HOME=/home/demo", b"CODEX_HOME=/profiles/test", b"FORMATION_HOME=/fleet",
                b"TMUX=/mux,100,0", b"EXTRA=" + HIDDEN.encode(), b""])

        with mock.patch.object(self.host, "run", return_value=table), \
                mock.patch.object(self.host.sys, "platform", "darwin"), \
                mock.patch.object(self.host.os, "getuid", return_value=501), \
                mock.patch.object(self.host.darwin_process, "process_args", args), \
                mock.patch.object(self.host, "start", return_value=123), \
                mock.patch.object(self.host, "rollout_fds", return_value={31: [], 33: [], 34: []}):
            _, jobs = self.host.processes()
        self.assertEqual([job["pid"] for job in jobs], [31, 33, 34])
        self.assertEqual(jobs[0]["mode"], "embedded")
        self.assertEqual(jobs[1]["mode"], "shared")
        self.assertEqual(jobs[2]["error"], "unreadable-process")
        self.assertNotIn(HIDDEN, json.dumps(jobs))
        print("embedded, shared and foreign processes 3/3, supervisors excluded 2/2, private fields 0/3")

    def test_linux_procfs(self):
        names = ("codex", "codex-app-server", "codex-tui", "ordinary-helper",
                 "codex-code-mode-host", "future-client", "claude-harness-codex-real")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            table = []
            for pid, name in enumerate(names, 21):
                process = root / "proc" / str(pid)
                table.append(f"{pid} 1 {os.getuid()} S {name[:15]}")
                (process / "fd").mkdir(parents=True)
                (process / "exe").symlink_to(root / "bin" / name)
                write(process / "stat", f"{pid} ({name[:15]}) S 1 " + "0 " * 17 + f"{pid * 100} 0")
                flag = "app-server" if pid == 22 else "--no-daemon"
                write(process / "cmdline", f"{name}\0{flag}\0{HIDDEN}\0")
                write(process / "environ", f"HOME={root}\0CODEX_HOME={root}/codex\0EXTRA={HIDDEN}\0")
                if pid in (21, 22, 23, 26):
                    rollout = root / "codex/sessions/2026/12/23" / f"rollout-test-{uuid.uuid4()}.jsonl"
                    write(rollout, HIDDEN)
                    (process / "fd/5").symlink_to(rollout)
            with mock.patch.object(self.host, "PROC", root / "proc"), \
                    mock.patch.object(self.host.sys, "platform", "linux"), \
                    mock.patch.object(self.host, "run", return_value="\n".join(table).encode()):
                parents, jobs = self.host.processes()
                found = {job["pid"]: job for job in jobs}
                self.assertEqual(set(found), {21, 22, 23, 26, 27})
                self.assertEqual(found[22]["binary"], "codex-app-server")
                self.assertEqual(found[22]["start"], 2200)
                self.assertEqual(found[22]["mode"], "shared")
                self.assertEqual(found[26]["error"], "unrecognized-rollout-owner")
                self.assertNotIn(HIDDEN, json.dumps(jobs))
                rows = self.host.reconcile(parents, jobs, {}, [])
                self.assertEqual(len(rows), 5)
                self.assertTrue(all(row["error"] for row in rows))
                (root / "proc/22/exe").unlink()
                _, jobs = self.host.processes()
                self.assertEqual(next(job for job in jobs if job["pid"] == 22)["error"], "unreadable-process")
        print("Linux procfs truncated binaries 2/2, unrelated/helper excluded 2/2, "
              "renamed owner and unreadable executable held 2/2")
        if sys.platform == "linux":
            with tempfile.TemporaryDirectory() as tmp, ExitStack() as cleanup:
                children = []
                env = dict(HOME=tmp, HISTFILE="/dev/null", FORMATION_TEST_FIXTURE="1", FORMATION_HOME=tmp + "/formation",
                           CODEX_HOME=tmp + "/codex")
                for name in names[:4]:
                    # A renamed multicall sleep can exit before discovery. Bash waits on our pipe.
                    binary = shutil.copy2("/bin/bash", Path(tmp) / name)
                    child = cleanup.enter_context(subprocess.Popen(
                        [binary, "-c", "echo ready; read -r -t 30"], env=env,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE))
                    self.assertEqual(child.stdout.readline(), b"ready\n")
                    self.assertEqual(Path(f"/proc/{child.pid}/comm").read_text().strip(), name[:15])
                    children.append(str(child.pid))
                # Restrict discovery to our own children, including on slim images without ps.
                table = b"".join(f"{pid} {os.getpid()} {os.getuid()} S ".encode()
                                 + Path(f"/proc/{pid}/comm").read_bytes() for pid in children)
                with mock.patch.object(self.host, "run", return_value=table):
                    _, jobs = self.host.processes()
                self.assertEqual({job["binary"] for job in jobs}, set(names[:3]))
            print("native Linux process discovery 3/3, unrelated 15-byte name excluded 1/1")

    def test_dead_tmux_socket(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, clear=True, HOME=tmp, PATH=tmp):
            tmux = Path(tmp) / "tmux"
            write(tmux, """#!/bin/sh
case "$2" in
    */dead) echo "no server running on $2" >&2; exit 1 ;;
    */missing) echo "error connecting to $2 (No such file or directory)" >&2; exit 1 ;;
    */refused) echo "error connecting to $2 (Connection refused)" >&2; exit 1 ;;
    */live) echo '100|%7|200|0|worker|codex|parent|%8|' ;;
    */denied) echo "error connecting to $2 (Permission denied)" >&2; exit 1 ;;
    *) echo "server exited unexpectedly" >&2; exit 1 ;;
esac
""")
            tmux.chmod(0o755)
            dead = tmp + "/dead"
            Path(dead).touch()
            job = dict(pid=301, socket=dead, files=[], error="")
            with mock.patch.object(self.host, "processes", return_value=({}, [job])):
                rows = self.host.scan([], [tmp + "/live", tmp + "/missing", tmp + "/refused"])
            self.assertCountEqual([(r["pid"], r.get("pane"), r["error"]) for r in rows],
                                  [(301, None, "unowned"), (200, "%7", "pane-without-process")])
            for name in ("denied", "broken"):
                with self.subTest(name=name), self.assertRaises(subprocess.CalledProcessError):
                    self.host.read_panes([tmp + "/" + name])

    def test_private_tmux(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            socket = str(Path(tmp) / "tmux")
            env = dict(HOME=tmp, PATH=os.environ["PATH"], HISTFILE="/dev/null",
                       FORMATION_HOME=tmp, FORMATION_TEST_FIXTURE="1")

            def mux(*args):
                return subprocess.check_output(["tmux", "-f", "/dev/null", "-S", socket, *args],
                                               text=True, env=env, timeout=5).strip()

            pane = mux("new-session", "-d", "-P", "-F", "#{pane_id}", "sleep 60")
            try:
                route = mux("new-window", "-d", "-P", "-F", "#{pane_id}", "sleep 60")
                mux("set-option", "-pt", route, "@formation_identity_locked", "parent")
                for option, value in (("identity_locked", "worker"), ("cli", "codex"),
                                      ("parent_id", "parent"), ("parent_pane", route)):
                    mux("set-option", "-pt", pane, "@formation_" + option, value)
                with mock.patch.dict(os.environ, env, clear=True):
                    panes = self.host.read_panes([socket])
                info = panes[socket, pane]
                self.assertEqual(info["worker"], "worker")
                pid = info["root"]
                registry = [dict(worker="worker", parent="parent", pane=pane, route=route,
                                 fleet=tmp, spawn=str(uuid.uuid4()))]
                job = dict(pid=pid, socket=socket, fleet=tmp, mode="embedded")
                self.assertEqual(self.host.bind(job, {pid: info["server"]}, panes, registry), "")
                self.assertEqual(self.host.bind(job, {pid: 1}, panes, registry), "unowned")
                print("private tmux locked route and process ancestry 2/2")
            finally:
                mux("kill-server")


if __name__ == "__main__":
    if sys.argv[1:2] == ["native"]:
        native()
    elif sys.argv[1:2] == ["driver"]:
        driver()
    else:
        unittest.main()
