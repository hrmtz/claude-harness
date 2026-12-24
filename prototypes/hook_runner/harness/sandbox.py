"""Local Docker, or native Darwin under sandbox-exec (lane YD). The session reader
and synthetic corpus never share a mount."""
from contextlib import contextmanager
import os
from pathlib import Path
import platform
import re
import shutil
import stat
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


def checked(step, argv, codes=False, **kwargs):
    try:
        return subprocess.run(argv, capture_output=True, check=True, **kwargs).stdout
    except subprocess.CalledProcessError as error:
        failed(step, argv[0], error.returncode)
        if codes:  # #753: the failing check by its fixed code name; the rest of stderr stays hidden
            print(f"step={step} check={check_code(error.stderr)}", file=sys.stderr, flush=True)
    except OSError as error:
        failed(step, argv[0], f"unavailable errno={error.errno}")
    raise Invalid("subprocess-failed")


# The 7a script's stages and guard tests, as in_container.sh and capture_tests.sh name them.
STEPS = ("isolation", "setup", "gen_inputs", "run_diff", "capture_tests", "ere_lines", "go_test", "summarize")
GUARD_TESTS = ("test_audit0803_guard_holes.py", "test_codex_hook_contract_smoke.py", "test_guard_deobf_and_ack.py",
               "test_guard_scanner_failclosed.py", "test_ps_argv_guard.py", "test_systemctl_status_guard.py",
               "test_tmux_isolation.py", "test_agy_hooks.py", "test_credential_eradication.py",
               "test_bcg_template_exempt.sh", "test_credential_guard.sh", "test_lib_agy_compat.sh",
               "test_lib_grok_compat.sh")
STEP_LINE = re.compile(rb"^stage7-step (\S{1,80})$", re.M)
REQUIRE_CODE = re.compile(r"[a-z][a-z0-9-]{0,39}")


def check_code(stderr):
    """The allowlisted stage7-step code of the failure, else "unknown". Nothing else is echoed.
    The script's EXIT trap names the stage last; a detail line (test or require code) from inside
    that stage comes before it and wins."""
    found = []
    for raw in STEP_LINE.findall(stderr or b""):
        code = raw.decode("ascii", "replace")
        stage, _, detail = code.partition(":")
        if (stage in STEPS and not detail) or (stage == "capture_tests" and detail in GUARD_TESTS) or \
                (stage == "summarize" and REQUIRE_CODE.fullmatch(detail)):
            found.append(code)
    if not found:
        return "unknown"
    stage = found[-1]
    detailed = [c for c in found if c.startswith(stage + ":")]
    return detailed[-1] if detailed else stage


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

    def call(self, step, *args, data=None, codes=False):
        return checked(step, [*self.docker, *args], codes=codes, input=data, env=self.env)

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

    def worker_launch(self):
        core = "plugins/harness-core"
        cmd = (self.docker + self.base + self.tmpfs("/work", 192) + self.mounts +
               bind(self.frozen / core / "hooks", "/repo/" + core + "/hooks") +
               bind(self.frozen / core / "lib/portable.sh", "/repo/" + core + "/lib/portable.sh") +
               ["-i", self.image, *self.priority, "python3", "-IB", "/runner/harness/replay_worker.py"])
        return cmd, {"env": self.env}

    @contextmanager
    def worker(self):
        cmd, options = self.worker_launch()
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, **options)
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
                   # 7a runs at normal priority (lead decision); the replay workers keep self.priority.
                   [self.image, "bash", "/runner/harness/in_container.sh", encode(self.baseline).decode()])
            return self.check_corpus(parse(self.call("7a-corpus", *cmd, codes=True)))

    def check_corpus(self, result):
        require(result["baseline"] == self.baseline and result["totals"]["comparisons"] == 3705 and
                result["totals"]["byte_equal"] == 3370 and sum(result["pins"].values()) == 335,
                "corpus-summary")
        return result


# Lane YD. Every version probe and the profile below read only these tools.
USERLAND = {"bash": ["--version"], "jq": ["--version"], "python3": ["--version"], "grep": ["--version"],
            "sed": ["--version"], "perl": ["-e", "print $^V"], "git": ["--version"], "go": ["version"]}
# Not /System as a whole: /System/Volumes/Data holds the live HOME behind the /Users firmlink.
SYSTEM_READ = ("/usr", "/bin", "/sbin", "/System/Library", "/System/Cryptexes", "/System/Volumes/Preboot",
               "/Library", "/opt/homebrew", "/private/etc", "/private/var/db")
LOCALE = {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}


def probe(argv, path):
    """One line from a fixed version argv. A probe failure is recorded, never fatal by itself."""
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=10, stdin=subprocess.DEVNULL,
                              env={"PATH": path, "HOME": "/var/empty", **LOCALE})
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = (proc.stdout or proc.stderr).decode("utf-8", "replace").splitlines()
    return {"rc": proc.returncode, "first_line": lines[0] if lines else ""}


def resolve(bash, path):
    """`command -v` inside the absolute bash the shell guard runs, with the guard's env keys."""
    script = 'for t in "$@"; do command -v -- "$t" || echo; done'
    try:
        proc = subprocess.run([bash, "--noprofile", "--norc", "-c", script, "resolve", *USERLAND],
                              capture_output=True, timeout=10, stdin=subprocess.DEVNULL,
                              env={"PATH": path, "HOME": "/var/empty", "TMPDIR": "/var/empty", **LOCALE})
    except (OSError, subprocess.TimeoutExpired):
        raise Invalid("userland") from None
    lines = proc.stdout.decode("utf-8", "replace").split("\n")
    require(proc.returncode == 0 and len(lines) == len(USERLAND) + 1 and lines[-1] == "", "userland")
    return dict(zip(USERLAND, lines))


def userland(bash, path):
    """OS, tool and locale facts for the baseline. Only paths, versions and hashes."""
    tools = {}
    for name, found in resolve(bash, path).items():
        args = USERLAND[name]
        if not found:
            tools[name] = None
            continue
        require(found.startswith("/"), "userland")
        real = os.path.realpath(found)
        tools[name] = {"path": found, "realpath": real, "sha256": sha(Path(real).read_bytes()),
                       "version": probe([found, *args], path)}
    modules = None
    if tools["python3"]:
        # The guard's scanners import yaml (bash_command_guard.sh, sops classification).
        code = ("import json, sys\ntry:\n import yaml; v = yaml.__version__\nexcept ImportError:\n v = None\n"
                "print(json.dumps({'version': sys.version.split()[0], 'yaml': v}))")
        modules = probe([tools["python3"]["path"], "-I", "-c", code], path)
    sw = [probe(["/usr/bin/sw_vers", flag], path) for flag in ("-productName", "-productVersion", "-buildVersion")]
    return {"os": {"sw_vers": sw, "machine": platform.machine(), "release": platform.release()},
            "path": path, "path_sha256": sha(path.encode()),
            "path_entries": [{"dir": d, "exists": os.path.isdir(d)} for d in path.split(":")],
            "tools": tools, "python_modules": modules,
            "harness_python": {"path": sys.executable, "version": sys.version.split()[0],
                               "sha256": sha(Path(os.path.realpath(sys.executable)).read_bytes())},
            "locale": {**LOCALE, "locale": probe(["/usr/bin/locale"], path)}}


# The private PyYAML of lane YD, one pinned wheel per hook-PATH python (PyPI digests).
PYYAML_WHEELS = {
    "pyyaml-6.0.5-cp315-cp315-macosx_11_0_arm64.whl": "898692e16e960e3fc48a300f4b005b89041eb6381cfbf09a9fdfc8cdbb03daac",
    "pyyaml-6.0.3-cp39-cp39-macosx_11_0_arm64.whl": "c3355370a2c156cffb25e876646f149d5d68f5e0a3ce86a5084dd0b64a994917",
}
# The one guard test that runs outside sandbox-exec (it runs the setuid process lister).
OUTSIDE_TEST = "test_guard_scanner_failclosed.py"


def read_wheel(path, python_tag):
    """The --pyyaml-wheel file: regular, 0600, ours, a pinned name for this python, the pinned bytes."""
    try:
        info = os.lstat(path)
        data = Path(path).read_bytes()
    except OSError:
        raise Invalid("pyyaml-wheel") from None
    name = Path(path).name
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o777 == 0o600 and
            name in PYYAML_WHEELS and sha(data) == PYYAML_WHEELS[name] and
            name.split("-")[2] == python_tag, "pyyaml-wheel")
    return name, data


def install_wheel(data, site):
    """Extract a wheel into site-packages with zipfile. Every member is checked before any is
    written: no absolute name, no `..`, no symlink, each destination below site. Then RECORD's
    hashes must match the written files. Returns the sha256 of the installed RECORD."""
    import base64
    import io
    import zipfile
    site = Path(os.path.realpath(site))
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        members = archive.infolist()
    except (zipfile.BadZipFile, ValueError):
        raise Invalid("wheel-member") from None
    plan = []
    for m in members:
        name = m.filename
        parts = name.split("/")
        link = (m.external_attr >> 16) & 0o170000 == 0o120000
        require(name and not name.startswith("/") and "\\" not in name and "\0" not in name and
                ".." not in parts and not link, "wheel-member")
        dest = site.joinpath(*[p for p in parts if p])
        require(os.path.normpath(dest).startswith(str(site) + os.sep), "wheel-member")
        try:  # read (and CRC-check) every member before anything is written
            body = None if m.is_dir() else archive.read(m)
        except (zipfile.BadZipFile, ValueError, OSError):
            raise Invalid("wheel-member") from None
        plan.append((m, dest, body))
    records = [d for m, d, _ in plan if m.filename.endswith(".dist-info/RECORD") and m.filename.count("/") == 1]
    require(len(records) == 1, "wheel-record")
    for m, dest, body in plan:
        if body is None:
            dest.mkdir(parents=True, exist_ok=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            with open(dest, "xb") as stream:
                stream.write(body)
    record = records[0].read_bytes()
    for line in record.decode().splitlines():
        rel, digest, _ = line.rsplit(",", 2)
        if not digest:  # RECORD lists itself without a hash
            require(rel.endswith(".dist-info/RECORD"), "wheel-record")
            continue
        algo, _, value = digest.partition("=")
        got = base64.urlsafe_b64encode(bytes.fromhex(sha((site / rel).read_bytes()))).rstrip(b"=").decode()
        require(algo == "sha256" and got == value, "wheel-record")
    return sha(record)


def sbpl(path):
    # Interpreter prefixes contain "@" (python@3.12): any absolute path without a quote, backslash, LF or NUL.
    require(path.startswith("/") and not any(c in path for c in '"\\\n\0'), "profile-path")
    return '"' + path + '"'


DATA = "/System/Volumes/Data"
# system.sb allows global names, one local name (cfprefsd.agent) and the XPC prefix.
MACH_DENY = '(deny mach-lookup (global-name-prefix "") (local-name-prefix "") (xpc-service-name-prefix ""))'
NETWORK_DENY = ('(deny network-outbound network-inbound network-bind (remote ip) (local ip) (remote unix-socket)'
                ' (literal "/private/var/run/syslog"))')


def profile(root, reads, home):
    """Allowlist on top of bsd.sb. The last matching rule wins, so after bsd.sb and the
    allows come the HOME and data-volume denies, then the narrow re-allows, then the
    network and /dev/tty denies. Nothing bsd.sb allows can re-open those."""
    def spellings(paths):
        # The sandbox may see a data-volume path under either name.
        return sorted(set(paths) | {DATA + p for p in paths if not p.startswith(DATA + "/")})

    require(root != home and Path(root).is_relative_to(home), "profile-root")
    system = spellings(r for r in reads if not Path(r).is_relative_to(home))
    inside = spellings([root, *(r for r in reads if Path(r).is_relative_to(home))])
    writes = spellings([root + "/work", root + "/out"])
    parents = sorted({str(q) for r in inside for q in Path(r).parents} - set(inside))
    subpaths = lambda paths: " ".join(f"(subpath {sbpl(p)})" for p in paths)
    return "\n".join([
        "(version 1)",
        "(deny default)",
        '(import "bsd.sb")',
        # bsd.sb grants many Mach services (trustd, XPC prefixes); a daemon could reach the
        # network for the guard. Keep only the user/group lookup.
        # An unfiltered deny loses to bsd.sb's filtered allows (seen with the syslog socket),
        # so every deny below names its filter.
        MACH_DENY,
        "(allow process-fork process-exec)",
        "(allow signal (target same-sandbox))",
        "(allow sysctl-read)",
        '(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))',
        "(allow file-read* " + subpaths(system) +
        ' (literal "/dev/null") (literal "/dev/zero") (literal "/dev/random") (literal "/dev/urandom")'
        ' (regex #"^/dev/fd/[0-9]+$"))',
        '(allow file-ioctl (literal "/dev/null") (regex #"^/dev/fd/[0-9]+$"))',
        # Every HOME child and the whole data volume, whatever bsd.sb or the system reads allow.
        # file-test-existence too: system.sb grants it with file-read* on (subpath "/System").
        f"(deny file-read* file-write* file-test-existence {subpaths(spellings([home]))} (subpath {sbpl(DATA)}))",
        # Then only: search on the ancestors, the root and the hook PATH directories inside HOME,
        # and the data-volume spellings of the system reads.
        "(allow file-read-metadata file-test-existence " +
        " ".join(f"(literal {sbpl(q)})" for q in parents) + ")",
        "(allow file-read* file-test-existence " + subpaths(inside) + " " +
        subpaths(p for p in system if p.startswith(DATA + "/")) + ")",
        # dyld maps the interpreter's and the tools' libraries and extension modules.
        "(allow file-map-executable " + subpaths(system) + " " + subpaths(inside) + ")",
        "(allow file-write* " + subpaths(writes) + ' (literal "/dev/null") (regex #"^/dev/fd/[0-9]+$"))',
        # Named operations with filters: system.sb allows network-outbound to the syslog socket
        # by path, and neither an unfiltered deny nor the network* wildcard overrides that.
        NETWORK_DENY,
        # No controlling terminal: a guard child must not reach the operator's tty (TIOCSTI).
        '(deny file-read* file-write* file-ioctl (literal "/dev/tty"))',
        ""])


class NativeSandbox(Sandbox):
    """Lane YD: the same plan below one new private root, under sandbox-exec, on the hook PATH."""
    SANDBOX_EXEC = "/usr/bin/sandbox-exec"
    PRIORITY = ("/usr/bin/nice", "-n", "19")  # replay workers only

    def __init__(self, frozen, build, dev, scratch, root, path, wheel):
        # Codex code-mode parsing selects inputs and stays in the container,
        # so YL and YD select identical prefixes. No guard runs there.
        StaticParser.__init__(self, scratch)
        require(sys.platform == "darwin" and platform.machine() == "arm64" and self.arch == "arm64", "platform")
        require(os.environ.get("STAGE7_ROOT") == str(root) and os.environ.get("STAGE7_PATH") == path and
                os.access(self.SANDBOX_EXEC, os.X_OK), "native-setup")
        # The lane PATH: the private PyYAML venv first, then the captured hook PATH.
        self.venv = root / "venv"
        first, _, self.hook_path = path.partition(":")
        require(first == str(self.venv / "bin") and self.hook_path, "native-setup")
        self.frozen, self.build, self.root, self.path = frozen, build, root, path
        # A sibling of the root. Inside the sandbox, reading it must answer EPERM.
        self.probe = root.parent / (root.name + ".outside")
        self.live_home = Path.home()
        self.binary = build / "harness-check-darwin-arm64"
        self.check_build()
        # The live hook execs `bash` by PATH search; the record must name that bash.
        self.bash = shutil.which("bash", path=path)
        require(self.bash is not None and self.bash.startswith("/"), "shell")
        # The venv is made from the hook PATH's python3, and the wheel must be built for it.
        self.python = shutil.which("python3", path=self.hook_path)
        require(self.python is not None and self.python.startswith("/"), "pyyaml-python")
        tag = probe([self.python, "-I", "-c", "import sys; print('cp%d%d' % sys.version_info[:2])"], self.hook_path)
        require(tag and tag["rc"] == 0, "pyyaml-python")
        self.wheel_name, self.wheel_data = read_wheel(wheel, tag["first_line"])
        self.baseline = {"head": git("runner-head", "rev-parse", "HEAD"), "dev": dev,
                         "fixture_blob": FIXTURE_BLOB, "fixture_sha256": FIXTURE_SHA256,
                         "binary_sha256": sha(self.binary.read_bytes()), "image": self.image, "arch": self.arch,
                         "dockerfile_sha256": self.digest, "lane": "YD", "native_root": str(root)}
        # A record taken without the venv would not match: take it in a tree.
        self.userland = None
        self.userland = self.measure_userland()
        self.baseline["userland"] = self.userland
        self.baseline["source_comparison"] = source_comparison(frozen, self.baseline["head"])

    def measure_userland(self):
        """The userland record, taken in a fresh tree with the venv in place."""
        with self.tree():
            land = userland(self.bash, self.path)
            require(land["tools"]["bash"] and land["tools"]["bash"]["path"] == self.bash and
                    land["tools"]["python3"] and land["tools"]["python3"]["path"] == str(self.venv / "bin/python3"),
                    "shell")
            # yaml as the guard sees it: imported inside the sandbox, by the venv's python3.
            code = "import yaml, sys; print(yaml.__version__, sys.prefix)"
            proc = subprocess.run(self.sandboxed([str(self.venv / "bin/python3"), "-I", "-c", code], land),
                                  capture_output=True, timeout=30, env=self.environment(), cwd=self.root / "work",
                                  stdin=subprocess.DEVNULL, start_new_session=True)
            version, _, prefix = proc.stdout.decode("utf-8", "replace").strip().partition(" ")
            require(proc.returncode == 0 and prefix == str(self.venv), "pyyaml-import")
            land["pyyaml"] = {"venv": str(self.venv), "wheel": self.wheel_name,
                              "wheel_sha256": PYYAML_WHEELS[self.wheel_name],
                              "record_sha256": self.record_sha256, "version_in_sandbox": version}
        return land

    def environment(self):
        work = str(self.root / "work")
        return {"PATH": self.path, "HOME": work, "TMPDIR": work, **LOCALE, "STAGE7_ROOT": str(self.root),
                "STAGE7_PATH": self.path, "STAGE7_PYTHON": sys.executable, "STAGE7_BASH": self.bash,
                "STAGE7_PROBE": str(self.probe), "STAGE7_LIVE_HOME": str(self.live_home),
                # capture_tests.sh: the sandboxed part; only the outside phase says "outside".
                "STAGE7_PART": "inside"}

    def sandboxed(self, argv, land=None):
        land = land or self.userland
        reads = [*SYSTEM_READ, *(d for d in self.path.split(":") if os.path.isdir(d)),
                 sys.prefix, sys.base_prefix,
                 *(os.path.dirname(t["realpath"]) for t in land["tools"].values() if t)]
        return [self.SANDBOX_EXEC, "-p", profile(str(self.root), reads, str(self.live_home)), *argv]

    def make_venv(self):
        """<root>/venv from the hook PATH's python3, no pip, the pinned wheel extracted into it."""
        env = {"PATH": self.hook_path, "HOME": "/var/empty", "TMPDIR": str(self.root / "tmp"), **LOCALE}
        (self.root / "tmp").mkdir(mode=0o700)
        checked("pyyaml-venv", [self.python, "-I", "-m", "venv", "--without-pip", str(self.venv)], env=env,
                stdin=subprocess.DEVNULL)
        site = checked("pyyaml-site", [str(self.venv / "bin/python3"), "-I", "-c",
                                       "import sysconfig; print(sysconfig.get_path('purelib'))"],
                       env=env, stdin=subprocess.DEVNULL).decode().strip()
        require(site.startswith(str(self.venv) + "/") and os.path.isdir(site), "pyyaml-site")
        self.record_sha256 = install_wheel(self.wheel_data, site)
        shutil.rmtree(self.root / "tmp")

    @contextmanager
    def tree(self, fixture=None):
        """Fill the root as the container mounts do, then remove all of it."""
        root = self.root
        require(not os.path.lexists(root) and root.parent.is_dir() and not root.parent.is_symlink(),
                "native-root")
        require(not os.path.lexists(self.probe), "native-root")
        root.mkdir(mode=0o700)
        try:
            self.probe.write_bytes(b"outside\n")
            self.make_venv()  # first on the lane PATH, before anything runs from it
            shutil.copytree(self.frozen, root / "repo", symlinks=True)
            shutil.copytree(PROTO / "harness", root / "runner/harness", symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
            # capture.py reads the recorded bash here; the sandbox cannot write below runner.
            (root / "runner/bash").write_text(self.bash)
            (root / "runner/guard").mkdir()
            shutil.copyfile(PROTO / "guard/catalog.json", root / "runner/guard/catalog.json")
            (root / "build").mkdir()
            shutil.copyfile(self.binary, root / "build/harness-check")
            os.chmod(root / "build/harness-check", 0o700)
            require(sha((root / "build/harness-check").read_bytes()) == self.baseline["binary_sha256"],
                    "binary-copy")
            if fixture is not None:
                shutil.copytree(self.build / "src", root / "build/src", symlinks=True)
                (root / "hippo/scripts").mkdir(parents=True)
                (root / "hippo/scripts/test_scrub_fixtures.py").write_bytes(fixture)
            for name in ("work", "out"):
                (root / name).mkdir(mode=0o700)
            yield
        finally:
            shutil.rmtree(root)
            if os.path.lexists(self.probe):
                self.probe.unlink()
            require(not os.path.lexists(root) and not os.path.lexists(self.probe), "native-root-retained")

    def worker_launch(self):
        argv = [sys.executable, "-IB", str(self.root / "runner/harness/replay_worker.py")]
        # Workers run low; 7a (corpus) does not. Darwin has no ionice. The runbook must not nice
        # replay.py itself: an unprivileged child cannot undo an inherited niceness.
        return [*self.PRIORITY, *self.sandboxed(argv)], {"env": self.environment(), "cwd": self.root / "work",
                                      "start_new_session": True}

    @contextmanager
    def worker(self):
        with self.tree(), super().worker() as proc:
            yield proc

    def corpus(self, fixture):
        self.check_build()
        require(fixture.name == "test_scrub_fixtures.py" and fixture.is_file() and
                not fixture.is_symlink(), "fixture-path")
        data = fixture.read_bytes()
        verify_fixture(data)
        with self.tree(data):
            self.outside_phase()
            argv = [self.bash, str(self.root / "runner/harness/in_container.sh"), encode(self.baseline).decode()]
            raw = checked("7a-corpus", self.sandboxed(argv), codes=True, env=self.environment(), cwd=self.root / "work",
                          stdin=subprocess.DEVNULL, start_new_session=True)
            # 13 of 13 by name: each guard test once per side, the outside one included.
            for side in ("base", "shim"):
                names = [line.split("\t")[0] for line in self.rc_lines(side)]
                require(sorted(names) == sorted(GUARD_TESTS), "outside-gate")
        return self.check_corpus(parse(raw))

    def rc_lines(self, side):
        path = self.root / "work/logs" / side / "rc.tsv"
        require(path.is_file() and not path.is_symlink(), "outside-gate")
        return path.read_text().splitlines()

    def outside_phase(self):
        """Lead decision (iii): the one guard test that runs the setuid process lister, outside
        sandbox-exec, with the native environment, HOME and TMPDIR below work and the same capture.
        It must pass, and its capture writers must be done before the sandboxed part starts."""
        work = self.root / "work"
        require(not os.path.lexists(work / "logs") and not os.path.lexists(work / "capture"), "outside-stale")
        for name in ("home", "tmp", "bin", "x"):
            (work / name).mkdir(mode=0o700)
        shutil.copyfile(self.root / "build/harness-check", work / "bin/harness-check")
        os.chmod(work / "bin/harness-check", 0o700)
        env = {**self.environment(), "HOME": str(work / "home"), "TMPDIR": str(work / "tmp"),
               "PYTHONDONTWRITEBYTECODE": "1", "STAGE7_PART": "outside"}
        checked("7a-outside", [self.bash, str(self.root / "runner/harness/capture_tests.sh")], codes=True,
                env=env, cwd=work, stdin=subprocess.DEVNULL, start_new_session=True)
        for side in ("base", "shim"):
            require(self.rc_lines(side) == [OUTSIDE_TEST + "\t0"], "outside-gate")
