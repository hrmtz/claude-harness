"""Offline observations for the operator-only Claude probe."""

from probe_spawn_claude_real import evidence


def test_evidence():
    row = {"session_id": "fixture", "relay_state": "READY"}
    live = "0|worker|claude"
    seed = "Formation bootstrap. Your Formation identity is 'worker'"
    sent = f"❯ {seed}\nBriefing: fixture\n❯ "
    cases = [
        (row, live, sent, "started"),
        (row, live, f"│ > {seed}\nesc to interrupt", "started"),
        (row, live, "Do you trust the files in this folder?\nNo, exit", "trust-dialog"),
        (row, live, "Claude Code didn't start because this folder isn't trusted.", "trust-dialog"),
        (row, live, f"❯ {seed}", None),
        (row, live, f"$ {seed}\n$ ", None),
        (row, live, "❯ ", None),
        (row, live, sent.replace("worker", "earlier"), None),
        (row, "0|other|claude", sent, None),
        (row, "1|worker|claude", sent, None),
        (dict(row, relay_state="STARTING"), live, sent, None),
        ({}, live, sent, None),
    ]
    passed = sum(evidence("worker", *args) == expected for *args, expected in cases)
    print(f"Claude startup evidence and refusal controls: {passed}/{len(cases)}")
    assert passed == len(cases)


if __name__ == "__main__":
    test_evidence()
