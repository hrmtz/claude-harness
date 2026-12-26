#!/usr/bin/env python3
"""Shell guard registration and decisions for Claude Code and Grok.

Claude Code's Monitor tool runs tool_input.command as a shell stream (#525).

Claude Code 2.1.314 and later already deliver a shell-backed Monitor call to
Bash-only PreToolUse hooks as tool_name "Bash". This file does not show a
runtime bypass on those hosts. It requires the explicit registration instead,
so the guards also hold on hosts without that conversion and on Grok, whose
tool is `monitor`:

- every PreToolUse shell guard is registered for Monitor (and Grok's monitor);
- each guard gives the real Monitor payload the same decision as the Bash
  payload. The Bash payload is also the host-dispatch control: it is what a
  converting host sends a Bash-only hook for the same Monitor call.

Calling a hook directly skips the host's conversion, so a failure here on an
older revision is a registration gap, not proof of a live bypass.
Run: python3 -m pytest -q plugins/harness-core/tests/test_monitor_shell_guard.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PLUGINS = ROOT / "plugins"
CORE = PLUGINS / "harness-core" / "hooks"
RAILS = PLUGINS / "harness-rails" / "hooks"

SHELL_GUARDS = {
    "bash_command_guard.sh", "subaruedit_hex_codec_guard.py", "branch_policy_guard.sh",
    "pg_rotation_propagation_guard.sh", "sanada_autobackup.sh",
    "pipeline_preflight_gate.sh", "phase_review_gate.sh",
}
# Bash PreToolUse hooks not registered for Monitor by name (advice only). A
# converting host still delivers Monitor calls to them as Bash.
BASH_ONLY_ADVISORS = {"fat_output_advisor.sh"}
MONITOR_SCRUBBERS = {"credential_value_scrub.sh", "credential_scrub.sh"}


def matches(matcher: str | None, tool: str) -> bool:
    """Claude Code matcher rules: exact names, a `|` list, or a regex."""
    if matcher in (None, "", "*"):
        return True
    if re.fullmatch(r"[A-Za-z0-9_|]+", matcher):
        return tool in matcher.split("|")
    return re.search(matcher, tool) is not None


def registered(event: str, tool: str) -> set[str]:
    names = set()
    for hooks_json in PLUGINS.glob("*/hooks/hooks.json"):
        for block in json.loads(hooks_json.read_text()).get("hooks", {}).get(event, []):
            if not matches(block.get("matcher"), tool):
                continue
            for hook in block["hooks"]:
                names.update(re.findall(r"hooks/([A-Za-z0-9_]+\.(?:sh|py))", hook["command"]))
    return names


def test_shell_guards_registered_for_monitor():
    bash, monitor = registered("PreToolUse", "Bash"), registered("PreToolUse", "Monitor")
    assert SHELL_GUARDS <= bash
    assert SHELL_GUARDS <= monitor, SHELL_GUARDS - monitor
    # A new Bash PreToolUse hook covers Monitor unless it is added to the allowlist.
    assert bash - monitor <= BASH_ONLY_ADVISORS, bash - monitor
    assert MONITOR_SCRUBBERS <= registered("PostToolUse", "Monitor")
    # Grok names its tool `monitor` and has no Monitor alias; its matcher is exact.
    grok = json.loads((PLUGINS / "cross_cli_hooks.json").read_text())["grok"]["hooks"]
    grok = {Path(item if isinstance(item, str) else item["path"]).name for item in grok}
    assert (SHELL_GUARDS & grok) <= registered("PreToolUse", "monitor")
    assert (MONITOR_SCRUBBERS & grok) <= registered("PostToolUse", "monitor")
    assert (MONITOR_SCRUBBERS & grok) <= registered("PostToolUseFailure", "monitor")


def test_powershell_refusal(tmp_path):
    """Replay Claude Code 2.1.352 PreToolUse inputs through the actual command (#544)."""
    blocks = json.loads((CORE / "hooks.json").read_text())["hooks"]["PreToolUse"]
    hook, = (h for block in blocks if block.get("matcher") == "PowerShell"
             for h in block["hooks"] if "powershell_guard.sh" in h["command"])
    assert hook["onFailure"] == "block"
    assert not hook.get("if") and not hook.get("async")
    other_tools = ("Bash", "Monitor", "REPL")
    for name in other_tools:
        assert "powershell_guard.sh" not in registered("PreToolUse", name)

    inputs = ({"command": "Write-Output BLOCK544"},
              {"command": "Write-Output OK544", "description": "Fixture 544",
               "timeout": 5000, "run_in_background": False}, {})
    env = dict(HOME=str(tmp_path), PATH=os.environ["PATH"], CLAUDE_PLUGIN_ROOT=str(CORE.parent))
    dispatcher = tmp_path / ".local/bin/harness-hook"
    refused = 0
    for use_dispatcher in (False, True):
        if use_dispatcher:
            dispatcher.parent.mkdir(parents=True)
            dispatcher.symlink_to(CORE.parent / "bin/harness-hook")
            env["CLAUDE_PLUGIN_ROOT"] = str(tmp_path / "missing-fallback")
        for data in inputs:
            payload = dict(hook_event_name="PreToolUse", tool_name="PowerShell", tool_input=data)
            proc = subprocess.run(["sh", "-c", hook["command"]], input=json.dumps(payload),
                                  env=env, cwd=tmp_path, text=True, capture_output=True, timeout=5)
            assert proc.returncode == 2, proc.stderr
            assert "PowerShell" in proc.stderr and "Bash" in proc.stderr
            assert "Write-Output" not in proc.stderr + proc.stdout
            refused += 1
    print(f"PowerShell refused {refused}/{2 * len(inputs)}, "
          f"other tools excluded {len(other_tools)}/{len(other_tools)}")


def test_code_mode_bash_contract(tmp_path):
    """Synthetic documented inner Bash calls. The loopback gateway cannot enable REPL (#544)."""
    assert "bash_command_guard.sh" in registered("PreToolUse", "Bash")
    cases = (("cd 'app' && pgrep -af '[z]zz-nonexistent-probe-544'", "deny"),
             ("cd 'app' && printf OK544", "allow"))
    for i, (command, expected) in enumerate(cases, 1):
        payload = dict(hook_event_name="PreToolUse", tool_name="Bash", tool_use_id=f"repl_{i}",
                       cwd=str(tmp_path), tool_input={"command": command})
        result = run(CORE / "bash_command_guard.sh", payload, tmp_path)
        assert decision(result) == expected
        if expected == "deny":
            assert "pgrep" in result.stdout
    print(f"Synthetic Code Mode Bash controls {i}/{len(cases)}")


def test_grok_monitor_payload_is_guarded(tmp_path):
    payload = {"toolName": "monitor", "hookEventName": "pre_tool_use",
               "toolInput": {"command": "sops -d x.enc.yaml", "description": "x"}}
    env_extra = {"GROK_HOOK_EVENT": "pre_tool_use"}
    for hook in (CORE / "bash_command_guard.sh", RAILS / "pipeline_preflight_gate.sh"):
        if hook.name == "pipeline_preflight_gate.sh":
            payload["toolInput"]["command"] = "vastai create instance 1"
        assert decision(run(hook, payload, tmp_path, env_extra=env_extra)) == "deny", hook.name


def clean_env(home: Path) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GROK_", "ANTIGRAVITY_", "CODEX_", "KIMI_", "HARNESS_"))}
    env["HOME"] = str(home)
    return env


def run(hook: Path, payload: dict, home: Path, cwd: Path | None = None, env_extra=None):
    runner = [sys.executable] if hook.suffix == ".py" else ["bash"]
    env = dict(clean_env(home), **(env_extra or {}))
    proc = subprocess.run(runner + [str(hook)], input=json.dumps(payload), capture_output=True,
                          text=True, env=env, cwd=cwd, timeout=30, check=False)
    return proc


def decision(proc) -> str:
    if proc.returncode == 2:
        return "deny"
    assert proc.returncode == 0, (proc.returncode, proc.stderr)
    out = proc.stdout.strip()
    if not out:
        return "allow"
    data = json.loads(out)
    return data.get("hookSpecificOutput", {}).get("permissionDecision") or data.get("decision") or "allow"


def payloads(command, cwd: Path):
    common = {"session_id": "s525", "hook_event_name": "PreToolUse", "cwd": str(cwd)}
    return (
        dict(common, tool_name="Bash", tool_input={"command": command, "description": "x"}),
        dict(common, tool_name="Monitor",
             tool_input={"command": command, "description": "x", "timeout_ms": 300000}),
    )


def parity(hook: Path, command: str, tmp_path: Path, cwd: Path | None = None) -> str:
    cwd = cwd or tmp_path
    results = []
    for index, payload in enumerate(payloads(command, cwd)):
        home = tmp_path / f"home{index}"
        home.mkdir(exist_ok=True)
        results.append(decision(run(hook, payload, home, cwd)))
    assert results[0] == results[1], (command, results)
    return results[0]


def test_bash_command_guard_monitor_parity(tmp_path):
    hook = CORE / "bash_command_guard.sh"
    assert parity(hook, "sops -d secrets.enc.yaml", tmp_path) == "deny"
    assert parity(hook, "while true; do sops -d x.enc.yaml | grep KEY; sleep 5; done", tmp_path) == "deny"
    assert parity(hook, "tail -f app.log | grep --line-buffered ERROR", tmp_path) == "allow"


def test_formation_order_text_parity(tmp_path):
    hook = CORE / "bash_command_guard.sh"
    for command in (
        'formation order --why "isolation" worker "check TMUX_TMPDIR"',
        'formation object ord-1 "TMUX_TMPDIR is shared"',
        'formation cancel ord-1 ord-2 "TMUX_TMPDIR changed"',
    ):
        assert parity(hook, command, tmp_path) == "allow", command
    for command in (
        'formation orders "TMUX_TMPDIR"',
        'formation order-extra worker "TMUX_TMPDIR"',
        'formation object ord-1 "TMUX_TMPDIR" >out',
        'formation cancel ord-1 "TMUX_TMPDIR" | sh',
    ):
        assert parity(hook, command, tmp_path) == "deny", command


def test_quoted_heredoc_parity(tmp_path):
    """#802, #803, #807: a stray or paired quote must neither block prose nor hide a denial."""
    hook = CORE / "bash_command_guard.sh"
    cases = json.loads(Path(__file__).with_name("quoted_heredocs.json").read_text())
    for key, templates in cases.items():
        want = key.split("_")[0]  # deny_credential is a deny with another reason
        for template in templates:
            for owner in ("owners", "owner's", 'owner"s'):
                command = template.replace("owner's", owner)
                for payload in payloads(command, tmp_path):
                    proc = run(hook, payload, tmp_path, tmp_path)
                    assert proc.returncode == 0, (command, proc.stderr)
                    assert decision(proc) == want, command
                    if key == "deny":
                        assert "systemctl" in proc.stdout, command


def test_bash_command_guard_monitor_shapes(tmp_path):
    hook = CORE / "bash_command_guard.sh"
    base = {"session_id": "s525", "hook_event_name": "PreToolUse", "tool_name": "Monitor",
            "cwd": str(tmp_path)}
    # ws source: no shell runs, nothing to guard.
    ws = dict(base, tool_input={"ws": {"url": "wss://example.invalid/s"}, "description": "x",
                                "timeout_ms": 1000})
    assert decision(run(hook, ws, tmp_path)) == "allow"
    # A command that is not a string is refused, as for Bash.
    bad = dict(base, tool_input={"command": ["sops", "-d", "x.enc.yaml"], "description": "x",
                                 "timeout_ms": 1000})
    assert decision(run(hook, bad, tmp_path)) == "deny"


def test_branch_policy_guard_monitor_parity(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    hook = CORE / "branch_policy_guard.sh"
    assert parity(hook, f"cd {repo} && git commit -m x", tmp_path, cwd=repo) == "deny"
    assert parity(hook, f"cd {repo} && git log --oneline -n 3", tmp_path, cwd=repo) == "allow"


def test_pg_rotation_guard_monitor_parity(tmp_path):
    hook = CORE / "pg_rotation_propagation_guard.sh"
    assert parity(hook, "bash scripts/_rotate_mars_pg_roles.sh app", tmp_path) == "deny"
    assert parity(hook, "bash scripts/_rotate_mars_pg_roles.sh --dry-run", tmp_path) == "allow"


def test_preflight_gate_monitor_parity(tmp_path):
    hook = RAILS / "pipeline_preflight_gate.sh"
    assert parity(hook, "vastai create instance 123 --image x", tmp_path) == "deny"
    assert parity(hook, "vastai show instances", tmp_path) == "allow"


def test_sanada_backs_up_monitor_command(tmp_path):
    hook = CORE / "sanada_autobackup.sh"
    original = b"DATA-525\x00\xff\n"
    cases = (("rm target.txt", True), ("date > target.txt", True), ("date >> target.txt", False))
    for tool in ("Bash", "Monitor"):
        for index, (command, want_backup) in enumerate(cases):
            work, home = tmp_path / f"work-{tool}-{index}", tmp_path / f"home-{tool}-{index}"
            work.mkdir()
            home.mkdir()
            (work / "target.txt").write_bytes(original)
            payload = {"tool_name": tool, "cwd": str(work), "hook_event_name": "PreToolUse",
                       "tool_input": {"command": command, "description": "x", "timeout_ms": 1000}}
            assert decision(run(hook, payload, home, work)) == "allow"
            saved = [p for p in (home / "sanada_backup_persistent").rglob("target.txt") if p.is_file()]
            if want_backup:
                assert saved and all(p.read_bytes() == original for p in saved), (tool, command, saved)
            else:
                assert not saved, (tool, command, saved)
