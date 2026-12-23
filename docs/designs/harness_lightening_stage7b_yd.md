# Stage 7b lane YD: native Darwin executor (gh #728)

Lane YD (`harness_lightening_stage7b_cutover.md`) compares shell@G and Go@G
natively on yoichi: Darwin arm64, the live hooks' Bash and BSD userland.
`prototypes/hook_runner/harness/replay.py` runs both gates (7a corpus, 7b
replay) only in a Linux container (`sandbox.Sandbox`). YD adds a second
executor. Runner, frozen tree, plan generator, bindings scheme, gates,
output files and `verify_outputs.py` stay as they are; YD facts go into
`corpus.baseline`, whose extra keys the verifier already accepts.

## Mode

`replay.py --lane {YL,YD,CH}` is required for a replay. Each lane fixes its
executor and platform: YL container on Darwin arm64, CH container on Linux
amd64, YD native on Darwin arm64. A mismatch is `Invalid`. Nothing is
inferred. The lane is recorded in the baseline and named in `coverage.md`.
YD refuses `--resume` (a journal row is a proof that skips both guards)
and `--workers` > 1 (one root).

## Root (option B, lead decision)

No change to the macOS root volume. YD compares shell and Go on one host
with the same paths, so it runs the plan below one root instead of the
container paths. `STAGE7_ROOT` prefixes every fixed plan path (`/work`,
`/repo`, `/build`, `/runner`, `/out`, `/hippo`); container lanes leave it
unset and their plan is byte-identical to today.

- `--native-root` names a new directory. Its parent is a private directory
  (0700, owner self, not a symlink) below the live HOME. The runner creates
  the root (0700, fresh, not a symlink), refuses the live HOME, `/`, the
  checkout and the CLI log directories, fills it as the container mounts do
  and removes it afterwards.
- The plan embeds the **logical** root as given. Nothing is passed through
  `realpath`: `/Users` is a firmlink, and a resolved plan would never feed
  the guards the logical paths live hooks receive. stdout and stderr are
  compared raw. A difference that exists only between logical and resolved
  paths stays `unexplained`.
- Layout matches the container: guard HOME, TMPDIR and cwd are siblings
  (`work/replay/{home,tmp,cwd}`; 7a `work/home`, `work/wd`). cwd and the
  plugin copy (`repo/...`) are never under guard HOME.
- The root and the sha256 of the generated 7a plan (`cases.jsonl`) are
  recorded. Path-dependent differences count like any other; no new
  exclusion class.

## Isolation

Every worker **and** the 7a script run under `/usr/bin/sandbox-exec` with an
allowlist profile: deny by default and network; process fork/exec; reads of
the system prefixes, the hook PATH directories and the tools' resolved
directories, and the root; writes only below `<root>/work`, `<root>/out`
and `/dev/null`. The runner writes a probe file beside the root. Inside the
worker (before any call) and at the start of the 7a script the runner's
code proves: a loopback connect, a write below `<root>/repo`, a read of the
sibling probe file and a listing of the live HOME each answer EPERM. Any
other answer is `Invalid`.

## Userland

YD takes the hook PATH from the captured probe file (`--hook-path-file`:
regular, 0600, owner self), never from an argument or the runner's own
environment, and uses that one PATH for the shell guard, 7a and the record.
No tool is added: the 7a `go test` needs GNU grep
(`guard/ere_equiv_test.go:22`); failing there is a YD finding.

The live hook execs `bash` by PATH search. The runner resolves it the same
way, then runs that absolute bash with the guard's environment to resolve
`bash`, `grep`, `sed`, `jq`, `perl`, `git`, `python3` and `go` with
`command -v`, and records path, realpath, sha256 and a version line, the
Python version and `yaml` version, `sw_vers`, arch, locale and PATH. The
two `bash` resolutions must agree. The worker receives that bash as
`STAGE7_BASH` and refuses to start unless its own resolution matches; the
shell side's argv is that bash, not `/bin/bash`. The record is taken before
and after the run and must not change.

The probe (lead-approved, done): a throwaway Claude Code session with one
SessionStart hook wrote only `PATH`, once started the Formation way and once
from a plain login shell. They differ (Homebrew Bash 5 and Python first vs
`/bin/bash` 3.2 and `/usr/bin/python3`), so YD runs once per PATH, each with
its own report. Values stay in local notes.

## Fail-closed

Unchanged: any executor error, timeout, missing reply, failed control,
stale build, drifted source, `Invalid`, exit 2. Added: lane/platform
mismatch, bad root or parent, root retained, bad PATH file, bash
disagreement, failed isolation proof, binary copy hash mismatch, userland
drift, `--resume` or `--workers` > 1 with YD. The Codex code-mode parser
stays in the container so YL and YD select identical prefixes; its failure
is `Invalid`, with no host-parser fallback.

## Darwin pins (lead decision)

A separate Darwin allowed-differences list, same class (stderr wording),
new pins. An entry is allowed only when both decisions, exit codes and
stdout are equal, and carries its reason; a verdict difference always
fails. Candidates come only from a real YD run, reviewed by Grok, then the
lead. Until then YD has no Darwin pins.

## Tests (`test_replay.py`, run only on the lead's go)

Each fails if its protection is removed: lane flag required and checked;
YD refuses `--resume` and `--workers 2`; plan root stays logical (a
symlinked parent is not resolved into the plan); HOME, TMPDIR and cwd are
siblings and the plugin is outside HOME; root checks (live HOME, `/`,
existing, symlink, public parent); PATH file checks; worker refuses a
`STAGE7_BASH` that its PATH does not resolve, and the old side's argv is
that bash; container lanes keep `/bin/bash`, `/work` and their PATH; one
real `sandbox-exec` run of the generated profile denies the sibling read,
the HOME listing and loopback; userland drift is `Invalid`.

## Cutover memo

The same PR amends the YD paragraph: the same binding scheme with the root
and plan hash recorded; YD rows are not comparable row by row with YL.
