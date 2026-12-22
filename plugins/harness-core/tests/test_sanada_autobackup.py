#!/usr/bin/env python3
"""Tests for sanada_autobackup.sh (gh #35). Uses an isolated HOME so real backups
are untouched. 'backed up' == a file matching the target appears under
<HOME>/sanada_backup_persistent/. Run: python3 plugins/harness-core/tests/test_sanada_autobackup.py"""
import subprocess, json, os, tempfile, shutil, glob, sys

HOOK = os.path.join(os.path.dirname(__file__), "..", "hooks", "sanada_autobackup.sh")
PATTERNS = os.path.join(os.path.dirname(__file__), "..", "hooks", "credential_patterns.sh")

def run(cmd, files=("target.txt",), make=True, content=None, path_prefix=None):
    home = tempfile.mkdtemp(); work = tempfile.mkdtemp()
    try:
        if make:
            for f in files:
                value = content if content is not None else "DATA-" + f
                open(os.path.join(work, f), "w").write(value)
        env = dict(os.environ, HOME=home)
        if path_prefix:
            env["PATH"] = path_prefix + os.pathsep + env["PATH"]
        subprocess.run(["bash", HOOK], input=json.dumps({"tool_input": {"command": cmd}, "cwd": work}),
                       capture_output=True, text=True, env=env)
        backed = glob.glob(os.path.join(home, "sanada_backup_persistent", "**"), recursive=True)
        names = {os.path.basename(p) for p in backed if os.path.isfile(p)}
        return names
    finally:
        shutil.rmtree(home, ignore_errors=True); shutil.rmtree(work, ignore_errors=True)

ok = True
def expect(cmd, want_backup, label, target="target.txt", **kw):
    global ok
    names = run(cmd, **kw)
    got = target in names
    if got != want_backup:
        ok = False
        print(f"  ✗ FAIL want_backup={want_backup} got={got} :: {label}: {cmd}")

# --- SHOULD back up (real destructive ops on an existing named file) ---
expect("rm target.txt",            True,  "rm")
expect("rm -rf target.txt",        True,  "rm -rf")
expect("cat /etc/hostname > target.txt", True, "redirect overwrite")
expect("cat /etc/hostname >| target.txt", True, "clobber redirect >|")
expect("sed -i s/x/y/ target.txt", True,  "sed -i")
expect("truncate -s 0 target.txt", True,  "truncate")
expect("mv other target.txt",      True,  "mv overwrite dest")
expect("cp other target.txt",      True,  "cp overwrite dest")
expect("dd if=/dev/zero of=target.txt", True, "dd of=")
expect("tee target.txt",           True,  "tee overwrite")
expect("ls; rm target.txt",        True,  "chained rm segment")

# --- should NOT back up (read / mention / append / harmless / nonexistent / glob) ---
expect("grep rm target.txt",       False, "grep (read, not destroy)")
expect('echo "rm target.txt"',     False, "echo mention")
expect("cat other >> target.txt",  False, "append (>>) not overwrite")
expect("tee -a target.txt",        False, "tee -a append")
expect("ls -la target.txt",        False, "ls metadata")
expect("cat target.txt",           False, "cat read")
expect("rm nonexistent.txt",       False, "nonexistent target", make=False)
expect("rm *.tmp",                 False, "glob skipped")

# --- issue #155: never persist a second copy of credential-shaped plaintext ---
synthetic = "ghp_" + ("Z" * 30)
expect("rm target.txt", False, "credential-shaped rm suppressed", content=synthetic)
expect("sed -i s/Z/X/ target.txt", False, "credential-shaped redact suppressed", content=synthetic)
synthetic_name = f"session-{synthetic}.jsonl"
expect(f"rm {synthetic_name}", False, "credential-shaped filename suppressed",
       target=synthetic_name, files=(synthetic_name,), content="safe")

# Issue #203: filesystems cannot preserve `://`, so DSN-derived basenames use
# mangled separators.  Safe content must not let those filenames enter backup.
for scheme in ("postgresql", "postgres", "mysql", "mongodb", "mongodb+srv",
               "redis", "amqp", "libsql"):
    for separator in ("::", "--", ":--"):
        synthetic_name = (
            f"{scheme}{separator}fixture_user:fixture_password@db.invalid-dump.sql"
        )
        expect(
            f"rm {synthetic_name}",
            False,
            f"mangled {scheme} DSN filename suppressed ({separator})",
            target=synthetic_name,
            files=(synthetic_name,),
            content="safe",
        )

expect(
    "rm postgresql-backup@2026.txt",
    True,
    "scheme-prefixed ordinary filename remains backup eligible",
    target="postgresql-backup@2026.txt",
    files=("postgresql-backup@2026.txt",),
    content="safe",
)

redacted = subprocess.run(
    [
        "bash",
        "-c",
        'source "$1"; credential_redact_text "$2"',
        "credential-redact-test",
        PATTERNS,
        "postgresql::fixture_user:fixture_password@db.invalid-dump.sql",
    ],
    capture_output=True,
    text=True,
    check=True,
).stdout
if "fixture_user" in redacted or "fixture_password" in redacted or "<REDACTED>" not in redacted:
    ok = False
    print("  ✗ FAIL mangled DSN diagnostic label must be redacted")

with tempfile.TemporaryDirectory() as scan_dir:
    scan_error = subprocess.run(
        [
            "bash",
            "-c",
            (
                'source "$1"; '
                "grep() { return 2; }; "
                'credential_path_name_has_shape "$2"'
            ),
            "credential-name-scan-test",
            PATTERNS,
            scan_dir,
        ],
        capture_output=True,
        text=True,
    )
    if scan_error.returncode != 0:
        ok = False
        print("  ✗ FAIL pathname grep error must fail closed")

expect("rm target.txt", True, "lowercase CMCP identifier is not a credential",
       content="cmcp_check_config_fw_match")
expect("rm target.txt", True, "allowlisted placeholder is not a credential",
       content="API_TOKEN=example0123456789012345")

# --- dir-dest overwrite + private perms (codex #35 REVISE) ---
def run_setup(cmd, builder):
    home = tempfile.mkdtemp(); work = tempfile.mkdtemp()
    try:
        builder(work)
        subprocess.run(["bash", HOOK], input=json.dumps({"tool_input": {"command": cmd}, "cwd": work}),
                       capture_output=True, text=True, env=dict(os.environ, HOME=home))
        root = os.path.join(home, "sanada_backup_persistent")
        files = [p for p in glob.glob(os.path.join(root, "**"), recursive=True) if os.path.isfile(p)]
        names = {os.path.basename(p) for p in files}
        perms_ok = all((os.stat(p).st_mode & 0o077) == 0 for p in files) and \
                   all((os.stat(d).st_mode & 0o077) == 0 for d in glob.glob(os.path.join(root, "auto_*")) if os.path.isdir(d))
        return names, perms_ok
    finally:
        shutil.rmtree(home, ignore_errors=True); shutil.rmtree(work, ignore_errors=True)

def build(*paths):
    def b(w):
        for p in paths:
            fp = os.path.join(w, p)
            if os.path.dirname(fp): os.makedirs(os.path.dirname(fp), exist_ok=True)
            open(fp, "w").write("D")
    return b

names, perms = run_setup("cp src dest", build("src", "dest/src"))
if "src" not in names: ok = False; print("  ✗ FAIL cp-into-dir should back up dest/src")
names, perms = run_setup("rm secret.env", build("secret.env"))
if not perms: ok = False; print("  ✗ FAIL backup dir/files must be private (go-rwx)")

def build_synthetic_credential_dir(work):
    path = os.path.join(work, "leakdir")
    os.makedirs(path)
    open(os.path.join(path, "session.jsonl"), "w").write("ghp_" + ("Z" * 30))

names, _ = run_setup("rm -rf leakdir", build_synthetic_credential_dir)
if names:
    ok = False
    print("  ✗ FAIL credential-shaped directory must not be copied")

def build_named_child(name):
    def builder(work):
        path = os.path.join(work, "leakdir")
        os.makedirs(path)
        open(os.path.join(path, name), "w").write("safe")
    return builder

for separator in ("::", "--", ":--"):
    name = f"postgresql{separator}fixture_user:fixture_password@db.invalid-dump.sql"
    names, _ = run_setup("rm -rf leakdir", build_named_child(name))
    if names:
        ok = False
        print(f"  ✗ FAIL directory containing {separator} DSN filename must not be copied")

ordinary_name = "postgresql-backup@2026.txt"
names, _ = run_setup("rm -rf leakdir", build_named_child(ordinary_name))
if ordinary_name not in names:
    ok = False
    print("  ✗ FAIL directory with ordinary scheme-prefixed child must be copied")

# Issue #379: a du that cannot measure the backup dir must not reset the aggregate
# cap to 0 bytes used. The same rm is backed up with a working du (first case above).
failing_du = tempfile.mkdtemp()
with open(os.path.join(failing_du, "du"), "w") as f:
    f.write("#!/bin/sh\necho 'du: fts_read: Permission denied' >&2\nexit 1\n")
os.chmod(os.path.join(failing_du, "du"), 0o755)
expect("rm target.txt", False, "du failure fails closed (#379)", path_prefix=failing_du)
shutil.rmtree(failing_du, ignore_errors=True)

print("sanada_autobackup: ALL PASS ✓" if ok else "sanada_autobackup: FAILURES ✗")
sys.exit(0 if ok else 1)
