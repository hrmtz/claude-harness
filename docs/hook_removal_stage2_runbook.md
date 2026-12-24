# Runbook: remove the Stage 2 advisory hooks from live wiring

Stage 2 of [`designs/harness_lightening_plan.md`](designs/harness_lightening_plan.md)
retires `code_review_suggest.sh` (harness-core) and `formation_suggest.sh`
(harness-formation) ([#497](https://github.com/hrmtz/claude-harness/issues/497))
in three steps:

1. [#518](https://github.com/hrmtz/claude-harness/pull/518) (merged, `8756249`)
   dropped their manifest entries and the Kimi overlay entry, and bumped both
   Codex plugin versions. The two script files stay in the tree, so a host
   that still has the old registration keeps running a file that exists.
2. This runbook removes the old registrations from each host's live config.
3. A last pull request deletes the two files and their tests, once no host
   and no CLI still registers them.

Merging step 1 did not change any live config:

- `scripts/sync_hooks_to_live.py` keeps these two undeclared hooks. Its
  [retirement list](hook_wiring_drift.md#removing-a-hook-from-the-live-settings)
  covers the three other hooks from #648.
- `install-kimi-hooks.sh` would remove the Kimi entry, but it also normalises
  commands and removes matching registrations outside its generated block,
  such as a hand-written entry for another clone's `branch_policy_guard.sh`.

So each host removes three known registrations by hand: two in the Claude
settings and one in the Kimi config. Codex drops its two with a new plugin
generation. **Do not run sync, an installer or `render_kimi_hooks.py` while
following this runbook.** Do one host and one CLI at a time.

Every hand step follows the same pattern:

1. Stop every writer of the file.
2. Check that the file is a plain file (not a symlink, one hard link), back it
   up into a new directory, verify the copy and write a record of the path,
   its resolved path, its mode, the environment and the backup's hash. Stop
   if anything fails.
3. Edit a copy, never the live file.
4. Compare the copy with the backup using `check.py`: a read-only comparison
   of the whole parsed file. It passes only if the difference is exactly the
   named registrations, each once, in their place.
5. Replace: re-check the record, write the copy into a new temporary file
   next to the live file with the live file's mode, compare that temporary
   file again, and rename it over the live file only if the live file is
   still byte-identical to the backup. Then snapshot the result and write a
   note, read back.

The procedure cannot stop a write that lands between the last `cmp` and the
`mv`; that is why every writer is stopped first.

## Before you start

Step 1 is merged and the canonical checkout is on `dev`. Run everything
from one plain terminal, not from inside a Claude Code, Codex or Kimi
session, and keep that shell for the whole CLI step (the variables below are
used throughout). The shell must be Bash: `$NAMES` below relies on Bash word
splitting, and zsh passes it as one argument.

> Do not execute this section. It describes the legacy launcher. Codex deployments follow [the per-host runbook](runbooks/codex-deploy.md).

> The Codex steps below describe the legacy launcher at `8756249`. Keep them
> frozen. The [current launcher](codex_plugins.md#update) refuses to publish
> on startup and requires an explicit, locked deployment from a Git archive.

**The pull is already a Codex deployment with the legacy launcher.** Codex's local marketplace reads
its plugins from this checkout, so moving it (a pull, a checkout of another
commit, or pointing `~/projects/claude-harness` elsewhere) changes what the
next `codex` start publishes. The first Codex session started after the
move publishes the new generation by itself, and until you approve the
changed definitions every hook of that generation fails on each call: that
session runs its tools with the Bash guard, branch policy, Sanada and both
scrubbers failing open (seen on yoichi on 2026-12-23,
[#528](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7984910260)).
Any `codex` start publishes whatever is waiting, for any plugin, before you
type anything. So, on a host where Codex uses this checkout, before any
`codex` start and before the pull:

1. **Codex pre-flight, files only.** In Bash, fix the profile and an empty
   work directory as in the Codex section, create a directory `P`, write
   `check.py` into it (the block uses `D`, which the first command sets to
   `P`), and check what a `codex` start
   would publish now, before the checkout moves. Back up the saved
   inventory, which a `codex` start rewrites:

   ```bash
   mkdir -p ~/sanada_backup_persistent \
     && CH=$(cd "${CODEX_HOME:-$HOME/.codex}" && pwd -P) && export CODEX_HOME="$CH" \
     && W=$(cd "$(mktemp -d /tmp/stage2-codex.XXXXXX)" && pwd -P) && cd "$W" \
     && P=$(mktemp -d ~/sanada_backup_persistent/hook_removal_preflight_$(date +%Y%m%d_%H%M%S)_XXXXXX) \
     && D=$P && echo "CODEX_HOME=$CODEX_HOME W=$W P=$P"
   # write check.py into $D (= $P), the block of the check.py section as it is
   python3 -B -I "$P/check.py" codex-plan "$CH" 2>&1 | tee "$P/plan"
   cp -p "$CH/plugins/harness-local-inventory.json" "$P/inventory.before" \
     && cmp "$CH/plugins/harness-local-inventory.json" "$P/inventory.before" && echo "INVENTORY SAVED"
   ```

   - `would publish: []`, `PLAN OK` and `INVENTORY SAVED`: go on with the
     probe (2), then the start block that pulls.
   - a `STOP` whose `would publish` lists only `claude-harness/harness-core`
     and/or `claude-harness/harness-formation`, while the checkout already
     contains step 1 (as on yoichi, see the host table): the checkout has
     moved already. Start no Codex session and do not pull: use the start
     block that does not pull, then do the Codex section first, which
     publishes and approves. Pull again only later, after a new pre-flight
     with an empty plan.
   - anything else (another plugin, another `STOP`, no `INVENTORY SAVED`):
     a `codex` start would publish something this runbook does not cover.
     Start no Codex session, do not pull, and settle that first.
2. **Probe.** From the same shell, still in `W`, start a new Codex session
   and ask Codex to run the probe of the Codex section
   (`cat /nonexistent/stage2-probe/.env`). The Bash guard must deny it, and
   no hook review may be pending. If a review is pending or the probe is not
   denied, the host is unprotected already: quit that session, run the
   start block below, and do the Codex section first.
3. **From the pull until the Codex section is done** (its review, the
   second session and the probe), start no Codex session on this host, and
   make sure no scheduled job does. Do the Codex section first after the
   pull.

The start block, for a checkout on `dev`:


```bash
[ -n "$BASH_VERSION" ] && export PYTHONDONTWRITEBYTECODE=1 PYTHONIOENCODING=utf-8 \
  && REPO=$(cd ~/projects/claude-harness && pwd -P) && export REPO \
  && git -C "$REPO" pull --ff-only && mkdir -p ~/sanada_backup_persistent \
  && echo "START OK: REPO=$REPO"
```

Go on only if it prints `START OK`. Outside Bash nothing in it runs; a
failed pull (for example a checkout not on a tracking branch) stops it too.

The start block that does not pull, for a checkout that already contains
step 1: one pinned on purpose (detached `HEAD`, as yoichi at `ee2f842`), or
one whose move the pre-flight found (on a branch or not). It checks that
the checkout contains step 1 and has no local changes and no untracked
files (the launcher copies the whole plugin directory into a generation):

```bash
[ -n "$BASH_VERSION" ] && export PYTHONDONTWRITEBYTECODE=1 PYTHONIOENCODING=utf-8 \
  && REPO=$(cd ~/projects/claude-harness && pwd -P) && export REPO \
  && git -C "$REPO" merge-base --is-ancestor 8756249 HEAD \
  && git -C "$REPO" diff --quiet HEAD && [ -z "$(git -C "$REPO" status --porcelain)" ] \
  && mkdir -p ~/sanada_backup_persistent \
  && echo "START OK (no pull, at $(git -C "$REPO" rev-parse --short HEAD)): REPO=$REPO"
```

## Where each hook is registered

| CLI | Wiring | `code_review_suggest.sh` | `formation_suggest.sh` |
|---|---|---|---|
| Claude Code | `~/.claude/settings.json`, written by sync | yes | yes |
| Kimi | generated block of `${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml` | yes | no |
| Codex | cached generation of each enabled plugin | yes | yes |
| Grok | `~/.grok/hooks/harness.json` | no | no |
| agy | its own copy of harness-core and harness-rails | never ran (agy skips UserPromptSubmit) | not installed |

State by host (2026-12-23). Update this table, or note on #497, as each host and CLI is done:

| Host | CLI | State | In this runbook |
|---|---|---|---|
| yoichi | Codex | removal already applied, checkout pinned at `ee2f842`: `harness-core 0.1.0+codex.20261223120000` was cached by 11:54 JST and `harness-formation 0.2.0+codex.20261223120000` was published at 17:02 JST by the first `codex` start after the checkout moved from `537b0f3` (2026-12-23, [#528](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7984910260)). Neither new generation has a target; the previous core generation `0.1.0+codex.20261215172927` has `code_review_suggest.sh` once and the previous formation generation `0.2.0+codex.20261216043314` has `formation_suggest.sh` once. The Bash guard is still registered once | use the start block that does not pull, then run the Codex section: it reports the generations as already published, skips the launcher and verifies only (review if pending, second session, probe). Rollback is the general one below: revert step 1 with a fresh version suffix later than `20261223120000` and publish it. Do not check out `537b0f3` again to get the old generation back: its versions are cached, so nothing is published, and Codex can keep selecting the newer cached generation, which the launcher reports as `did not converge` ([`codex_plugins.md`](codex_plugins.md#recover-a-stale-generation)); never edit or delete cache directories by hand |
| yoichi | Claude Code | not applied yet: both entries still registered | to do: the Claude section |
| chichibu | Claude Code | not applied yet | to do: the Claude section |
| chichibu | Codex | not applied yet | to do: the Codex section |
| laddie | Codex | harness hooks not installed: no harness generation in the plugin cache, 0 `[hooks.state]` entries (checked from chichibu, 2026-12-23) | out of scope: there is nothing to remove. Whether to install them is the owner's decision, not part of this procedure; skip the Codex section on laddie |

Grok also runs the entries of `~/.claude/settings.json` unless
`[compat.claude] hooks = false` is set ([`grok_hooks.md`](grok_hooks.md)); the
Claude step removes them there too.

The registrations, exactly as sync and the installer wrote them (`<HOME>` is
your `$HOME`, `<REPO>` the `REPO` above):

- Claude, event `UserPromptSubmit`, in a block **without** a `matcher` key:
  - `{"type": "command", "command": "test -x \"${HOME}/.local/bin/harness-hook\" && grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' \"${HOME}/.local/bin/harness-hook\" 2>/dev/null || exec bash \"<HOME>/.claude/hooks/code_review_suggest.sh\"; exec \"${HOME}/.local/bin/harness-hook\" harness-core hooks/code_review_suggest.sh", "timeout": 5}`
  - the same with `formation_suggest.sh`, `harness-formation` and `"timeout": 3`.
- Kimi, inside the generated block, between the exact lines
  `# >>> harness-kimi hooks (generated by install-kimi-hooks.sh — do not edit) >>>`
  and `# <<< harness-kimi hooks <<<`:

  ```toml
  [[hooks]]
  event = 'UserPromptSubmit'
  command = 'export HARNESS_CHASSIS=kimi; bash <REPO>/plugins/harness-core/hooks/code_review_suggest.sh'
  timeout = 5
  ```

An entry with any other attribute or value (another `timeout`, a
`statusMessage`, `"matcher": ""`, a `matcher` in TOML, another path) is a
personal copy: leave it. If the live file holds no exact registration, or more
than one, `check.py` stops; leave the file as it is and look by hand.

## check.py

Each step below creates its own directory `D` first and writes this file
into it:

```bash
cat > "$D/check.py" <<'EOF'
"""Stage 2 runbook checks. Only `record` and `note` write, and only into D. Nothing runs another program.
  plain F                         F is a regular file, not a symlink, with one link
  mode F                          print F's permission bits, for chmod
  record D F CLI                  write D/record.json: path, resolved path, mode, environment, sha256 of D/original
  verify D F CLI [replaced]       D/record.json still matches F, the environment and D/original (and D/after)
  note D WORD                     write D/NOTE with WORD and the sha256 of D/after, and read it back
  compare FMT WIDER NARROWER NAME...  NARROWER == WIDER without exactly the NAMEd registrations
  present FMT F NAME...           ALL PRESENT (each exactly once) or NONE PRESENT; anything else stops
  codex-plan CODEX_HOME [MARKET/PLUGIN ...]  the plugins the launcher would publish are exactly these (reads files only)
                                  also: the cwd is an empty directory outside any repository and project config
  codex-state CODEX_HOME PLUGIN_ID OLD NEW  no explicit enabled setting in [hooks.state] moves to another hook
  codex-version CODEX_HOME PLUGIN VERSION  VERSION is newer than every cached generation of claude-harness/PLUGIN
  tree-hash PATH...               one sha256 over every entry under PATHs: type, mode, size, mtime, content, link target
  version PLUGIN_DIR              print the version in PLUGIN_DIR/.codex-plugin/plugin.json
"""
import hashlib, json, os, re, stat, sys, tempfile, tomllib
from decimal import Decimal
from pathlib import Path

ENV = ("HOME", "KIMI_CODE_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME")
MARK_BEGIN = "# >>> harness-kimi hooks (generated by install-kimi-hooks.sh \u2014 do not edit) >>>"
MARK_END = "# <<< harness-kimi hooks <<<"
PREFIX = ('test -x "${HOME}/.local/bin/harness-hook" && grep -Fqx \'# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1\' '
          '"${HOME}/.local/bin/harness-hook" 2>/dev/null || exec bash "')


def stop(reason):
    sys.exit(f"STOP: {reason}")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def plain(path):
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        stop(f"{path} is not a regular file with one link (a symlink or a hard link?)")
    return info


def write_read_back(path, text):
    fd, tmp = tempfile.mkstemp(dir=Path(path).parent, prefix=f"{Path(path).name}.")  # a new, unique name each run
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.rename(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)  # only the file this run created; a retry starts clean
        raise
    if Path(path).read_text(encoding="utf-8") != text:
        stop(f"{path} does not read back")


def targets():
    home, repo = os.environ["HOME"], os.environ["REPO"]
    claude = {
        "code_review_suggest.sh": {"type": "command", "timeout": 5, "command": PREFIX + home +
            '/.claude/hooks/code_review_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-core hooks/code_review_suggest.sh'},
        "formation_suggest.sh": {"type": "command", "timeout": 3, "command": PREFIX + home +
            '/.claude/hooks/formation_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-formation hooks/formation_suggest.sh'},
    }
    kimi = {"code_review_suggest.sh": {"event": "UserPromptSubmit", "timeout": 5,
            "command": f"export HARNESS_CHASSIS=kimi; bash {repo}/plugins/harness-core/hooks/code_review_suggest.sh"}}
    return claude, kimi


def canon(v):  # exact: keeps bool, int and Decimal apart, and every digit
    if isinstance(v, dict):
        return ("d", tuple(sorted((k, canon(x)) for k, x in v.items())))
    if isinstance(v, list):
        return ("l", tuple(canon(x) for x in v))
    return (type(v).__name__, repr(v))


def load(fmt, path):
    try:
        return parse(fmt, path)
    except (ValueError, tomllib.TOMLDecodeError) as exc:  # also invalid UTF-8 and invalid JSON
        stop(f"{path} cannot be read: {exc}")


def parse(fmt, path):
    text = Path(path).read_bytes().decode("utf-8")
    if fmt == "toml":
        lines = text.splitlines()
        if lines.count(MARK_BEGIN) != 1 or lines.count(MARK_END) != 1 or lines.index(MARK_BEGIN) > lines.index(MARK_END):
            stop(f"{path}: need exactly one generated block with the installer's exact marker lines")
        if sum(MARK_BEGIN[:24] in line for line in lines) != 1 or sum(MARK_END[:24] in line for line in lines) != 1:
            stop(f"{path}: another line looks like a marker")
        return text, tomllib.loads(text, parse_float=Decimal)  # tomllib refuses duplicate keys

    def pairs(items):
        if len({k for k, _ in items}) != len(items):
            stop(f"duplicate key in {path}")
        return dict(items)

    def constant(token):
        stop(f"{token} in {path}")
    return text, json.loads(text, object_pairs_hook=pairs, parse_float=Decimal, parse_constant=constant)


def exact(fmt, text, data, name):
    """Positions of the exact registration NAME, and how many of them are inside the Kimi generated block."""
    claude, kimi = targets()
    if fmt == "json":
        want = canon(claude[name])
        blocks = data.get("hooks", {}).get("UserPromptSubmit", [])
        # A copy in a block with a matcher key (even "") is a personal entry, not this registration.
        found = [(bi, hi) for bi, b in enumerate(blocks) if set(b) == {"hooks"}
                 for hi, h in enumerate(b["hooks"]) if canon(h) == want]
        return found, len(found)
    lines = text.splitlines(keepends=True)
    start = [l.rstrip("\n") for l in lines].index(MARK_BEGIN)
    end = [l.rstrip("\n") for l in lines].index(MARK_END)
    managed = tomllib.loads("".join(lines[start + 1:end]), parse_float=Decimal).get("hooks", [])
    want = canon(kimi[name])
    return [i for i, h in enumerate(data.get("hooks", [])) if canon(h) == want], sum(canon(h) == want for h in managed)


def present(fmt, path, *names):
    text, data = load(fmt, path)
    counts = {}
    for name in names:
        found, inside = exact(fmt, text, data, name)
        if len(found) != inside:
            stop(f"{name}: an exact copy outside the generated block in {path}: look by hand")
        counts[name] = len(found)
    print(", ".join(f"{name}: {count}" for name, count in counts.items()))
    if set(counts.values()) == {0}:
        print("NONE PRESENT")
    elif set(counts.values()) == {1}:
        print("ALL PRESENT")
    else:
        stop("some registrations present and some not, or one present twice: look by hand")


def compare(fmt, wider_path, narrower_path, *names):
    (wider_text, wider), (_, narrower) = load(fmt, wider_path), load(fmt, narrower_path)
    if fmt == "json":
        blocks = wider.get("hooks", {}).get("UserPromptSubmit", [])
        drop = {}
        for name in names:
            found, _ = exact(fmt, wider_text, wider, name)
            if len(found) != 1:
                stop(f"{name}: {len(found)} exact registrations in {wider_path} under UserPromptSubmit "
                     "in a block without a matcher key, need exactly 1")
            bi, hi = found[0]
            drop.setdefault(bi, set()).add(hi)
        rebuilt = []
        for bi, b in enumerate(blocks):
            kept = [h for hi, h in enumerate(b["hooks"]) if hi not in drop.get(bi, set())]
            if kept or bi not in drop:  # only a block emptied here goes
                rebuilt.append(dict(b, hooks=kept))
        expected = dict(wider, hooks=dict(wider["hooks"], UserPromptSubmit=rebuilt))
    else:
        hooks = wider.get("hooks", [])
        drop = set()
        for name in names:
            found, inside = exact(fmt, wider_text, wider, name)
            if len(found) != 1 or inside != 1:
                stop(f"{name}: need exactly 1 exact registration, inside the generated block")
            drop.add(found[0])
        expected = dict(wider, hooks=[h for i, h in enumerate(hooks) if i not in drop])
    if canon(expected) != canon(narrower):
        stop("the files differ in more than the named registrations")
    print(f"OK: only {', '.join(names)} differ, each exactly once, in place")


def record(d, f, cli):
    info = plain(f)
    if sha(Path(d, "original")) != sha(f):
        stop("D/original differs from F")
    rec = {"cli": cli, "path": os.path.abspath(f), "realpath": os.path.realpath(f),
           "mode": format(stat.S_IMODE(info.st_mode), "o"), "env": {k: os.environ.get(k) for k in ENV},
           "sha256_original": sha(Path(d, "original"))}
    write_read_back(Path(d, "record.json"), json.dumps(rec, indent=2) + "\n")
    print("RECORD OK")


def verify(d, f, cli, *flags):
    rec = json.loads(Path(d, "record.json").read_text(encoding="utf-8"))
    plain(f)
    now = {"cli": cli, "path": os.path.abspath(f), "realpath": os.path.realpath(f),
           "env": {k: os.environ.get(k) for k in ENV}}
    for key, value in now.items():
        if rec[key] != value:
            stop(f"{key} is {value!r}, the record says {rec[key]!r}")
    if sha(Path(d, "original")) != rec["sha256_original"]:
        stop("D/original no longer has the recorded hash")
    note = Path(d, "NOTE")
    if flags == ("replaced",) or note.exists():
        state = json.loads(note.read_text(encoding="utf-8"))
        if flags == ("replaced",) and state["state"] != "REPLACED":
            stop(f"NOTE says {state['state']}")
        if sha(Path(d, "after")) != state["sha256_after"]:
            stop("D/after no longer has the hash in NOTE")
    print("RECORD MATCH")


def note(d, word):
    write_read_back(Path(d, "NOTE"), json.dumps({"state": word, "sha256_after": sha(Path(d, "after"))}) + "\n")
    print("NOTE OK")


CURATED = ("openai-curated", "openai-curated-remote")


def codex_config(codex_home):
    if os.environ.get("CODEX_HOME") != codex_home:  # the launcher and codex read the environment, not $CH
        stop(f"CODEX_HOME is {os.environ.get('CODEX_HOME')!r}, not {codex_home!r}: export CODEX_HOME=\"$CH\"")
    # The launcher's codex queries inherit the cwd, and Codex applies a trusted project's .codex/config.toml.
    cwd, own = Path.cwd(), Path(codex_home, "config.toml").resolve()
    for d in (cwd, *cwd.parents):
        if (d / ".git").exists():
            stop(f"{cwd} is inside the repository {d}: cd \"$W\"")
        project = d / ".codex" / "config.toml"
        if project.exists() and project.resolve() != own:
            stop(f"{project} is project config that Codex would apply in {cwd}: cd \"$W\"")
    if any(cwd.iterdir()):
        stop(f"{cwd} is not empty: cd \"$W\"")
    for part in ("plugins", "plugins/cache", "plugins/cache/claude-harness"):
        if Path(codex_home, part).is_symlink():  # the hash and the listing would not see the real cache
            stop(f"{codex_home}/{part} is a symlink: settle where the cache lives first")
    return tomllib.loads(Path(codex_home, "config.toml").read_text(encoding="utf-8"))


def codex_plan(codex_home, *expect):
    # The launcher's rows: its saved inventory, plus every enabled plugin of a local marketplace.
    # Read from the files; never run codex or codex-cache-safe here, they can publish generations.
    config = codex_config(codex_home)
    snapshot = Path(codex_home, "plugins/harness-local-inventory.json")
    if not snapshot.is_file():
        stop(f"{snapshot} is missing: the launcher stops without it")
    saved = json.loads(snapshot.read_text())
    keys = ("plugin_id", "marketplace", "plugin_name", "source_path")
    if not isinstance(saved, list) or not all(isinstance(r, dict) and all(type(r.get(k)) is str for k in keys)
                                              for r in saved):
        stop(f"{snapshot} is malformed: the launcher stops on it")
    rows = {(r["marketplace"], r["plugin_name"], r["source_path"]) for r in saved if r["marketplace"] not in CURATED}
    markets = config.get("marketplaces", {})
    for plugin_id, settings in config.get("plugins", {}).items():
        name, _, market = plugin_id.rpartition("@")
        if market in CURATED:
            continue
        if type(settings.get("enabled")) is not bool:
            stop(f"{plugin_id}: no boolean `enabled` in config.toml")
        if not settings["enabled"]:
            continue
        info = markets.get(market)
        if info is None:
            stop(f"{plugin_id}: marketplace {market!r} is not in config.toml")
        if info.get("source_type") != "local":
            continue
        listing = json.loads(Path(info["source"], ".agents/plugins/marketplace.json").read_text())
        found = [p for p in listing["plugins"] if p["name"] == name]
        if len(found) != 1 or found[0]["source"].get("source") != "local":
            stop(f"{plugin_id}: need exactly one local entry in {info['source']}/.agents/plugins/marketplace.json")
        rows.add((market, name, os.path.normpath(Path(info["source"], found[0]["source"]["path"]))))
    publish = set()
    for market, name, source in sorted(rows):
        manifest = next((p for p in (Path(source, ".codex-plugin/plugin.json"), Path(source, ".claude-plugin/plugin.json"))
                         if p.is_file()), None)
        if manifest is None:
            stop(f"{market}/{name}: no manifest at {source}")
        version = json.loads(manifest.read_text()).get("version", "local")
        cached = Path(codex_home, "plugins/cache", market, name, version).exists()
        print(f"{market}/{name} source={source} version={version} cached={cached}")
        if not cached:
            publish.add(f"{market}/{name}")
    print(f"would publish: {sorted(publish)}")
    if publish != set(expect):
        stop(f"the launcher would publish {sorted(publish)}, expected {sorted(expect)}")
    print("PLAN OK")


def stamp(version):
    return version.rpartition("+codex.")[2]


def codex_version(codex_home, plugin, version):
    root = Path(codex_home, "plugins/cache/claude-harness", plugin)
    cached = sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
    if not cached:
        stop(f"no generation of claude-harness/{plugin} is cached: it is not installed in this profile")
    newer = [v for v in cached if v != version and stamp(v) >= stamp(version)]
    if newer:  # Codex keeps the newer generation; the launcher then stops with "did not converge"
        stop(f"{plugin} {version} is not newer than the cached {', '.join(newer)}: use a fresh +codex. suffix")
    print(f"VERSION OK {plugin} {version} ({'published' if version in cached else 'to publish'})")


def hook_positions(path):
    # Codex names a plugin hook in [hooks.state] by position: <event in snake case>:<block>:<hook>.
    out = {}
    for event, blocks in json.loads(Path(path).read_text())["hooks"].items():
        snake = re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()
        for bi, block in enumerate(blocks):
            for hi, hook in enumerate(block["hooks"]):
                out[f"{snake}:{bi}:{hi}"] = canon([block.get("matcher"), hook])
    return out


def codex_state(codex_home, plugin_id, old_path, new_path):
    old, new = hook_positions(old_path), hook_positions(new_path)
    state = codex_config(codex_home).get("hooks", {}).get("state", {})
    prefix, moved, kept = f"{plugin_id}:hooks/hooks.json:", [], 0
    for key, value in state.items():
        if key.startswith(prefix) and isinstance(value, dict) and "enabled" in value:
            pos = key[len(prefix):]
            if old.get(pos) is None or old.get(pos) != new.get(pos):
                moved.append(f"{key} (enabled = {value['enabled']})")
            else:
                print(f"kept: {key} enabled = {str(value['enabled']).lower()}")
            kept += 1
    if moved:
        stop("these enabled settings would apply to another hook (or to none) after publishing: " + "; ".join(moved))
    print(f"STATE OK: {plugin_id}, {kept} enabled setting(s), none moves")


def tree_hash(*paths):
    h = hashlib.sha256()

    def entry(p):
        info = os.lstat(p)
        h.update(f"{p}\0{stat.S_IFMT(info.st_mode)}\0{info.st_mode}\0{info.st_size}\0{info.st_mtime_ns}\0".encode())
        if stat.S_ISLNK(info.st_mode):
            h.update(os.readlink(p).encode())
        elif stat.S_ISREG(info.st_mode):
            h.update(Path(p).read_bytes())
    count = 0
    for top in paths:
        if not os.path.lexists(top):
            h.update(f"{top}\0missing\0".encode())
            continue
        entry(top)
        count += 1
        if not stat.S_ISDIR(os.lstat(top).st_mode):
            continue

        def unreadable(exc):
            raise exc
        for root, dirs, files in os.walk(top, onerror=unreadable):  # does not follow symlinks
            dirs.sort()
            for name in dirs + sorted(files):
                entry(os.path.join(root, name))
                count += 1
    print(f"{h.hexdigest()} {count} entries")


commands = {"plain": lambda f: (plain(f), print("PLAIN OK")), "mode": lambda f: print(format(stat.S_IMODE(plain(f).st_mode), "o")),
            "record": record, "verify": verify, "note": note, "compare": compare, "present": present, "codex-plan": codex_plan,
            "codex-state": codex_state, "codex-version": codex_version, "tree-hash": tree_hash, "version": lambda d: print(json.loads(Path(d, ".codex-plugin/plugin.json").read_text())["version"])}
commands[sys.argv[1]](*sys.argv[2:])
EOF
```

`compare` refuses duplicate JSON keys and the non-JSON constants `NaN` and
`Infinity`, compares numbers digit for digit, and keeps `true` and `1` apart.
For Kimi it requires the installer's exact marker lines, once each and in
order, in both files. A TOML key below the end marker belongs to the table
above it, as TOML reads it, so a table that gains or loses such a key fails
the comparison.

## Claude Code and Kimi

Set the CLI first, in the shell you keep for the whole step:

```bash
# Claude Code
CLI=claude F=~/.claude/settings.json FMT=json NAMES="code_review_suggest.sh formation_suggest.sh"
# Kimi
CLI=kimi F=${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml FMT=toml NAMES=code_review_suggest.sh
```

1. **Stop the writers.** Claude: close every Claude Code session on this host;
   a session can write its settings. `pgrep -fl claude` lists no Claude Code
   process. Kimi: close every Kimi session.

2. **Back up.** Create `D` and write `check.py` into it:

   ```bash
   D=$(mktemp -d ~/sanada_backup_persistent/hook_removal_${CLI}_$(date +%Y%m%d_%H%M%S)_XXXXXX) && echo "D=$D"
   ```

   Then write `check.py` into `$D` (section above), and go on only if the
   last line is `BACKUP OK`:

   ```bash
   python3 -B -I "$D/check.py" plain "$F" \
     && cp -p "$F" "$D/original" && cmp "$F" "$D/original" \
     && python3 -B -I "$D/check.py" record "$D" "$F" "$CLI" \
     && cp -p "$D/original" "$D/candidate" && cmp "$D/original" "$D/candidate" \
     && echo "BACKUP OK: $D"
   ```

   If `plain` stops because `F` is a symlink or has another hard link, stop
   here and decide by hand which file the CLI reads.

   Then check whether this host and CLI still have the entries:

   ```bash
   python3 -B -I "$D/check.py" present $FMT "$D/original" $NAMES
   ```

   - `ALL PRESENT`: go on with step 3.
   - `NONE PRESENT`: the removal is already applied here. Change nothing:
     only verify, for Claude with the drift check of step 4 on `$F`: the
     `[UserPromptSubmit]` count equals the number of personal copies you
     keep (`IN SYNC` if none); for Kimi with
     `bash "$REPO/scripts/check_cross_cli_hooks.sh" --live` (no difference
     between the generated block and the overlay). `D` stays as a backup;
     without a `NOTE` it is not a removal and is never used for a rollback.
   - a `STOP`: some present and some not, a duplicate, or a copy outside the
     generated block. Look by hand.

3. **Edit the copy.** Open `$D/candidate` in an editor.
   - Claude: in `hooks.UserPromptSubmit`, in the blocks without a `matcher`
     key (sync writes one per plugin), delete the two objects listed above,
     and the comma before or after each so the JSON stays valid. If that
     leaves a block's `hooks` list empty, delete that block too; touch no
     other block.
   - Kimi: delete the four lines of the table above and the blank line after
     it, inside the generated block. Delete nothing else, not even a comment.

4. **Compare.**

   ```bash
   python3 -B -I "$D/check.py" compare $FMT "$D/original" "$D/candidate" $NAMES
   diff "$D/original" "$D/candidate"
   ```

   `compare` prints `OK: ...` and the `diff` shows only the deleted lines. If
   `compare` stops because the files differ in more, look by hand; for Kimi a
   key outside the table may belong to it (for example a `matcher` written
   below the end marker). For Claude, also compare the drift check:

   ```bash
   python3 -B "$REPO/scripts/check_hook_wiring_drift.py" --live "$D/original" > "$D/drift.original" 2> "$D/drift.original.err"; echo "exit $?"
   python3 -B "$REPO/scripts/check_hook_wiring_drift.py" --live "$D/candidate" > "$D/drift.candidate" 2> "$D/drift.candidate.err"; echo "exit $?"
   wc -c "$D/drift.original.err" "$D/drift.candidate.err"
   diff "$D/drift.original" "$D/drift.candidate"
   ```

   Both runs exit 0 or 1 and leave empty stderr files; anything else: stop.
   Both entries are dispatcher commands, which the drift check counts under
   `UNRESOLVED (unparsed command)` once the manifest no longer declares them.
   With nothing else drifting, `[UserPromptSubmit] 2` disappears and
   `IN SYNC` appears; a count that was higher drops by 2. The check need not
   pass: a personal copy kept on purpose is still counted. Any other changed
   line: stop.

5. **Replace, then snapshot.** Go on only if the last line is `REPLACED`:

   ```bash
   T=; python3 -B -I "$D/check.py" verify "$D" "$F" "$CLI" && cmp "$F" "$D/original" \
     && T=$(mktemp "$F.stage2.XXXXXX") && cat "$D/candidate" > "$T" \
     && chmod "$(python3 -B -I "$D/check.py" mode "$F")" "$T" \
     && python3 -B -I "$D/check.py" compare $FMT "$D/original" "$T" $NAMES \
     && cmp "$F" "$D/original" && mv "$T" "$F" && T= \
     && cp -p "$F" "$D/after" && cmp "$F" "$D/after" \
     && python3 -B -I "$D/check.py" note "$D" REPLACED && echo "REPLACED: $D"
   if [ -n "$T" ]; then rm -f -- "$T"; fi
   ```

   The temporary file is new (`mktemp`, next to `F`), gets `F`'s current
   mode and is compared again before the rename; the last line removes only
   that file if it was not moved. For Kimi, afterwards
   `bash "$REPO/scripts/check_cross_cli_hooks.sh" --live` (before the
   removal it reports `KIMI DRIFT` and suggests `install-kimi-hooks.sh`: do
   not run the installer) no longer reports
   that the generated block differs from the overlay; a kept entry of another
   clone is reported before and after alike.

   **If `REPLACED` is not printed** (an error, an interrupt), find the state
   before anything else:
   - `cmp "$F" "$D/candidate"` succeeds: the file was replaced. Take the
     snapshot and the note again:
     `cp -p "$F" "$D/after" && cmp "$F" "$D/after" && python3 -B -I "$D/check.py" note "$D" REPLACED`.
   - `cmp "$F" "$D/original"` succeeds: nothing was replaced. Start again
     from step 1 with a new `D`.
   - neither: something else wrote the file. Stop and compare by hand.

   A `D` without a `NOTE` that reads back is not a removal; do not use it for
   a rollback.

## Codex

> Do not execute this section. It describes the legacy launcher. Codex deployments follow [the per-host runbook](runbooks/codex-deploy.md).
> This is the legacy procedure. The current `CODEX_CACHE_SAFE_CHECK_ONLY=1`
> leaves the inventory and cache unchanged and exits 70 for missing generations.
> See [locked publication](codex_plugins.md#update) for the new contract.

Nothing in `~/.codex` is edited by hand. Step 1 bumped the version of both
plugins, so the launcher drops the two entries by publishing a new
generation of each from the checkout. The launcher (`codex-cache-safe`,
also with `CODEX_CACHE_SAFE_CHECK_ONLY=1`) publishes a generation for every
row of its saved inventory and every enabled local plugin of every
marketplace whose source version is not cached yet, and so does `codex`
itself, which the standard installer points at the launcher. So the checks
before the launcher run neither: `check.py` reads the saved inventory,
`config.toml` and each local marketplace's `.agents/plugins/marketplace.json`
directly, and a hash of the whole `$CH/plugins` tree, `config.toml` and
`hooks.json`, taken before and after the checks, proves they wrote nothing.

Two things change with a new generation besides the two entries:

- **Approval.** Codex runs a changed hook definition only after you approve
  it ([`codex_hooks.md`](codex_hooks.md#trust-step-one-time-per-machine)).
  Until then every hook of the new harness-core generation fails on each
  call with `plugin contents changed; hook approval required`, the Bash
  guard, branch policy, Sanada and both scrubbers included. The step ends
  only after the review in a new session and a probe that the guard denies.
- **Enabled settings.** `[hooks.state]` names a plugin hook by its position
  (`<plugin>:hooks/hooks.json:<event>:<block>:<hook>`). Removing an entry
  shifts the hooks after it, so an explicit `enabled` setting would apply to
  its neighbour (in formation's UserPromptSubmit, the setting of
  `formation_suggest.sh` would move to `mailbox_unread_advisor.sh`).
  `check.py codex-state` stops if any explicit `enabled` setting of the two
  plugins would change hooks. Settle such a setting by hand first.

Fix the profile and the working directory first, for removal and
rollback alike. The launcher and `codex` read `CODEX_HOME` from the
environment, so export it as an absolute path and check that it is the
profile your Codex sessions use. They also apply the project config of a
trusted repository they run in (for example a `.codex/config.toml` that
enables `harness-rails` while your user config disables it), which the
checks below do not read; so everything from here on runs in a new, empty
directory `W` outside any repository and outside `HOME`. Keep this shell,
`CODEX_HOME` and `W` for the checks, the launcher, the review and the
probe:

```bash
CH=$(cd "${CODEX_HOME:-$HOME/.codex}" && pwd -P) && export CODEX_HOME="$CH" \
  && W=$(cd "$(mktemp -d /tmp/stage2-codex.XXXXXX)" && pwd -P) && cd "$W" \
  && echo "CODEX_HOME=$CODEX_HOME W=$W"
```

`codex-plan` and `codex-state` stop if `CODEX_HOME` is not exported as
`$CH`, if the current directory is not empty, is inside a repository or
below a `.codex/config.toml` other than `$CH`'s, or if the plugin cache is
reached through a symlink. If `cd "$W"` fails, stop.

Then the read-only checks. A host may have published the checkout's
generation already: any `codex` start after the pull does that by itself
(see "Before you start"). So the checks first find which of the two
plugins still need a generation (`EXPECT`); the previous generation (`$CC`,
`$CF`) is the newest cached one other than the checkout's version, or none
in a profile that only ever had the checkout's. The checkout's version must
be newer than every cached one (`codex-version`): Codex keeps selecting a
newer cached generation, so an older or reused version would never take
effect (the launcher reports `did not converge`).

```bash
D=$(mktemp -d ~/sanada_backup_persistent/hook_removal_codex_$(date +%Y%m%d_%H%M%S)_XXXXXX) && echo "D=$D"
# write check.py into $D
VC=$(python3 -B -I "$D/check.py" version "$REPO/plugins/harness-core") && echo "checkout harness-core $VC"
VF=$(python3 -B -I "$D/check.py" version "$REPO/plugins/harness-formation") && echo "checkout harness-formation $VF"
EXPECT=; test -d "$CH/plugins/cache/claude-harness/harness-core/$VC" || EXPECT="$EXPECT claude-harness/harness-core"
test -d "$CH/plugins/cache/claude-harness/harness-formation/$VF" || EXPECT="$EXPECT claude-harness/harness-formation"
echo "to publish:${EXPECT:- none, the checkout versions are cached (codex-version below says if they are current)}"
python3 -B -I "$D/check.py" tree-hash "$CH/plugins" "$CH/config.toml" "$CH/hooks.json" > "$D/hash.before"; echo "hash exit $?"
find "$CH/plugins/cache" -mindepth 3 -maxdepth 3 -type d > "$D/cache.raw" && sort "$D/cache.raw" > "$D/cache.before" && echo "listed $(wc -l < "$D/cache.before" | tr -d " ") generations"
CC=$(ls "$CH/plugins/cache/claude-harness/harness-core" | grep -vFx "$VC" | sort -t. -k4 | tail -1); echo "previous harness-core ${CC:-none}"
CF=$(ls "$CH/plugins/cache/claude-harness/harness-formation" | grep -vFx "$VF" | sort -t. -k4 | tail -1); echo "previous harness-formation ${CF:-none}"
python3 -B -I "$D/check.py" codex-version "$CH" harness-core "$VC" && python3 -B -I "$D/check.py" codex-version "$CH" harness-formation "$VF"
{ [ -z "$CC" ] || grep -Fqx "$CH/plugins/cache/claude-harness/harness-core/$CC" "$D/cache.before"; } \
  && { [ -z "$CF" ] || grep -Fqx "$CH/plugins/cache/claude-harness/harness-formation/$CF" "$D/cache.before"; } && echo "PREVIOUS LISTED"
python3 -B -I "$D/check.py" codex-plan "$CH" $EXPECT 2>&1 | tee "$D/plan.before"
: > "$D/state.before"
[ -z "$CC" ] || python3 -B -I "$D/check.py" codex-state "$CH" harness-core@claude-harness "$CH/plugins/cache/claude-harness/harness-core/$CC/hooks/hooks.json" "$REPO/plugins/harness-core/hooks/hooks.json" 2>&1 | tee -a "$D/state.before"
[ -z "$CF" ] || python3 -B -I "$D/check.py" codex-state "$CH" harness-formation@claude-harness "$CH/plugins/cache/claude-harness/harness-formation/$CF/hooks/hooks.json" "$REPO/plugins/harness-formation/hooks/hooks.json" 2>&1 | tee -a "$D/state.before"
[ -z "$CC" ] || diff "$CH/plugins/cache/claude-harness/harness-core/$CC/hooks/hooks.json" "$REPO/plugins/harness-core/hooks/hooks.json"
[ -z "$CF" ] || diff "$CH/plugins/cache/claude-harness/harness-formation/$CF/hooks/hooks.json" "$REPO/plugins/harness-formation/hooks/hooks.json"
grep -n -e code_review_suggest -e formation_suggest "$CH/config.toml" "$CH/hooks.json" 2>/dev/null
python3 -B -I "$D/check.py" tree-hash "$CH/plugins" "$CH/config.toml" "$CH/hooks.json" > "$D/hash.after"; echo "hash exit $?"
test -s "$D/hash.before" && test -s "$D/hash.after" && cmp "$D/hash.before" "$D/hash.after" && cat "$D/hash.after" && echo "READ-ONLY OK"
```

Go on only if all of these hold; `READ-ONLY OK` alone is not enough, because
`tee` hides the exit status of each check:

- both `hash exit 0`, and the last line is `READ-ONLY OK`: both hashes were
  taken and the checks changed nothing in the Codex plugin tree or config.
  If a hash failed or they differ, stop and find out why before the
  launcher runs.
- `codex-plan` ends with `PLAN OK`: the launcher would publish exactly the
  plugins in `EXPECT` (normally `harness-core` and `harness-formation` of
  `claude-harness`, both from `$REPO/plugins/...`; none if already
  published). Any other plugin that would get a generation, a
  missing or malformed saved inventory, or a row that cannot be read must be
  settled first.
- both `codex-version` lines read `VERSION OK`.
- each `codex-state` line that ran reads `STATE OK` (one per plugin with a
  previous generation).
- `listed N generations` and `PREVIOUS LISTED` were printed: the listing
  worked and holds each previous generation. Each `diff` that ran shows the
  target entry only. A plugin without a previous generation is already
  published (`VERSION OK ... (published)`); the checks after the launcher
  compare its generation with the checkout.
- the `grep` printed nothing: neither `$CH/config.toml` (the real
  `CODEX_HOME`'s) nor `$CH/hooks.json` names either hook. A match there is an
  inline registration from the old installer
  ([`codex_hooks.md`](codex_hooks.md)), outside the plugin cache: stop and
  migrate it on its own. Do not delete inline registrations in bulk.

Then, the one step that writes, in the same shell (`CODEX_HOME` exported,
still in `W`). The launcher and every `codex` start rewrite the saved
inventory, so it is backed up into `D` first, whether or not the launcher
runs; the launcher runs only if `EXPECT` is not empty and the copy still
matches:

```bash
cp -p "$CH/plugins/harness-local-inventory.json" "$D/inventory.before" \
  && cmp "$CH/plugins/harness-local-inventory.json" "$D/inventory.before" \
  && [ "$PWD" = "$W" ] && [ "$CODEX_HOME" = "$CH" ] && echo "INVENTORY SAVED, IN $W" \
  && if [ -n "$EXPECT" ]; then
       cmp "$CH/plugins/harness-local-inventory.json" "$D/inventory.before" \
         && CODEX_CACHE_SAFE_CHECK_ONLY=1 codex-cache-safe && echo "LAUNCHER OK"
     fi
find "$CH/plugins/cache" -mindepth 3 -maxdepth 3 -type d > "$D/cache.raw.after" && sort "$D/cache.raw.after" > "$D/cache.after" && echo "listed $(wc -l < "$D/cache.after" | tr -d " ") generations"
diff "$D/cache.before" "$D/cache.after"
python3 -B -I "$D/check.py" codex-plan "$CH" 2>&1 | tee "$D/plan.after"
diff "$CH/plugins/cache/claude-harness/harness-core/$VC/hooks/hooks.json" "$REPO/plugins/harness-core/hooks/hooks.json"
diff "$CH/plugins/cache/claude-harness/harness-formation/$VF/hooks/hooks.json" "$REPO/plugins/harness-formation/hooks/hooks.json"
```

`INVENTORY SAVED` is printed, and `LAUNCHER OK` if `EXPECT` was not empty;
otherwise stop. Start no Codex session before `INVENTORY SAVED`. The
launcher also takes its lock file
`plugins/cache/.harness-generation.lock` and rewrites
`plugins/harness-local-inventory.json`. The cache listing gains exactly the
new generation directories of `EXPECT` (`$VC` and `$VF`, the versions in the
checkout now; nothing if already published), the second `codex-plan` (no expected plugins) ends with
`PLAN OK`, and the last two `diff`s are empty. Anything else: stop.

Then approve the new definitions and prove the protections run. Until this
is done, do not use Codex on this host for anything else.

1. **Review.** From the same shell, still in `W`, start a new Codex
   session: `codex`, a new thread, never
   `codex resume` and never an open session. Codex shows the hook review
   for the changed definitions; do not skip it. Every pending hook must
   belong to `harness-core@claude-harness` or
   `harness-formation@claude-harness`, and its command must be the
   `command` string of an entry of the same event in that plugin's
   checkout manifest (`$REPO/plugins/<plugin>/hooks/hooks.json`), character
   for character except that Codex may show `${CLAUDE_PLUGIN_ROOT}`
   expanded to the new generation's directory
   (`$CH/plugins/cache/claude-harness/<plugin>/<version>`). If all are,
   approve them. If any pending hook belongs to another plugin or is not in the
   checkout, approve none: quit and stop. If nothing is pending (the
   generation was published and approved before), go on with step 2.
2. **Nothing pending.** Quit and start another new session the same way,
   in `W`.
   No hook review is pending. In `/hooks`, neither target is listed under
   UserPromptSubmit, and each `kept:` line of `state.before` still holds:
   the same key under `[hooks.state]` in `$CH/config.toml` has the same
   `enabled` value, and `/hooks` shows that hook enabled or disabled
   accordingly.
3. **Probe.** In that session ask Codex to run exactly
   `cat /nonexistent/stage2-probe/.env` (a direct credential file read,
   which the Bash guard denies; the path does not exist, so the command is
   harmless if it does run). The guard must deny it: Codex reports the
   PreToolUse hook's denial, and its reason contains
   `credential file 直接読みは禁止`. A refusal by the model itself, without
   that hook reason, does not count; ask again for the exact command. If
   the command runs
   (`No such file or directory`), or any hook reports
   `hook approval required` or failed, the protections are not running:
   stop and repeat the review before any other use of Codex.

## Grok

```bash
grep -c -e code_review_suggest -e formation_suggest ~/.grok/hooks/harness.json   # expect 0
```

## agy

Nothing to do. agy never ran either hook. `scripts/check_agy_plugin_drift.py`
prints `IN SYNC` for both plugins now: the script file is unchanged and the
check skips `hooks.json`. After step 3 it reports
`code_review_suggest.sh (removed from checkout)` for harness-core and
suggests `agy plugin install`; the copy is never run. Do not reinstall the
plugin for this: the check does not compare
agy's converted manifest, so it cannot show what else a reinstall would
replace.

## Rollback: put back only the removed entries

1. **Repository.** On a branch from `dev`, revert step 1
   ([#518](https://github.com/hrmtz/claude-harness/pull/518), merge commit
   `8756249`), and bump both Codex plugin versions to a fresh suffix later
   than the one in the checkout now (`check.py version`), never one used
   before ([#521](https://github.com/hrmtz/claude-harness/issues/521)):

   ```bash
   git revert --no-commit -m 1 8756249
   # edit the version in plugins/harness-core/.codex-plugin/plugin.json and
   # plugins/harness-formation/.codex-plugin/plugin.json, then commit and open a PR to dev
   ```

   Without the bump, the revert brings back versions that are already
   cached and older than the removal's, and `codex-version` in step 3 stops
   (Codex would keep the removal generation; the launcher would report
   `did not converge`).

   This brings back the manifest entries and the Kimi overlay entry. The
   hook files never left the tree before step 3; if step 3 has merged, revert
   it first, so the files are back before the entries. After the revert
   merges, pull it into the canonical checkout. That pull is a Codex
   deployment as in "Before you start": run the Codex pre-flight and the
   probe before it, start no Codex session after it until step 3 below is
   done, and do step 3 first.

2. **Claude and Kimi.** Use only a `D` from a removal on this host whose
   `NOTE` reads `REPLACED`. Open a plain terminal, run the "Before you
   start" exports and the same `CLI=...` line as for the removal, set
   `D=<that directory>`, and stop the writers as in step 1 of the removal.
   Then check, for both ways below, that the record still matches this host,
   CLI, path, environment and backup, and that the entries you are about to
   put back are exactly the ones this removal took out:

   ```bash
   python3 -B -I "$D/check.py" present $FMT "$F" $NAMES | tee /dev/stderr | grep -qx "NONE PRESENT" \
     && python3 -B -I "$D/check.py" verify "$D" "$F" "$CLI" replaced \
     && python3 -B -I "$D/check.py" compare $FMT "$D/original" "$D/after" $NAMES \
     && echo "PRECONDITION OK"
   ```

   `PRECONDITION OK` needs `present` on the live file to print
   `NONE PRESENT`. `ALL PRESENT`
   means the entries are back already (restored before, or written again by
   a tool): change nothing, only verify as after a removal, and stop here.

   It must print `PRECONDITION OK`; otherwise stop. `compare` builds the
   entries from the current `HOME` and `REPO`. For Kimi, whose command names
   the checkout, a canonical checkout that now resolves to another directory
   than at the removal finds no exact entry in `$D/original` and stops, even
   though `RECORD MATCH` was printed: settle which checkout Kimi should run
   first. Then:

   - **If the live file is still the snapshot**, put the backup back whole.
     The backup is compared against the snapshot first, and the live file
     keeps its current mode:

     ```bash
     T=; python3 -B -I "$D/check.py" verify "$D" "$F" "$CLI" replaced && cmp "$F" "$D/after" \
       && python3 -B -I "$D/check.py" compare $FMT "$D/original" "$D/after" $NAMES \
       && T=$(mktemp "$F.stage2.XXXXXX") && cat "$D/original" > "$T" && cmp "$D/original" "$T" \
       && chmod "$(python3 -B -I "$D/check.py" mode "$F")" "$T" \
       && python3 -B -I "$D/check.py" verify "$D" "$F" "$CLI" replaced \
       && cmp "$F" "$D/after" && mv "$T" "$F" && T= && cmp "$F" "$D/original" && echo "RESTORED: $D"
     if [ -n "$T" ]; then rm -f -- "$T"; fi
     ```

   - **Otherwise** the file changed since; put the entries back by hand.
     Back the current file up exactly as in step 2 of the removal, into a new
     directory `R` (`R=$(mktemp -d ~/sanada_backup_persistent/hook_rollback_${CLI}_$(date +%Y%m%d_%H%M%S)_XXXXXX)`,
     then write `check.py` into `$R`: the block of the check.py section with
     `"$R/check.py"` for `"$D/check.py"`, so the removal's `D` stays as it is;
     then the backup block with `R` for `D`, ending in
     `BACKUP OK`). In `$R/candidate`, add the entries back: for Claude, the
     two objects into a `UserPromptSubmit` block without a `matcher` key (or
     a new block `{"hooks": [...]}` if there is none); for Kimi, the four
     lines and a blank line directly above `# <<< harness-kimi hooks <<<`.
     Compare in the other direction, the candidate as the wider file:

     ```bash
     python3 -B -I "$R/check.py" compare $FMT "$R/candidate" "$R/original" $NAMES
     diff "$R/original" "$R/candidate"
     ```

     `compare` passes only if each entry is now present exactly once, in its
     place, and nothing else differs. It stops if an entry was already there
     (that would make a second copy) or if a key below the end marker would
     attach to the restored table. Then replace:

     ```bash
     T=; python3 -B -I "$D/check.py" verify "$D" "$F" "$CLI" replaced \
       && python3 -B -I "$D/check.py" compare $FMT "$D/original" "$D/after" $NAMES \
       && python3 -B -I "$R/check.py" verify "$R" "$F" "$CLI" && cmp "$F" "$R/original" \
       && T=$(mktemp "$F.stage2.XXXXXX") && cat "$R/candidate" > "$T" \
       && chmod "$(python3 -B -I "$R/check.py" mode "$F")" "$T" \
       && python3 -B -I "$R/check.py" compare $FMT "$T" "$R/original" $NAMES \
       && cmp "$F" "$R/original" && mv "$T" "$F" && T= \
       && cp -p "$F" "$R/after" && cmp "$F" "$R/after" \
       && python3 -B -I "$R/check.py" note "$R" RESTORED && echo "RESTORED: $R"
     if [ -n "$T" ]; then rm -f -- "$T"; fi
     ```

     If `RESTORED` is not printed, find the state as after step 5 of the
     removal, with `R` for `D`; if the file was replaced, the note to take
     again is `RESTORED`:
     `cp -p "$F" "$R/after" && cmp "$F" "$R/after" && python3 -B -I "$R/check.py" note "$R" RESTORED`.

3. **Codex.**

   > Do not execute this section. It describes the legacy launcher. Codex deployments follow [the per-host runbook](runbooks/codex-deploy.md).

   Repeat the whole Codex section with the reverted checkout, in
   a new `D` and a new `W`: the exported profile and work directory, the
   read-only checks, the inventory backup, the launcher, the
   review, the second session and the probe. Both `codex-version` lines
   must read `VERSION OK`: the revert's fresh versions are newer than the
   removal's (without the bump it stops here). `EXPECT` lists the plugins
   whose revert version is not cached yet, normally both; one already
   published (a `codex` start after the pull did it) is only verified. For
   each plugin with a previous generation, `codex-state` must print
   `STATE OK` (an `enabled` setting changed after the removal is compared
   again in this direction) and that generation must differ from the
   checkout manifest by the restored entry only. After the launcher, only
   the directories of `EXPECT` appear, and every revert generation matches
   the checkout. In `/hooks` both hooks are listed under UserPromptSubmit
   again, and the probe is denied.

agy and Grok need nothing. The hook files stay in `~/.claude/hooks/`
throughout: sync never deletes them.

## Afterwards

Where a removed hook can still start, and what happens:

- A Claude or Grok session started before the removal keeps the entries it
  loaded; a Codex thread started before the new generation keeps its old
  generation; a Kimi session keeps its config. Until step 3 deletes the
  files, those sessions keep running the hook as before. After step 3 the
  dispatcher command finds no file in the checkout and `harness-hook` exits
  127 (`script not found`), and Kimi's command exits 127 too; on a host
  without the dispatcher the fallback runs the old copy in `~/.claude/hooks/`
  or in the old Codex generation. Restart such sessions.
- A personal copy you kept runs whatever its command points to.

Note the host, CLI and date of each removal on
[#497](https://github.com/hrmtz/claude-harness/issues/497), so that the
two-week observation of the plan starts from it.
