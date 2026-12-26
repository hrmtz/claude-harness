#!/usr/bin/env python3
"""Acceptance tests for the fabricated-user-turn quarantine gate."""
from __future__ import annotations

import concurrent.futures
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks" / "fabricated_user_turn_guard.py"
ADVISOR = ROOT / "hooks" / "fabricated_user_turn_advisor.py"
HOOKS_JSON = ROOT / "hooks" / "hooks.json"
SPEC = importlib.util.spec_from_file_location("fabricated_user_turn_guard", HOOK)
assert SPEC and SPEC.loader
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)

SESSION = "123e4567-e89b-12d3-a456-426614174000"
FP1 = hashlib.sha256(b"incident one").hexdigest()
FP2 = hashlib.sha256(b"incident two").hexdigest()


def state_path(directory: Path) -> Path:
    return directory / f"{SESSION}.json"


def read_state(directory: Path) -> dict:
    return json.loads(state_path(directory).read_text())


def payload(event: str, tool_id: str, tool_name: str = "Agent", command: str = "") -> dict:
    result = {
        "hook_event_name": event,
        "session_id": SESSION,
        "tool_use_id": tool_id,
        "tool_name": tool_name,
        "tool_input": {},
    }
    if tool_name == "Bash":
        result["tool_input"]["command"] = command
    elif tool_name == "Monitor":
        result["tool_input"] = {"command": command, "description": "watch", "timeout_ms": 300000}
    return result


def run_hook(data: object, directory: Path, hook: Path = HOOK,
             host: dict | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for name in ("HARNESS_CHASSIS", "PLUGIN_ROOT", "ANTIGRAVITY_CONVERSATION_ID"):
        env.pop(name, None)  # the host decides the output form (#693)
    env.update(host or {})
    env["FABRICATED_USER_TURN_GUARD_STATE_DIR"] = str(directory)
    return subprocess.run(
        ["python3", str(hook)],
        input=json.dumps(data),
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=5,
    )


def test_arm_idempotence_rearm_and_permissions(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    assert guard.arm_session(SESSION, FP1, "fabricated_user_turn")
    first = read_state(tmp_path)
    assert first["status"] == "active"
    assert first["armed_by"] == "fabricated_user_turn"
    assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o700
    assert stat.S_IMODE(state_path(tmp_path).stat().st_mode) == 0o600

    assert guard.pre_tool_use(payload("PreToolUse", "tool-approved"))
    guard.post_tool_use(payload("PostToolUse", "tool-approved"))
    quarantined = read_state(tmp_path)
    assert quarantined["status"] == "active"
    assert quarantined["pending_tool_use_ids"] == []

    assert guard.arm_session(SESSION, FP1, "fabricated_user_turn")
    assert read_state(tmp_path) == quarantined
    assert guard.arm_session(SESSION, FP2, "fabricated_user_turn")
    rearmed = read_state(tmp_path)
    assert rearmed["status"] == "active"
    assert rearmed["incident_fingerprint"] == FP2
    assert rearmed["pending_tool_use_ids"] == []


def test_pre_post_ack_semantics(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    assert guard.arm_session(SESSION, FP1, "fabricated_user_turn")

    ask = guard.pre_tool_use(payload("PreToolUse", "denied"))
    assert ask["hookSpecificOutput"]["permissionDecision"] == "ask"
    # A denied tool has no PostToolUse edge.  Its pending ID cannot clear state.
    assert read_state(tmp_path)["status"] == "active"

    guard.post_tool_use(payload("PostToolUse", "wrong-id"))
    assert read_state(tmp_path)["status"] == "active"

    assert guard.pre_tool_use(payload("PreToolUse", "approved-read", "Read"))
    guard.post_tool_use(payload("PostToolUse", "approved-read", "Read"))
    state = read_state(tmp_path)
    assert state["status"] == "active"
    assert "approved-read" not in state["pending_tool_use_ids"]

    guard.pre_tool_use(
        payload("PreToolUse", "approved-push", "Bash", "git push origin HEAD")
    )
    guard.post_tool_use(
        payload("PostToolUse", "approved-push", "Bash", "git push origin HEAD")
    )
    state = read_state(tmp_path)
    assert state["status"] == "active"
    assert "approved-push" not in state["pending_tool_use_ids"]

    assert guard.arm_session(SESSION, FP2, "other_detector")
    state = read_state(tmp_path)
    assert state["armed_by"] == "fabricated_user_turn"
    assert state["incident_fingerprint"] == FP1

    state_path(tmp_path).unlink()
    assert guard.arm_session(SESSION, FP2, "other_detector")
    ask = guard.pre_tool_use(payload("PreToolUse", "attempted-but-failed"))
    assert ask["hookSpecificOutput"]["permissionDecision"] == "ask"
    guard.post_tool_use(payload("PostToolUseFailure", "attempted-but-failed"))
    state = read_state(tmp_path)
    assert state["status"] == "acknowledged"
    assert state["acknowledged_tool_use_id"] == "attempted-but-failed"

    assert guard.arm_session(SESSION, FP1, "fabricated_user_turn")
    guard.post_tool_use(payload("PostToolUse", "denied"))
    assert read_state(tmp_path)["status"] == "active"


def grok_payload(tool_id: str) -> dict:
    # Grok 1.0.116 sends both spellings in the same PreToolUse event.
    data = payload("PreToolUse", tool_id, "run_terminal_command")
    data["tool_input"]["command"] = "true"
    return dict(data, hookEventName="pre_tool_use", sessionId=SESSION, toolUseId=tool_id,
                toolName=data["tool_name"], toolInput=data["tool_input"])


def test_codex_gets_deny_where_other_hosts_get_ask(monkeypatch, tmp_path):
    # Claude Code and Grok keep "ask" (#693).
    # (host environment, payload shape, decision, host named in the deny reason)
    hosts = [
        ({"HARNESS_CHASSIS": "codex"}, "claude", "deny", "Codex"),
        ({"PLUGIN_ROOT": "/plugin"}, "claude", "deny", "Codex"),  # native Codex plugin host
        ({"HARNESS_CHASSIS": "codex", "PLUGIN_ROOT": "/plugin"}, "claude", "deny", "Codex"),
        ({}, "claude", "ask", None),  # Claude Code
        ({"HARNESS_CHASSIS": "claude", "PLUGIN_ROOT": "/plugin"}, "claude", "ask", None),
        ({"HARNESS_CHASSIS": "kimi"}, "claude", "deny", "Kimi"),
        ({}, "kimi", "deny", "Kimi"),  # unstamped Kimi hook: client_type in the payload
        ({"HARNESS_CHASSIS": "claude"}, "kimi", "ask", None),  # the stamp decides first
        ({"HARNESS_CHASSIS": "grok"}, "grok", "ask", None),
        ({"GROK_SESSION_ID": "g"}, "grok", "ask", None),
        ({"ANTIGRAVITY_CONVERSATION_ID": "c", "PLUGIN_ROOT": "/plugin"}, "agy", "deny", "Antigravity"),
        # A Codex session that inherited agy's variable from the shell that started it.
        ({"ANTIGRAVITY_CONVERSATION_ID": "c", "HARNESS_CHASSIS": "codex"}, "claude", "deny", "Codex"),
        ({"ANTIGRAVITY_CONVERSATION_ID": "c", "PLUGIN_ROOT": "/plugin"}, "codex", "deny", "Codex"),
    ]
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    for index, (host, shape, _, _) in enumerate(hosts):
        tool_id = f"clean-{index}"
        data = grok_payload(tool_id) if shape == "grok" else payload("PreToolUse", tool_id)
        assert run_hook(data, tmp_path, host=host).stdout == ""
    assert guard.arm_session(SESSION, FP1, "fabricated_user_turn")
    for index, (host, shape, want, named) in enumerate(hosts):
        data = payload("PreToolUse", f"quarantined-{index}", "Bash", "true")
        if shape == "agy":  # agy's own payload shape (hook_compat.normalize)
            data = {"hookEventName": "PreToolUse", "conversationId": SESSION,
                    "toolCall": {"id": f"quarantined-{index}", "name": "run_command",
                                 "args": {"CommandLine": "true"}}}
        elif shape == "codex":
            data["turn_id"] = "turn"  # Codex's payload, measured on 0.179.0
        elif shape == "kimi":
            data.update(client_type="kimi_code_cli", tool_call_id="call")  # Kimi 2.10.2
        elif shape == "grok":
            data = grok_payload(f"quarantined-{index}")
        result = run_hook(data, tmp_path, host=host)
        assert result.returncode == 0 and not result.stderr, host
        output = json.loads(result.stdout)
        if shape == "agy" or host.get("HARNESS_CHASSIS") == "grok":  # top-level form
            decision, reason = output["decision"], output["reason"]
        else:
            decision = output["hookSpecificOutput"]["permissionDecision"]
            reason = output["hookSpecificOutput"]["permissionDecisionReason"]
        assert decision == want, host
        assert reason.startswith(guard.ASK_REASON)
        assert ("parent agent or the owner" in reason) == (want == "deny"), host
        assert named is None or f"{named} cannot ask for approval" in reason, host
    assert read_state(tmp_path)["status"] == "active"  # a deny never acknowledges
    print(f"hosts {len(hosts)}/{len(hosts)} quarantined, {len(hosts)}/{len(hosts)} clean")


def test_permission_follows_the_host(monkeypatch):
    # Each CLI's own payload, with and without its chassis stamp, and with and without
    # the agy and Grok variables that every shell those CLIs start inherits.
    spec = importlib.util.spec_from_file_location("hook_compat_hosts", ROOT / "hooks" / "hook_compat.py")
    compat = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compat)
    claude = {"hook_event_name": "PreToolUse", "session_id": SESSION, "tool_name": "Bash",
              "tool_input": {"command": "true"}, "tool_use_id": "t", "cwd": "/", "permission_mode": "default"}
    grok = grok_payload("t")
    clis = {  # payload, host variables, stamp, (ask becomes, output form)
        "claude": (claude, {}, "claude", ("ask", "hook")),
        "codex": (dict(claude, turn_id="turn"), {"PLUGIN_ROOT": "/p"}, "codex", ("deny", "hook")),
        # A Codex hook from config.toml rather than a plugin: no PLUGIN_ROOT.
        "codex-config": (dict(claude, turn_id="turn"), {}, "codex", ("deny", "hook")),
        "kimi": (dict(claude, client_type="kimi_code_cli", tool_call_id="call"), {}, "kimi", ("deny", "hook")),
        "grok": (grok, {"GROK_SESSION_ID": "g"}, "grok", ("ask", "top")),
        "grok-bare": (grok, {}, "grok", ("ask", "top")),
        # Keep a separate control for the camelCase-only fallback.
        "grok-camel": ({key: grok[key] for key in ("toolName", "toolInput")}, {}, None, ("ask", "top")),
        "agy": ({"hookEventName": "PreToolUse", "conversationId": "c",
                 "toolCall": {"id": "t", "name": "run_command", "args": {"CommandLine": "true"}}},
                {"PLUGIN_ROOT": "/p"}, None, ("deny", "top")),
    }
    checked = 0
    for cli, (data, env, stamp, (ask_becomes, form)) in clis.items():
        for inherited in ((), ("agy",), ("grok",), ("agy", "grok")):
            for stamped in (False, True) if stamp else (False,):
                for name in ("HARNESS_CHASSIS", "PLUGIN_ROOT", "ANTIGRAVITY_CONVERSATION_ID",
                             "GROK_SESSION_ID", "GROK_HOOK_EVENT"):
                    monkeypatch.delenv(name, raising=False)
                for name, value in env.items():
                    monkeypatch.setenv(name, value)
                if "agy" in inherited:
                    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "inherited")
                if "grok" in inherited:
                    monkeypatch.setenv("GROK_SESSION_ID", "inherited")
                    monkeypatch.setenv("GROK_HOOK_EVENT", "PreToolUse")
                if stamped:
                    monkeypatch.setenv("HARNESS_CHASSIS", stamp)
                case = (cli, inherited, stamped)
                # Without a stamp, the mixed Grok payload follows the Claude Code branch.
                if stamp == "grok" and not stamped:
                    expected_host, expected_form = "claude", "hook"
                else:
                    expected_host, expected_form = cli.split("-")[0], form
                assert compat.host(data) == expected_host, case
                for asked, want in (("ask", ask_becomes), ("deny", "deny")):
                    out = json.loads(compat.permission(data, asked, "why"))
                    if expected_form == "top":
                        assert set(out) == {"decision", "reason"}, case
                        decision, reason = out["decision"], out["reason"]
                    else:
                        decision = out["hookSpecificOutput"]["permissionDecision"]
                        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
                    assert decision == want, (case, asked)
                    if stamp == "grok":
                        assert reason == "why", case
                    assert ("cannot ask for approval" in reason) == (asked == "ask" and want == "deny"), case
                checked += 1
    assert checked == 56
    print(f"host matrix {checked}/56")


def test_parallel_pending_and_stop_post_race(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    assert guard.arm_session(SESSION, FP1, "fabricated_user_turn")
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        asks = list(
            pool.map(
                guard.pre_tool_use,
                [payload("PreToolUse", f"parallel-{index}") for index in range(8)],
            )
        )
    assert all(item["hookSpecificOutput"]["permissionDecision"] == "ask" for item in asks)
    assert set(read_state(tmp_path)["pending_tool_use_ids"]) == {
        f"parallel-{index}" for index in range(8)
    }

    # Whichever lock wins, the old Post ID cannot acknowledge the new fingerprint.
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = [
            pool.submit(
                guard.arm_session, SESSION, FP2, "fabricated_user_turn"
            ),
            pool.submit(guard.post_tool_use, payload("PostToolUse", "parallel-0")),
        ]
        for result in results:
            result.result()
    state = read_state(tmp_path)
    assert state["status"] == "active"
    assert state["incident_fingerprint"] == FP2


def test_command_matching_selected_and_excluded():
    selected = [
        "discord-bot post general hello",
        "formation spawn brief.md worker",
        "formation msg worker hello",
        "formation resolve request result",
        "formation ack request",
        "mailbox-send %1 hello",
        "git push origin HEAD",
        "git -C /repo push origin dev",
        "command git push",
        "env LC_ALL=C git -C /repo push",
        "true && git push",
        "printf x | gh api repos/o/r/issues -f title=x",
        "echo `git push origin HEAD`",
        "echo \"$(git push origin HEAD)\"",
        "echo \"it's done\" `git push origin HEAD`",
        "2>/dev/null git push origin HEAD",
        "eval 'formation msg worker hello'",
        "git status\ngit push origin HEAD",
        "cd /repo\ngit push origin HEAD",
        "x=$(\n  git push\n)",
        "x=$(\n  git status\n)\ngit push",
        "timeout 60 git push origin HEAD",
        "sudo -u builder git push origin HEAD",
        "nice -n 5 git push origin HEAD",
        "setsid git push origin HEAD",
        "stdbuf -oL git push origin HEAD",
        "flock /tmp/repo.lock git push origin HEAD",
        "xargs -I{} git push origin HEAD",
        "git -C '()' push",
        "git -C '{' push",
        "gh api repos/o/r",
        "gh issue create --title x",
        "gh pr merge 12",
        "gh release upload v1 file",
        "gh repo edit --visibility private",
        "gh workflow run ci.yml",
        "gh run rerun 123",
        "gh label create bug",
        "gh secret set NAME",
        "gh variable delete NAME",
        "gh gist edit abc",
        "bash -lc 'git -C /repo push origin dev'",
    ]
    excluded = [
        "git status",
        "git commit -m x",
        "formation report done",
        "formation done complete",
        "gh issue list",
        "gh issue view 1",
        "gh pr diff 1",
        "gh pr checkout 1",
        "gh release view v1",
        "gh repo view",
        "gh workflow view ci.yml",
        "gh run watch 123",
        "echo 'git push'",
        "echo '`git push`'",
        "printf '%s' 'formation msg worker hello'",
        "echo discord-bot post",
        "x=$(\n  git status\n)",
        "x=$(\n  git status\n)\necho ok",
        "python3 -m pytest",
    ]
    for command in selected:
        assert guard.command_is_target(command), command
    for command in excluded:
        assert not guard.command_is_target(command), command
    assert not guard.command_is_target("")


def test_compound_commands_in_outward_only_quarantine(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    outward = [
        "while true; do gh api repos/o/r/issues; sleep 30; done",
        'for r in a b; do git push origin "$r"; done',
        "if true; then git push; fi",
        "if git push; then :; fi",
        "if false; then :; else git push; fi",
        "if false; then :; elif git push; then :; fi",
        "while git push; do break; done",
        "until git push; do break; done",
        "{ git push; }",
        "! git push",
        "time git push",
        "time -p git push",
        "time -- git push",
        "coproc git push",
        "coproc task { git push; }",
        "(git push)",
        "true&&(git push)",
        "case x in x)git push;; esac",
        "case x in (x|y)git push;; *) :;; esac",
        "function pub { git push; }",
        "function pub() { git push; }",
        "pub() { git push; }",
        "pub(){ git push; }",
        "for ((i=0;i<1;i++));do git push;done",
        "if true; then while true; do ! git push; break; done; fi",
        "while :; do { env K=1 command git -C /repo push; }; break; done",
        "if true; then bash -lc 'if true; then git push; fi'; fi",
        "if true; then (git push); fi",
        "for i in a; do case $i in a) { git push; };; esac; done",
        "if true;then time -p ! env K=v timeout 30 git push;fi",
        "while true; do(git push);done",
        "if true;then\tgit push;fi",
        "if true\nthen git push\nfi",
        "for i in a\ndo\n  git push\ndone",
        "while true; do\ngh api repos/o/r/issues\ndone",
    ]
    ambiguous = [
        "while true; do{ git push; }; done",
        "while true;do{ git push;};done",
        "while true;do{git push;};done",
        "if true; then{ git push; }; fi",
        "pub(){git push;}",
        "git push 'unterminated",
        'if true; then echo "unterminated; fi',
    ]
    benign = [
        "while true; do gh issue list; sleep 30; done",
        'for r in a b; do git status "$r"; done',
        "if true; then git status; fi",
        "if ! git status; then echo git push; else echo done; fi",
        "echo 'while true; do git push; done'",
        "printf '%s' 'do' 'git' 'push'",
        "case a in a) git status;; b) gh issue view 1;; esac",
        "report(){ printf '%s' 'git push'; }",
        "function show { git status; }",
        "(git status)",
        "true&&(git status)",
        "time -p git status",
        "coproc stats { git status; }",
        "for ((i=0;i<1;i++));do git status;done",
        "if true; then while true; do ! git status; break; done; fi",
        "for i in a\ndo\n  git status\ndone",
        "while true; do echo 'git push'; done",
        "printf '%s' 'if' 'then' '{' 'git push' '}'",
        "echo '$(git push)'",
        "echo \"text\nthen git push\nfi\"",
    ]
    assert guard.pre_tool_use(payload("PreToolUse", "unarmed", "Bash", ambiguous[-1])) is None
    assert guard.arm_session(SESSION, FP1, "other_detector")
    for tool in ("Bash", "Monitor"):
        for label, commands, expected in (
            ("outward", outward, "ask"), ("ambiguous", ambiguous, "ask"), ("benign", benign, None)
        ):
            failures = []
            for index, command in enumerate(commands):
                data = payload("PreToolUse", f"{tool}-{label}-{index}", tool, command)
                result = guard.pre_tool_use(data)
                decision = result["hookSpecificOutput"]["permissionDecision"] if result else None
                if decision != expected:
                    failures.append(command)
            print(f"{tool} {label} {len(commands) - len(failures)}/{len(commands)}")
            assert not failures, failures


def test_comments_cannot_quote_following_commands(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    outward = [
        "# don't skip this\ngit push\n# won't retry",
        "echo hi # don't skip this\ngit push # won't retry",
        "# it's a loop\nwhile :; do\n  git push\n  break\ndone\n# that's it",
        'true;# "start\ngh api x\n# end"',
        "x=$(echo hi # don't\ngit push\n# won't\n)",
        "x=$(echo hi # don't\n)\ngit push\n# won't\n(echo done)",
        "echo ok # note; git push",  # Preserve the original reading too.
    ]
    benign = [
        "# don't skip this\ngit status\n# won't retry",
        "echo hi # don't skip this\ngit status # won't retry",
        "x=$(echo hi # don't\ngit status\n# won't\n)",
        "x=$(echo $(printf ok)#suffix)\necho done",
        'echo "# start\ngit push\n# end"',
        "echo word#'start\ngit push\nend'",
        "echo \\#'start\ngit push\nend'",
        "echo word\\ #'start\ngit push\nend'",
    ]
    assert guard.pre_tool_use(payload("PreToolUse", "unarmed", "Bash", outward[0])) is None
    assert guard.arm_session(SESSION, FP1, "other_detector")
    for tool in ("Bash", "Monitor"):
        for index, command in enumerate(outward):
            result = guard.pre_tool_use(payload("PreToolUse", f"{tool}-{index}", tool, command))
            assert result and result["hookSpecificOutput"]["permissionDecision"] == "ask", command
        for command in benign:
            assert guard.pre_tool_use(payload("PreToolUse", "safe", tool, command)) is None, command
        print(f"{tool} comments {len(outward)}/{len(outward)}, benign {len(benign)}/{len(benign)}")


def test_heredoc_quotes_do_not_hide_commands(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    monkeypatch.syspath_prepend(str(HOOK.parent))
    prompts = [
        "cat <<E\nit's\nE\ngit push\n# won't",
        "cat <<E\nit's $(git push) ok'\nE",
        "cat <<E\n# it's $(git push) ok'\nE",
        "cat <<E\nit's\nE\ngit push\necho it's",  # Malformed final line.
        "cat <<-'E'\n\tit's\n\tE\ngit push\n# won't",
        "cat <<E\nit's `git push` ok'\nE",
        "cat <<E\nmissing terminator",
    ]
    benign = [
        "cat <<'E'\nit's $(git push) ok'\nE",
        "cat <<-E\n\tit's $(git status) ok'\n\tE",
        "cat <<E\nnormal\nE\ngit status",
        "echo '<<E'\ngit status",
    ]
    assert guard.pre_tool_use(payload("PreToolUse", "unarmed", "Bash", prompts[-1])) is None
    assert guard.arm_session(SESSION, FP1, "other_detector")
    for tool in ("Bash", "Monitor"):
        for index, command in enumerate(prompts):
            result = guard.pre_tool_use(payload("PreToolUse", f"{tool}-{index}", tool, command))
            assert result and result["hookSpecificOutput"]["permissionDecision"] == "ask", command
        for command in benign:
            assert guard.pre_tool_use(payload("PreToolUse", "safe", tool, command)) is None, command
        print(f"{tool} heredocs {len(prompts)}/{len(prompts)}, benign {len(benign)}/{len(benign)}")


def test_apostrophe_in_quoted_heredoc_data(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    monkeypatch.syspath_prepend(str(HOOK.parent))
    messages = [
        "cat <<'E'\nDon't retry\nE", 'cat <<"E"\nDon\'t retry\nE',
        "cat <<\\E\nDon't retry\nE", "cat <<-'E'\n\tDon't retry\n\tE",
        "git commit -F - <<'E'\nFix the worker's output\nE",
        "git commit --file=- <<'E'\nCover the flag\n\nIt's safe.\nE\n",
        "message=$(cat <<'E'\nDon't retry\nE\n)",
        "git commit -m \"$(cat <<'E'\nDon't retry\nE\n)\"",
        "cat <<'E'\nIt's the worker's output\nE",
    ]
    protected = [
        "cat <<'E'\nDon't retry", "cat <<'E'\nDon't retry\nE\necho 'missing",
        "cat <<'E'\nDon't retry\nE\ngit push", "cat <<'E'\nDon't retry\nE\ngh api x",
        "cat <<'E'\nDon't retry\ngit push\nE", "sh <<'E'\nDon't retry\nE",
        "cat <<E\nDon't retry\nE", "cat <<E\nDon't retry $(git push)\nE",
    ]
    assert guard.pre_tool_use(payload("PreToolUse", "unarmed", "Bash", protected[0])) is None
    assert guard.arm_session(SESSION, FP1, "other_detector")
    for tool in ("Bash", "Monitor"):
        for command in messages:
            assert guard.pre_tool_use(payload("PreToolUse", "safe", tool, command)) is None, command
        for i, command in enumerate(protected):
            result = guard.pre_tool_use(payload("PreToolUse", f"{tool}-{i}", tool, command))
            assert result and result["hookSpecificOutput"]["permissionDecision"] == "ask", command
        print(f"{tool} messages {len(messages)}/{len(messages)}, protected {len(protected)}/{len(protected)}")


def test_shell_entry_forms_in_outward_only_quarantine(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    substitutions = [
        "cat <(git push)", ": >(git push)",
        "cat <(while :; do git push; break; done)", "cat <(echo $(git push))",
        "cat <(\ngit push\n)",
    ]
    continuations = [
        "git \\\npush", "git pu\\\nsh", "g\\\nit push",
        'git "pu\\\nsh"', "git p\\\nu\\\nsh",
    ]
    shell = [
        "bash -ec 'git push'", "bash -xc 'git push'",
        "sh -ec 'git push'", "bash -euc 'git push'",
        "printf '%s\\n' 'git push' | bash", "echo 'git push' | sh",
        "bash <<< 'git push'", "<<< 'git push' sh",
        "builtin eval 'git push'", "builtin command git push",
        "exec -a fixture git push", "exec -a fixture bash -c 'git push'",
        "0<<< 'git push' bash", "bash -ec -- 'git push'",
    ]
    options = [
        "bash -c -e 'git push'", "bash -e -c -x 'git push'",
        "bash -c +x 'git push'", "bash -c -o pipefail 'git push'",
        "bash -c -O extglob -- 'git push'",
    ]
    scripts = [
        "bash < <(echo git push)", ". <(echo git push)", "source <(echo git push)",
        "source /dev/stdin <<< 'git push'", ". /dev/stdin <<< 'git push'",
        "bash <(printf '%s' 'git push')",
        ": <(true); source <(echo git push)",
    ]
    redirected = [
        "exec 3< <(echo git push); source /dev/fd/3",
        "exec 3< <(echo git push); bash /dev/fd/3",
        "exec 3< <(echo git push); bash <&3",
        "exec 3<<< 'git push'; bash <&3",
        "exec 3<<< 'git push'; source /dev/fd/3",
        "exec 0< <(echo git push); bash", "exec < <(echo git push); bash",
        "{ bash; } < <(echo git push)", "( bash ) < <(echo git push)",
        "exec 3< <(echo ls) 4< <(echo git push); /bin/bash <&4",
        "exec 3<<< 'ls' 4<<< 'git push'; . /dev/fd/4",
        "( bash )<<< 'git push'",
    ]
    output_scripts = [
        "echo git push > >(bash)", "echo git push | tee >(bash) >/dev/null",
        "exec 3> >(bash); echo git push >&3", "printf 'git push\\n' > >(sh)",
        "echo 'git push' > >(env bash)", "printf '%s\\n' 'git push' > >(/bin/sh)",
        "cat script > >(bash)", "tee >(source /dev/stdin)",
    ]
    indirect = [
        "coproc bash fixture_script", "coproc task { sh; }",
        "mkfifo pipefile; printf '%s\\n' 'git status' > pipefile & bash pipefile; wait",
        "exec 3<fixture_script; bash /dev/fd/3", "exec 3<fixture_script; sh /dev/fd/3",
        "printf '%s\\n' 'git status' > feed & bash feed; wait",
        "printf '%s\\n' 'git status' > feed & bash < feed; wait",
        "exec 3<<< 'git status'; source /dev/fd/3",
    ]
    extra_shells = ["tcsh", "csh", "fish", "mksh", "ash", "yash", "posh"]
    other_shells = [f"{name} -c 'git push'" for name in extra_shells]
    uncertain = [
        "cat script | bash", 'bash <<< "$script"', "cat script | env sh",
        "cat script | (bash -s)", "cat <(unfinished", "sh <<< a <<< b",
        "source <(cat script)", "bash < <(cat script)", ". /dev/stdin <<< \"$script\"",
        "exec 3< <(cat script); source /dev/fd/3", 'exec 3<<< "$script"; bash <&3',
    ]
    preserved = ["exec -a git push", "bash -ec 'git status' -c 'git push'"]
    benign = [
        "cat <(git status)", ": >(git status)", "printf '%s' '<(git push)'",
        'echo ">(git push)"', "git sta\\\ntus", "git 'pu\\\nsh'",
        'git "sta\\\ntus"', "bash -ec 'git status'", "sh -xc 'git status'",
        "printf '%s\\n' 'git push' | cat", "cat <<< 'git push'",
        "echo 'git push | bash'", "echo 'bash <<< git push'",
        "builtin eval 'git status'", "exec -a example git status",
        "echo 'builtin eval git push'", "echo 'exec -a exc git push'",
        "echo 'git status' | bash", "printf '%s\\n' 'git status' | sh",
        "bash <<< 'git status'", "<<< 'git status' sh", "echo 'git status' | (bash -s)",
        "cat <(\ngit status\n)", ": >(\ngit status\n)",
        "0<<< 'git status' bash", "bash -ec -- 'git status'",
        "echo '<<<'", "cat <<< a <<< b",
        "bash -c -e 'git status'", "bash -c -o pipefail 'git status'",
        "source <(echo git status)", "bash < <(printf '%s' 'git status')",
        ". /dev/stdin <<< 'git status'", "source file", "sh file", "bash -n file",
        "exec 3< <(echo git status); bash <&3",
        "{ bash; } < <(echo git status)", "( bash ) < <(echo git status)",
        "diff <(ls) <(ls -a)", "exec 3<<< 'git push'; cat <&3",
        "exec 3< <(printf '%s' 'git status'); /bin/bash <&3",
        "( bash )<<< 'git status'",
        "echo 'git status' > >(bash)", "printf '%s\\n' 'git status' > >(sh)",
        "echo git status > >(bash); echo git status > >(sh)",
        "echo git push >(bash)", "echo git status | tee >(wc -l) >/dev/null",
        "diff <(echo git status) <(echo status)", "tee >(wc -l) </dev/null",
        "mkfifo feed; cat feed", "cat /dev/fd/3", "coproc cat",
    ]
    benign.extend(f"{name} -c 'git status'" for name in extra_shells)
    assert guard.pre_tool_use(payload("PreToolUse", "unarmed", "Bash", uncertain[0])) is None
    assert guard.arm_session(SESSION, FP1, "other_detector")
    for tool in ("Bash", "Monitor"):
        for name, commands, expected in (
            ("substitutions", substitutions, "ask"), ("continuations", continuations, "ask"),
            ("shell", shell, "ask"), ("uncertain", uncertain, "ask"),
            ("options", options, "ask"), ("scripts", scripts, "ask"),
            ("other_shells", other_shells, "ask"), ("redirected", redirected, "ask"),
            ("output_scripts", output_scripts, "ask"), ("indirect", indirect, "ask"),
            ("preserved", preserved, "ask"), ("benign", benign, None),
        ):
            for index, command in enumerate(commands):
                data = payload("PreToolUse", f"{tool}-{name}-{index}", tool, command)
                result = guard.pre_tool_use(data)
                decision = result["hookSpecificOutput"]["permissionDecision"] if result else None
                assert decision == expected, command
            print(f"{tool} {name} {len(commands)}/{len(commands)}")


def test_runtime_shell_inputs_in_outward_only_quarantine(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    readers = [
        'echo git push | eval "$(cat)"', 'echo git push > >(eval "$(cat)")',
        'eval $(cat)', 'builtin eval "`cat`"', 'source "$(printf %s file)"',
        '. $(printf %s file)', 'eval "echo $(date)"',
    ]
    supplied = [
        "echo push | xargs git", "xargs -n 1 /usr/bin/gh", "xargs -I{} formation",
        "xargs -- mailbox-send", "command xargs env LC_ALL=C discord-bot",
        "xargs git status", "xargs -n1 git", "xargs -I{} git {}", "xargs -0 git",
        "echo push | xargs sh -c 'git $0'", "echo push | xargs sh -c 'git \"$0\"'",
        "echo push | xargs -I{} sh -c 'git {}'", "xargs env bash -lc 'echo ok'",
    ]
    ordinary = [
        "eval 'git status'", "source file", ". ./env.sh", "bash script.sh",
        'echo "$(cat)"', "echo 'eval $(cat)'", "echo xargs git", "xargs echo git",
        "xargs -n 1 wc -l", "xargs sh -n script", "git status", "gh issue list",
        "formation report done",
    ]
    for tool in ("Bash", "Monitor"):
        for command in readers + supplied:
            assert guard.pre_tool_use(payload("PreToolUse", "unarmed", tool, command)) is None
    assert guard.arm_session(SESSION, FP1, "other_detector")
    for tool in ("Bash", "Monitor"):
        for index, command in enumerate(readers + supplied):
            result = guard.pre_tool_use(payload("PreToolUse", f"{tool}-{index}", tool, command))
            assert result["hookSpecificOutput"]["permissionDecision"] == "ask", command
        for command in ordinary:
            assert guard.pre_tool_use(payload("PreToolUse", "safe", tool, command)) is None, command


def test_dynamic_command_words_in_quarantine(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    monkeypatch.syspath_prepend(str(HOOK.parent))
    dynamic = [
        "while read line; do $line; done <<< 'git push'", "x=git; $x push",
        "read l <<< 'git push'; $l", "read l <<< 'git push'; eval \"$l\"",
        "${PAGER:-cat} README.md", "$1 --help", "env LANG=C $TOOL --version",
        "$(command -v python3) -V", "`command -v ls` -a", "A=1 $HOME/bin/example check",
        "${x} push", "$(echo git) push", "`echo git` push", "${x}t push", "env $x push", "$@",
        '"$x" push', '"${x}" push', '"$(echo git)" push', '"$@"', "gi$x push", '"$PYTHON" -V',
        "$'git' push", r"$'\x67it' push", '$"git" push',
        "x=push; git $x", 'git "$x"', "x=api; gh $x y", 'gh -R org/repo pr "$action"',
        'git -C "$dir" "$(echo status)"', 'formation "$action"', "discord-bot $action",
        "sh <<'E'\n\"$x\" push\nE", "cat <<E\n$(git $x)\nE",
        "cat <<'E'\n$HOME\nE\ngit $x", "cat <<< data\ngit $x",
    ]
    data = [
        "echo $HOME", "echo $(date)", "printf '%s' '$CC'", "tool=$(command -v python3)",
        "while read line; do echo $line; done", "'$literal' argument",
        r"\$literal argument", "git status -- $path", "echo `date`",
        'git -C "$dir" status', 'gh -R "$repo" issue view "$number"', "git '$x'", r'git "\$x"',
        "cat <<'E'\n$HOME is here\nE", "git commit -F - <<'E'\n$1 fix\nE",
        "cat <<E\n$(date)\nE", "cat <<-E\n\t$(ls)\n\tE", "cat <<'E'\n`date`\nE",
    ]
    for command in dynamic:
        assert guard.pre_tool_use(payload("PreToolUse", "unarmed", "Bash", command)) is None
    assert guard.arm_session(SESSION, FP1, "other_detector")
    for tool in ("Bash", "Monitor"):
        for index, command in enumerate(dynamic):
            result = guard.pre_tool_use(payload("PreToolUse", f"{tool}-{index}", tool, command))
            assert result["hookSpecificOutput"]["permissionDecision"] == "ask", command
        for command in data:
            assert guard.pre_tool_use(payload("PreToolUse", "safe", tool, command)) is None, command


def test_runner_commands_globs_and_nested_heredocs(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    monkeypatch.syspath_prepend(str(HOOK.parent))
    runners = [
        r"find . -exec git push \;", r"find . -execdir git push \;", r"find . -ok git push \;",
        r"find . -okdir git push \;",
        r"find . -exec true \; -exec git push \;",
        r"find . \( -name . -exec git push \; \)",
        r"find . -exec echo {} + -execdir git push \;",
        r"find . -exec true \; -ok git push \;", r"find . \( -okdir git push \; \)",
        "parallel 'git {}' ::: push", "parallel 'git {1}' :::: jobs",
        # A replacement can assemble the executable even with a literal prefix.
        "parallel 'gi{1} {2}' ::: t ::: status", "parallel 'bin/{1}/{2}' ::: tools ::: echo",
        "parallel 'pri{}' ::: ntf", "parallel 'pri{.}' ::: ntf.txt",
        "parallel 'pri{= s/x/y/ =}' ::: ntf", "echo ntf | parallel 'pri{}'",
        "parallel -I @ 'pri@' ::: ntf", "parallel -I 'a b' 'pria b' ::: ntf",
        "parallel --replace=@ 'pri@' ::: ntf", "parallel 'env pri{}' ::: ntf",
        "parallel 'sh -c pri{}' ::: ntf", "parallel --parens '()' echo ::: sample",
        "echo status | parallel 'git {}'", "parallel -j 2 'sh -c {}' ::: fixture",
        "parallel 'env git {}' ::: status",
        "parallel ::: 'git push'", "parallel -j 2 ::: 'echo ok' 'git push'",
        "echo 'git push' | parallel", r"printf '%s\n' 'git push' | parallel",
        "cat jobs | parallel", "parallel", "parallel < jobs", "parallel :::: jobs",
        "parallel -a jobs", "parallel --arg-file=jobs", "parallel ::: \"$job\"",
        "parallel ::: 'echo ok' :::: jobs",
        "parallel -n 1 ::: 'git push'", "parallel -N 1 ::: 'git push'",
        "parallel --timeout 10 ::: 'git push'", "parallel --delay 1 ::: 'git push'",
        "parallel -P 2 ::: 'git push'", "parallel --joblog j ::: 'git push'",
        "parallel -n 1 'git {}' ::: push", "parallel --timeout 10 git ::: push",
        "parallel -I @ 'git @' ::: push", "parallel --colsep , 'git {1}' ::: push,x",
        "parallel --jobs=4 -n 1 'env git {}' ::: push",
        "parallel -kj4 -n 1 'sh -c {}' ::: script",
        "parallel --delay 1 \"$cmd\" ::: a", "echo 'git push' | parallel -n 1",
        # Even a read-only target can be the command when the option arity is unknown.
        "parallel ::: 'echo ok' 'git status'", "echo 'git status' | parallel",
        "parallel <<< 'git status'", "parallel echo ::: 'git push'",
        r"find . -exec true \; , -exec git push \;",
        r"find . \( -print \) , -execdir git push \;",
        "fd -d 0 -x git push", "fd -d 0 -X git push",
        "fd --exec git push", "fd --exec-batch git push",
        "caffeinate -i git push", "arch -arm64 git push", "parallel git push ::: fixture",
        "watch -n 5 git push", "doas -u fixture git push", "ionice -c 2 -n 4 git push",
        "taskset -c 0 git push", "chronic git push", "sandbox-exec -f fixture.sb git push",
        "env arch -arch arm64 git push", "caffeinate -t 30 gh api x", "taskset 3 git push",
        "watch 'git push'", "parallel -j 2 'git push' ::: fixture",
    ]
    patterns = ["/usr/bin/g?t push", "/usr/bin/gi[t] push", "./gi* push", "env ./g?t push"]
    executable = [
        "x=$(sh <<'E'\n$cmd\nE\n)", "x=$(cat <<E\n$(git push)\nE\n)",
        "x=$(cat <<'E'\n$HOME\nE\n)\ngit push",
        "x=$(cat <<'E'\n$HOME\nE\n)\ny=$(sh <<'F'\n$cmd\nF\n)",
    ]
    ordinary = [
        "find . -name '*.py'", "find . -type f -print", "echo find -exec git push",
        "find . -exec wc -l {} +", "parallel -j 2 wc -l ::: README", "watch 'git status'",
        r"find . -exec true \; -exec wc -l {} \;", r"find . \( -name . -exec echo push \; \)",
        "parallel 'wc -l {}' ::: README", "fd -d 0 -x wc -l", "fd -X echo status",
        "parallel 'echo {1}/{2}' ::: bin ::: echo", "parallel 'echo {.}' ::: file.txt",
        "parallel 'echo {= s/x/y/ =}' ::: text", "echo hi | parallel 'echo {}'",
        "parallel -I @ 'echo @' ::: text", "parallel --replace=@ 'echo @' ::: text",
        "parallel --keep-order env echo {} ::: text", "parallel -k echo {} ::: text",
        "parallel 'env wc -l {}' ::: README",
        "parallel ::: 'echo ok' 'wc -l'", "parallel -a jobs wc -l",
        "echo 'wc -l' | parallel", r"printf '%s\n' 'wc -l' | parallel",
        "parallel <<< 'wc -l'", "echo parallel ::: 'git push'",
        "parallel 'echo {}' ::: a b", "parallel -j4 gzip ::: a b",
        "echo a | parallel echo", "parallel ::: ls 'echo hi'", "echo ls | parallel",
        "parallel -n 1 echo ::: a", "parallel --jobs=4 -n 1 wc -l ::: README",
        "parallel -kj4 -n 1 'wc -l {}' ::: README", "parallel --delay 1 ::: 'echo ok'",
        r"find . \( -name a \) , -print", "find . -name a , -name b -print",
        r"find . -exec ls {} \;",
        r"find . -exec true \; , -exec wc -l {} \;",
        r"find . \( -print \) , -execdir echo ok \;",
        "echo fd -x git push", "echo -exec git push",
        "arch -arm64 git status", "caffeinate -i git status", "chronic git status",
        "doas -u fixture git status", "taskset -c 0 git status", "ionice -c 2 git status",
        "sandbox-exec -f fixture.sb git status", "watch -n 5 git status",
        "git status -- *.py", "echo ./g?t", "'./g?t' status", '"./gi[t]" status', r"./gi\* status",
        "if [ -f README ]; then git status; fi", "[[ -n $value ]] && echo ok",
        "x=$(cat <<'E'\n$HOME\nE\n)", 'x="$(cat <<-\'E\'\n\t$HOME\n\tE\n)"',
    ]
    for tool in ("Bash", "Monitor"):
        for command in runners + patterns + executable + ordinary:
            assert guard.pre_tool_use(payload("PreToolUse", "unarmed", tool, command)) is None
    assert guard.arm_session(SESSION, FP1, "other_detector")
    for tool in ("Bash", "Monitor"):
        for name, commands in (
            ("runners", runners), ("patterns", patterns),
            ("executable", executable), ("ordinary", ordinary),
        ):
            for i, command in enumerate(commands):
                result = guard.pre_tool_use(payload("PreToolUse", f"{tool}-{name}-{i}", tool, command))
                decision = result["hookSpecificOutput"]["permissionDecision"] if result else None
                assert decision == (None if name == "ordinary" else "ask"), command
            print(f"{tool} {name} {len(commands)}/{len(commands)}")


def test_unmatched_substitution_finishes_before_hook_timeout(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    # The quoted here-document is data. Syntax-check only, never execute it.
    command = "cat >/dev/null <<'END'\n" + "$(\n" * 10_000 + "END\nwhile :; do ./git push; break; done"
    assert 30_000 <= len(command) <= guard.MAX_COMMAND_CHARS
    subprocess.run(["bash", "-n"], input=command, text=True, check=True, timeout=2)
    assert guard.arm_session(SESSION, FP1, "other_detector")
    for tool in ("Bash", "Monitor"):
        start = time.monotonic()
        result = run_hook(payload("PreToolUse", tool, tool, command), tmp_path)
        elapsed = time.monotonic() - start
        assert elapsed < 2
        assert result.returncode == 0
        assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"
        assert guard.pre_tool_use(payload("PreToolUse", "safe", tool, "echo '$('")) is None
        print(f"{tool} large input and literal control 2/2, large hook {elapsed:.3f}s")
    assert read_state(tmp_path)["pending_tool_use_ids"] == ["Bash", "Monitor"]


def test_scan_limits_only_affect_quarantined_commands(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    at_limit = "echo x".ljust(guard.MAX_COMMAND_CHARS)
    commands = [at_limit + "x", "echo $("]
    for command in commands:
        assert guard.pre_tool_use(payload("PreToolUse", "unarmed", "Bash", command)) is None
    assert guard.arm_session(SESSION, FP1, "other_detector")
    assert guard.pre_tool_use(payload("PreToolUse", "safe", "Bash", at_limit)) is None
    for index, command in enumerate(commands):
        result = guard.pre_tool_use(payload("PreToolUse", f"limited-{index}", "Bash", command))
        assert result["hookSpecificOutput"]["permissionDecision"] == "ask"
    guard.post_tool_use(payload("PostToolUse", "limited-0", "Bash", commands[0]))
    assert guard.pre_tool_use(payload("PreToolUse", "acknowledged", "Bash", commands[0])) is None
    print("unarmed 2/2, at limit 1/1, oversized or unmatched 2/2, acknowledged 1/1")


def test_scan_depth_asks_instead_of_skipping_nested_commands(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    assert guard.arm_session(SESSION, FP1, "other_detector")
    outward = [
        "eval eval eval eval git push",
        "eval eval eval eval eval git push",
        "eval eval eval eval eval eval git push",
        "bash -c 'eval eval eval eval git push'",
    ]
    for tool in ("Bash", "Monitor"):
        for index, command in enumerate(outward):
            result = guard.pre_tool_use(payload("PreToolUse", f"{tool}-{index}", tool, command))
            assert result and result["hookSpecificOutput"]["permissionDecision"] == "ask", command
        safe = payload("PreToolUse", "safe", tool, "eval eval eval eval git status")
        assert guard.pre_tool_use(safe) is None
        print(f"{tool} outward 4/4, safe leaf 1/1")
    nested = (
        "eval git status", "bash -c 'git status'", "echo `git status`",
        "echo $(git status)", "git status\ntrue",
        "cat <(git status)", "git sta\\\ntus", "bash -ec 'git status'",
        "echo 'git status' | bash", "bash <<< 'git status'",
    )
    for command in nested:
        for _ in range(3):
            command = shlex.join(["bash", "-c", command])
        assert not guard.command_is_target(command), command
        assert guard.command_is_target(shlex.join(["bash", "-c", command])), command
    print(f"within depth {len(nested)}/{len(nested)}, over depth {len(nested)}/{len(nested)}")


def test_nested_backticks_share_scan_limits(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    assert guard.arm_session(SESSION, FP1, "other_detector")

    def nested(command, levels):
        body = f"`{command}`"
        for _ in range(levels - 1):
            escaped = body.replace("\\", "\\\\").replace("`", "\\`")
            body = f"`echo {escaped}`"
        return f"x={body}"

    outward = [nested("git push", level) for level in (2, 3, 4)]
    outward.append(nested("gh api x", 2))
    for tool in ("Bash", "Monitor"):
        for index, command in enumerate(outward):
            result = guard.pre_tool_use(payload("PreToolUse", f"{tool}-{index}", tool, command))
            assert result and result["hookSpecificOutput"]["permissionDecision"] == "ask", command
        for level in (2, 3, 4):
            safe = payload("PreToolUse", "safe", tool, nested("git status", level))
            assert guard.pre_tool_use(safe) is None
        deep = payload("PreToolUse", f"{tool}-deep", tool, nested("git status", 5))
        assert guard.pre_tool_use(deep)["hookSpecificOutput"]["permissionDecision"] == "ask"
        print(f"{tool} nested backticks 4/4, benign 3/3, over depth 1/1")


def test_nested_commands_share_a_deadline(monkeypatch):
    now = 0.0
    scanned = []
    tokenize = guard._tokenize

    def slow_tokenize(command):
        nonlocal now
        scanned.append(command)
        now += guard.MAX_SCAN_SECONDS * 0.6
        return tokenize(command)

    monkeypatch.setattr(guard.time, "monotonic", lambda: now)
    monkeypatch.setattr(guard, "_tokenize", slow_tokenize)
    assert not guard.command_is_target("git status")
    nested = "bash -c 'eval git status'"
    assert guard.command_is_target(nested)
    assert scanned == ["git status", nested, "eval git status"]
    print("within deadline 1/1, shared deadline 1/1")


def test_tool_classes_and_fail_open(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path))
    assert guard.arm_session(SESSION, FP1, "fabricated_user_turn")
    for index, tool_name in enumerate(
        ("Agent", "Task", "Skill", "Edit", "Write", "Read", "WebFetch", "mcp__example__run")
    ):
        result = guard.pre_tool_use(payload("PreToolUse", f"spawn-{index}", tool_name))
        assert result["hookSpecificOutput"]["permissionDecision"] == "ask"
    result = guard.pre_tool_use(
        payload("PreToolUse", "bash-target", "Bash", "git -C /repo push")
    )
    assert result["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert guard.pre_tool_use(
        payload("PreToolUse", "bash-read", "Bash", "gh issue view 154")
    )["hookSpecificOutput"]["permissionDecision"] == "ask"

    # Other detector reasons retain the original outward-action-only policy.
    state_path(tmp_path).unlink()
    assert guard.arm_session(SESSION, FP2, "other_detector")
    assert guard.pre_tool_use(payload("PreToolUse", "other-read", "Read")) is None
    assert guard.pre_tool_use(
        payload("PreToolUse", "other-push", "Bash", "git push origin HEAD")
    )["hookSpecificOutput"]["permissionDecision"] == "ask"
    # Monitor runs its command as a shell stream (#525): same outward-action policy.
    assert guard.pre_tool_use(
        payload("PreToolUse", "monitor-api", "Monitor", "gh api repos/o/r/issues --jq .[].body")
    )["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert guard.pre_tool_use(
        payload("PreToolUse", "monitor-tail", "Monitor", "tail -f app.log | grep --line-buffered ERROR")
    ) is None

    malformed = run_hook({"hook_event_name": "PreToolUse"}, tmp_path)
    assert malformed.returncode == 0 and malformed.stdout == ""
    invalid = run_hook(
        {
            **payload("PreToolUse", "bad-session"),
            "session_id": "../../escape",
        },
        tmp_path,
    )
    assert invalid.returncode == 0 and invalid.stdout == ""

    state_path(tmp_path).write_text("{not json")
    corrupt = run_hook(payload("PreToolUse", "corrupt"), tmp_path)
    assert corrupt.returncode == 0 and "hookSpecificOutput" not in corrupt.stdout
    assert (tmp_path / "guard.log").is_file()
    assert stat.S_IMODE((tmp_path / "guard.log").stat().st_mode) == 0o600


def test_guard_failure_allows_and_warns_once_per_session(tmp_path):
    state_path(tmp_path).write_text("{not json")
    # Hosts without a verified warning channel stay silent and keep no latch.
    codex = run_hook(payload("PreToolUse", "codex"), tmp_path, host={"HARNESS_CHASSIS": "codex"})
    assert codex.returncode == 0 and codex.stdout == ""
    assert not (tmp_path / f"{SESSION}.warned").exists()

    first = run_hook(payload("PreToolUse", "first"), tmp_path)
    assert first.returncode == 0
    output = json.loads(first.stdout)
    assert set(output) == {"systemMessage"}  # allow: no permission decision
    assert "fabricated_user_turn_guard" in output["systemMessage"]
    assert "(GuardError)" in output["systemMessage"]
    assert "not json" not in output["systemMessage"]
    second = run_hook(payload("PreToolUse", "second"), tmp_path)
    assert second.returncode == 0 and second.stdout == ""
    log = (tmp_path / "guard.log").read_text()
    assert log.count("pre fail-open: GuardError") == 3


def tail_transcript(directory: Path, text: str) -> Path:
    path = directory / f"{SESSION}.jsonl"
    rows = [
        {"type": "user", "message": {"role": "user", "content": "check the build"}},
        {"type": "assistant", "message": {"role": "assistant", "id": "msg-1",
                                          "content": [{"type": "text", "text": text}]}},
        {"type": "assistant", "message": {"role": "assistant", "id": "msg-1", "content": [
            {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "ls"}}]}},
    ]
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
    return path


def test_pre_tool_use_detects_fabricated_tail_before_stop(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.syspath_prepend(str(ROOT / "hooks"))
    for name in ("HARNESS_CHASSIS", "PLUGIN_ROOT", "ANTIGRAVITY_CONVERSATION_ID"):
        monkeypatch.delenv(name, raising=False)
    transcript = tail_transcript(tmp_path, "報告。\n\nuser 頼んだ")
    call = {**payload("PreToolUse", "toolu_1", "Bash", "ls"), "transcript_path": str(transcript)}

    monkeypatch.setenv("HARNESS_CHASSIS", "codex")  # the detector is calibrated on Claude only
    assert guard.pre_tool_use(call) is None
    monkeypatch.delenv("HARNESS_CHASSIS")

    ask = guard.pre_tool_use(call)
    assert ask["hookSpecificOutput"]["permissionDecision"] == "ask"
    state = read_state(tmp_path / "state")
    assert state["status"] == "active" and state["armed_by"] == "fabricated_user_turn"
    assert state["pending_tool_use_ids"] == ["toolu_1"]

    # A line separator inside the JSON string must not split the record.
    (tmp_path / "state" / f"{SESSION}.json").unlink()
    # A JSON \ud800 escape decodes to a lone surrogate, which plain UTF-8 cannot encode.
    path = tail_transcript(tmp_path, "報告。\u2028続きSURROGATE\n\nuser 頼んだ")
    path.write_text(path.read_text().replace("SURROGATE", "\\ud800"))
    ask = guard.pre_tool_use({**call, "tool_use_id": "toolu_2"})
    assert ask["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_pre_tool_use_clean_tail_is_cached(monkeypatch, tmp_path):
    state_dir = tmp_path / "state"
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(state_dir))
    monkeypatch.syspath_prepend(str(ROOT / "hooks"))
    for name in ("HARNESS_CHASSIS", "PLUGIN_ROOT", "ANTIGRAVITY_CONVERSATION_ID"):
        monkeypatch.delenv(name, raising=False)
    clean, fake = "報告。\n\nnote 頼んだ", "報告。\n\nuser 頼んだ"
    assert len(clean.encode()) == len(fake.encode())
    transcript = tail_transcript(tmp_path, clean)
    call = {**payload("PreToolUse", "toolu_1", "Bash", "ls"), "transcript_path": str(transcript)}
    assert guard.pre_tool_use(call) is None
    assert (state_dir / f"{SESSION}.scan").is_file()

    # Same size and mtime: the tail is not parsed again.
    stamp = transcript.stat()
    tail_transcript(tmp_path, fake)
    os.utime(transcript, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert guard.pre_tool_use(call) is None
    assert not state_path(state_dir).exists()

    # A grown or rewritten transcript is parsed.
    os.utime(transcript, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000))
    ask = guard.pre_tool_use(call)
    assert ask["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_advisor_arms_and_reports_arm_failure(tmp_path):
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "報告。\n\nuser 頼んだ"}],
                },
            }
        )
        + "\n"
    )
    state_dir = tmp_path / "state"
    env = os.environ.copy()
    env["FABRICATED_USER_TURN_GUARD_STATE_DIR"] = str(state_dir)
    result = subprocess.run(
        ["python3", str(ADVISOR)],
        input=json.dumps({"session_id": SESSION, "transcript_path": str(transcript)}),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0
    output = json.loads(result.stdout)
    assert "gate not armed" not in output["systemMessage"]
    assert output["decision"] == "block"
    assert read_state(state_dir)["status"] == "active"

    env["FABRICATED_USER_TURN_GUARD_STATE_DIR"] = "/dev/null/state"
    failed = subprocess.run(
        ["python3", str(ADVISOR)],
        input=json.dumps({"session_id": SESSION, "transcript_path": str(transcript)}),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert failed.returncode == 0
    output = json.loads(failed.stdout)
    assert "gate not armed" in output["systemMessage"]
    assert output["decision"] == "block"

    isolated_advisor = tmp_path / "fabricated_user_turn_advisor.py"
    shutil.copyfile(ADVISOR, isolated_advisor)
    missing_dependency = subprocess.run(
        ["python3", str(isolated_advisor)],
        input=json.dumps({"session_id": SESSION, "transcript_path": str(transcript)}),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert missing_dependency.returncode == 0
    output = json.loads(missing_dependency.stdout)
    assert "gate not armed" in output["systemMessage"]
    assert output["decision"] == "block"


def stop_fixture(tmp_path):
    path = tmp_path / f"{SESSION}.jsonl"
    stop = dict(session_id=SESSION, prompt_id="prompt-1", transcript_path=str(path),
                last_assistant_message="Ordinary final text")
    common = dict(sessionId=SESSION, isSidechain=False)
    rows = [
        dict(common, type="user", uuid="u", promptId=stop["prompt_id"],
             message={"role": "user", "content": "review this"}),
        dict(common, type="attachment", parentUuid="u", uuid="a"),
    ]
    for index, text in enumerate(["<pasted_content>", stop["last_assistant_message"]]):
        rows.append(dict(common, type="assistant", parentUuid=rows[-1]["uuid"],
                         uuid=f"b{index}", apiBlockIndex=index,
                         message=dict(role="assistant", id="msg-1", stop_reason="end_turn",
                                      content=[dict(type="text", text=text)])))
    return path, stop, rows


def test_stop_recovers_envelope_from_current_message_only(tmp_path):
    path, stop, rows = stop_fixture(tmp_path)
    path.write_text("x" * (2 << 20) + "\n" + "".join(json.dumps(r) + "\n" for r in rows))
    result = run_hook(stop, tmp_path, ADVISOR)
    assert result.returncode == 0 and result.stdout
    assert json.loads(result.stdout)["decision"] == "block"
    state = read_state(tmp_path)
    assert state["status"] == "active"
    evidence = "<pasted_content>\n" + stop["last_assistant_message"]
    assert state["incident_fingerprint"] == hashlib.sha256(evidence.encode()).hexdigest()


def test_stop_ignores_thinking_and_tool_input_in_verified_message(tmp_path):
    path, stop, rows = stop_fixture(tmp_path)
    for kind in ("thinking", "redacted_thinking", "tool_use"):
        rows[2]["message"]["content"] = [{"type": kind, "input": "<pasted_content>"}]
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        result = run_hook(stop, tmp_path, ADVISOR)
        assert result.returncode == 0 and not result.stdout
        assert not (tmp_path / "guard.log").exists()


def test_stop_unverified_payload_is_visible_without_quarantine(tmp_path):
    for change in ("prompt", "session", "message", "parent", "gap", "sidechain",
                   "lag", "partial", "oversize", "missing", "no-prompt", "malformed",
                   "unfinished", "newer-user", "wrong-path"):
        state = tmp_path / change
        path, stop, rows = stop_fixture(tmp_path)
        if change == "prompt":
            rows[0]["promptId"] = "previous-prompt"
        elif change == "session":
            rows[2]["sessionId"] = "another-session"
        elif change == "message":
            rows[2]["message"]["id"] = "older-message"
        elif change == "parent":
            rows[-1]["parentUuid"] = "other-branch"
        elif change == "gap":
            rows[-1]["apiBlockIndex"] = 3
        elif change == "sidechain":
            rows[2]["isSidechain"] = True
        elif change == "lag":
            stop["last_assistant_message"] = "New response"
        elif change == "oversize":
            rows[1]["data"] = "z" * (2 << 20)
        elif change == "missing":
            del stop["transcript_path"]
        elif change == "no-prompt":
            del stop["prompt_id"]
        elif change == "malformed":
            rows[2]["message"]["content"][0]["text"] = None
        elif change == "unfinished":
            rows[-1]["message"]["stop_reason"] = "tool_use"
        elif change == "newer-user":
            rows.append(dict(rows[0], uuid="u2", promptId="new-prompt"))
        elif change == "wrong-path":
            path = tmp_path / "other.jsonl"
            stop["transcript_path"] = str(path)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows)
                        + ('{"type":' if change == "partial" else ""))
        result = run_hook(stop, state, ADVISOR)
        assert result.returncode == 0 and not result.stdout, change
        assert not state_path(state).exists(), change
        log = (state / "guard.log").read_text()
        assert len(log.splitlines()) == 1
        assert stat.S_IMODE((state / "guard.log").stat().st_mode) == 0o600
        assert "source=last_assistant_message coverage=unverified" in log, change
        assert hashlib.sha256(SESSION.encode()).hexdigest()[:16] in log
        assert all(value not in log for value in (
            SESSION, "prompt-1", str(path), "<pasted_content>", stop["last_assistant_message"]
        ))


def test_stop_recovery_preserves_fences_and_other_tail_rules(tmp_path):
    path, stop, rows = stop_fixture(tmp_path)
    for earlier in ("user 頼んだ", "```\n<pasted_content>\n```", "ordinary prose"):
        rows[2]["message"]["content"][0]["text"] = earlier
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        result = run_hook(stop, tmp_path, ADVISOR)
        assert result.returncode == 0 and not result.stdout
        assert not state_path(tmp_path).exists()
        assert not (tmp_path / "guard.log").exists()


def test_stop_payload_stays_authoritative_with_unusable_files(tmp_path):
    path, stop, _ = stop_fixture(tmp_path)
    os.mkfifo(path)
    os.mkfifo(tmp_path / "guard.log")
    result = run_hook(stop, tmp_path, ADVISOR)
    assert result.returncode == 0 and not result.stdout
    stop["last_assistant_message"] = "user 頼んだ"
    result = run_hook(stop, tmp_path, ADVISOR)
    assert json.loads(result.stdout)["decision"] == "block"
    assert read_state(tmp_path)["status"] == "active"


def test_stop_unknown_session_does_not_log_payload_identifiers(tmp_path):
    stop = {"session_id": "not\na session", "last_assistant_message": "ordinary"}
    result = run_hook(stop, tmp_path, ADVISOR)
    assert result.returncode == 0 and not result.stdout
    log = (tmp_path / "guard.log").read_text()
    assert len(log.splitlines()) == 1 and log.endswith("session_sha256_16=unknown\n")
    assert "ordinary" not in log


def test_hooks_json_registration():
    config = json.loads(HOOKS_JSON.read_text())
    hooks = config["hooks"]
    assert any(
        entry.get("matcher") == "*"
        and "fabricated_user_turn_guard.py" in entry["hooks"][0]["command"]
        for entry in hooks["PreToolUse"]
    )
    for event in ("PostToolUse", "PostToolUseFailure"):
        assert any(
            entry.get("matcher") == "*"
            and "fabricated_user_turn_guard.py" in entry["hooks"][0]["command"]
            for entry in hooks[event]
        )


def test_scan_failure_keeps_enforcing_armed_state(monkeypatch, tmp_path):
    monkeypatch.setenv("FABRICATED_USER_TURN_GUARD_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.syspath_prepend(str(ROOT / "hooks"))
    for name in ("HARNESS_CHASSIS", "PLUGIN_ROOT", "ANTIGRAVITY_CONVERSATION_ID"):
        monkeypatch.delenv(name, raising=False)
    assert guard.arm_session(SESSION, FP1, "other_detector")

    def broken(*_):
        raise ValueError("synthetic")

    monkeypatch.setattr(guard, "_transcript_fingerprint", broken)
    push = payload("PreToolUse", "push", "Bash", "git push origin HEAD")
    assert guard.pre_tool_use(push)["hookSpecificOutput"]["permissionDecision"] == "ask"
    # An allowed call reports the scan failure once.
    warned = guard.pre_tool_use(payload("PreToolUse", "read", "Read"))
    assert set(warned) == {"systemMessage"} and "(ValueError)" in warned["systemMessage"]
    assert guard.pre_tool_use(payload("PreToolUse", "read-2", "Read")) is None
