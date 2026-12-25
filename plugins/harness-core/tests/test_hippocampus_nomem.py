"""claude-nomem alias and injection markers; a temp HOME and a stubbed companion only."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
HOOKS = {"ghost": ROOT / "hooks" / "ghost_inject.sh",
         "recent_topics": ROOT / "hooks" / "recent_topics_inject.sh"}
SESSION = "opaque/session:id"


def alias_line():
    match = re.search(r"^alias claude-nomem=.*$", (ROOT / "README.md").read_text(), re.M)
    assert match, "README must document the claude-nomem alias"
    return match.group(0)


@pytest.fixture
def home(tmp_path):
    stub = tmp_path / "stub"
    stub.mkdir()
    # sops exec-env FILE CMD: run CMD without any secret.
    (stub / "sops").write_text('#!/bin/sh\nshift 2\nexec sh -c "$1"\n')
    (stub / "python").write_text("#!/bin/sh\necho STUB_MEMORY\n")
    (stub / "claude").write_text(
        '#!/bin/sh\necho "child=${HARNESS_HIPPOCAMPUS_INJECT_DISABLE:-unset}"\n')
    for f in stub.iterdir():
        f.chmod(0o755)
    (tmp_path / "script.py").touch()
    (tmp_path / "secrets.enc.yaml").touch()
    key = tmp_path / ".config" / "sops" / "age" / "keys.txt"
    key.parent.mkdir(parents=True)
    key.touch()
    env = {"HOME": str(tmp_path), "PATH": f"{stub}:{os.environ['PATH']}",
           "HARNESS_HIPPOCAMPUS_PYTHON": str(stub / "python"),
           "HARNESS_GHOST_INJECT_SCRIPT": str(tmp_path / "script.py"),
           "HARNESS_RECENT_TOPICS_SCRIPT": str(tmp_path / "script.py"),
           "HARNESS_HIPPOCAMPUS_SECRETS": str(tmp_path / "secrets.enc.yaml")}
    return tmp_path, env


def run_hook(hook, env):
    result = subprocess.run(["bash", str(HOOKS[hook])], capture_output=True, text=True,
                            input=json.dumps({"session_id": SESSION, "cwd": "/x"}),
                            env=env, timeout=20)
    assert result.returncode == 0, result.stderr
    return result.stdout


def marker(tmp_path):
    return (tmp_path / ".claude" / "state" / "hippocampus_inject"
            / hashlib.sha256(SESSION.encode()).hexdigest())


def test_hooks_inject_and_mark_by_default(home):
    tmp_path, env = home
    for hook in HOOKS:
        out = json.loads(run_hook(hook, env))
        assert out["hookSpecificOutput"]["additionalContext"].strip() == "STUB_MEMORY"
    assert marker(tmp_path).read_text() == "ghost\nrecent_topics\n"  # names only


def test_alias_sets_the_variable_for_the_child_only(home):
    tmp_path, env = home
    script = (f"shopt -s expand_aliases\n{alias_line()}\n"
              "claude-nomem\necho \"parent=${HARNESS_HIPPOCAMPUS_INJECT_DISABLE:-unset}\"\n"
              "claude\n")
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                         env=env, check=True).stdout
    assert out.split() == ["child=1", "parent=unset", "child=unset"]


def test_hooks_emit_nothing_and_mark_nothing_under_the_variable(home):
    tmp_path, env = home
    for hook in HOOKS:
        assert run_hook(hook, env | {"HARNESS_HIPPOCAMPUS_INJECT_DISABLE": "1"}) == ""
    assert not marker(tmp_path).exists()


@pytest.mark.parametrize("locked", ["state", "hippocampus_inject"])
def test_marker_failure_never_changes_exit_or_injection(home, locked):
    tmp_path, env = home
    expected = {hook: run_hook(hook, env) for hook in HOOKS}
    marker(tmp_path).unlink()
    state = tmp_path / ".claude" / "state"
    if locked == "state":
        (state / "hippocampus_inject").rmdir()  # mkdir must now fail
    target = state if locked == "state" else state / "hippocampus_inject"
    target.chmod(0o500)  # read-only: the marker cannot be written
    try:
        for hook in HOOKS:
            assert run_hook(hook, env) == expected[hook]  # run_hook asserts exit 0
    finally:
        target.chmod(0o700)
    assert not marker(tmp_path).exists()
