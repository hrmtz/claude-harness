#!/bin/bash
# The exact Kimi matcher selects TowerExec. Drain the payload without interpreting or echoing it.
cat >/dev/null
printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"TowerExec denied. The sandbox is unverified and Bash guards cannot check JavaScript."}}'
