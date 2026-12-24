#!/usr/bin/env python3
"""Codex PostToolUse hook: auto-tag and release after a main-branch push.

This hook is intentionally narrow:
- off unless opted in: HARNESS_VERSIONING_AUTORUN=1, or the marker file
  ~/.config/harness/enable/versioning_autorun (the variable at 0 wins)
- only reacts to Bash tool calls whose command looks like `git push`
- only runs on the `main` ref
- skips docs-only pushes
- auto-tags and optionally creates a GitHub Release

The manual `plugins/harness-rails/skills/versioning/SKILL.md` flow remains
available for explicit, confirm-gated use. This hook is the Codex automation
layer requested for the repo's push path.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import shutil
from dataclasses import dataclass
from pathlib import Path


DRYRUN_ENV = "HARNESS_VERSIONING_DRYRUN"


@dataclass
class Commit:
    sha: str
    subject: str
    body: str


def run(cmd: list[str], cwd: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, check=check, text=True, capture_output=True)


def repo_root() -> str | None:
    try:
        out = run(["git", "rev-parse", "--show-toplevel"], check=True)
    except subprocess.CalledProcessError:
        return None
    return out.stdout.strip() or None


def current_branch(root: str) -> str:
    try:
        out = run(["git", "branch", "--show-current"], cwd=root)
    except subprocess.CalledProcessError:
        return ""
    return out.stdout.strip()


def parse_cmd(payload: dict) -> str:
    tool_input = payload.get("tool_input") or payload.get("toolInput") or {}
    return str(tool_input.get("command") or "")


def tool_output(payload: dict) -> str:
    """The Bash tool's output, across the Codex/Claude/Kimi payload shapes."""
    parts: list[str] = []
    for key in ("tool_response", "toolResponse", "tool_output", "toolOutput"):
        value = payload.get(key)
        if isinstance(value, dict):
            parts += [str(value.get(k)) for k in ("stdout", "stderr", "output", "content") if value.get(k)]
        elif isinstance(value, str):
            parts.append(value)
    return "\n".join(parts)


# git push names the destination ("To <url>") and reports each ref it changed,
# human-readable: " * [new branch]  main -> main", "   1a2b3c4..5d6e7f8  main -> main"
# ("+ a...b" when forced), or with --porcelain: "*\tmain:refs/heads/main\t[new branch]",
# " \trefs/heads/main:refs/heads/main\ta..b". "[up to date]", "[rejected]" and
# "!" lines change nothing.
PUSH_TO = re.compile(r"^To (.+?)\s*$", re.MULTILINE)  # a local path may contain spaces
# A new ref's summary ("[new branch]") may be translated; its "*" flag is not,
# and only a successful new ref carries it ("!" is rejected, "=" up to date).
PUSH_UPDATE = re.compile(
    r"^\s*(?:\*\s*\[[^\]\n]+\]|[ +]?\s*[0-9a-f]{4,}\.\.\.?(?P<new>[0-9a-f]{4,}))"
    r"\s+(?P<src>\S+)\s+->\s+(?:refs/heads/)?(?P<dst>\S+)\s*(?:\([^)\n]*\))?\s*$",  # "(forced update)", maybe translated
    re.MULTILINE,
)
PORCELAIN_UPDATE = re.compile(
    r"^[ +*]\t(?P<src>[^:\t]+):refs/heads/(?P<dst>[^\t]+)\t"
    r"(?:\[new branch\]|[0-9a-f]{4,}\.\.\.?(?P<new>[0-9a-f]{4,}))",
    re.MULTILINE,
)


SCP_LIKE = re.compile(r"^(?:[^/@:]*@)?(?P<host>[^/:]+):(?P<path>.*)$")


def _anonymized(url: str) -> str:
    """git prints push URLs without userinfo; compare them the same way.

    Covers both URL forms (scheme://user@host/path) and scp-like ones
    (user@host:path, printed as host:path).
    """
    url = url.rstrip("/")
    if "://" in url:
        return re.sub(r"^([a-z][a-z0-9+.-]*://)[^/@]*@", r"\1", url)
    if not url.startswith("/"):
        scp = SCP_LIKE.match(url)
        if scp:
            return f"{scp.group('host')}:{scp.group('path')}"
    return url


# SSH-only endpoints and the host gh must be given for them.
GH_API_HOST = {"ssh.github.com": "github.com"}


def ssh_hostname(alias: str) -> str:
    """The host an SSH alias connects to (`Host github-work` -> github.com)."""
    try:
        out = subprocess.run(["ssh", "-G", "--", alias], text=True, capture_output=True,
                             timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return alias
    for line in out.splitlines():
        key, _, value = line.partition(" ")
        if key == "hostname" and value.strip():
            return value.strip()
    return alias


def gh_repo(push_url: str, resolve=ssh_hostname) -> str | None:
    """HOST/OWNER/REPO for `gh --repo`, from the URL the push went to, or None.

    An SSH host may be an alias from ~/.ssh/config; gh needs the real host.
    """
    url = push_url.strip().rstrip("/")
    m = re.match(r"^(?P<scheme>https?|ssh|git\+ssh|ssh\+git|git)://(?:[^/@]*@)?(?P<host>[^/:]+)(?::\d+)?/(?P<path>.+)$", url)
    ssh = bool(m) and m.group("scheme") in ("ssh", "git+ssh", "ssh+git")
    if not m and "://" not in url and not url.startswith("/"):
        m = SCP_LIKE.match(url)
        ssh = bool(m)
    if not m:
        return None
    parts = re.sub(r"\.git$", "", m.group("path").strip("/")).split("/")
    if len(parts) != 2 or not all(re.fullmatch(r"[A-Za-z0-9_.-]+", x) for x in parts):
        return None
    host = (resolve(m.group("host")) if ssh else m.group("host")).lower()
    return f"{GH_API_HOST.get(host, host)}/{parts[0]}/{parts[1]}"


def pushed_update(output: str, ref: str, push_url: str) -> tuple[str, str] | None:
    """(source ref, new short SHA or "") for the update of <ref> at push_url, if any."""
    destinations = PUSH_TO.findall(output)
    if [_anonymized(d) for d in destinations] != [_anonymized(push_url)]:
        return None  # pushed somewhere else, or to several remotes
    for regex in (PUSH_UPDATE, PORCELAIN_UPDATE):
        for match in regex.finditer(output):
            if match.group("dst") == ref:
                return match.group("src"), match.group("new") or ""
    return None


def enabled() -> bool:
    """Opt-in (#768/#773): VAR=1 on, VAR=0 off; otherwise on only if the marker file exists."""
    flag = os.environ.get("HARNESS_VERSIONING_AUTORUN")
    if flag in ("0", "1"):
        return flag == "1"
    marker = os.path.join(os.path.expanduser("~"), ".config", "harness", "enable", "versioning_autorun")
    return os.path.isfile(marker) and os.access(marker, os.R_OK)


def is_dry_run(cmd: str) -> bool:
    return bool(re.search(r"\bgit\s+push\b[^;&|]*\s(?:--dry-run|-n)(?=\s|$)", cmd))


def should_trigger(cmd: str, branch: str) -> bool:
    if not re.search(r"(^|[;&|]\s*|\s)git\s+push(\s|$)", cmd):
        return False
    if "--tags" in cmd or "refs/tags/" in cmd:
        return False
    # Trigger when the current branch is main, or the command explicitly
    # mentions main/HEAD:main as the pushed ref.
    if branch == "main":
        return True
    return bool(re.search(r"(\bmain\b|HEAD:main|refs/heads/main)", cmd))


def semver_parts(tag: str) -> tuple[int, int, int] | None:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag.strip())
    if not m:
        return None
    return tuple(int(x) for x in m.groups())  # type: ignore[return-value]


def next_version(current: str, bump: str) -> str:
    major, minor, patch = semver_parts(current) or (0, 0, 0)
    if bump == "major":
        return f"v{major + 1}.0.0"
    if bump == "minor":
        return f"v{major}.{minor + 1}.0"
    return f"v{major}.{minor}.{patch + 1}"


def commits_since(root: str, base: str, ref: str = "main") -> list[Commit]:
    fmt = "%H%x00%s%x00%b%x00"
    out = run(["git", "log", f"{base}..{ref}", f"--format={fmt}"], cwd=root)
    raw = out.stdout.strip("\n")
    if not raw:
        return []
    parts = raw.split("\x00")
    commits: list[Commit] = []
    for i in range(0, len(parts) - 1, 3):
        sha, subject, body = parts[i : i + 3]
        if sha:
            commits.append(Commit(sha=sha, subject=subject.strip(), body=body.strip()))
    return commits


def classify(commits: list[Commit]) -> tuple[str | None, bool]:
    """Return (bump, docs_only). bump is major/minor/patch or None."""
    bump = None
    docs_only = True
    for c in commits:
        text = f"{c.subject}\n{c.body}"
        subject = c.subject.lower()
        if re.search(r"(^|\n)BREAKING CHANGE:", text) or re.search(r"^[a-z]+(!):", subject):
            return "major", False
        if subject.startswith("feat"):
            bump = "minor" if bump != "major" else bump
            docs_only = False
            continue
        if subject.startswith(("fix", "refactor", "perf", "chore")):
            bump = bump or "patch"
            docs_only = False
            continue
        if subject.startswith("docs"):
            continue
        if c.subject:
            docs_only = False
            bump = bump or "patch"
    return bump, docs_only


def release_notes(tag: str, commits: list[Commit], next_tag: str) -> str:
    lines = [
        f"{next_tag} — automated release",
        "",
        f"Generated after push on top of {tag}.",
        "",
        "Commits since the last tag:",
    ]
    for c in commits:
        lines.append(f"- {c.subject} ({c.sha[:7]})")
    return "\n".join(lines) + "\n"


def codex_session() -> bool:
    """Only Codex runs this hook.

    hooks.json is shared with Claude Code, which must not tag and release on
    push. Mirror codex_hippocampus_session_start.sh: trust an explicit chassis,
    else treat PLUGIN_ROOT (set by the Codex plugin host, never by Claude or
    the harness-hook dispatcher) as the Codex signal.
    """
    if os.environ.get("ANTIGRAVITY_CONVERSATION_ID"):
        return False  # agy sets PLUGIN_ROOT too
    chassis = os.environ.get("HARNESS_CHASSIS", "")
    if chassis:
        return chassis == "codex"
    return bool(os.environ.get("PLUGIN_ROOT"))


def main() -> int:
    if not enabled():
        return 0
    if not codex_session():
        return 0
    payload = json.loads(sys.stdin.read() or "{}")
    cmd = parse_cmd(payload)
    root = repo_root()
    if not root:
        return 0
    branch = current_branch(root)
    if not should_trigger(cmd, branch):
        return 0

    ref = "main" if branch == "main" or "main" in cmd else branch
    if is_dry_run(cmd):
        return 0
    # Release what the push left on the remote, not HEAD: `git push origin main`
    # from a feature checkout must not tag the feature commit. Ask the push
    # destination for the branch tip: refs/remotes/origin/<ref> can be absent or
    # stale when remote.origin.fetch does not track it, and `git ls-remote origin`
    # reads the fetch URL, which remote.origin.pushurl can point elsewhere.
    try:
        push_urls = run(["git", "remote", "get-url", "--push", "--all", "origin"], cwd=root).stdout.splitlines()
    except subprocess.CalledProcessError:
        return 0
    # `git push origin <tag>` goes to every push URL, but only one can be checked
    # against the push output: with several, tag nothing rather than tag a
    # repository whose main this push never moved.
    if len(push_urls) != 1:
        if len(push_urls) > 1:
            print("[versioning_autorun] skip: origin has several push URLs", file=sys.stderr)
        return 0
    push_url = push_urls[0]
    # Only a push that really moved <ref> at origin's push URL releases, and only
    # the commit it pushed. Its output names both the destination and the source
    # ref; a dry run, another remote or branch, a rejected or up-to-date push, or
    # a quiet push (no output) does not qualify.
    update = pushed_update(tool_output(payload), ref, push_url)
    if update is None:
        return 0
    source, new_short = update
    # Read the tip where the push went. When origin pushes where it fetches, ask
    # origin. Otherwise define a one-off remote through GIT_CONFIG_* (the
    # environment, never argv: the URL may hold a token, AGENTS.md §3) whose URL
    # is the configured pushurl before rewriting, so url.*.insteadOf applies once,
    # as it did for the push.
    try:
        fetch_url = run(["git", "remote", "get-url", "origin"], cwd=root).stdout.strip()
        raw_push = run(["git", "config", "--get-all", "remote.origin.pushurl"], cwd=root,
                       check=False).stdout.splitlines()
    except subprocess.CalledProcessError:
        return 0
    env = None
    if push_url == fetch_url and not raw_push:
        remote = "origin"
    else:
        remote = "harness-versioning-push-target"
        env = dict(os.environ)
        n = int(env.get("GIT_CONFIG_COUNT", "0") or 0)
        env.update({"GIT_CONFIG_COUNT": str(n + 1), f"GIT_CONFIG_KEY_{n}": f"remote.{remote}.url",
                    f"GIT_CONFIG_VALUE_{n}": raw_push[0] if raw_push else push_url})
    try:
        target = run(["git", "rev-parse", "--verify", f"{source}^{{commit}}"], cwd=root).stdout.strip()
        listed = subprocess.run(["git", "ls-remote", "--", remote, f"refs/heads/{ref}"], cwd=root,
                                env=env, check=True, text=True, capture_output=True).stdout.split()
    except (subprocess.CalledProcessError, ValueError):
        return 0
    # The remote must still hold exactly that commit (no later push in between).
    if not listed or listed[0] != target or (new_short and not target.startswith(new_short)):
        return 0
    # The pushed commit came from this repository, so it must exist locally.
    if run(["git", "cat-file", "-e", f"{target}^{{commit}}"], cwd=root, check=False).returncode:
        return 0
    try:
        last_tag = run(["git", "describe", "--tags", "--abbrev=0", target], cwd=root).stdout.strip()
    except subprocess.CalledProcessError:
        return 0
    if not last_tag:
        return 0

    commits = commits_since(root, last_tag, ref=target)
    if not commits:
        return 0

    bump, docs_only = classify(commits)
    if docs_only or bump is None:
        print(f"[versioning_autorun] skip: docs-only push since {last_tag}", file=sys.stderr)
        return 0

    next_tag = next_version(last_tag, bump)
    if run(["git", "tag", "--list", next_tag], cwd=root).stdout.strip():
        print(f"[versioning_autorun] skip: tag already exists: {next_tag}", file=sys.stderr)
        return 0

    notes = release_notes(last_tag, commits, next_tag)
    dryrun = os.environ.get(DRYRUN_ENV, "0") == "1"

    print(
        f"[versioning_autorun] {bump} bump after push: {last_tag} -> {next_tag} "
        f"at {target[:12]} ({len(commits)} commit(s))",
        file=sys.stderr,
    )
    if dryrun:
        sys.stdout.write(notes)
        return 0

    try:
        run(["git", "tag", "-a", next_tag, target, "-m", f"{next_tag} — automated release"], cwd=root)
        run(["git", "push", "origin", next_tag], cwd=root)

        gh = shutil.which("gh")
        # Publish the Release where the tag was pushed, never where gh would
        # guess from the local remotes (the fetch URL may be another repository).
        repo = gh_repo(push_url)
        if gh and not repo:
            print("[versioning_autorun] push URL is not a GitHub-style OWNER/REPO; tag pushed without GitHub Release", file=sys.stderr)
        elif gh:
            with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as fh:
                fh.write(notes)
                notes_path = fh.name
            try:
                existing = subprocess.run([gh, "release", "view", next_tag, "--repo", repo], cwd=root, text=True, capture_output=True)
                if existing.returncode != 0:
                    subprocess.run(
                        [gh, "release", "create", next_tag, "--repo", repo, "--latest", "--title", f"{next_tag} — automated release", "--notes-file", notes_path],
                        cwd=root,
                        check=True,
                        text=True,
                        capture_output=True,
                    )
            finally:
                try:
                    os.unlink(notes_path)
                except OSError:
                    pass
        else:
            print("[versioning_autorun] gh CLI not found; tag pushed without GitHub Release", file=sys.stderr)
    except subprocess.CalledProcessError as exc:
        print(
            f"[versioning_autorun] warning: release automation failed after computing {next_tag}: {exc}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
