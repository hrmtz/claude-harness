#!/usr/bin/env python3
"""Prepare a private before/after pair. Apply or roll back only on an exact match."""
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess as sp
import sys
import time

from run import CONF, HERE, HOME, INGEST_HOURS, PATH, require

RUN = HERE / "run.py"
LABEL = "org.agent-session-backup.stage1"
PLIST = HOME / "Library/LaunchAgents" / (LABEL + ".plist")
DOMAIN = f"gui/{os.getuid()}"
LOG = HOME / ".local/log/agent-session-backup-stage1.log"
BACKUPS = HOME / "sanada_backup_persistent"


def launch_agent():
    return plistlib.dumps({
        "Label": LABEL, "ProgramArguments": [str(RUN), "backup", "all"],
        "EnvironmentVariables": {"PATH": PATH}, "StartCalendarInterval": {"Hour": 4, "Minute": 30},
        "StandardOutPath": str(LOG), "StandardErrorPath": str(LOG), "Umask": 0o077,
    })


def cron_plan(original, *, report=False):
    output, backups, hours = [], [], []
    lines = original.decode().splitlines(keepends=True)
    assignments = [m[1] for line in lines if (m := re.match(r"\s*([^\s=#]+)\s*=", line))]
    if report:
        print(f"cron-assignments={len(assignments)}")
    require(set(assignments) <= {"SHELL", "MAILTO", "PATH"}, "cron-environment")
    before, after = [], []
    for line in lines:
        stripped = line.lstrip()
        require(stripped.startswith("#") or "HIPPOCAMPUS_MAC_INGEST" not in line, "existing-mac-flag")
        if (stripped.startswith("#") or re.match(r"\w+\s*=", stripped)
                or not any(name in line for name in ("agent-session-backup", "cron_ingest.sh"))):
            output.append(line)
            continue
        minute, hour, dom, month, dow, cmd = stripped.split(None, 5)
        require((dom, month, dow) == ("*", "*", "*"), "non-daily")
        match = re.fullmatch(
            r'(?:(?:/bin/)?bash\s+)?(?:"?)([~$\w/.-]+)"?(?:\s+(claude|codex))?'
            r'(\s+>>\s*["~$\w/.-]+(?:\s+2>&1)?)?(?:\s+#.*)?\s*', cmd)
        require(match, "unknown-command")
        before.append(line.partition("#")[0].rstrip())
        path = match[1].replace("$HOME", str(HOME)).replace("~/", str(HOME) + "/")
        if path in ("agent-session-backup", str(HOME / ".local/bin/agent-session-backup")):
            backups.append((int(minute), int(hour), match[2]))
            jobs = [backups[-1]]
            if match[2] == "codex":
                jobs.extend([(0, 5, "grok"), (15, 5, "kimi"), (30, 5, "agy")])
            for m, h, name in jobs:
                job = f"{m} {h} * * * {RUN} backup {name} >>{LOG} 2>&1"
                after.append(job)
                output.append(job + "\n")
            continue
        require(path == str(HOME / "projects/hippocampus-mcp/scripts/cron_ingest.sh")
                and not match[2] and int(minute) == 0, "unknown-ingest")
        hours.extend(map(int, hour.split(",")))
        log = match[3] or f" >>{HOME}/logs/personal-memory-ingest.log"
        if not log.endswith("2>&1"):
            log += " 2>&1"
        job = f"0 {hour} * * * {RUN} cron{log}"
        after.append(job)
        output.append(job + "\n")
    require(sorted(backups) == [(30, 4, "claude"), (45, 4, "codex")] and
            tuple(sorted(hours)) == INGEST_HOURS, "cron-shape")
    require(original.endswith(b"\n"), "cron-eol")
    if report:
        print("before", *before, "after", *after, sep="\n")
    return "".join(output).encode()


def loaded():
    return sp.run(["launchctl", "print", f"{DOMAIN}/{LABEL}"], capture_output=True).returncode == 0


def installed(mac):
    if mac:
        require(not PLIST.is_symlink(), "plist-symlink")
        return PLIST.read_bytes() if PLIST.is_file() else b""
    return sp.check_output(["crontab", "-l"], stderr=sp.DEVNULL)


def main(action):
    os.umask(0o077)
    if action == "inspect":
        require(sys.platform == "linux", "platform")
        current = installed(False)
        cron_plan(current, report=True)
        calls = [line for line in current.decode().splitlines() if not line.lstrip().startswith("#")
                 and "backup_claude_sessions_r2.sh" in line]
        require(len(calls) == 1 and calls[0].split()[:5] == ["30", "3", "*", "*", "*"]
                and "projects/capacity-oracle-mcp/scripts/backup_claude_sessions_r2.sh" in calls[0],
                "capacity-job")
        print("cron=original mac-flag=absent capacity=03:30")
        return
    host = json.loads((CONF / "profile.json").read_text())["host"]
    mac = host != "chichibu"
    require(mac == (sys.platform == "darwin"), "platform")
    marker = CONF / "schedule"
    current = installed(mac)
    if action == "plan":
        require(not marker.exists() and (CONF / "manual-ok").is_file(), "manual-run-or-existing-plan")
        if mac:
            require(not current and not PLIST.exists() and not loaded(), "existing-agent")
            sp.run(["launchctl", "print", DOMAIN], check=True, capture_output=True)
        else:
            require((BACKUPS / (CONF / "snapshot").read_text() / "full-ok").is_file(), "backfill")
        dest = BACKUPS / time.strftime("logs_schedule_%Y%m%d_%H%M%S")
        dest.mkdir(mode=0o700, parents=True)
        (dest / "before").write_bytes(current)
        (dest / "after").write_bytes(launch_agent() if mac else cron_plan(current, report=True))
        if mac:
            sp.run(["plutil", "-lint", "--", dest / "after"], check=True, capture_output=True)
        with marker.open("x") as file:
            file.write(dest.name)
        print("plan=ok", dest.name)
        return
    dest = BACKUPS / marker.read_text()
    before, after = (dest / "before").read_bytes(), (dest / "after").read_bytes()
    require(after == (launch_agent() if mac else cron_plan(before)), "plan-changed")
    require(action in ("install", "check", "undo"), "action")
    if action == "install":
        require(current == before, "schedule-drift")
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("x"):
            pass
        if mac:
            require(not loaded(), "already-loaded")
            PLIST.parent.mkdir(parents=True, exist_ok=True)
            with PLIST.open("xb") as plist:
                plist.write(after)
            sp.run(["launchctl", "bootstrap", DOMAIN, PLIST], check=True, capture_output=True)
        else:
            sp.run(["crontab", "-"], input=after, check=True, capture_output=True)
    elif action == "undo":
        require(current == after, "schedule-drift")
        if mac:
            if loaded():
                sp.run(["launchctl", "bootout", f"{DOMAIN}/{LABEL}"], check=True, capture_output=True)
            PLIST.rename(dest / "retired.plist")
        else:
            sp.run(["crontab", "-"], input=before, check=True, capture_output=True)
    enabled = action != "undo"
    require(installed(mac) == (after if enabled else before), "schedule-verify")
    if mac:
        require(loaded() == enabled, "launchd-state")
    print("schedule=" + ("installed" if enabled else "original"))


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception as error:
        sys.exit("STOP " + type(error).__name__)
