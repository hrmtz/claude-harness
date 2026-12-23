"""Local Docker only. The session reader and synthetic corpus never share a mount."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

from codex_blocks import parse_batches
from evidence import Invalid, encode, parse, require, sha
from gen_inputs import FIXTURE_BLOB, FIXTURE_SHA256, verify_fixture

PROTO = Path(__file__).resolve().parents[1]
REPO = PROTO.parents[1]
SOURCE_FILES = ("hooks/bash_command_guard.sh", "hooks/lib.sh", "lib/portable.sh",
                "hooks/guard_heredocs.py", "hooks/credential_patterns.sh", "hooks/credential_file_read_guard.sh")


def image_tag():
    digest = sha((PROTO / "harness" / "Dockerfile").read_bytes())
    return "hook-runner-7b:" + digest, digest


def failed(step, program, rc):
    # Only fixed step names and executables. Exceptions can include the entire argv.
    print(f"step={step} argv[0]={program} rc={rc}", file=sys.stderr, flush=True)


def checked(step, argv, **kwargs):
    try:
        return subprocess.run(argv, capture_output=True, check=True, **kwargs).stdout
    except subprocess.CalledProcessError as error:
        failed(step, argv[0], error.returncode)
    except OSError as error:
        failed(step, argv[0], f"unavailable errno={error.errno}")
    raise Invalid("subprocess-failed")


def git(step, *args):
    return checked(step, ["git", "-C", REPO, *args]).decode().strip()


def source_comparison(frozen, head):
    result = {}
    for name in SOURCE_FILES:
        path = Path("plugins/harness-core") / name
        require((frozen / path).resolve().is_relative_to(frozen.resolve()), "source-path")
        actual = (frozen / path).read_bytes()
        # Read the committed blob, with the final newline intact, even in a dirty checkout.
        original = checked("head-source", ["git", "-C", REPO, "cat-file", "blob", f"{head}:{path}"])
        result[name] = {"frozen_sha256": sha(actual), "head_sha256": sha(original), "equal": actual == original}
    return result


def bind(src, dst):
    return ["--mount", f"type=bind,src={src},dst={dst},readonly"]


class StaticParser:
    def __init__(self, scratch):
        self.env = {"PATH": os.environ["PATH"], "HOME": str(scratch), "TMPDIR": str(scratch)}
        mac = sys.platform == "darwin"
        require(mac or sys.platform == "linux", "platform")
        socket = Path.home() / ".colima/default/docker.sock" if mac else Path("/var/run/docker.sock")
        require(socket.is_socket(), "local-docker")
        self.docker = ["docker", "--host", "unix://" + str(socket)]
        self.priority = [] if mac else ["nice", "-n", "19", "ionice", "-c3"]
        tag, digest = image_tag()
        fmt = '{{.Id}} {{.Architecture}} {{index .Config.Labels "stage7.dockerfile"}}'
        image, arch, label = self.call("image-inspect", "image", "inspect", "--format", fmt, tag).decode().strip().split(" ", 2)
        require(label == digest, "stale-image")
        require(arch in ("arm64", "amd64") and re.fullmatch(r"sha256:[0-9a-f]{64}", image), "image")
        self.image, self.arch, self.digest = image, arch, digest
        self.base = ["run", "--rm", "--pull", "never", "--init", "--network", "none",
                     "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                     "--pids-limit", "1024", "--ulimit", "core=0", "--log-driver", "none"]
        if not mac:
            self.base += ["--user", f"{os.getuid()}:{os.getgid()}"]
        self.owner = "" if mac else f",uid={os.getuid()},gid={os.getgid()}"

    def call(self, step, *args, data=None):
        return checked(step, [*self.docker, *args], input=data, env=self.env)

    def tmpfs(self, path, size, mode="noexec"):
        return ["--tmpfs", f"{path}:{mode},nosuid,nodev,mode=0700,size={size}m{self.owner}"]

    def static_commands(self, items):
        # The parser sees only code-mode input strings on stdin. No logs are mounted.
        probe = [
            ['store("f", "async (cmd,o={})=>tools.exec_command({cmd,...o})")', False],
            ['await eval(load("f"))("a\\nb",{workdir:"/dir"})', True],
            [r'await tools.exec_command({cmd:String.raw`a\nb`})', True],
            ['await tools.exec_command({cmd:dynamic()})', True],
            ['await tools.exec_command({cmd:"a"});await tools.exec_command({cmd:"b"})', True],
            ['if (flag) store("f", "other")', False],
            ['await eval(load("f"))("c")', True],
        ]
        cmd = (self.base + bind(PROTO / "harness/codex_static.js", "/parser.js") +
               ["-i", self.image, *self.priority, "node", "--disallow-code-generation-from-strings",
                "--no-addons", "--max-old-space-size=256", "/parser.js"])
        return parse_batches(items, probe, lambda data: self.call("codex-static", *cmd, data=data))


class Sandbox(StaticParser):
    def __init__(self, frozen, build, dev, scratch):
        super().__init__(scratch)
        self.frozen = frozen
        self.build = build
        self.binary = build / ("harness-check-" + self.arch)
        self.check_build()
        self.baseline = {"head": git("runner-head", "rev-parse", "HEAD"), "dev": dev,
                         "fixture_blob": FIXTURE_BLOB, "fixture_sha256": FIXTURE_SHA256,
                         "binary_sha256": sha(self.binary.read_bytes()), "image": self.image, "arch": self.arch,
                         "dockerfile_sha256": self.digest}
        self.baseline["source_comparison"] = source_comparison(frozen, self.baseline["head"])
        self.mounts = (bind(self.binary, "/build/harness-check") +
                       bind(PROTO / "harness", "/runner/harness") +
                       bind(PROTO / "guard/catalog.json", "/runner/guard/catalog.json"))

    def check_build(self):
        src = self.build / "src"
        for part in ("guard", "cmd", "go.mod", "go.sum", "gen_catalog.sh"):
            def inventory(root):
                path = root / part
                files = [path] if path.is_file() else path.rglob("*")
                return {f.relative_to(root): sha(f.read_bytes()) for f in files if f.is_file()}
            require(inventory(PROTO) == inventory(src), "stale-build")
        require((src / "vendor/modules.txt").is_file() and self.binary.is_file()
                and not self.binary.is_symlink(), "incomplete-build")

    @contextmanager
    def worker(self):
        core = "plugins/harness-core"
        cmd = (self.docker + self.base + self.tmpfs("/work", 192) + self.mounts +
               bind(self.frozen / core / "hooks", "/repo/" + core + "/hooks") +
               bind(self.frozen / core / "lib/portable.sh", "/repo/" + core + "/lib/portable.sh") +
               ["-i", self.image, *self.priority, "python3", "-IB", "/runner/harness/replay_worker.py"])
        try:
            proc = subprocess.Popen(cmd, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
        except OSError as error:
            failed("replay-worker", cmd[0], f"unavailable errno={error.errno}")
            raise Invalid("worker-start") from None
        try:
            with proc:
                yield proc
        finally:
            if proc.returncode:
                failed("replay-worker", cmd[0], proc.returncode)

    @contextmanager
    def fixture(self, source):
        # Colima does not share /private/tmp. Pipe only the verified synthetic
        # fixture into a private volume, then mount it read-only for generation.
        require(source.name == "test_scrub_fixtures.py" and source.is_file() and
                not source.is_symlink(), "fixture-path")
        data = source.read_bytes()
        verify_fixture(data)
        if sys.platform == "linux":
            yield bind(source.resolve(), "/hippo/scripts/test_scrub_fixtures.py")
            return
        name = "stage7-" + uuid.uuid4().hex
        mount = "type=volume,src=" + name + ",dst=/hippo"
        self.call("fixture-create", "volume", "create", name)
        try:
            writer = ("import os,pathlib,sys; os.umask(0o077); p=pathlib.Path('/hippo/scripts'); "
                      "p.mkdir(); (p/'test_scrub_fixtures.py').write_bytes(sys.stdin.buffer.read())")
            self.call("fixture-write", *self.base, "--mount", mount, "-i", self.image,
                      "python3", "-IB", "-c", writer, data=data)
            yield ["--mount", mount + ",readonly"]
        finally:
            self.call("fixture-remove", "volume", "rm", name)
            require(name.encode() not in self.call("fixture-check", "volume", "ls", "-q"), "volume-retained")

    def corpus(self, fixture):
        self.check_build()
        with self.fixture(fixture) as mount:
            cmd = (self.base + self.tmpfs("/work", 1900, "exec") + self.tmpfs("/out", 1000) +
                   self.tmpfs("/tmp", 512, "exec") + mount + self.mounts +
                   bind(self.build / "src", "/build/src") + bind(self.frozen, "/repo") +
                   [self.image, *self.priority, "bash", "/runner/harness/in_container.sh",
                    encode(self.baseline).decode()])
            result = parse(self.call("7a-corpus", *cmd))
        require(result["baseline"] == self.baseline and result["totals"]["comparisons"] == 3705 and
                result["totals"]["byte_equal"] == 3370 and sum(result["pins"].values()) == 335,
                "corpus-summary")
        return result
