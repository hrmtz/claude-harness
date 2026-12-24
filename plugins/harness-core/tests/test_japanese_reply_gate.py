#!/usr/bin/env python3
"""Tests for japanese_reply_gate.py."""
import json
import os
import shutil
import subprocess
import tempfile

HOOK = os.path.join(os.path.dirname(__file__), "..", "hooks", "japanese_reply_gate.py")
VAR = "HARNESS_JAPANESE_REPLY_GATE"
HOME = tempfile.mkdtemp()  # private HOME: never the real ~/.config/harness


def env(flag=None, home=HOME):
    e = dict(os.environ, HOME=home)
    # A chassis variable from the caller would change the output shape.
    for key in (VAR, "ANTIGRAVITY_CONVERSATION_ID", "GROK_SESSION_ID", "GROK_HOOK_EVENT", "HARNESS_CHASSIS"):
        e.pop(key, None)
    if flag is not None:
        e[VAR] = flag
    return e


ON = env("1")


def run(payload=None, transcript_text=None, environ=None):
    payload = dict(payload or {})
    path = None
    if transcript_text is not None:
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n")
            f.write(json.dumps({"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": transcript_text}]}}) + "\n")
        payload["transcript_path"] = path
    try:
        out = subprocess.run(["python3", HOOK], input=json.dumps(payload), capture_output=True, text=True, check=True, env=environ or ON).stdout
    finally:
        if path:
            os.unlink(path)
    return json.loads(out) if out.strip() else None


def test_blocks_english_reply():
    r = run({"last_assistant_message": "PR #442 is up for the six worker fixes. Codex is reviewing it now."})
    assert r and r["decision"] == "block"


def test_passes_japanese_reply_with_code_and_paths():
    text = "PR #442 を出した。`workers/i18n-sync/src/index.ts` を直した。\n```\nAll 36 tests passed\n```\n詳細は https://github.com/x/y/pull/442 を見よ。"
    assert run({"last_assistant_message": text}) is None


def test_short_reply_is_ignored():
    assert run({"last_assistant_message": "ok"}) is None


def test_one_retry_only():
    assert run({"last_assistant_message": "This is English.", "stop_hook_active": True}) is None


def test_reads_transcript_when_no_last_message():
    r = run(transcript_text="Waiting for the other three agents to finish.")
    assert r and r["decision"] == "block"


def test_bad_stdin_is_ignored():
    out = subprocess.run(["python3", HOOK], input="not json", capture_output=True, text=True, env=ON)
    assert out.returncode == 0 and not out.stdout.strip()


def test_japanese_with_paths_identifiers_and_fences():
    for text in [
        "修正作業完了。対象はsrc/index.tsを確認。 Status check passed.",
        "関数 parse_the_complete_assistant_transcript_and_validate_language を修正。",
        "結果:\n```\nlong English text in the fence\n````\n全部通った。",
        "``a `b` English words inside``を確認した。",
    ]:
        assert run({"last_assistant_message": text}) is None, text


def test_records_without_id_are_separate_messages():
    fd, path = tempfile.mkstemp(suffix=".jsonl")
    with os.fdopen(fd, "w") as f:
        f.write('{"type":"assistant","message":"oops"}\n')
        f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": 42}]}}) + "\n")
        for text in ["This was a long English reply from an earlier turn of the chat.", "修正完了。全部通った。"]:
            f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}) + "\n")
    try:
        out = subprocess.run(["python3", HOOK], input=json.dumps({"transcript_path": path}), capture_output=True, text=True, env=ON)
    finally:
        os.unlink(path)
    assert out.returncode == 0 and not out.stdout.strip(), out


ENGLISH = {"last_assistant_message": "PR #442 is up for the six worker fixes. Codex is reviewing it now."}


def with_marker(make):
    """Run the English payload with no variable and HOME/.config/harness/enable/japanese_reply_gate made by make(path)."""
    home = tempfile.mkdtemp()
    enable = os.path.join(home, ".config", "harness", "enable")
    os.makedirs(enable)
    marker = os.path.join(enable, "japanese_reply_gate")
    if make:
        make(marker)
    try:
        out = subprocess.run(["python3", HOOK], input=json.dumps(ENGLISH), capture_output=True, text=True, check=True, env=env(home=home))
        return out.stdout
    finally:
        shutil.rmtree(home)


def touch(path):
    open(path, "w").close()


def test_off_by_default():
    assert run(ENGLISH, environ=env()) is None
    assert with_marker(None) == ""


def test_on_by_variable():
    assert run(ENGLISH, environ=env("1"))["decision"] == "block"


def test_on_by_marker_file_any_content():
    assert json.loads(with_marker(touch))["decision"] == "block"
    assert json.loads(with_marker(lambda p: open(p, "w").write("0\n")))["decision"] == "block"


def test_zero_forces_off_even_with_marker():
    home = tempfile.mkdtemp()
    try:
        os.makedirs(os.path.join(home, ".config", "harness", "enable"))
        touch(os.path.join(home, ".config", "harness", "enable", "japanese_reply_gate"))
        assert run(ENGLISH, environ=env("0", home=home)) is None
        assert run(ENGLISH, environ=env("", home=home))["decision"] == "block"  # other values count as unset
    finally:
        shutil.rmtree(home)


def test_other_values_without_marker_are_off():
    for flag in ("", "true", "yes", " 1", "01"):
        assert run(ENGLISH, environ=env(flag)) is None, flag


def test_bad_marker_counts_as_off():
    def unreadable(p):
        touch(p)
        os.chmod(p, 0)

    cases = [os.mkdir, lambda p: os.symlink(p + ".missing", p)]
    if os.geteuid() != 0:  # root reads mode-0 files
        cases.append(unreadable)
    for make in cases:
        assert with_marker(make) == "", make


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
