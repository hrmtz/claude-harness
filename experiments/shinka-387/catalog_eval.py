"""Score a credential-shape catalog with the hook's own engines (#387).

A catalog is a list of entries 'ERE|replacement' (split at the last '|'), as in
PATTERNS of plugins/harness-core/hooks/credential_patterns.sh. Detection uses
`grep -E` plus the hook's allowlist filter (credential_value_scrub.sh); redaction
uses `sed -E "s~ERE~replacement~g"` (credential_redact_text). Patterns are passed
to the tools as data; nothing from a candidate is executed by Python or a shell.

  positive caught  <=> some entry's grep -E match survives the allowlist
                       AND no 8-char run of `secret` (LEAK_WINDOW) survives the
                       all-entry sed -E output
  negative FP      <=> some entry's grep -E match survives the allowlist
                       OR the all-entry sed -E output differs from the input
"""
from __future__ import annotations

import collections
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
LIVE_CATALOG = REPO / "plugins/harness-core/hooks/credential_patterns.sh"
# test_scrub_perf.py T4: a 300KB single run must return in < 2.0s.
STRESS_LIMIT_S = 2.0
STRESS_BYTES = 300_000
ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C.UTF-8"}
# GNU-only escapes break BSD grep/sed on macOS (bash 3.2 hosts).
GNU_ONLY = re.compile(r"(?<!\\)(?:\\\\)*\\[wWsSdDbB<>`']")


def export_catalog(path: Path = LIVE_CATALOG) -> tuple[list[str], str]:
    raw = subprocess.run(["bash", str(HERE / "export_catalog.sh"), str(path)],
                         capture_output=True, check=True, env=ENV).stdout.decode()
    items = raw.split("\0")[:-1]
    cut = items.index("ALLOWLIST")
    return items[:cut], items[cut + 1]


def load_fixtures(path: Path) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    for row in rows:
        assert "\n" not in row["text"] and "\r" not in row["text"], row["id"]
    return rows


def stress_lines() -> list[str]:
    n = STRESS_BYTES
    return ["a" * n, "sk-" * (n // 3), "eyJ" + "A" * n, "postgres://" + "u:" * (n // 2),
            "https://" + ":" * n, "-----BEGIN RSA PRIVATE KEY-----" + "\\n" + "A" * n,
            "Bearer " * (n // 7), "\\" * n + "n", "cmcp_" + "a" * n, "x" + "a@" * (n // 2)]


def split_entry(entry: str) -> tuple[str, str]:
    i = entry.rfind("|")
    return entry[:i], entry[i + 1:]


def _run(cmd: list[str], data: str, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=data.encode(), capture_output=True, timeout=timeout, env=ENV)


def sed_rule(pat: str, rep: str) -> str:
    """The only builder of a sed script from a candidate. A '~' (the delimiter),
    newline or NUL lets candidate text close the s command and append others
    (GNU sed's `e` runs a shell), so refuse before any tool sees it."""
    if any(c in pat or c in rep for c in "~\n\0"):
        raise ValueError("candidate contains '~', newline or NUL")
    return f"s~{pat}~{rep}~g"


def validate(entries: list[str]) -> list[str]:
    """Static + engine validity. Returns a list of problems (empty = valid)."""
    problems = []
    if not entries:
        return ["empty catalog"]
    for i, entry in enumerate(entries):
        if not isinstance(entry, str) or "|" not in entry:
            problems.append(f"entry {i}: not 'ERE|replacement'")
            continue
        pat, rep = split_entry(entry)
        if "~" in entry or "\n" in entry or "\0" in entry:
            problems.append(f"entry {i}: contains '~', newline or NUL (sed delimiter is '~')")
            continue
        if "<REDACTED" not in rep:
            problems.append(f"entry {i}: replacement must keep a <REDACTED...> marker")
        if GNU_ONLY.search(pat):
            problems.append(f"entry {i}: GNU-only escape, not portable to BSD grep")
        if not pat:
            problems.append(f"entry {i}: empty ERE")
            continue
        g = _run(["grep", "-cE", "-e", pat], "probe\n", 5)
        if g.returncode == 2:
            problems.append(f"entry {i}: grep -E rejects ERE")
        s = _run(["sed", "-E", sed_rule(pat, rep)], "probe\n", 5)
        if s.returncode != 0:
            problems.append(f"entry {i}: sed -E rejects rule")
    return problems


def stress(entries: list[str]) -> list[str]:
    data = "\n".join(stress_lines()) + "\n"
    slow = []
    for i, entry in enumerate(entries):
        pat, rep = split_entry(entry)
        for cmd in (["grep", "-cE", "-e", pat], ["sed", "-E", sed_rule(pat, rep)]):
            t0 = time.perf_counter()
            try:
                _run(cmd, data, STRESS_LIMIT_S)
            except subprocess.TimeoutExpired:
                slow.append(f"entry {i}: {cmd[0]} exceeded {STRESS_LIMIT_S}s on stress input")
                break
            if time.perf_counter() - t0 >= STRESS_LIMIT_S:
                slow.append(f"entry {i}: {cmd[0]} took >= {STRESS_LIMIT_S}s on stress input")
                break
    return slow


def detections(entries: list[str], allowlist: str, texts: list[str]) -> list[set[int]]:
    """Per entry, the fixture indexes whose grep -E match is not allowlisted."""
    data = "\n".join(texts) + "\n"
    out = []
    for entry in entries:
        pat, _ = split_entry(entry)
        hits = _run(["grep", "-noE", "-e", pat], data, 30).stdout.decode(errors="replace")
        lines = hits.splitlines()
        matches = "\n".join(l.split(":", 1)[1] for l in lines) + "\n"
        keep = _run(["grep", "-nvE", "-e", allowlist], matches, 30).stdout.decode(errors="replace")
        out.append({int(lines[int(k.split(":", 1)[0]) - 1].split(":", 1)[0]) - 1
                    for k in keep.splitlines()} if lines else set())
    return out


def redact(entries: list[str], texts: list[str]) -> list[str]:
    rules = []
    for entry in entries:
        pat, rep = split_entry(entry)
        rules += ["-e", sed_rule(pat, rep)]
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
        fh.write("\n".join(texts) + "\n")
    try:
        out = subprocess.run(["sed", "-E", *rules, fh.name], capture_output=True,
                             timeout=60, env=ENV, check=True).stdout.decode(errors="replace")
    finally:
        os.unlink(fh.name)
    return out.split("\n")[:len(texts)]


LEAK_WINDOW = 8


def leaks(secret: str, redacted: str) -> bool:
    """True if any LEAK_WINDOW-char run of the secret survives redaction.
    Checking only the whole secret let a partial redaction (the regex stops at
    a character it excludes) pass while the tail of the value stayed visible."""
    k = min(LEAK_WINDOW, len(secret))
    return any(secret[i:i + k] in redacted for i in range(len(secret) - k + 1))


def score(entries: list[str], allowlist: str, fixtures: list[dict]) -> dict:
    """Full result. `fn`/`fp` are fixture ids; per-entry attribution included."""
    problems = validate(entries)
    if problems:
        return {"valid": False, "problems": problems}
    slow = stress(entries)
    if slow:
        return {"valid": False, "problems": slow}
    texts = [f["text"] for f in fixtures]
    det = detections(entries, allowlist, texts)
    red = redact(entries, texts)
    detected = set().union(*det)
    fn, fp = [], []
    for i, f in enumerate(fixtures):
        if f["kind"] == "pos":
            if i not in detected or leaks(f["secret"], red[i]):
                fn.append(f["id"])
        elif i in detected or red[i] != f["text"]:
            fp.append(f["id"])
    # Per-entry FN attribution:
    #   fn   = positives this entry flags that still leak after redaction
    #          (the entry matched but did not remove the value);
    #   sole = caught positives no other entry flags (become FN if it is removed);
    #   FNs no entry flags are reported as `fn_unmatched` (attributable to none).
    fn_idx = {i for i, f in enumerate(fixtures) if f["id"] in set(fn)}
    counts = collections.Counter(i for d in det for i in d)
    per_entry = [{"tp": sum(1 for i in d if fixtures[i]["kind"] == "pos" and i not in fn_idx),
                  "fn": sum(1 for i in d if i in fn_idx),
                  "sole": sum(1 for i in d if fixtures[i]["kind"] == "pos" and counts[i] == 1
                              and i not in fn_idx),
                  "fp": sum(1 for i in d if fixtures[i]["kind"] == "neg")} for d in det]
    size = sum(len(split_entry(e)[0]) for e in entries)
    return {"valid": True, "fn": fn, "fp": fp, "size": size, "entries": len(entries),
            "per_entry": per_entry,
            "fn_unmatched": [fixtures[i]["id"] for i in sorted(fn_idx) if i not in detected]}


def combined(result: dict) -> float:
    """FN gate > FP > size. Size term is always < 1, so one FP outweighs any size."""
    if not result["valid"] or result["fn"]:
        return 0.0
    return 1000.0 - len(result["fp"]) - result["size"] / (result["size"] + 10_000)
