#!/usr/bin/env python3
"""Translate the stand-in tools of a fail-closed test into harness-check faults.

Today's guard tests break one tool at a time with an executable first on PATH
(test_guard_scanner_failclosed.py, test_agy_hooks.py, ...). harness-check runs
none of those tools, so the gate replays each break as a fault at the step of
the port that does that tool's work (guard/faults.go). The translation reads
only the stand-in files, never the old guard's answer, so a step the port
misses, or a different refusal, is still a mismatch.

Steps with their own watchdog in today's guard (guard_timeout: the Python
scanners and the body-file read) turn a hang into that step's failure; any
other hang reaches the overall deadline.

usage: faults.py STUB_DIR   prints HARNESS_CHECK_FAULT (may be empty); exit 3
                            when a stand-in is not understood
"""
import os
import re
import sys

PY_MARKERS = {  # unique text of each embedded Python scanner -> its step
    "def inspect_systemctl": "execution-output classification",
    "import yaml": "sops exec-env target classification",
    "UPLOAD_FILE_OPTS = ": "body-file path scan",
    "NAME = re.compile": "symlink target scan",
}
SYSTEM_DIRS = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")
HANGS = re.compile(r"\bsleep\s+30\b")


def classify(stub_dir):
    faults, unknown = {}, []
    for name in sorted(os.listdir(stub_dir)):
        path = os.path.join(stub_dir, name)
        # The evidence copy lives on a noexec mount. Check the recorded mode.
        if not (os.path.isfile(path) and os.stat(path).st_mode & 0o111
                and any(os.access(os.path.join(d, name), os.X_OK) for d in SYSTEM_DIRS)):
            continue
        try:
            with open(path, errors="replace") as stream:
                body = stream.read()
        except OSError:
            unknown.append(name)
            continue
        hang = bool(HANGS.search(body))
        if name == "python3":
            slow = re.search(r"\bsleep\s+([0-9.]+)\s*;;", body)
            hit = False
            for marker, step in PY_MARKERS.items():
                if f'"{marker}"' in body:
                    hit = True
                    faults[step] = f"sleep={slow.group(1)}" if slow and not hang else "fail"
            if not hit:
                unknown.append(name)
        elif name == "bash" and "credential_file_read_guard.sh" in body:
            faults["symlink target classification"] = "fail"
        elif name == "perl":
            faults["message scrub"] = "hang" if hang else "fail"
        elif name == "sed":
            faults["de-obfuscation pass"] = "hang" if hang else "fail"
        elif name == "grep":
            if "-Iq)" in body:
                faults["body-file read"] = "fail"
            elif "-oE)" in body:
                faults["credential value scan"] = "hang" if hang else "fail"
            else:  # -qE) hang, or every grep broken: the first grep is the pattern match
                faults["pattern match"] = "hang" if hang else "fail"
        elif name == "jq":
            if hang:
                faults["input"] = "hang"
                faults["jq"] = "hang"  # the watchdog's agy check cannot run either
            else:
                faults["jq"] = "fail"
        elif name == "head" and 'case "$*"' in body:  # fails only on the body file
            faults["body-file read"] = "fail"
        elif name in ("dirname", "head", "wc"):
            faults["input"] = "hang" if hang else "die"
            if name == "head":  # the watchdog copies the payload with head
                faults["head"] = faults["input"]
        elif name == "date":
            faults["log"] = "hang" if hang else ""
        elif name == "sleep":
            pass  # the guard's timers use /bin/sleep
        elif name == "mktemp":
            pass  # the watchdog uses /usr/bin/mktemp (#495)
        else:
            unknown.append(name)
    return ";".join(f"{k}={v}" for k, v in sorted(faults.items()) if v), unknown


if __name__ == "__main__":
    fault, unknown = classify(sys.argv[1])
    print(fault)
    if unknown:
        print("unknown stand-ins: " + " ".join(unknown), file=sys.stderr)
        sys.exit(3)
