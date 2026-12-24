#!/usr/bin/env python3
"""Prepare a private before/after pair. Apply or roll back only on an exact match."""
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess as sp
import sys
import tempfile
import time

from run import (BACKUPS, CONF, HERE, HOME, HOSTS, INGEST_HOURS, MACS, PATH, SOURCES, keep, mac_scope, pins,
                 require, restore_receipt)

RUN = HERE / "run.py"
LABEL = "org.agent-session-backup.stage1"
PLIST = HOME / "Library/LaunchAgents" / (LABEL + ".plist")
DOMAIN = f"gui/{os.getuid()}"
LOG = HOME / ".local/log/agent-session-backup-stage1.log"
INGEST_LOG = HOME / "logs/personal-memory-ingest.log"
CRON_LOCK = HOME / ".local/state/harness/crontab.lock"
BACKUP_JOBS = ((30, 4, "claude"), (45, 4, "codex"), (0, 5, "grok"), (15, 5, "kimi"), (30, 5, "agy"))


def launch_agent():
    return plistlib.dumps({
        "Label": LABEL, "ProgramArguments": [str(RUN), "backup", "all"],
        "EnvironmentVariables": {"PATH": PATH}, "StartCalendarInterval": {"Hour": 4, "Minute": 30},
        "StandardOutPath": str(LOG), "StandardErrorPath": str(LOG), "Umask": 0o077,
    })


def cron_plan(original, phase, *, report=False, rollback=None):
    require(phase in ("backup", "ingest"), "phase")
    output, backups, hours = [], [], []
    jobs = [f"{m} {h} * * * /usr/bin/python3 {RUN} backup {name} >>{LOG} 2>&1\n"
            for m, h, name in BACKUP_JOBS]
    lines = original.decode().splitlines(keepends=True)
    assignments = [m[1] for line in lines if (m := re.match(r"\s*([^\s=#]+)\s*=", line))]
    if report:
        print(f"cron-assignments={len(assignments)}")
    require(set(assignments) <= {"SHELL", "MAILTO", "PATH"}, "cron-environment")
    before, after = [], []
    for line in lines:
        stripped = line.lstrip()
        require(stripped.startswith("#") or "HIPPOCAMPUS_MAC_INGEST" not in line, "existing-mac-flag")
        if phase == "ingest" and line in jobs:
            backups.append(BACKUP_JOBS[jobs.index(line)])
            output.append(line)
            continue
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
        path = match[1].replace("$HOME", str(HOME)).replace("~/", str(HOME) + "/")
        if path in ("agent-session-backup", str(HOME / ".local/bin/agent-session-backup")):
            require(phase == "backup", "backup-required")
            before.append(line.partition("#")[0].rstrip())
            backups.append((int(minute), int(hour), match[2]))
            for index, job in enumerate(jobs[:1] if match[2] == "claude" else jobs[1:]):
                if rollback is not None:
                    rollback[job] = line if index == 0 else ""
                after.append(job.rstrip())
                output.append(job)
            continue
        require(path == str(HOME / "projects/hippocampus-mcp/scripts/cron_ingest.sh")
                and not match[2] and int(minute) == 0, "unknown-ingest")
        hours.extend(map(int, hour.split(",")))
        if phase == "backup":
            output.append(line)
            continue
        before.append(line.partition("#")[0].rstrip())
        log = match[3] or f" >>{HOME}/logs/personal-memory-ingest.log"
        if not log.endswith("2>&1"):
            log += " 2>&1"
        job = f"0 {hour} * * * /usr/bin/python3 {RUN} cron{log}"
        after.append(job)
        output.append(job + "\n")
    require(sorted(backups) == sorted(BACKUP_JOBS[:2] if phase == "backup" else BACKUP_JOBS) and
            tuple(sorted(hours)) == INGEST_HOURS, "cron-shape")
    require(original.endswith(b"\n"), "cron-eol")
    if report:
        print("before", *before, "after", *after, sep="\n")
    return "".join(output).encode()


def backup_pair(dest, *, adopt=None):
    """Preserve independent edits and reverse only the five planned rows, even before acceptance."""
    before, after = (dest / "before").read_bytes(), (dest / "after").read_bytes()
    rollback = {}
    require(cron_plan(before, "backup", rollback=rollback) == after, "plan-changed")
    revised = dest / "rebased.json"
    if adopt is None and not revised.exists():
        return before, after
    require((dest / "accepted").is_file() or (dest / "logs.json").is_file(), "backup-required")
    saved = None
    if adopt is None:
        saved = json.loads(revised.read_bytes())
        adopt = saved["after"].encode()

    def managed(table):
        names = (bytes(RUN), b"agent-session-backup", b"cron_ingest.sh", b"backup_claude_sessions_r2.sh")
        return [line for line in table.splitlines(keepends=True)
                if re.match(rb"\s*PATH\s*=", line) or any(name in line.partition(b"#")[0] for name in names)]

    require(managed(adopt) == managed(after), "managed-drift")
    original = "".join(rollback.get(line, line) for line in adopt.decode().splitlines(keepends=True))
    if saved is not None:
        require(original == saved["before"], "plan-changed")
    else:
        require(not (CONF / "schedule").exists(), "undo-ingest-first")
        inspect(adopt, "ingest")
        require(installed(False) == adopt, "schedule-drift")
        with tempfile.NamedTemporaryFile(dir=dest, mode="w", delete=False) as out:
            json.dump(dict(before=original, after=adopt.decode()), out)
        os.replace(out.name, revised)
    return original.encode(), adopt


def inspect(current, phase):
    lines = current.decode().splitlines()
    require(lines and re.match(r"\s*PATH\s*=", lines[0]) and
            not any(re.match(r"\s*[^\s=#]+\s*=", line) for line in lines[1:]), "cron-environment")
    active = [line.partition("#")[0] for line in lines]
    require(not any(re.search(r"\bcrontab\b", line) for line in active), "scheduled-crontab-editor")
    calls = [line for line in active if "backup_claude_sessions_r2.sh" in line]
    require(len(calls) == 1 and calls[0].split()[:5] == ["30", "3", "*", "*", "*"]
            and "projects/capacity-oracle-mcp/scripts/backup_claude_sessions_r2.sh" in calls[0],
            "capacity-job")
    print("retention-jobs=" + str(sum("sanada_backup_retention" in line for line in active)))
    after = cron_plan(current, phase, report=True)
    print(f"cron={phase}-preview mac-flag=absent capacity=03:30")
    return after


def position(path):
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid(), "log-owner")
    return [st.st_dev, st.st_ino, st.st_size]


def first_run(dest, phase):
    def lines(path, saved):
        dev, inode, size = position(path)
        require([dev, inode] == saved[:2] and size >= saved[2], "log-rotated")
        with path.open("rb") as stream:
            stream.seek(saved[2])
            for line in stream:
                require(not line.startswith((b"STOP ", b"mac=skipped", b"stage1-cron=failed", b"deferred=")),
                        "scheduled-failure")
                yield line.rstrip()

    saved = json.loads((dest / "logs.json").read_bytes())
    if phase == "backup":
        sources = []
        for line in lines(LOG, saved):
            match = re.fullmatch(rb"(\w+) [\dTZ:-]+ backup: total=\d+ uploaded=\d+ skipped=\d+ failed=0 "
                                 rb"bytes=\d+ unmatched=\d+ excluded=\d+ symlinks=\d+", line)
            if match:
                sources.append(match[1].decode())
        require(sorted(sources) == sorted(SOURCES), "scheduled-evidence")
        print("backups=5 failures=0")
        return
    pairs = []
    local = mac = locks = 0
    for line in lines(INGEST_LOG, saved):
        local += line == b"stage1-local=exit-0"
        mac += line == b"stage1-mac=ok"
        locks += line == b"ingest-lock=acquired"
        if line.startswith(b"backup host="):
            match = re.fullmatch(rb"backup host=(yoichi|laddie) source=(\w+) staged=\d+ pending=0 failed=0", line)
            require(match, "scheduled-fetch")
            pairs.append(tuple(value.decode() for value in match.groups()))
    expected = [(h, s) for h in MACS for s in SOURCES]
    require(local == mac == locks == 1 and sorted(pairs) == sorted(expected), "scheduled-evidence")
    print(f"local={local} mac={mac} pairs=10 failures=0")


def loaded():
    return sp.run(["launchctl", "print", f"{DOMAIN}/{LABEL}"], capture_output=True).returncode == 0


def installed(mac):
    if mac:
        require(not PLIST.is_symlink(), "plist-symlink")
        return PLIST.read_bytes() if PLIST.is_file() else b""
    return sp.check_output(["crontab", "-l"], stderr=sp.DEVNULL)


def main(action, phase=None, exclusive=None):
    os.umask(0o077)
    if action == "inspect":
        require(sys.platform == "linux", "platform")
        inspect(installed(False), phase or "backup")
        return
    host = json.loads((CONF / "profile.json").read_text())["host"]
    require(host in HOSTS, "host")
    mac = host != "chichibu"
    require(mac == (sys.platform == "darwin"), "platform")
    require(phase is None if mac else phase in ("backup", "ingest"), "phase")
    if action == "rebase":
        require(phase == "backup", "phase")
    if not mac and action in ("install", "undo", "rebase"):
        # The operator also suspends legacy and third-party editors that ignore this lock.
        require(exclusive == "--exclusive", "exclusive-crontab-window")
        CRON_LOCK.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with CRON_LOCK.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return schedule(action, phase, mac)
    require(exclusive is None, "arguments")
    return schedule(action, phase, mac)


def schedule(action, phase, mac):
    marker = CONF / ("backup-schedule" if phase == "backup" else "schedule")
    current = installed(mac)
    if action == "plan":
        require(not marker.exists() and (CONF / "manual-ok").is_file(), "manual-run-or-existing-plan")
        if mac:
            require(not current and not PLIST.exists() and not loaded(), "existing-agent")
            sp.run(["launchctl", "print", DOMAIN], check=True, capture_output=True)
        elif phase == "backup":
            require(all((CONF / ("verified-" + host)).is_file() for host in MACS), "restore-evidence")
            after = inspect(current, phase)
        else:
            backup = BACKUPS / (CONF / "backup-schedule").read_text()
            keep(backup)
            require((backup / "accepted").is_file(), "backup-required")
            require(current == backup_pair(backup)[1], "backup-drift")
            point = BACKUPS / (CONF / "snapshot").read_text()
            keep(point)
            require((point / "full-ok").is_file() and not (point / "reverting").exists()
                    and (point / "restored-ok").is_file()
                    and (point / "restored-ok").read_text() == restore_receipt(point), "backfill")
            after = inspect(current, phase)
            versions = pins()
            require(versions == json.loads((point / "pins.json").read_bytes()), "pin-drift")
            mac_scope()
        dest = BACKUPS / time.strftime(f"logs_schedule_{phase or 'mac'}_%Y%m%d_%H%M%S")
        dest.mkdir(mode=0o700, parents=True)
        keep(dest, create=True)
        (dest / "before").write_bytes(current)
        (dest / "after").write_bytes(launch_agent() if mac else after)
        if mac:
            sp.run(["plutil", "-lint", "--", dest / "after"], check=True, capture_output=True)
        elif phase == "ingest":
            (dest / "pins.json").write_text(json.dumps(versions))
            (dest / "point").write_text(point.name)
            (dest / "target.json").write_bytes((point / "target.json").read_bytes())
            (dest / "smoke-ok").write_bytes((point / "smoke-ok").read_bytes())
            (dest / "policy").write_text(json.loads((point / "seed.json").read_bytes())["policy"])
        with marker.open("x") as file:
            file.write(dest.name)
        print("plan=ok", dest.name)
        return
    dest = BACKUPS / marker.read_text()
    keep(dest)
    if phase == "backup":
        before, after = backup_pair(dest, adopt=current if action == "rebase" else None)
        if action == "rebase":
            print("backup=rebased")
            return
    else:
        before, after = (dest / "before").read_bytes(), (dest / "after").read_bytes()
        require(after == (launch_agent() if mac else cron_plan(before, phase)), "plan-changed")
    require(action in ("install", "check", "undo", "cancel") or (not mac and action == "first"), "action")
    if action == "cancel":
        require(current == before and (not mac or not loaded()), "schedule-drift")
        marker.rename(dest / "retired")
        print("schedule=original")
        return
    if action == "install":
        require(current == before, "schedule-drift")
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if not LOG.exists():
            LOG.touch(mode=0o600, exist_ok=False)
        position(LOG)
        require(stat.S_IMODE(LOG.lstat().st_mode) == 0o600, "log-mode")
        if mac:
            require(not loaded(), "already-loaded")
            PLIST.parent.mkdir(parents=True, exist_ok=True)
            with PLIST.open("xb") as plist:
                plist.write(after)
            sp.run(["launchctl", "bootstrap", DOMAIN, PLIST], check=True, capture_output=True)
        else:
            if phase == "ingest":
                require(pins() == json.loads((dest / "pins.json").read_bytes()), "pin-drift")
                mac_scope()
            log = INGEST_LOG if phase == "ingest" else LOG
            (dest / "logs.json").write_text(json.dumps(position(log)))
            require(installed(False) == before, "schedule-drift")
            sp.run(["crontab", "-"], input=after, check=True, capture_output=True)
    elif action == "undo":
        require(current == after, "schedule-drift")
        if mac:
            if loaded():
                sp.run(["launchctl", "bootout", f"{DOMAIN}/{LABEL}"], check=True, capture_output=True)
            PLIST.rename(dest / "retired.plist")
        else:
            require(phase != "backup" or not (CONF / "schedule").exists(), "undo-ingest-first")
            require(installed(False) == after, "schedule-drift")
            sp.run(["crontab", "-"], input=before, check=True, capture_output=True)
    enabled = action != "undo"
    require(installed(mac) == (after if enabled else before), "schedule-verify")
    if mac:
        require(loaded() == enabled, "launchd-state")
    if action == "undo":
        marker.rename(dest / "retired")
    if action == "first":
        if phase == "ingest":
            mac_scope()
        first_run(dest, phase)
        if not (dest / "accepted").exists():
            (dest / "accepted").touch(exist_ok=False)
    print("schedule=" + ("installed" if enabled else "original"))


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception as error:
        sys.exit("STOP " + type(error).__name__)
