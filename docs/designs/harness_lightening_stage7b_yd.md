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
- The plan embeds the **logical** root as given. Nothing in the plan or its
  checks is passed through `realpath`: `/Users` is a firmlink, and a
  resolved plan would never feed the guards the logical paths live hooks
  receive. `capture.py` keeps the path it was started with (`abspath`,
  not `resolve`); the worker checks its cwd with `samefile`, not by
  comparing a resolved string. stdout and stderr are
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
allowlist profile: deny by default and network; process fork/exec; no
`/dev/tty`; read-data only on named system prefixes (not `/System` as a
whole, which holds `/System/Volumes/Data`), the hook PATH directories, the
tools' resolved directories and the root; metadata (search) only on the
literal ancestors of those, including the root's parents inside HOME, so
every other HOME child stays unreadable; writes only below `<root>/work`,
`<root>/out` and `/dev/null`. Children start in a new session. The runner
writes a probe file beside the root: an existing live-HOME child. Inside
the worker (before any call) and at the start of the 7a script the
runner's code proves: a loopback connect, a write below `<root>/repo`,
reading the probe file's data, listing the live HOME and opening
`/dev/tty` all fail, the first four with EPERM. Any other answer is
`Invalid`. The real `sandbox-exec` test also reads another existing HOME
child file.

The profile imports `bsd.sb` for process basics (dyld, libSystem). The last
matching SBPL rule wins, so the order is fixed: `bsd.sb` and the system
allows first; then a deny of every HOME path and of `/System/Volumes/Data`;
then the narrow re-allows (search on the root's ancestors, the root, hook
PATH directories inside HOME, data-volume spellings of the system reads);
then the network and `/dev/tty` denies last. Nothing `bsd.sb` allows can
re-open those. Measured on the first real run: a filtered allow beats an
unfiltered deny, and the `network*` wildcard does not override
`system.sb`'s syslog allow, so every deny names its operations and
filters (`network-outbound network-inbound network-bind` with
`remote/local ip`, `remote unix-socket` and the syslog path; Mach by
`global-name-prefix ""`, `local-name-prefix ""` (system.sb allows the
local name `com.apple.cfprefsd.agent`) and `xpc-service-name-prefix ""`).
`test_real_profile_each_deny_is_what_refuses` runs the drop-one-deny
controls every time: without the network deny syslog opens; without the
Mach deny trustd and a forced-local cfprefsd lookup open. Default deny
already refuses HOME on this host, so the HOME control injects a base-like
allow of HOME right after the import: the HOME deny still refuses the HOME
child and the sibling probe, and without the HOME deny the same allow
opens them on both spellings. The earlier note that a forced-local lookup
was refused even without `local-name-prefix` came from a probe using flag 4,
which is `BOOTSTRAP_DENY_JOB_CREATION`, not `BOOTSTRAP_FORCE_LOCAL`
(`1 << 4`); it showed nothing about local names. The probe now uses
`1 << 4`. Measured at `7a5323b`: with the whole Mach deny removed the
forced-local cfprefsd lookup opens (0); with only `local-name-prefix`
removed it is still refused (1100). So on this host another name class of
the deny covers local lookups, and **a run cannot show `local-name-prefix`
necessary**. The prediction that it would open was wrong. The filter stays,
required by the static test, and
`test_real_profile_local_lookup_without_the_local_name_filter` records the
measured refusal; if that lookup ever opens, the filter has become what
refuses it. The HOME leak control held on both spellings (child and
child_data open only without the HOME deny). Right after the import `(deny mach-lookup)` closes the
Mach services `system.sb` grants (trustd, the XPC prefix); only
`opendirectoryd.libinfo` comes back. The HOME deny also names
`file-test-existence`, which `system.sb` grants beside `file-read*` on
`/System`. `file-map-executable` is allowed on the system reads and the
re-opened directories so dyld can map libraries and extension modules.

A static test fails if any rule before the HOME deny names a HOME path; if
any later allow names another HOME path, or a subpath containing the live
HOME (`/System/Volumes/Data`, `/System/Volumes/Data/Users`, HOME itself or
any ancestor); if an ancestor rule is anything but `literal`; if a later
rule allows another Mach name; or if the network and `/dev/tty` denies are
not last. The real `sandbox-exec` test must reach every probe (rc 0) and
prints each errno: loopback, the syslog socket `system.sb` grants, the
sibling probe and another HOME child under both spellings, existence of
that child through the data volume, listings of HOME, its data-volume
spelling and `/System/Volumes/Data/Users`, a write below `repo` (EPERM), a
write below `work` (allowed), `/dev/tty`, a `com.apple.trustd` lookup
(refused) and the libinfo lookup (allowed).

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
shell side's argv is that bash, not `/bin/bash`. The 7a capture shim runs
the captured guard with the same bash. Guard tests can clear the
environment, so it reads `<root>/runner/bash`, which the host writes before
the sandbox starts and the sandbox cannot write; containers use
`/bin/bash`. A file written below `work` has no effect. The record is taken before
and after the run and must not change.

The probe (lead-approved, done): a throwaway Claude Code session with one
SessionStart hook wrote only `PATH`, once started the Formation way and once
from a plain login shell. They differ (Homebrew Bash 5 and Python first vs
`/bin/bash` 3.2 and `/usr/bin/python3`). YD is therefore two required
reports, YD-F and YD-L, each with its own digest in the cutover memo; one
never fills both cells. The probe covered Claude only: Codex, Grok, Kimi
and agy stay on shell on macOS until a probe of their own hook PATH gives
its own complete report. Values stay in local notes.

## Fail-closed

Unchanged: any executor error, timeout, missing reply, failed control,
stale build, drifted source, `Invalid`, exit 2. Added: lane/platform
mismatch, bad root or parent, root retained, bad PATH file, bash
disagreement, failed isolation proof, binary copy hash mismatch, userland
drift, `--resume` or `--workers` > 1 with YD. The Codex code-mode parser
stays in the container so YL and YD select identical prefixes; its failure
is `Invalid`, with no host-parser fallback.

## 7a under bash (found by the first YD-F run)

The 7a script is bash, and bash exports `PWD`, `SHLVL` and `_` to every
child, so the exact environment check refused it after a complete replay.
`in_container.sh` starts the isolation check through
`env -u PWD -u SHLVL -u _`: those three only, which the launcher's
environment never holds; any other extra key still fails.

Lane difference: inside the sandbox git's repository search reaches the
root's parent, which answers EPERM, not ENOENT, and git aborts.
`capture_tests.sh` exports `GIT_CEILING_DIRECTORIES` set to the root's
parent in the native lane only, so the search ends at the root as `/` ends
it in a container. The guard tests and the guard run git too, so they see
this variable; containers do not set it.

## Darwin pins (lead decision)

A separate Darwin allowed-differences list, same class (stderr wording),
new pins. An entry is allowed only when both decisions, exit codes and
stdout are equal, and carries its reason; a verdict difference always
fails. A pair whose stderr differs only by a firmlink spelling
(`/Users` vs `/System/Volumes/Data/Users`, `evidence.firmlink_only`) is
never pinnable: that is the logical-vs-resolved difference above, and it
stays `unexplained`. Pins are hash pairs, so the worker, which holds the
raw bytes, applies `firmlink_only` before any Darwin pin and the verifier
rejects a pin list entry marked firmlink-only; both land with the list.
Candidates come only from a real YD run, reviewed by Grok, then the lead.
Until then YD has no Darwin pins.

## Tests (`test_replay.py`, run only on the lead's go)

Each fails if its protection is removed: lane flag required and checked;
YD refuses `--resume` and `--workers 2`; plan root stays logical (a
symlinked parent is not resolved into the plan); HOME, TMPDIR and cwd are
siblings and the plugin is outside HOME; root checks (live HOME, `/`,
existing, symlink, public parent); PATH file checks; worker refuses a
`STAGE7_BASH` that its PATH does not resolve, and the old side's argv is
that bash; container lanes keep `/bin/bash`, `/work` and their PATH;
capture's root and the worker's cwd check work with `realpath` and
`resolve` disabled; firmlink-only stderr pairs are recognized; one real
`sandbox-exec` run of the generated profile denies loopback, the sibling
read, another HOME child's read, the HOME listing and `/dev/tty`;
userland drift is `Invalid`. In the real sandbox, with `/bin/bash` and
Homebrew bash, the top of `in_container.sh` passes as written and fails
without the `env -u` or with any other extra key, and the setup of
`capture_tests.sh` passes with git finding no repository and fails without
the ceiling.

## Cutover memo

The same PR amends the YD paragraph and the lane table: the same binding
scheme with the root and plan hash recorded; YD rows are not comparable row
by row with YL; YD is two reports (YD-F, YD-L); unprobed CLIs stay on shell
on macOS.
