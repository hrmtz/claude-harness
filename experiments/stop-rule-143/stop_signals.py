#!/usr/bin/env python3
"""Measure candidate magi stop signals per round across recorded campaigns (#143 / #184).

Read-only over /home/hrmtz/projects: walks `.dual-magi*` / `.ultramagi*` state dirs, reads round
JSON, and recovers reviewed design-doc revisions from git history with `git log` / `git show`
(never a mutating git command). Writes a JSON dataset and prints the report tables.

    python3 stop_signals.py extract --out campaigns.json
    python3 stop_signals.py analyze campaigns.json > tables.md
    python3 stop_signals.py selftest
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import random
import re
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path("/home/hrmtz/projects")
SKIP_DIR = re.compile(r"-wt-|_formation_wt|^node_modules$|^\.git$|^\.venv$")
ROUND_FILE = re.compile(r"^round_(\d+)(?:_(.*))?\.json$")
NOT_REVIEW = re.compile(r"synth|meta|raw|FINAL|summary|state", re.I)
BLOCK = {"CRITICAL", "HIGH", "REJECT"}
SEV_ALIAS = {"MEDIUM": "MED", "MAJOR": "HIGH", "INFO": "nit", "NIT": "nit"}
# dup_flag values that mean "not seen in an earlier round". Missing values are tracked as
# coverage gaps, never counted as new.
NEW_PREFIX = re.compile(r"^(?:new|unique|not[- ]dup|not[- ]duplicate|non[- ]dup|false|regression|novel|fresh)\b")
SEAM_FLAGS = {"regression"}
SEAM_REL = {"fix-induced-regression"}
# Free-text seam evidence: the reviewer says the finding was left or introduced by the previous fix.
SEAM_PROSE = re.compile(
    r"residue of|residual of|fix[- ]induced|introduced by (?:the |its )?(?:previous|prior|last|v\d+|r\d+|round|revision|fix|edit)"
    r"|propagation (?:miss|gap|failure)|left (?:\w+ ){0,4}un-?(?:rewritten|updated|propagated)|regress(?:ion|ed) (?:from|by|in) "
    r"(?:the )?(?:previous|prior|last|v\d+|r\d+|round)|(?:previous|prior|last) (?:round's |revision's )?fix (?:left|broke|introduced|created)"
    r"|seam between", re.I)
# Reviewer self-failure reported as a finding ("could not run grounding commands"): not a design defect.
SELF_FAIL = re.compile(r"unable to (?:perform|execute|complete)|could not be (?:performed|executed)|cannot complete schema"
                       r"|no verification commands executed|self[- ]fail", re.I)
PLATEAU_OK = {"GO", "APPROVE", "APPROVED", "PASS", "CONFIRM"}
JULY_CUTOFF = datetime(2026, 7, 27, 23, 59, tzinfo=timezone.utc).timestamp()
HARD_STOP_ROUND = 8          # dual-magi artifact-round hard stop
HARD_STOP_WEIGHTED = 12      # per-campaign default after claude-harness#189


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def is_new_flag(flag: str) -> bool:
    return bool(NEW_PREFIX.match(flag))


def norm_sev(v) -> str:
    s = str(v or "").strip()
    s = SEV_ALIAS.get(s.upper(), s.upper() if s.upper() in {"CRITICAL", "HIGH", "MED", "LOW", "REJECT"} else s)
    return s or "UNKNOWN"


# ---------------------------------------------------------------- discovery

def state_dirs():
    """Yield every directory under ROOT that directly holds round_N*.json."""
    for dp, dn, fn in os.walk(ROOT):
        dn[:] = [d for d in dn if not SKIP_DIR.search(d)]
        if not any(".dual-magi" in p or ".ultramagi" in p for p in Path(dp).parts):
            continue
        if any(ROUND_FILE.match(f) for f in fn):
            yield Path(dp)


def load_dir(d: Path):
    files = {}
    for f in sorted(os.listdir(d)):
        m = ROUND_FILE.match(f)
        if not m:
            continue
        b = (d / f).read_bytes()
        files[f] = (int(m.group(1)), m.group(2) or "", b, (d / f).stat().st_mtime)
    return files


def dedupe(dirs):
    """Content-digest dedupe: drop a dir whose round-file digest set is a subset of a kept one."""
    loaded = []
    for d in dirs:
        files = load_dir(d)
        digs = frozenset(sha256(v[2]) for v in files.values())
        if digs:
            loaded.append((d, files, digs))
    # prefer larger sets, then shorter paths (the original checkout over a clone)
    loaded.sort(key=lambda x: (-len(x[2]), len(str(x[0])), str(x[0])))
    kept, mtimes = [], defaultdict(float)
    for d, files, digs in loaded:
        owner = next((k for k in kept if digs <= k[2]), None)
        min_m = min(v[3] for v in files.values())
        if owner is None:
            kept.append((d, files, digs))
            mtimes[d] = min_m
        else:
            mtimes[owner[0]] = min(mtimes[owner[0]], min_m)
    return [(d, files, mtimes[d]) for d, files, _ in kept], len(loaded) - len(kept)


# ---------------------------------------------------------------- doc revisions

def repo_root(p: Path):
    for q in [p, *p.parents]:
        if (q / ".git").exists():
            return q
    return None


_git_cache: dict = {}


def git_revisions(repo: Path, rel: str) -> tuple[dict[str, str], list[tuple[int, int]]]:
    """(sha256 -> text, [(commit_time, line_count)]) for committed revisions of rel (read-only git)."""
    key = (repo, rel)
    if key in _git_cache:
        return _git_cache[key]
    out, timeline = {}, []
    try:
        log = subprocess.run(["git", "-C", str(repo), "log", "--all", "--format=%H %ct", "-n", "400", "--", rel],
                             capture_output=True, text=True, timeout=60).stdout.split("\n")
        for row in filter(None, log):
            c, ct = row.split()
            r = subprocess.run(["git", "-C", str(repo), "show", f"{c}:{rel}"], capture_output=True, timeout=30)
            if r.returncode == 0:
                text = r.stdout.decode("utf-8", "replace")
                out.setdefault(sha256(r.stdout), text)
                timeline.append((int(ct), len(text.splitlines())))
    except (subprocess.SubprocessError, OSError, ValueError):
        pass
    _git_cache[key] = (out, sorted(timeline))
    return _git_cache[key]


def doc_candidates(d: Path, jsons):
    """Relative/absolute doc paths named by the artifacts or the campaign ledger."""
    paths = set()
    for j in jsons:
        for sa in j.get("source_artifacts") or []:
            if isinstance(sa, dict) and str(sa.get("path", "")).endswith(".md") and "/.dual-magi" not in str(sa["path"]) \
                    and "snapshot" not in str(sa["path"]):
                paths.add(sa["path"])
        for k in ("doc", "artifact", "doc_path"):
            if isinstance(j.get(k), str) and j[k].endswith(".md"):
                paths.add(j[k])
    for q in [d, d.parent]:
        for f in q.glob("CAMPAIGN.*.json"):
            try:
                led = json.loads(f.read_bytes())
                if any(str(c.get("launches", [{}])[0].get("state_dir", "")) == str(d)
                       for c in led.get("campaigns", []) if c.get("launches")):
                    paths.add(led["doc_path"])
            except (ValueError, KeyError, IndexError, AttributeError, TypeError):
                pass
    return paths


def resolve_texts(d: Path, jsons, wanted: set[str]):
    """Exact texts for reviewed shas, plus the commit timeline of the doc that matches most shas
    (used only for an approximate, flagged size when the reviewed revision was never committed)."""
    repo = repo_root(d)
    texts: dict[str, str] = {}
    for f in list(d.glob("*.md")) + list(d.glob("*.snapshot*")):
        b = f.read_bytes()
        texts.setdefault(sha256(b), b.decode("utf-8", "replace"))
    best = (0, [])
    for p in doc_candidates(d, jsons):
        ap = Path(p) if os.path.isabs(p) else (repo / p if repo else None)
        hits = set()
        if ap and ap.exists():
            b = ap.read_bytes()
            texts.setdefault(sha256(b), b.decode("utf-8", "replace"))
            hits.add(sha256(b))
        r2 = repo_root(ap.parent) if ap and ap.parent.exists() else repo
        if r2:
            try:
                rel = str(ap.resolve().relative_to(r2.resolve())) if ap else p
            except (ValueError, AttributeError):
                rel = p
            revs, timeline = git_revisions(r2, rel)
            texts.update({h: t for h, t in revs.items() if h not in texts})
            hits |= set(revs)
            score = len(hits & wanted)
            if score > best[0]:
                best = (score, timeline)
    return texts, best[1]


# ---------------------------------------------------------------- seam derivation

HEAD = re.compile(r"^#{1,6}\s*(?:§\s*)?(\d+(?:\.\d+)*)[.)]?\s")
LINE_REF = re.compile(r"(?:\blines?\s*|\bL)(\d{1,5})(?:\s*[-–~]\s*L?(\d{1,5}))?", re.I)
SEC_REF = re.compile(r"§\s*(\d+(?:\.\d+)*)")
CODE_REF = re.compile(r"[\w/.-]+\.(?:py|sh|ts|js|sql|toml|yaml|yml|json|rs|c|h|go)\b"
                      r"(?::\d+(?:\s*[-–]\s*\d+)?|\s+(?:lines?\s*|L)\d+(?:\s*[-–]\s*L?\d+)?)?(?:\s+and\s+\d+(?:\s*[-–]\s*\d+)?)?")


def changed_lines(prev: str, cur: str) -> set[int]:
    a, b = prev.splitlines(), cur.splitlines()
    out = set()
    for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("replace", "insert"):
            out.update(range(j1 + 1, j2 + 1))
        elif tag == "delete":
            out.add(j1 + 1)   # deletion seam sits at the join point
    return out


def section_spans(text: str) -> dict[str, tuple[int, int]]:
    lines = text.splitlines()
    heads = [(i + 1, m.group(1)) for i, ln in enumerate(lines) if (m := HEAD.match(ln))]
    spans = {}
    for idx, (ln, num) in enumerate(heads):
        end = len(lines)
        for ln2, num2 in heads[idx + 1:]:
            if not num2.startswith(num + "."):
                end = ln2 - 1
                break
        spans.setdefault(num, (ln, end))
    return spans


def derive_seam(location: str, changed: set[int], spans) -> bool | None:
    """True if the cited doc location overlaps text changed by the previous revision; None if unlocatable."""
    loc = CODE_REF.sub(" ", location or "")   # drop line refs that point into source files
    hits = []
    for m in LINE_REF.finditer(loc):
        lo = int(m.group(1))
        hi = int(m.group(2) or lo)
        if hi < lo or hi - lo > 400:
            continue
        hits.append(any(x in changed for x in range(lo - 2, hi + 3)))
    for m in SEC_REF.finditer(loc):
        sp = spans.get(m.group(1))
        if sp:
            hits.append(any(sp[0] <= x <= sp[1] for x in changed))
    if not hits:
        return None
    return any(hits)


# ---------------------------------------------------------------- extraction

def extract_campaign(d: Path, files, min_mtime):
    rounds = defaultdict(lambda: {"reviewers": 0, "findings": [], "verdicts": [], "shas": set(), "t": 0.0})
    jsons, json_mt = [], []
    for name, (n, suffix, b, mt) in files.items():
        try:
            j = json.loads(b)
        except ValueError:
            continue
        if not isinstance(j, dict):
            continue
        jsons.append(j)
        json_mt.append((j, mt))
        if NOT_REVIEW.search(suffix) or str(j.get("reviewer", "")).upper() == "SYNTHESIS":
            continue
        r = rounds[n]
        r["reviewers"] += 1
        r["t"] = max(r["t"], mt)
        r["verdicts"].append(str(j.get("verdict") or "").split()[0].upper() if j.get("verdict") else "")
        if j.get("artifact_sha"):
            r["shas"].add(j["artifact_sha"])
        r["kind"] = "xfamily" if re.search(r"xfamily|codex|contabo|grok|kimi|claude", suffix, re.I) else "fanout"
        for f in j.get("findings") if isinstance(j.get("findings"), list) else []:
            if isinstance(f, dict):
                r["findings"].append(f)
    if not rounds:
        return None
    wanted = {s for r in rounds.values() for s in r["shas"]}
    texts, timeline = resolve_texts(d, jsons, wanted) if wanted else ({}, [])

    out_rounds, prev_text, prev_sha = [], None, None
    for n in sorted(rounds):
        r = rounds[n]
        sha = sorted(r["shas"])[0] if r["shas"] else None
        text = texts.get(sha) if sha else None
        if text is not None and prev_text is not None and sha != prev_sha:
            changed, spans = changed_lines(prev_text, text), section_spans(text)
        else:
            changed = spans = None
        rec = Counter()
        seam_rows = []
        seen = set()
        for f in r["findings"]:
            # the same finding copied into two files of one round (e.g. round_N_xfamily.json and
            # round_N_codex.json) is one finding
            fkey = (str(f.get("finding_id") or f.get("id") or ""), str(f.get("title", "")).strip())
            if fkey != ("", "") and fkey in seen:
                rec["dup_within_round"] += 1
                continue
            seen.add(fkey)
            sev = norm_sev(f.get("severity") or f.get("sev"))
            flag = str(f.get("dup_flag")).strip().lower() if "dup_flag" in f else None
            is_new = is_new_flag(flag) if flag is not None else None
            if SELF_FAIL.search(f"{f.get('title', '')} {f.get('finding_id', '')}"):
                rec["self_fail"] += 1
                continue
            rec["all"] += 1
            rec["CRITICAL" if sev in ("CRITICAL", "REJECT") else sev] += 1
            if flag is None:
                rec["no_dup_flag"] += 1
                continue
            if not is_new:
                continue
            rec["new"] += 1
            if sev in BLOCK:
                rec["new_ch"] += 1
                if sev in ("CRITICAL", "REJECT"):
                    rec["new_c"] += 1
                # Schema seam tag. dup_flag is an enum (new|duplicate|regression|...), so an exact "new"
                # is the reviewer saying "not a regression"; free-text flags carry no tag.
                rel = f.get("relation_to_prior")
                if flag.startswith("regression") or str(rel) in SEAM_REL:
                    tag = True
                elif rel in ("new-root", "same-root") or flag == "new":
                    tag = False
                else:
                    tag = None
                prose = bool(SEAM_PROSE.search(" ".join(str(f.get(k, "")) for k in ("dup_flag", "rationale", "title"))))
                der = derive_seam(str(f.get("location", "")), changed, spans) if changed is not None else None
                seam_rows.append({"tag": tag, "prose": prose, "derived": der, "sev": sev,
                                  "id": f.get("finding_id") or f.get("id"), "title": str(f.get("title", ""))[:140]})
        out_rounds.append({
            "round": n, "kind": r.get("kind", "fanout"), "reviewers": r["reviewers"], "mtime": r["t"],
            "verdicts": r["verdicts"], "artifact_sha": sha,
            "doc_lines": len(text.splitlines()) if text is not None else None,
            "doc_lines_approx": next((ln for ct, ln in reversed(timeline) if ct <= r["t"] + 60), None),
            "counts": dict(rec), "new_ch_rows": seam_rows,
        })
        if text is not None:
            prev_text, prev_sha = text, sha
    artifact_ids = {j.get("artifact_id") for j in jsons if j.get("artifact_id")}
    return {
        "dir": str(d), "min_mtime": min_mtime, "artifact_ids": sorted(artifact_ids),
        "rounds": out_rounds, **classify(d, json_mt, out_rounds, artifact_ids),
    }


def classify(d: Path, json_mt, rounds, artifact_ids):
    """Outcome label. A plateau marker/declaration counts only if it covers the campaign's LAST
    reviewed revision: a campaign that kept reviewing after a marker (kimi-143 review of #393:
    PRS-LLM-dev 389, ISSUE_108 slice1-design) is labeled by what happened after it."""
    last_t = max(r["mtime"] for r in rounds)
    last_sha = next((r["artifact_sha"][:16] for r in reversed(rounds) if r["artifact_sha"]), None)
    stale = 0

    def current(marker_sha, mt):
        if marker_sha and last_sha:
            return marker_sha == last_sha
        return mt >= last_t - 60

    for q in [d, d.parent]:
        for f in q.glob("PLATEAU*"):
            parts = f.name.split(".")
            if parts[-1] == "md":
                continue
            mine = q == d or (len(parts) >= 2 and parts[1] in artifact_ids)
            if not mine:
                continue
            sha = parts[2] if len(parts) >= 3 else None
            if current(sha, f.stat().st_mtime):
                return {"outcome": "PLATEAU", "stale_plateau": stale}
            stale += 1
    for j, mt in json_mt:
        p = j.get("plateau")
        if p is True or (isinstance(p, dict) and p.get("declared") is True) or \
                (isinstance(p, str) and "CONFIRM" in p.upper() and "NOT" not in p.upper()):
            if current(None, mt):
                return {"outcome": "PLATEAU", "stale_plateau": stale}
            stale += 1
    weighted = sum(r["reviewers"] for r in rounds)
    last = rounds[-1]
    if last["kind"] == "xfamily" and last["counts"].get("CRITICAL", 0) + last["counts"].get("HIGH", 0) == 0 \
            and last["verdicts"] and all(v in PLATEAU_OK for v in last["verdicts"]):
        return {"outcome": "PLATEAU_INFERRED", "stale_plateau": stale}
    if last["round"] >= HARD_STOP_ROUND or weighted >= HARD_STOP_WEIGHTED:
        return {"outcome": "HARD_STOP", "stale_plateau": stale}
    age_days = (datetime.now(timezone.utc).timestamp() - last_t) / 86400
    return {"outcome": "ABANDONED" if age_days > 14 else "UNKNOWN", "stale_plateau": stale}


SIBLING = re.compile(r"^(.*?)(?:-r(\d+))?$")


def merge_siblings(dirs):
    """One campaign can span sibling dirs `name`, `name-r2`, ... (one revision per dir, e.g. the
    diary-reflection-import campaign in #143). Merge them in suffix order, renumbering rounds."""
    groups = defaultdict(list)
    for d, files, mt in dirs:
        m = SIBLING.match(d.name)
        groups[(d.parent, m.group(1))].append((int(m.group(2) or 1), d, files, mt))
    for (_parent, _base), members in groups.items():
        members.sort(key=lambda x: x[0])
        if len(members) == 1 or len({x[0] for x in members}) != len(members):
            for _, d, files, mt in members:
                yield d, files, mt, [d]
            continue
        merged, offset = {}, 0
        for _, d, files, _mt in members:
            for name, (n, suffix, b, fmt) in files.items():
                merged[f"{d.name}/{name}"] = (n + offset, suffix, b, fmt)
            offset += max(v[0] for v in files.values())
        yield members[-1][1], merged, min(x[3] for x in members), [x[1] for x in members]


def cmd_extract(args):
    dirs, dropped = dedupe(state_dirs())
    camps = []
    for d, files, mt, members in merge_siblings(dirs):
        c = extract_campaign(d, files, mt)
        if c:
            c["member_dirs"] = [str(x) for x in members]
            camps.append(c)
        print(f"{len(camps)} {d}", file=sys.stderr)
    # Round records that exist only as markdown prose are outside this JSON parser; count them.
    md_dirs = md_only = 0
    for dp, dn, fn in os.walk(ROOT):
        dn[:] = [x for x in dn if not SKIP_DIR.search(x)]
        if not any(".dual-magi" in q or ".ultramagi" in q for q in Path(dp).parts):
            continue
        if any(re.match(r"round_.*\.md$", f) for f in fn):
            md_dirs += 1
            md_only += not any(ROUND_FILE.match(f) for f in fn)
    Path(args.out).write_text(json.dumps({"dropped_duplicates": dropped, "md_round_dirs": md_dirs,
                                          "md_only_dirs": md_only, "campaigns": camps}, indent=1))


# ---------------------------------------------------------------- analysis

def size(r):
    """Exact reviewed-revision size when recovered, else the flagged commit-time approximation."""
    return r["doc_lines"] if r.get("doc_lines") is not None else r.get("doc_lines_approx")


def to_units(c, unit):
    """unit='round': artifact rounds as recorded. unit='cycle': one full round = a fan-out round plus
    the single-reviewer (cross-family) round after it, so 3+1 launches do not read as a sawtooth."""
    units = []
    for r in c["rounds"]:
        single = r["reviewers"] < 2
        if unit == "round" or not units or not single or units[-1]["has_single"]:
            units.append({"round": r["round"], "reviewers": 0, "counts": Counter(), "new_ch_rows": [],
                          "size": None, "has_single": False})
        u = units[-1]
        u["reviewers"] += r["reviewers"]
        u["counts"].update(r["counts"])
        u["new_ch_rows"] = u["new_ch_rows"] + r["new_ch_rows"]
        u["has_single"] = u["has_single"] or single
        if size(r) is not None:
            u["size"] = size(r)
    return units


def nch(u):
    return u["counts"].get("new_ch", 0)


def share(us, pred, denom):
    rows = [x for u in us for x in u["new_ch_rows"] if denom(x)]
    return (sum(pred(x) for x in rows) / len(rows)) if rows else None


def slope(ys):
    n = len(ys)
    mx, my = (n - 1) / 2, sum(ys) / n
    den = sum((i - mx) ** 2 for i in range(n))
    return sum((i - mx) * (y - my) for i, y in enumerate(ys)) / den


SIGNALS = {
    # name: fn(units prefix) -> float | None (None = not computable from the artifacts)
    "new_ch": lambda us: nch(us[-1]),
    "win2": lambda us: nch(us[-1]) + nch(us[-2]) if len(us) >= 2 else None,
    "ratio_last2_first2": lambda us: (nch(us[-1]) + nch(us[-2])) / max(1, nch(us[0]) + nch(us[1])) if len(us) >= 4 else None,
    "slope3": lambda us: slope([nch(u) for u in us[-3:]]) if len(us) >= 3 else None,
    "seam_tag_share": lambda us: share(us[-2:], lambda x: x["tag"], lambda x: x["tag"] is not None),
    "seam_any_share": lambda us: share(us[-2:], lambda x: bool(x["tag"]) or x["prose"], lambda x: True),
    "growth": lambda us: (lambda s: s[-1] / s[0] if len(s) >= 2 and s[0] else None)([u["size"] for u in us if u["size"]]),
}


def _ge(sig, th):
    return lambda us: None if (v := SIGNALS[sig](us)) is None else v >= th


RULES = {
    "nondecay3": (lambda us: None if len(us) < 3 else nch(us[-1]) >= nch(us[-2]) >= nch(us[-3]) and nch(us[-1]) > 0),
    "still_ch_2": (lambda us: None if len(us) < 2 else nch(us[-1]) >= 1 and nch(us[-2]) >= 1),
    "win2>=3": _ge("win2", 3),
    "new_ch>=3": _ge("new_ch", 3),
    "new_ch>=4": _ge("new_ch", 4),
    "ratio>=0.5": _ge("ratio_last2_first2", 0.5),
    "ratio>=1.0": _ge("ratio_last2_first2", 1.0),
    "slope3>=0": (lambda us: None if len(us) < 3 else slope([nch(u) for u in us[-3:]]) >= 0 and nch(us[-1]) > 0),
    "seam_tag>=0.5": _ge("seam_tag_share", 0.5),
    "seam_any>=0.5": _ge("seam_any_share", 0.5),
    "growth>=1.5": _ge("growth", 1.5),
    "still_ch_2&ratio>=0.5": (lambda us: None if (a := RULES["still_ch_2"](us)) is None or (b := RULES["ratio>=0.5"](us)) is None
                              else a and b),
}


def first_fire(units, rule, k_min):
    """1-based unit index after which the rule stops the campaign; 'na' if never computable; None if it never fires.
    A rule is never applied after the terminal unit: there is nothing left to save."""
    computable = False
    for i in range(k_min - 1, len(units) - 1):
        v = RULES[rule](units[: i + 1])
        if v is None:
            continue
        computable = True
        if v:
            return i + 1
    return None if computable else "na"


def covered(c):
    allf = sum(r["counts"].get("all", 0) for r in c["rounds"])
    return allf > 0 and sum(r["counts"].get("no_dup_flag", 0) for r in c["rounds"]) / allf <= 0.2


def evaluate(camps, rule, k_min, unit):
    e = Counter()
    missed = []
    for c in camps:
        us = to_units(c, unit)
        pos = c["outcome"] == "HARD_STOP"
        k = first_fire(us, rule, k_min)
        if k == "na":
            e["not_evaluable"] += 1
            continue
        if k is None:
            e["tn" if not pos else "fn"] += 1
            continue
        e["tp" if pos else "fp"] += 1
        after = us[k:]
        e["saved" if pos else "cut"] += sum(u["reviewers"] for u in after)
        for u in after:
            for x in u["new_ch_rows"]:
                if x["sev"] in ("CRITICAL", "REJECT"):
                    e["missed_hs" if pos else "missed_pl"] += 1
                    missed.append((c["dir"].replace(str(ROOT) + "/", ""), c["outcome"], u["round"], x["id"], x["title"]))
    tp, fp, fn = e["tp"], e["fp"], e["fn"]
    e["precision"] = tp / (tp + fp) if tp + fp else float("nan")
    e["recall"] = tp / (tp + fn) if tp + fn else float("nan")
    return e, missed


def auc(pos, neg):
    if not pos or not neg:
        return float("nan")
    s = sum((p > q) + 0.5 * (p == q) for p in pos for q in neg)
    return s / (len(pos) * len(neg))


def last_new_ch_round(c):
    hit = [r["round"] for r in c["rounds"] if r["counts"].get("new_ch", 0)]
    return max(hit) if hit else None


def positive_control(camps, label, min_rounds=3):
    multi = [c for c in camps if len(c["rounds"]) >= min_rounds]
    lasts = [x for c in multi if (x := last_new_ch_round(c))]
    r8 = [c for c in multi if any(r["round"] == 8 for r in c["rounds"])]
    r8_new = [c for c in r8 if any(r["round"] == 8 and r["counts"].get("new_ch", 0) for r in c["rounds"])]
    dist = Counter(lasts)
    print(f"\n### Positive control: {label}\n")
    print(f"campaigns={len(camps)} with>={min_rounds} rounds={len(multi)} with-any-new-C/H={len(lasts)}")
    print(f"last-new-C/H artifact round distribution: {' '.join(f'R{k}:{v}' for k, v in sorted(dist.items()))}")
    print(f"median = R{statistics.median(lasts) if lasts else 'n/a'}; reached R8 = {len(r8)}, "
          f"new C/H at R8 = {len(r8_new)}")


def synthetic(counts, outcome="HARD_STOP", seam=None):
    """One fan-out round per entry (a cycle of its own); seam = per-round share of seam-tagged rows."""
    rs = []
    for i, n in enumerate(counts, 1):
        s = seam[i - 1] if seam else 0
        rows = [{"tag": j < round(s * n), "prose": False, "derived": None, "sev": "HIGH", "id": f"S{i}-{j}", "title": ""}
                for j in range(n)]
        rs.append({"round": i, "kind": "fanout", "reviewers": 3, "verdicts": ["REVISE"], "artifact_sha": None,
                   "doc_lines": None, "counts": {"new_ch": n, "new": n, "all": n}, "new_ch_rows": rows})
    return {"dir": "synthetic", "rounds": rs, "outcome": outcome}


def predict(c, rule, k_min):
    """Held-out prediction: True = 'will not converge'. A rule that cannot be computed predicts converge."""
    return isinstance(first_fire(to_units(c, "cycle"), rule, k_min), int)


def score(camps, rule, k_min):
    e = Counter()
    for c in camps:
        pos, fire = c["outcome"] == "HARD_STOP", predict(c, rule, k_min)
        e[("tp" if pos else "fp") if fire else ("fn" if pos else "tn")] += 1
    p = e["tp"] / (e["tp"] + e["fp"]) if e["tp"] + e["fp"] else 0.0
    r = e["tp"] / (e["tp"] + e["fn"]) if e["tp"] + e["fn"] else 0.0
    e["f1"] = 2 * p * r / (p + r) if p + r else 0.0
    e["precision"], e["recall"] = p, r
    return e


CANDIDATES = [(rule, k) for rule in RULES for k in (2, 3, 4)]


def select_rule(train):
    """Pick the candidate with the best F1 on train; ties -> higher precision, then fewer firings."""
    def key(rk):
        e = score(train, *rk)
        return (e["f1"], e["precision"], -(e["tp"] + e["fp"]))
    return max(CANDIDATES, key=key)


def held_out(labeled):
    print("\n## Held-out validation (rule chosen on training campaigns, scored on unseen ones)\n")
    print("Selection: best F1 over every rule x k_min in {2,3,4} cycles; a rule that cannot be computed "
          "for a campaign predicts 'converges'.\n")
    e, picks = Counter(), Counter()
    for i, c in enumerate(labeled):
        rk = select_rule(labeled[:i] + labeled[i + 1:])
        picks[f"{rk[0]}@{rk[1]}"] += 1
        pos, fire = c["outcome"] == "HARD_STOP", predict(c, *rk)
        e[("tp" if pos else "fp") if fire else ("fn" if pos else "tn")] += 1
    p = e["tp"] / max(1, e["tp"] + e["fp"])
    r = e["tp"] / max(1, e["tp"] + e["fn"])
    print(f"- leave-one-out (n={len(labeled)}): TP={e['tp']} FP={e['fp']} FN={e['fn']} TN={e['tn']} "
          f"precision={p:.2f} recall={r:.2f}; rules selected: "
          + ", ".join(f"{k} x{v}" for k, v in picks.most_common()))
    order = sorted(labeled, key=lambda c: c["min_mtime"])
    half = len(order) // 2
    for name, train, test in (("earlier half -> later half", order[:half], order[half:]),
                              ("later half -> earlier half", order[half:], order[:half])):
        rk = select_rule(train)
        tr, te = score(train, *rk), score(test, *rk)
        print(f"- time split, {name}: selected {rk[0]}@{rk[1]} (train F1 {tr['f1']:.2f}); "
              f"test n={len(test)} HS={sum(c['outcome'] == 'HARD_STOP' for c in test)}: TP={te['tp']} FP={te['fp']} "
              f"FN={te['fn']} TN={te['tn']} precision={te['precision']:.2f} recall={te['recall']:.2f}")
    print("\nIn-sample score of fixed candidates with the same 'not computable -> converges' convention:\n")
    print("| rule@k | TP | FP | FN | TN | precision | recall | F1 |\n|---|---:|---:|---:|---:|---:|---:|---:|")
    for rk in (("ratio>=1.0", 2), ("ratio>=0.5", 2), ("new_ch>=3", 2), ("new_ch>=4", 3), ("nondecay3", 2),
               ("still_ch_2&ratio>=0.5", 2), ("seam_tag>=0.5", 2)):
        x = score(labeled, *rk)
        print(f"| {rk[0]}@{rk[1]} | {x['tp']} | {x['fp']} | {x['fn']} | {x['tn']} | {x['precision']:.2f} | "
              f"{x['recall']:.2f} | {x['f1']:.2f} |")



def fmt(x):
    return "n/a" if x is None or (isinstance(x, float) and x != x) else (f"{x:.2f}" if isinstance(x, float) else str(x))


def cmd_analyze(args):
    data = json.loads(Path(args.data).read_text())
    camps = data["campaigns"]
    rel = lambda c: c["dir"].replace(str(ROOT) + "/", "")
    print(f"# stop-signal tables (generated by stop_signals.py)\n\nstate-dir campaigns kept={len(camps)}, "
          f"content-duplicate dirs dropped={data['dropped_duplicates']}, "
          f"sibling -rN dirs merged into {sum(len(c.get('member_dirs', [])) > 1 for c in camps)} campaigns\n")
    oc = Counter(c["outcome"] for c in camps)
    print("## Outcomes\n\n| outcome | all | >=2 rounds | >=2 rounds and dup_flag-covered |\n|---|---:|---:|---:|")
    for k in sorted(oc):
        g = [c for c in camps if c["outcome"] == k]
        print(f"| {k} | {len(g)} | {sum(len(c['rounds']) >= 2 for c in g)} | "
              f"{sum(len(c['rounds']) >= 2 and covered(c) for c in g)} |")

    allf = sum(r["counts"].get("all", 0) for c in camps for r in c["rounds"])
    nod = sum(r["counts"].get("no_dup_flag", 0) for c in camps for r in c["rounds"])
    rows = [x for c in camps for r in c["rounds"] for x in r["new_ch_rows"]]
    rr = [r for c in camps for r in c["rounds"]]
    print("\n## Coverage\n")
    print(f"- findings: {allf}; without dup_flag (never counted as new): {nod} ({nod / max(1, allf):.1%}); "
          f"campaigns failing the 80% dup_flag coverage bar: {sum(not covered(c) for c in camps)}")
    print(f"- campaigns with a stale plateau marker/declaration (review continued after it; labeled by what followed): "
          f"{sum(1 for c in camps if c.get('stale_plateau'))}: "
          + ", ".join(f"{rel(c)} -> {c['outcome']}" for c in camps if c.get("stale_plateau") and len(c["rounds"]) >= 2))
    print(f"- identical findings repeated in two files of one round, counted once: "
          f"{sum(r['counts'].get('dup_within_round', 0) for c in camps for r in c['rounds'])}")
    print(f"- reviewer self-failure entries excluded from findings: "
          f"{sum(r['counts'].get('self_fail', 0) for c in camps for r in c['rounds'])}")
    print(f"- new C/H findings: {len(rows)}; schema seam tag (relation_to_prior or dup_flag=regression) present: "
          f"{sum(x['tag'] is not None for x in rows)}; prose seam phrase matched: {sum(x['prose'] for x in rows)}; "
          f"seam derivable from an exact revision diff: {sum(x['derived'] is not None for x in rows)}")
    print(f"- rounds: {len(rr)}; with artifact_sha: {sum(r['artifact_sha'] is not None for r in rr)}; "
          f"exact reviewed revision recovered: {sum(r['doc_lines'] is not None for r in rr)}; "
          f"approximate size from commit timeline: {sum(r['doc_lines'] is None and r.get('doc_lines_approx') is not None for r in rr)}")

    print(f"- state dirs holding round_*.md prose records (not parsed): {data.get('md_round_dirs')}, "
          f"of which with no round JSON at all: {data.get('md_only_dirs')} (duplicates across clones not removed)")
    both = [x for x in rows if x["tag"] is not None and x["derived"] is not None]
    cm = Counter((x["tag"], x["derived"]) for x in both)
    print(f"- exact-diff seam vs schema tag: n={len(both)} (TT={cm[(True, True)]} TF={cm[(True, False)]} "
          f"FT={cm[(False, True)]} FF={cm[(False, False)]})")
    pt = [x for x in rows if x["tag"] is not None]
    cp = Counter((x["tag"], x["prose"]) for x in pt)
    print(f"- prose phrase vs schema tag (rows with a tag): n={len(pt)} tag&prose={cp[(True, True)]} "
          f"tag&!prose={cp[(True, False)]} !tag&prose={cp[(False, True)]} !tag&!prose={cp[(False, False)]}")

    labeled = [c for c in camps if c["outcome"] in ("HARD_STOP", "PLATEAU", "PLATEAU_INFERRED")
               and len(c["rounds"]) >= 2 and covered(c)]
    print("\n## Per-campaign trajectories (labeled population, cycles = fan-out + following cross-family round)\n")
    print("| campaign | outcome | new C/H per cycle | schema seam share per cycle | any-seam share per cycle | size per cycle |")
    print("|---|---|---|---|---|---|")
    for c in sorted(labeled, key=lambda c: (c["outcome"], rel(c))):
        us = to_units(c, "cycle")
        print(f"| {rel(c)} | {c['outcome']} | {' '.join(str(nch(u)) for u in us)} | "
              f"{' '.join(fmt(share([u], lambda x: x['tag'], lambda x: x['tag'] is not None)) for u in us)} | "
              f"{' '.join(fmt(share([u], lambda x: bool(x['tag']) or x['prose'], lambda x: True)) for u in us)} | "
              f"{' '.join(fmt(u['size']) for u in us)} |")

    print("\n## Separation by cycle: campaigns still running after cycle k (HARD_STOP vs converged)\n")
    print("AUC = P(signal of a HARD_STOP campaign > signal of a converged one); 0.5 = no separation.\n")
    print("| signal | k | n HS | n conv | median HS | median conv | AUC |\n|---|---:|---:|---:|---:|---:|---:|")
    for sig in SIGNALS:
        for k in range(1, 6):
            hs, cv = [], []
            for c in labeled:
                us = to_units(c, "cycle")
                if len(us) <= k:
                    continue
                v = SIGNALS[sig](us[:k])
                if v is not None:
                    (hs if c["outcome"] == "HARD_STOP" else cv).append(v)
            if hs or cv:
                print(f"| {sig} | {k} | {len(hs)} | {len(cv)} | {fmt(statistics.median(hs)) if hs else 'n/a'} | "
                      f"{fmt(statistics.median(cv)) if cv else 'n/a'} | {fmt(auc(hs, cv))} |")

    for unit in ("cycle", "round"):
        print(f"\n## Rule sweep by {unit} (n={len(labeled)}, HARD_STOP={sum(c['outcome'] == 'HARD_STOP' for c in labeled)})\n")
        print("saved = launches after the stop in HARD_STOP campaigns; cut = launches after a wrong stop in a converged "
              "campaign; missed C = new CRITICALs found after the stop point.\n")
        print("| rule | k_min | TP | FP | FN | TN | not evaluable | precision | recall | saved | cut | missed C (HS) | missed C (conv) |")
        print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for rule in RULES:
            for k in ((2, 3, 4) if unit == "cycle" else (3, 4, 5, 6)):
                e, _ = evaluate(labeled, rule, k, unit)
                print(f"| {rule} | {k} | {e['tp']} | {e['fp']} | {e['fn']} | {e['tn']} | {e['not_evaluable']} | "
                      f"{fmt(e['precision'])} | {fmt(e['recall'])} | {e['saved']} | {e['cut']} | {e['missed_hs']} | {e['missed_pl']} |")

    strict = [c for c in labeled if c["outcome"] != "PLATEAU_INFERRED"]
    print(f"\n## Sensitivity: cycle sweep, marker/declared PLATEAU only (n={len(strict)})\n")
    print("| rule | k_min | TP | FP | FN | TN | precision | recall | saved | cut |\n|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for rule in RULES:
        for k in (2, 3):
            e, _ = evaluate(strict, rule, k, "cycle")
            print(f"| {rule} | {k} | {e['tp']} | {e['fp']} | {e['fn']} | {e['tn']} | {fmt(e['precision'])} | "
                  f"{fmt(e['recall'])} | {e['saved']} | {e['cut']} |")

    for spec in args.rule or []:
        rule, k = spec.split("@")
        e, missed = evaluate(labeled, rule, int(k), "cycle")
        print(f"\n## Missed CRITICALs after the stop: {rule}, k_min={k} cycles\n")
        fired = defaultdict(list)
        for c in labeled:
            kk = first_fire(to_units(c, "cycle"), rule, int(k))
            if isinstance(kk, int):
                fired[c["outcome"]].append(f"{rel(c)} @cycle {kk}/{len(to_units(c, 'cycle'))}")
        for o, xs in sorted(fired.items()):
            print(f"- fired on {o}: " + "; ".join(xs))
        byc = defaultdict(list)
        for name, o, rnd, fid, title in missed:
            byc[(name, o)].append(f"R{rnd} {fid}: {title}")
        for (name, o), xs in sorted(byc.items()):
            print(f"- **{name}** ({o}, {len(xs)})")
            for x in xs:
                print(f"  - {x}")

    held_out(labeled)

    print("\n## Controls (cycle units, k_min=2)\n")
    flat = synthetic([5] * 8)
    flat_seam = synthetic([5] * 8, seam=[0, 0.2, 0.4, 0.6, 0.8, 0.8, 0.8, 0.8])
    decay = synthetic([8, 5, 3, 2, 1, 0, 0, 0], outcome="PLATEAU")
    print("| rule | flat 5x8 | flat 5x8 + rising seam | decay 8,5,3,2,1,0.. | shuffled HARD_STOP fire rate | shuffled converged fire rate | unshuffled HARD_STOP / converged |")
    print("|---|---|---|---|---|---|---|")
    rng = random.Random(143)
    hs = [c for c in labeled if c["outcome"] == "HARD_STOP"]
    cv = [c for c in labeled if c["outcome"] != "HARD_STOP"]

    def fire_rate(group, shuffle):
        n = hit = 0
        for c in group:
            for _ in range(20 if shuffle else 1):
                us = to_units(c, "cycle")
                if shuffle:
                    payload = [(u["counts"], u["new_ch_rows"]) for u in us]
                    rng.shuffle(payload)
                    us = [dict(u, counts=p[0], new_ch_rows=p[1]) for u, p in zip(us, payload)]
                k = first_fire(us, rule, 2)
                if k == "na":
                    continue
                n += 1
                hit += k is not None
        return hit / n if n else None

    for rule in RULES:
        ff = [first_fire(to_units(x, "cycle"), rule, 2) for x in (flat, flat_seam, decay)]
        print(f"| {rule} | " + " | ".join("never" if f is None else ("n/a" if f == "na" else f"cycle {f}") for f in ff) +
              f" | {fmt(fire_rate(hs, True))} | {fmt(fire_rate(cv, True))} | {fmt(fire_rate(hs, False))} / {fmt(fire_rate(cv, False))} |")

    july = [c for c in camps if c["min_mtime"] <= JULY_CUTOFF]
    positive_control(july, "July subset (min mtime across copies <= 2026-07-27)")
    positive_control(july, "July subset, >=2 rounds (looser 'multi-round')", 2)
    positive_control(camps, "all campaigns")


def cmd_selftest(_):
    assert changed_lines("a\nb\nc\n", "a\nB\nc\nd\n") == {2, 4}
    spans = section_spans("# 1. A\nx\n## 1.1 B\ny\n# 2. C\nz\n")
    assert spans["1"] == (1, 4) and spans["1.1"] == (3, 4) and spans["2"] == (5, 6), spans
    assert derive_seam("§2 line 6", {6}, spans) is True
    assert derive_seam("lines 1-2", {6}, spans) is False
    assert derive_seam("src/server.py:47-53 and 1-9; lines 47-53", {50}, spans) is True
    assert derive_seam("src/server.py lines 50", {50}, spans) is None   # only a source-file ref
    assert derive_seam("no ref here", {1}, spans) is None
    flat, decay = synthetic([5] * 8), synthetic([8, 5, 3, 2, 1, 0, 0, 0], outcome="PLATEAU")
    fu, du = to_units(flat, "cycle"), to_units(decay, "cycle")
    assert len(fu) == 8 and nch(fu[0]) == 5
    for rule in ("nondecay3", "still_ch_2", "ratio>=0.5", "slope3>=0"):
        assert first_fire(fu, rule, 2) not in (None, "na"), rule          # flat arrival must stop
    for rule in ("nondecay3", "ratio>=0.5", "slope3>=0"):                 # trend rules: decay must not stop
        assert first_fire(du, rule, 2) is None, rule
    assert first_fire(du, "still_ch_2", 2) == 2   # level rule: stops any campaign still producing (known cost)
    assert first_fire(fu, "seam_tag>=0.5", 2) == "na" or first_fire(fu, "seam_tag>=0.5", 2) is None
    # fan-out + cross-family rounds fold into one cycle; consecutive cross-family rounds do not
    c = {"rounds": [dict(flat["rounds"][0]), dict(flat["rounds"][1], reviewers=1), dict(flat["rounds"][2], reviewers=1)]}
    assert [u["round"] for u in to_units(c, "cycle")] == [1, 3]
    e, _ = evaluate([flat, decay], "still_ch_2", 2, "cycle")
    assert (e["tp"], e["fp"], e["tn"]) == (1, 1, 0), e
    pool = [synthetic([5] * 6), synthetic([6] * 6), synthetic([8, 4, 2, 1, 0, 0], outcome="PLATEAU"),
            synthetic([7, 3, 1, 0, 0, 0], outcome="PLATEAU")]
    rk = select_rule(pool)
    assert score(pool, *rk)["f1"] == 1.0, rk
    print("selftest ok")


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("extract")
    a.add_argument("--out", required=True)
    b = sp.add_parser("analyze")
    b.add_argument("data")
    b.add_argument("--rule", action="append", help="rule@k_min (cycles) to list missed CRITICALs for; repeatable")
    sp.add_parser("selftest")
    args = ap.parse_args()
    {"extract": cmd_extract, "analyze": cmd_analyze, "selftest": cmd_selftest}[args.cmd](args)


if __name__ == "__main__":
    main()
