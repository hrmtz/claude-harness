# Runbook: remove the Stage 2 advisory hooks from live wiring

Stage 2 of [`designs/harness_lightening_plan.md`](designs/harness_lightening_plan.md)
deletes `code_review_suggest.sh` (harness-core) and `formation_suggest.sh`
(harness-formation), their manifest entries and the Kimi overlay entry
([#497](https://github.com/hrmtz/claude-harness/issues/497)). Merging does not
change any live config:

- `scripts/sync_hooks_to_live.py` never removes an entry a manifest dropped
  ([#496](https://github.com/hrmtz/claude-harness/issues/496)).
- `install-kimi-hooks.sh` would remove the Kimi entry, but it also normalises
  commands and removes matching registrations outside its generated block,
  such as a hand-written entry for another clone's `branch_policy_guard.sh`.

So each host removes three known registrations by hand: two in the Claude
settings and one in the Kimi config. Codex drops its two with a new plugin
generation. **Do not run sync, an installer or `render_kimi_hooks.py` while
following this runbook.** Do one host and one CLI at a time.

Every hand step follows the same pattern:

1. Stop every writer of the file.
2. Back it up into a new directory and verify the copy; stop if anything fails.
3. Edit a copy, never the live file.
4. Compare the copy with the backup using `check.py` (below), a read-only
   comparison of the whole parsed file. It passes only if the difference is
   exactly the named registrations, each once, in their place.
5. Replace the live file only if it is still byte-identical to the backup,
   and keep a snapshot of the result.

The procedure cannot stop a write that lands between the last `cmp` and the
`mv`; that is why every writer is stopped first.

## Before you start

The Stage 2 pull request is merged and the canonical checkout is up to date.
Run everything from a plain terminal, not from inside a Claude Code or Kimi
session:

```bash
export PYTHONDONTWRITEBYTECODE=1 PYTHONIOENCODING=utf-8
export REPO=$(cd ~/projects/claude-harness && pwd -P)
git -C "$REPO" pull --ff-only
mkdir -p ~/sanada_backup_persistent
```

## Where each hook is registered

| CLI | Wiring | `code_review_suggest.sh` | `formation_suggest.sh` |
|---|---|---|---|
| Claude Code | `~/.claude/settings.json`, written by sync | yes | yes |
| Kimi | generated block of `${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml` | yes | no |
| Codex | cached generation of each enabled plugin | yes | yes |
| Grok | `~/.grok/hooks/harness.json` | no | no |
| agy | its own copy of harness-core and harness-rails | never ran (agy skips UserPromptSubmit) | not installed |

Grok also runs the entries of `~/.claude/settings.json` unless
`[compat.claude] hooks = false` is set ([`grok_hooks.md`](grok_hooks.md)); the
Claude step removes them there too.

The registrations, exactly as sync and the installer wrote them (`<HOME>` is
your `$HOME`, `<REPO>` the `REPO` above):

- Claude, event `UserPromptSubmit`, in a block **without** a `matcher` key:
  - `{"type": "command", "command": "test -x \"${HOME}/.local/bin/harness-hook\" && grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' \"${HOME}/.local/bin/harness-hook\" 2>/dev/null || exec bash \"<HOME>/.claude/hooks/code_review_suggest.sh\"; exec \"${HOME}/.local/bin/harness-hook\" harness-core hooks/code_review_suggest.sh", "timeout": 5}`
  - the same with `formation_suggest.sh`, `harness-formation` and `"timeout": 3`.
- Kimi, inside the generated block:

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

Write it into each backup directory `D` once step 2 below has created `D`:

```bash
cat > "$D/check.py" <<'EOF'
"""check.py FORMAT WIDER NARROWER NAME...: read-only. Passes only if NARROWER equals WIDER
without exactly the NAMEd registrations, each present exactly once in WIDER, in its place."""
import json, os, sys, tomllib
from decimal import Decimal

fmt, wider_path, narrower_path, *names = sys.argv[1:]
home, repo = os.environ["HOME"], os.environ["REPO"]
PREFIX = ('test -x "${HOME}/.local/bin/harness-hook" && grep -Fqx \'# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1\' '
          '"${HOME}/.local/bin/harness-hook" 2>/dev/null || exec bash "')
CLAUDE = {
    "code_review_suggest.sh": {"type": "command", "timeout": 5, "command": PREFIX + home +
        '/.claude/hooks/code_review_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-core hooks/code_review_suggest.sh'},
    "formation_suggest.sh": {"type": "command", "timeout": 3, "command": PREFIX + home +
        '/.claude/hooks/formation_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-formation hooks/formation_suggest.sh'},
}
KIMI = {"code_review_suggest.sh": {"event": "UserPromptSubmit", "timeout": 5,
        "command": f"export HARNESS_CHASSIS=kimi; bash {repo}/plugins/harness-core/hooks/code_review_suggest.sh"}}


def stop(reason):
    sys.exit(f"STOP: {reason}")


def canon(v):  # exact: keeps bool, int and Decimal apart, and every digit
    if isinstance(v, dict):
        return ("d", tuple(sorted((k, canon(x)) for k, x in v.items())))
    if isinstance(v, list):
        return ("l", tuple(canon(x) for x in v))
    return (type(v).__name__, repr(v))


def load(path):
    text = open(path, "rb").read().decode("utf-8")
    if fmt == "toml":
        return text, tomllib.loads(text, parse_float=Decimal)  # tomllib refuses duplicate keys

    def pairs(items):
        if len({k for k, _ in items}) != len(items):
            stop(f"duplicate key in {path}")
        return dict(items)

    def constant(token):
        stop(f"{token} in {path}")
    return text, json.loads(text, object_pairs_hook=pairs, parse_float=Decimal, parse_constant=constant)


(wider_text, wider), (_, narrower) = load(wider_path), load(narrower_path)
if fmt == "json":
    blocks = wider.get("hooks", {}).get("UserPromptSubmit", [])
    drop = {}
    for name in names:
        want = canon(CLAUDE[name])
        # A copy in a block with a matcher key (even "") is a personal entry, not this registration.
        found = [(bi, hi) for bi, b in enumerate(blocks) if set(b) == {"hooks"}
                 for hi, h in enumerate(b["hooks"]) if canon(h) == want]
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
    begin, end = "# >>> harness-kimi hooks", "# <<< harness-kimi hooks <<<"
    if wider_text.count(begin) != 1 or wider_text.count(end) != 1:
        stop("expected exactly one generated block")
    inside = wider_text[wider_text.index(begin):wider_text.index(end)].split("\n", 1)[1]
    managed = tomllib.loads(inside, parse_float=Decimal).get("hooks", [])
    hooks = wider.get("hooks", [])
    drop = set()
    for name in names:
        want = canon(KIMI[name])
        found = [i for i, h in enumerate(hooks) if canon(h) == want]
        if len(found) != 1 or sum(canon(h) == want for h in managed) != 1:
            stop(f"{name}: need exactly 1 exact registration, inside the generated block")
        drop.add(found[0])
    expected = dict(wider, hooks=[h for i, h in enumerate(hooks) if i not in drop])
if canon(expected) != canon(narrower):
    stop("the files differ in more than the named registrations")
print(f"OK: only {', '.join(names)} differ, each exactly once, in place")
EOF
```

It refuses duplicate JSON keys and the non-JSON constants `NaN` and
`Infinity`, compares numbers digit for digit, and keeps `true` and `1` apart.
A TOML key below the generated block's end marker belongs to the table above
it, as TOML reads it, so a table that gains or loses such a key fails the
comparison.

## Claude Code

1. **Stop the writers.** Close every Claude Code session on this host; a
   session can write its settings. `pgrep -fl claude` lists no Claude Code
   process.

2. **Back up.** Go on only if the last line is `BACKUP OK`:

   ```bash
   F=~/.claude/settings.json
   test -f "$F" && test ! -L "$F" \
     && D=$(mktemp -d ~/sanada_backup_persistent/hook_removal_claude_$(date +%Y%m%d_%H%M%S)_XXXXXX) \
     && cp -p "$F" "$D/original" && cmp "$F" "$D/original" \
     && cp -p "$D/original" "$D/candidate" && cmp "$D/original" "$D/candidate" \
     && python3 -B -I -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$D/original" > "$D/original.sha256" \
     && echo "BACKUP OK: $D"
   ```

   If `F` is a symlink, stop and decide by hand which file the CLI reads.
   Then write `check.py` into `$D`.

3. **Edit the copy.** Open `$D/candidate` in an editor. In
   `hooks.UserPromptSubmit`, in the blocks without a `matcher` key (sync
   writes one per plugin), delete the two objects listed above, and the comma
   before or after each so the JSON stays valid. If that leaves a block's
   `hooks` list empty, delete that block too; touch no other block.

4. **Compare.** All must pass:

   ```bash
   python3 -B -I "$D/check.py" json "$D/original" "$D/candidate" code_review_suggest.sh formation_suggest.sh
   diff "$D/original" "$D/candidate"
   python3 -B "$REPO/scripts/check_hook_wiring_drift.py" --live "$D/original" > "$D/drift.original" 2> "$D/drift.original.err"; echo "exit $?"
   python3 -B "$REPO/scripts/check_hook_wiring_drift.py" --live "$D/candidate" > "$D/drift.candidate" 2> "$D/drift.candidate.err"; echo "exit $?"
   wc -c "$D/drift.original.err" "$D/drift.candidate.err"
   diff "$D/drift.original" "$D/drift.candidate"
   ```

   `check.py` prints `OK: ...`. The first `diff` shows only the deleted
   lines. Both drift runs exit 0 or 1 and leave empty stderr files; anything
   else: stop. Both entries are dispatcher commands, which the drift check
   counts under `UNRESOLVED (unparsed command)` once the manifest no longer
   declares them. With nothing else drifting, `[UserPromptSubmit] 2`
   disappears and `IN SYNC` appears; a count that was higher drops by 2. The
   check need not pass: a personal copy kept on purpose is still counted. Any
   other changed line: stop.

5. **Replace, then snapshot.** Only if the live file is still the backup:

   ```bash
   cmp "$F" "$D/original" && cp -p "$D/candidate" "$F.stage2.tmp" && cmp "$D/candidate" "$F.stage2.tmp" \
     && cmp "$F" "$D/original" && mv "$F.stage2.tmp" "$F" \
     && cp -p "$F" "$D/after" && cmp "$F" "$D/after" && echo REPLACED | tee "$D/NOTE"
   ```

   If it does not print `REPLACED`, look at `$F` first: if `cmp "$F"
   "$D/candidate"` succeeds the replacement happened, so write `REPLACED` to
   `$D/NOTE` yourself and take the snapshot (`cp -p "$F" "$D/after"`).
   Otherwise remove `$F.stage2.tmp` if it exists and start again from step 1.

## Kimi (`code_review_suggest.sh` only)

The same five steps, with these differences:

1. Close every Kimi session on this host.
2. `F=${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml`, and the directory
   prefix `hook_removal_kimi_`.
3. In `$D/candidate`, delete the four lines of the table above and the blank
   line after it. They are inside the block between
   `# >>> harness-kimi hooks` and `# <<< harness-kimi hooks <<<`. Delete
   nothing else, not even a comment.
4. Compare:

   ```bash
   python3 -B -I "$D/check.py" toml "$D/original" "$D/candidate" code_review_suggest.sh
   diff "$D/original" "$D/candidate"
   ```

   If `check.py` stops because the files differ in more, a key outside the
   table belongs to it (for example a `matcher` written below the end
   marker). Leave the file and look by hand.
5. As for Claude. Afterwards, `bash "$REPO/scripts/check_cross_cli_hooks.sh" --live`
   no longer reports that the generated block differs from the overlay. A
   kept entry of another clone is reported before and after alike.

## Codex

Nothing in `~/.codex` is edited by hand. The Stage 2 pull request bumps the
version of both plugins (`harness-core` to `0.1.0+codex.20261223120000`,
`harness-formation` to `0.2.0+codex.20261223120000`). The launcher
(`codex-cache-safe`, also with `CODEX_CACHE_SAFE_CHECK_ONLY=1`) publishes a
generation for **every** enabled local plugin whose checkout version is not
cached yet, not only these two. So list every source first:

```bash
C="${CODEX_HOME:-$HOME/.codex}/plugins/cache/claude-harness"
S=$(mktemp -d)
ls -1 "$C"
ls -1 "$C"/* > "$S/cache.before"; cat "$S/cache.before"
python3 -B -I -c 'import json, pathlib, sys
for p in sorted(pathlib.Path(sys.argv[1]).glob("plugins/*/.codex-plugin/plugin.json")):
    print(p.parts[-3], json.loads(p.read_text())["version"])' "$REPO"
grep -l -e code_review_suggest -e formation_suggest "${CODEX_HOME:-$HOME/.codex}/hooks.json" 2>/dev/null
```

Go on only if:

- every cached plugin other than `harness-core` and `harness-formation`
  already has a directory named after its checkout version. Otherwise the
  launcher would publish that plugin too: settle it first.
- the newest cached directory of `harness-core` and of `harness-formation`
  (the current generation) differs from the checkout manifest by the target
  entry only:

  ```bash
  diff "$C/harness-core/<current>/hooks/hooks.json" "$REPO/plugins/harness-core/hooks/hooks.json"
  diff "$C/harness-formation/<current>/hooks/hooks.json" "$REPO/plugins/harness-formation/hooks/hooks.json"
  ```

- `${CODEX_HOME:-$HOME/.codex}/hooks.json`, if it exists, names neither hook
  (the `grep` printed nothing).

Then:

```bash
CODEX_CACHE_SAFE_CHECK_ONLY=1 codex-cache-safe
ls -1 "$C"/* > "$S/cache.after"
diff "$S/cache.before" "$S/cache.after"
diff "$C/harness-core/0.1.0+codex.20261223120000/hooks/hooks.json" "$REPO/plugins/harness-core/hooks/hooks.json"
diff "$C/harness-formation/0.2.0+codex.20261223120000/hooks/hooks.json" "$REPO/plugins/harness-formation/hooks/hooks.json"
```

The cache listing gains only the two new directories; the last two `diff`s
are empty. Start a new Codex thread and check `/hooks`: neither hook is listed
under UserPromptSubmit.

## Grok

```bash
grep -c -e code_review_suggest -e formation_suggest ~/.grok/hooks/harness.json   # expect 0
```

## agy

Nothing to do. agy never ran either hook. After the pull,
`scripts/check_agy_plugin_drift.py` reports
`code_review_suggest.sh (removed from checkout)` for harness-core; the copy is
never run. Do not reinstall the plugin for this: the check does not compare
agy's converted manifest, so it cannot show what else a reinstall would
replace.

## Rollback: put back only the removed entries

1. **Repository.** On a branch from `dev`, revert the Stage 2 pull request
   except this runbook and its two links, and bump both Codex plugin versions
   to a suffix later than `20261223120000`:

   ```bash
   git revert --no-commit -m 1 <merge commit of the Stage 2 pull request>   # no -m for a squash commit
   git restore --staged --worktree --source HEAD -- docs/hook_removal_stage2_runbook.md \
     docs/hook_wiring_drift.md docs/INDEX.md
   # edit the version in plugins/harness-core/.codex-plugin/plugin.json and
   # plugins/harness-formation/.codex-plugin/plugin.json, then commit and open a PR to dev
   ```

   This brings back the hook files, their manifest entries, the Kimi overlay
   entry, `test_formation_suggest.sh` and its CI step. After it merges, pull
   it into the canonical checkout: the dispatcher runs hooks from there, so
   the files must be back before the entries.

2. **Claude and Kimi**, for each `D` whose `NOTE` says `REPLACED`. Stop the
   writers as for the removal, and set `F` as for the removal. Then:

   - If the live file is still the snapshot, put the backup back whole:

     ```bash
     cmp "$F" "$D/after" && cp -p "$D/original" "$F.stage2.tmp" && cmp "$D/original" "$F.stage2.tmp" \
       && cmp "$F" "$D/after" && mv "$F.stage2.tmp" "$F" && cmp "$F" "$D/original" && echo RESTORED
     ```

   - Otherwise the file changed since; put the entries back by hand. Back it
     up exactly as in step 2 of the removal, into a new directory `R`
     (prefix `hook_rollback_<cli>_`, with `original` and `candidate`), and copy
     `$D/check.py` into it. In `$R/candidate`, add the entries back: for
     Claude, the two objects into a `UserPromptSubmit` block without a
     `matcher` key (or a new block `{"hooks": [...]}` if there is none); for
     Kimi, the four lines and a blank line directly above
     `# <<< harness-kimi hooks <<<`. Then compare in the other direction,
     with the candidate as the wider file:

     ```bash
     python3 -B -I "$R/check.py" json "$R/candidate" "$R/original" code_review_suggest.sh formation_suggest.sh   # Claude
     python3 -B -I "$R/check.py" toml "$R/candidate" "$R/original" code_review_suggest.sh                        # Kimi
     diff "$R/original" "$R/candidate"
     ```

     `check.py` passes only if each entry is now present exactly once, in its
     place, and nothing else differs. It stops if an entry was already there
     (that would make a second copy) or if a key below the end marker would
     attach to the restored table. Then replace as in step 5 of the removal,
     with `R` for `D`.

3. **Codex.** Repeat the Codex section with the reverted checkout: list the
   sources, check that only `harness-core` and `harness-formation` would get a
   generation, diff the current generation against the checkout (only the
   restored entry differs), run the launcher, and check that only the two new
   directories appeared and that they match the checkout.

agy and Grok need nothing. The hook files stay in `~/.claude/hooks/`
throughout: sync never deletes them.

## Afterwards

Where a removed hook can still start, and what happens:

- A Claude or Grok session started before the removal keeps the entries it
  loaded. Their dispatcher command runs the hook from the checkout, where the
  file no longer exists, so `harness-hook` exits 127 (`script not found`) and
  the hook does nothing. Only on a host without the dispatcher does the
  fallback run the old copy in `~/.claude/hooks/`.
- A Codex thread started before the new generation keeps its old generation.
  Its dispatcher commands exit 127 in the same way; without the dispatcher
  the old cached copy runs.
- A Kimi session started before the removal runs the command from the
  checkout directly and exits 127.
- A personal copy you kept runs whatever its command points to.

Note the host, CLI and date of each removal on
[#497](https://github.com/hrmtz/claude-harness/issues/497), so that the
two-week observation of the plan starts from it.
