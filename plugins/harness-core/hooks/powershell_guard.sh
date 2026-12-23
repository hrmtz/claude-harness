#!/bin/bash
# The PowerShell-only matcher supplies the policy. Never parse this input as POSIX shell.
printf '%s\n' 'harness-core cannot validate PowerShell commands. Use the Bash tool for POSIX shell commands.' >&2
exit 2
