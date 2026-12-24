"""Size limit in front of the deny-capable PreToolUse guards (#651). Synthetic payloads only."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import pytest

CORE = Path(__file__).resolve().parents[1]
DISPATCHER = CORE / "bin" / "harness-hook"
sys.path.insert(0, str(CORE / "bin"))
import harness_hook_size_gate as gate  # noqa: E402

SUBARU = "hooks/subaruedit_hex_codec_guard.py"  # small, fast, deny-capable
CANARY = "CANARY651" + "Qz" * 8  # synthetic marker, matches no real key


@pytest.fixture
def env(tmp_path):
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    return {"HOME": str(tmp_path), "TMPDIR": str(scratch), "PATH": os.environ["PATH"],
            "FABRICATED_USER_TURN_GUARD_STATE_DIR": str(tmp_path / "futg")}


def pre(tool, tool_input, event="PreToolUse"):
    return {"hook_event_name": event, "session_id": "s", "tool_use_id": "t",
            "tool_name": tool, "tool_input": tool_input}


def dispatch(env, payload, script=SUBARU, plugin="harness-core", host=None, raw=None):
    data = raw if raw is not None else json.dumps(payload, ensure_ascii=False).encode()
    start = time.monotonic()
    result = subprocess.run(["bash", str(DISPATCHER), plugin, script], input=data,
                            env=dict(env, **(host or {})), capture_output=True, timeout=60)
    elapsed = time.monotonic() - start
    out = json.loads(result.stdout) if result.stdout.strip() else None
    return result.returncode, out, elapsed


def decision(out):
    if out is None:
        return None
    if "hookSpecificOutput" in out:
        return out["hookSpecificOutput"]["permissionDecision"]
    return out["decision"]


def compact(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def padded(build, limit):
    """A tool input whose compact JSON is exactly `limit` bytes, built by build(text)."""
    text = ""
    while compact(build(text)) < limit:
        text += "a" * max(1, limit - compact(build(text)))
    assert compact(build(text)) == limit
    return build(text)


def test_gated_list_is_generated_from_hooks_json():
    listed = (CORE / "bin" / "harness-hook-gated").read_text().split()
    assert listed == gate.gated(), "regenerate: python3 plugins/harness-core/bin/harness_hook_size_gate.py --list"
    registered = set(gate.gated()) | gate.EXEMPT
    assert gate.EXEMPT <= registered and len(listed) == len(set(listed))
    print(f"gated {len(listed)}, exempt {len(gate.EXEMPT)}")


def test_every_pretooluse_guard_not_exempt_is_gated(tmp_path):
    # A new PreToolUse guard in hooks.json shows up in gated() and fails the list test above.
    plugins = tmp_path / "plugins"
    for plugin in gate.PLUGINS:
        hooks = plugins / plugin / "hooks"
        hooks.mkdir(parents=True)
        original = CORE.parent / plugin / "hooks" / "hooks.json"
        manifest = json.loads(original.read_text()) if original.exists() else {"hooks": {}}
        if plugin == "harness-core":
            command = manifest["hooks"]["PreToolUse"][1]["hooks"][0]["command"]
            new = command.replace("bash_command_guard.sh", "new_guard.sh")
            manifest["hooks"]["PreToolUse"].append({"matcher": "Bash", "hooks": [{"type": "command",
                                                                                  "command": new}]})
        (hooks / "hooks.json").write_text(json.dumps(manifest))
    found = gate.gated(plugins)
    assert "harness-core/hooks/new_guard.sh" in found
    assert not set(found) & gate.EXEMPT


TOOLS = [  # tool, build(text) -> tool_input, limit
    ("Bash", lambda t: {"command": "echo " + t}, gate.COMMAND_LIMIT),
    ("Monitor", lambda t: {"command": "echo " + t, "description": "d"}, gate.COMMAND_LIMIT),
    ("PowerShell", lambda t: {"command": "Write-Output " + t}, gate.COMMAND_LIMIT),
    ("mcp__x__read_file", lambda t: {"path": t}, gate.COMMAND_LIMIT),
    ("Write", lambda t: {"file_path": "/w/f", "content": t}, gate.FILE_LIMIT),
    ("Edit", lambda t: {"file_path": "/w/f", "old_string": "a", "new_string": t}, gate.FILE_LIMIT),
    ("MultiEdit", lambda t: {"file_path": "/w/f", "edits": [{"old_string": "a", "new_string": t}]},
     gate.FILE_LIMIT),
    ("NotebookEdit", lambda t: {"notebook_path": "/w/n.ipynb", "new_source": t}, gate.FILE_LIMIT),
    ("apply_patch", lambda t: {"input": "*** Begin Patch\n" + t}, gate.FILE_LIMIT),
]


@pytest.mark.parametrize("tool, build, limit", TOOLS, ids=[t[0] for t in TOOLS])
def test_limit_per_tool_at_and_over(env, tool, build, limit):
    at = padded(build, limit)
    code, out, _ = dispatch(env, pre(tool, at))
    assert code == 0 and decision(out) is None, "at the limit the guard runs (and allows)"
    over = padded(build, limit + 1)
    code, out, elapsed = dispatch(env, pre(tool, over))
    assert code == 0 and decision(out) == "ask" and elapsed < 1, (tool, elapsed)
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert f"{limit + 1} bytes" in reason and str(limit // 1024) in reason


def test_multibyte_counts_bytes_not_characters(env):
    def build(text):
        return {"command": "echo " + text}
    ascii_at = padded(build, gate.COMMAND_LIMIT)
    chars = len(ascii_at["command"])
    wide = {"command": "echo " + "あ" * ((chars - 5) // 3 + 1)}  # fewer characters, more bytes
    assert len(wide["command"]) < chars and compact(wide) > gate.COMMAND_LIMIT
    _, out, _ = dispatch(env, pre("Bash", wide))
    assert decision(out) == "ask"


def test_under_the_limit_the_guard_decides_as_before(env):
    deny = pre("Bash", {"command": "python3 scripts/epifan_roundtrip.py encrypt --in x --out y.hex"})
    allow = pre("Bash", {"command": "echo ok"})
    for payload, want in ((deny, "deny"), (allow, None)):
        direct = subprocess.run([sys.executable, str(CORE / SUBARU)], input=json.dumps(payload),
                                capture_output=True, text=True, env=env, timeout=30)
        code, out, _ = dispatch(env, payload)
        assert code == 0 and decision(out) == want
        assert out == (json.loads(direct.stdout) if direct.stdout.strip() else None)


def test_host_form_over_the_limit(env):
    big = pre("Bash", {"command": "echo " + "a" * 70_000})
    hosts = [({}, "ask", "hook"), ({"PLUGIN_ROOT": "/p"}, "deny", "hook"),
             ({"HARNESS_CHASSIS": "codex"}, "deny", "hook"), ({"HARNESS_CHASSIS": "kimi"}, "deny", "hook"),
             ({"HARNESS_CHASSIS": "grok"}, "ask", "top")]
    for host, want, form in hosts:
        _, out, _ = dispatch(env, big, host=host)
        assert decision(out) == want, host
        assert ("hookSpecificOutput" in out) == (form == "hook"), host
    print(f"hosts {len(hosts)}/{len(hosts)}")


def test_other_events_and_unreadable_input(env):
    post = pre("Bash", {"command": "cat big"}, event="PostToolUse")
    post["tool_response"] = "x" * 200_000
    code, out, _ = dispatch(env, post, script="hooks/fabricated_user_turn_guard.py")
    assert code == 0 and out is None  # not a PreToolUse call: the guard runs unchanged
    code, out, _ = dispatch(env, None, raw=b"{" + b"a" * 70_000)
    assert code == 0 and decision(out) == "ask"


def test_inputs_that_break_parsing_are_decided(env):
    lone = b'{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"echo \\ud800'
    lone += b"a" * 70_000 + b'"}}'
    deep = b'{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":' + b"[" * 70_000 + b"]" * 70_000 + b"}"
    for name, raw in (("lone surrogate", lone), ("deep nesting", deep)):
        code, out, elapsed = dispatch(env, None, raw=raw)
        assert code == 0 and decision(out) == "ask" and elapsed < 1, name


def test_missing_or_unknown_event_gets_the_limit(env):
    big = {"command": "echo " + "a" * 70_000}
    grok = {"toolName": "run_terminal_command", "toolInput": big}  # Grok's camelCase payload
    for payload, host in ((grok, {"GROK_SESSION_ID": "g", "GROK_HOOK_EVENT": "PreToolUse"}),
                          (grok, {}),
                          ({"hook_event_name": "SomethingNew", "tool_name": "Bash", "tool_input": big}, {})):
        _, out, _ = dispatch(env, payload, host=host)
        assert decision(out) == "ask", payload.get("hook_event_name")
    _, out, _ = dispatch(env, dict(pre("Bash", big), hook_event_name="PostToolUse"))
    assert out is None


def test_ungated_hooks_are_untouched(env):
    big = pre("Bash", {"command": "echo " + "a" * 70_000})
    code, out, _ = dispatch(env, big, script="hooks/fat_output_advisor.sh")
    assert code == 0 and (out is None or decision(out) != "ask")


@pytest.mark.parametrize("script, command", [
    (SUBARU, "python3 scripts/epifan_roundtrip.py encrypt --in x --out " + "y" * 800_000),
    ("hooks/pg_rotation_propagation_guard.sh",
     "psql " + "a" * 150_000 + " -c \"ALTER ROLE app PASSWORD 'x'\""),
    ("hooks/bash_command_guard.sh", "echo " + "b" * 10_000_000),
])
def test_known_slow_inputs_now_decide_within_a_second(env, script, command):
    # #640: these drove the guards past their 5 s timeout, which lets the call run.
    code, out, elapsed = dispatch(env, pre("Bash", {"command": command}), script=script)
    assert code == 0 and decision(out) == "ask" and elapsed < 1, elapsed
    print(f"{script} {len(command)} bytes: {elapsed:.3f} s")


def test_quarantined_guard_input_over_the_limit_asks(env, monkeypatch):
    monkeypatch.syspath_prepend(str(CORE / "hooks"))
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", env["FABRICATED_USER_TURN_GUARD_STATE_DIR"])
    import fabricated_user_turn_guard as futg
    assert futg.arm_session("s", "0" * 64, "fabricated_user_turn")
    _, out, elapsed = dispatch(env, pre("Bash", {"command": "echo " + "c" * 40_000}),
                               script="hooks/fabricated_user_turn_guard.py")
    assert decision(out) == "ask"  # under 64 KiB: the guard itself asks (#642)
    _, out, elapsed = dispatch(env, pre("Bash", {"command": "echo " + "c" * 200_000}),
                               script="hooks/fabricated_user_turn_guard.py")
    assert decision(out) == "ask" and elapsed < 1
    assert "64 KiB" in out["hookSpecificOutput"]["permissionDecisionReason"]


def tool_dir(tmp_path, *, python=None) -> str:
    """A PATH with only the tools the dispatcher needs, and a chosen python3."""
    bin_dir = tmp_path / "toolbin"
    bin_dir.mkdir()
    for tool in ("bash", "cat", "wc", "mktemp", "rm", "grep"):
        (bin_dir / tool).symlink_to(shutil.which(tool))
    if python is not None:
        (bin_dir / "python3").write_text(python)
        (bin_dir / "python3").chmod(0o755)
    return str(bin_dir)


# Without a payload the host is unknown unless stamped: deny, except a Claude stamp.
FAILURE_HOSTS = (({}, "deny"), ({"PLUGIN_ROOT": "/p"}, "deny"), ({"HARNESS_CHASSIS": "codex"}, "deny"),
                 ({"HARNESS_CHASSIS": "kimi"}, "deny"), ({"HARNESS_CHASSIS": "claude", "PLUGIN_ROOT": "/p"}, "ask"),
                 ({"HARNESS_CHASSIS": "grok"}, "deny"),
                 # inherited Grok variables with PLUGIN_ROOT (a Codex process): its own form
                 ({"GROK_SESSION_ID": "g", "PLUGIN_ROOT": "/p"}, "deny"))


def explicit(out, want):
    assert out is not None and decision(out) == want, out
    if "hookSpecificOutput" not in out:
        return out["reason"]
    return out["hookSpecificOutput"]["permissionDecisionReason"]


def test_no_private_buffer_is_an_explicit_decision(env, tmp_path):
    small = pre("Bash", {"command": "echo ok"})
    # root writes into a read-only directory, so that variant needs another user.
    broken_dirs = [tmp_path / "missing"] + ([tmp_path / "readonly"] if os.geteuid() else [])
    for broken in broken_dirs:
        if broken.name == "readonly":
            broken.mkdir()
            broken.chmod(0o500)
        for host, want in FAILURE_HOSTS:
            code, out, _ = dispatch(dict(env, TMPDIR=str(broken)), small, host=host)
            assert code == 0 and "private buffer" in explicit(out, want), (broken.name, host)


def test_without_python_a_large_input_is_decided(env, tmp_path):
    big = pre("Bash", {"command": "echo " + "a" * 70_000})
    path = tool_dir(tmp_path)
    for host, want in FAILURE_HOSTS:
        if not host:
            want = "ask"  # the buffered payload is Claude Code's
        code, out, _ = dispatch(dict(env, PATH=path), big, host=host)
        assert code == 0 and "measure a large input" in explicit(out, want), host
        assert ("hookSpecificOutput" in out) == (host.get("HARNESS_CHASSIS") != "grok"), host
    # Unstamped payloads without PLUGIN_ROOT: Codex and Kimi carry their own keys.
    for extra, want in (({"turn_id": "t"}, "deny"), ({"client_type": "kimi_code_cli"}, "deny"), ({}, "ask")):
        code, out, _ = dispatch(dict(env, PATH=path), dict(big, **extra))
        assert code == 0 and explicit(out, want), extra
    # An unstamped Grok payload, with or without its variables: top-level deny.
    grok = {"toolName": "run_terminal_command", "toolInput": big["tool_input"]}
    for host in ({}, {"GROK_SESSION_ID": "g", "GROK_HOOK_EVENT": "PreToolUse"}):
        code, out, _ = dispatch(dict(env, PATH=path), grok, host=host)
        assert code == 0 and set(out) == {"decision", "reason"} and out["decision"] == "deny", host


def test_a_crashing_gate_is_an_explicit_decision(env, tmp_path):
    big = pre("Bash", {"command": "echo " + "a" * 70_000})
    for name, script in (("exit 1", "#!/bin/sh\nexit 1\n"), ("killed", "#!/bin/sh\nkill -9 $$\n"),
                         ("silent 0", "#!/bin/sh\nexit 0\n")):
        folder = tmp_path / name.replace(" ", "_")
        folder.mkdir()
        code, out, _ = dispatch(dict(env, PATH=tool_dir(folder, python=script)), big)
        assert code == 0 and decision(out) == "ask", name


def test_a_failed_payload_check_is_never_a_claude_ask(env, tmp_path):
    # Without Python the dispatcher reads the payload with grep. A grep that is
    # missing (127) or killed (137) must not be read as "no Codex keys found".
    big = pre("Bash", {"command": "echo " + "a" * 70_000})
    for name, grep in (("missing", None), ("killed", "#!/bin/sh\nkill -9 $$\n")):
        folder = tmp_path / name
        folder.mkdir()
        path = tool_dir(folder)
        (Path(path) / "grep").unlink()
        if grep:
            (Path(path) / "grep").write_text(grep)
            (Path(path) / "grep").chmod(0o755)
        code, out, _ = dispatch(dict(env, PATH=path), big)
        assert code == 0 and explicit(out, "deny"), name


def test_a_payload_with_both_shapes_is_undecided(env, tmp_path):
    # A Grok payload whose input nests a snake_case tool_name is neither host for sure.
    nested = {"toolName": "run_terminal_command",
              "toolInput": {"command": "echo " + "a" * 70_000, "meta": {"tool_name": "x"}}}
    result = subprocess.run(["bash", str(DISPATCHER), "harness-core", SUBARU], input=json.dumps(nested),
                            env=dict(env, PATH=tool_dir(tmp_path)), capture_output=True, text=True,
                            timeout=30)
    assert result.returncode == 2 and not result.stdout and "measure a large input" in result.stderr


def test_without_a_payload_inherited_grok_variables_refuse_on_stderr(env, tmp_path):
    # No buffer, no stamp, GROK_* set: Claude Code, Codex or Grok. Status 2 blocks on all.
    small = pre("Bash", {"command": "echo ok"})
    result = subprocess.run(["bash", str(DISPATCHER), "harness-core", SUBARU], input=json.dumps(small),
                            env=dict(env, TMPDIR=str(tmp_path / "missing"), GROK_SESSION_ID="g"),
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 2 and not result.stdout and "private buffer" in result.stderr
    result = subprocess.run(["bash", str(DISPATCHER), "harness-core", SUBARU], input=json.dumps(small),
                            env=dict(env, TMPDIR=str(tmp_path / "missing"), GROK_SESSION_ID="g",
                                     HARNESS_CHASSIS="grok"), capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and json.loads(result.stdout)["decision"] == "deny"


def gated_commands():
    targets = set(gate.gated())
    for plugin in gate.PLUGINS:
        path = CORE.parent / plugin / "hooks/hooks.json"
        if not path.exists():
            continue
        for event, blocks in json.loads(path.read_text())["hooks"].items():
            for block in blocks:
                for hook in block["hooks"]:
                    command = hook["command"]
                    for target in targets:
                        if f'harness-hook" {target.replace("/", " ", 1)}' in command:
                            yield event, target, command


def test_gated_registrations_preserve_refusal(env, tmp_path):
    # The same script is gated on PostToolUse and PostToolUseFailure too (#708).
    link = tmp_path / ".local/bin/harness-hook"
    link.parent.mkdir(parents=True)
    link.symlink_to(DISPATCHER)
    commands = list(gated_commands())
    assert {target for _, target, _ in commands} == set(gate.gated())
    assert {event for event, target, _ in commands if target.endswith("/fabricated_user_turn_guard.py")} == {
        "PreToolUse", "PostToolUse", "PostToolUseFailure"}
    for event, target, command in commands:
        payload = json.dumps(pre("Bash", {"command": "echo ok"}, event))
        broken = dict(env, GROK_SESSION_ID="g", TMPDIR=str(tmp_path / "missing"))
        result = subprocess.run(["sh", "-c", command], input=payload, env=broken, text=True,
                                capture_output=True, timeout=10, cwd=tmp_path)
        assert result.returncode == 2 and not result.stdout and "private buffer" in result.stderr, (event, target)
        result = subprocess.run(["sh", "-c", command], input=payload, env=env, text=True,
                                capture_output=True, timeout=10, cwd=tmp_path)
        # The PowerShell guard refuses unconditionally, including on a small input.
        expected = 2 if target.endswith("/powershell_guard.sh") else 0
        assert result.returncode == expected and not result.stdout and "private buffer" not in result.stderr, target
    print(f"refusals and small controls {len(commands)}/{len(commands)} each")


def test_fabricated_turn_registrations_keep_fail_open(env, tmp_path):
    link = tmp_path / ".local/bin/harness-hook"
    link.parent.mkdir(parents=True)
    link.write_text("#!/bin/sh\n# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1\nexit 1\n")
    link.chmod(0o700)
    commands = [cmd for _, target, cmd in gated_commands() if target.endswith("/fabricated_user_turn_guard.py")]
    assert len(commands) == 3
    for command in commands:
        result = subprocess.run(["sh", "-c", command], input=b"{}", env=env, capture_output=True, timeout=10)
        assert result.returncode == 0 and not result.stdout
    print(f"non-refusal errors {len(commands)}/{len(commands)}")


@pytest.mark.parametrize("guard, expected", [
    ("fabricated_user_turn_guard.py", 0), ("bash_command_guard.sh", 127),
])
def test_registration_treats_unreadable_guard_as_missing(env, tmp_path, guard, expected):
    core = tmp_path / "harness-core"
    (core / "bin").mkdir(parents=True)
    (core / "hooks").mkdir()
    link = tmp_path / ".local/bin/harness-hook"
    link.parent.mkdir(parents=True)
    link.symlink_to(shutil.copy2(DISPATCHER, core / "bin"))
    script = core / "hooks" / guard
    (command,) = (cmd for event, target, cmd in gated_commands()
                  if event == "PreToolUse" and target.endswith("/" + guard))

    def run():
        result = subprocess.run(["sh", "-c", command], input=b"{}", env=env, capture_output=True, timeout=10)
        return result.returncode, result.stdout, result.stderr

    missing = run()
    assert missing[:2] == (expected, b"") and b"script not found" in missing[2]
    script.touch(mode=0)
    if os.access(script, os.R_OK):
        pytest.skip("this user can read mode 000 files")
    assert run() == missing


def test_an_unreadable_input_is_an_explicit_decision(env, tmp_path):
    for host, want in FAILURE_HOSTS:
        stdin = os.open(tmp_path, os.O_RDONLY)  # reading a directory fails
        try:
            result = subprocess.run(["bash", str(DISPATCHER), "harness-core", SUBARU], stdin=stdin,
                                    env=dict(env, **host), capture_output=True, timeout=30)
        finally:
            os.close(stdin)
        assert result.returncode == 0
        assert "read the hook input" in explicit(json.loads(result.stdout), want), host


def files_holding(directory: Path, marker: bytes) -> list[str]:
    found = []
    for path in directory.rglob("*"):
        try:
            if path.is_file() and marker in path.read_bytes():
                found.append(path.name)
        except OSError:
            pass
    return found


def test_no_payload_bytes_on_disk(env):
    scratch = Path(env["TMPDIR"])
    payload = json.dumps(pre("Bash", {"command": "echo " + CANARY + "x" * 3_000_000})).encode()
    proc = subprocess.Popen(["bash", str(DISPATCHER), "harness-core", SUBARU], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    seen, named, checks = [], [], 0
    for start in range(0, len(payload), 64 * 1024):
        proc.stdin.write(payload[start:start + 64 * 1024])
        proc.stdin.flush()
        seen += files_holding(scratch, CANARY.encode())
        named += [p.name for p in scratch.iterdir() if p.name.startswith("harness-hook.")]
        checks += 1
    proc.stdin.close()
    proc.wait(30)
    seen += files_holding(scratch, CANARY.encode())
    assert not seen and not named and proc.returncode == 0 and checks > 40

    killed = subprocess.Popen(["bash", str(DISPATCHER), "harness-core", SUBARU], stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                              start_new_session=True)
    killed.stdin.write(payload[: len(payload) // 2])
    killed.stdin.flush()
    time.sleep(0.3)
    os.killpg(killed.pid, signal.SIGKILL)  # a hook timeout in the middle of the write
    killed.wait(10)
    assert not files_holding(scratch, CANARY.encode())
    assert not [p for p in scratch.iterdir() if p.name.startswith("harness-hook.")]
    print(f"no payload file in {checks + 2} checks, normal run and SIGKILL")
