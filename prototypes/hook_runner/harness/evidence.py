"""The same wire protocol, counters and hashes for synthetic and real inputs."""
import collections
import hashlib
import json
import os
import re


CLIS = ("claude", "codex", "kimi", "grok", "agy")
DECISIONS = ("allow", "deny", "refuse", "timeout", "killed")
KILLED = "capture/test_guard_scanner_failclosed.py#0019"
ID = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,63}")
HEX = re.compile(r"[0-9a-f]{64}")
ROOT_PATH = re.compile(r"(/[A-Za-z0-9._@+-]+)+")


class Invalid(Exception):
    """Only constant error codes are safe to log."""


def require(ok, code):
    if not ok:
        raise Invalid(code)


def plain_dir(path):
    return bool(ROOT_PATH.fullmatch(path)) and not {".", ".."} & set(path.split("/"))


def at(path):
    """A plan path. Container lanes leave STAGE7_ROOT unset and keep the fixed paths."""
    root = os.environ.get("STAGE7_ROOT", "")
    require(not root or plain_dir(root), "stage7-root")
    return root + path


def hook_path(default):
    """The lane's PATH: the native lane passes the live hooks' PATH explicitly."""
    path = os.environ.get("STAGE7_PATH")
    if path is None:
        return default
    require(path and all(plain_dir(d) for d in path.split(":")), "stage7-path")
    return path


FIRMLINK = re.compile(rb"/System/Volumes/Data(?=/)")


def firmlink_only(old, new):
    """True when two stderr texts differ only by a data-volume firmlink spelling
    (/Users vs /System/Volumes/Data/Users). No Darwin pin may accept such a pair."""
    return old != new and FIRMLINK.sub(b"", old) == FIRMLINK.sub(b"", new)


def unique(pairs):
    result = {}
    for k, v in pairs:
        require(k not in result, "duplicate-key")
        result[k] = v
    return result


def parse(raw):
    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject_number)


def reject_number(_):
    raise Invalid("non-finite")


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def decision(cli, answer):
    """Classify the bytes a host actually sees. Invalid answers cannot agree."""
    rc, out, err = answer
    require(type(rc) is int and rc in (0, 2) and
            isinstance(out, bytes) and isinstance(err, bytes), "bad-exit")
    if b"guard run timed out or its watchdog could not start" in err:
        return "timeout"
    if rc == 2:
        return "allow" if cli == "agy" else "refuse"
    if not out.strip():
        return "allow"
    obj = parse(out.decode("utf-8"))
    require(isinstance(obj, dict), "invalid-verdict")
    if cli in ("agy", "grok"):
        require(obj.get("decision") == "deny", "wrong-protocol")
        reason = obj.get("reason")
    else:
        h = obj.get("hookSpecificOutput")
        require(isinstance(h, dict) and h.get("permissionDecision") == "deny" and
                h.get("hookEventName") == "PreToolUse", "wrong-protocol")
        reason = h.get("permissionDecisionReason")
    require(isinstance(reason, str) and reason, "missing-reason")
    if reason == "Bash guard failed or timed out." and b"run failed (status " not in err:
        return "timeout"
    if "refusing tool execution" in reason or reason in (
            "Bash guard failed or timed out.", "Harness could not serialize the guard decision."):
        return "refuse"
    return "deny"


def read_rules(raw):
    rows = [line.split("\t", 1) for line in raw.decode().splitlines()]
    require(rows and all(len(r) == 2 and ID.fullmatch(r[0]) and r[1] for r in rows), "rules")
    ids = [r[0] for r in rows]
    require(len(set(ids)) == len(ids), "duplicate-rule")
    return ids


def check_ids(ids, rules):
    require(isinstance(ids, list), "ids")
    for name in ids:
        base, mark, suffix = name.partition(":")
        require(base in rules and (not mark or (base in ("allow.meta", "allow.template")
                and re.fullmatch(r"P[0-9]{2}", suffix) and suffix in rules)), "unknown-rule")


def check_explain(raw, answer, verdict, rules):
    obj = parse(raw)
    ids = obj["ids"] if obj["ids"] is not None else []
    check_ids(ids, rules)
    rc, out, err = answer
    require(obj["exit"] == rc and obj["stdout"] == out.decode("utf-8", "replace") and
            obj["stderr"] == err.decode("utf-8", "replace"), "explain-answer")
    expected = "refuse" if verdict == "timeout" or rc == 2 else verdict
    require(obj["kind"] == expected and
            (expected == "allow") == all(i.startswith("allow.") for i in ids), "explain-kind")
    files = obj["files"]
    require(set(files) == {"Body", "Symlink", "Sops", "AgyCwd"} and
            all(type(v) is bool for v in files.values()), "file-checks")
    return ids, files


def counters():
    return collections.Counter(dict.fromkeys(("calls", *DECISIONS, "mismatches", "unexplained"), 0))


def count(stats, rule_hits, cli, verdict, ids, match):
    row = stats.setdefault(cli, counters())
    row["calls"] += 1
    row[verdict] += 1
    row["mismatches"] += match != "equal"
    row["unexplained"] += match == "unexplained"
    rule_hits.update({rid.partition(":")[0] for rid in ids})
