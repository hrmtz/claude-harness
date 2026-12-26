#!/usr/bin/env python3
"""A Claude subagent shares the pane, but cannot speak for its owner (#891).

This hook is the only wall against subagent order verbs: a subagent's Bash process has no
fact the formation CLI could check (#923). It reads the command text, so it stops slips by
our own subagents, not a subagent set on getting through.
"""
import json
import re
import shlex
import sys


def handles_orders(command):
    # A quoted message can describe a command without running it.
    lexer = shlex.shlex(command.replace("\\\n", ""), posix=True, punctuation_chars=";&|()`\n")
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    lexer.commenters = ""  # shlex starts a comment at any '#', bash only at a word start (#916)
    try:
        words = list(lexer)
    except ValueError:
        words = re.split(r"[\s;&|()`]+", command)
    for i, word in enumerate(words):
        if "formation" not in word:
            continue
        if word.rsplit("/", 1)[-1] == "formation-remote.sh":
            # The remote client answers orders only (#891 slice 4).
            if words[i + 1:i + 2] in (["ack"], ["object"], ["resolve"]):
                return True
        elif word.rsplit("/", 1)[-1] == "formation":
            start = i + 1
            if words[start:start + 1] == ["--operator"]:
                start += 1
            verb, key = (words[start:start + 2] + ["", ""])[:2]
            if verb in ("order", "orders", "object", "cancel", "reap", "inbox"):
                return True
            if verb in ("ack", "resolve") and key.startswith(("ord-", "$", "`")):
                return True
        elif (i and re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*|-Command|eval", words[i - 1])
              or "$(" in word or "`" in word) and len(word) < len(command):
            if handles_orders(word):
                return True
    return False


payload = json.load(sys.stdin)
command = payload.get("tool_input", {}).get("command", "")
if payload.get("agent_id") and isinstance(command, str) and handles_orders(command):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": "Only the pane owner handles Formation orders. Return results to the parent.",
    }}))
