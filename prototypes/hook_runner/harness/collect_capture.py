#!/usr/bin/env python3
"""Baseline-vs-shim outcome of each existing guard test, as one JSON file.
(The per-call answers stay as files under OUT_DIR/capture; summarize.py
compares those.)

usage: collect_capture.py LOG_DIR OUT_TESTS_JSON
"""
import json
import os
import re
import sys

FAILURE = re.compile(rb"^(?:FAIL|ERROR):.*|^not ok\b.*|^FAIL\b.*|.*\bFAILED\b.*", re.M)


def failures(log):
    return sorted({m.group(0).decode("utf-8", "surrogateescape")[:200] for m in FAILURE.finditer(log)})


def main():
    logs, tests_path = sys.argv[1:3]
    tests = {}
    for side in ("base", "shim"):
        for line in open(os.path.join(logs, side, "rc.tsv")):
            t, rc = line.rstrip("\n").split("\t")
            log = open(os.path.join(logs, side, t + ".log"), "rb").read()
            if side in tests.get(t, {}):
                raise ValueError("duplicate test")
            tests.setdefault(t, {})[side] = {"rc": int(rc), "failures": failures(log)}
    with open(tests_path, "w") as f:
        json.dump(tests, f, indent=1)


if __name__ == "__main__":
    main()
