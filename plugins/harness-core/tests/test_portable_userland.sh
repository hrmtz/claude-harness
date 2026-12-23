#!/bin/bash
# Hooks and the Codex launcher must run under macOS /bin/bash 3.2 and BSD
# userland as well as GNU/Linux. Each case below was silently broken on macOS:
# the hook exited without its effect and no test noticed, because CI only ran
# on Linux. The macOS CI job runs this file under /bin/bash 3.2.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
CORE="$ROOT/plugins/harness-core/hooks"
RAILS="$ROOT/plugins/harness-rails/hooks"
FIXTURE="$(mktemp -d)" && [[ -n "$FIXTURE" && -d "$FIXTURE" ]] || {
    printf 'FAIL cannot create a fixture directory\n' >&2; exit 1; }
trap 'rm -rf "$FIXTURE"' EXIT
# Hooks log under $HOME; keep the caller's live hook log out of it.
export HOME="$FIXTURE/caller-home"
mkdir -p "$HOME"
# The launcher prefers these over HOME; a caller's value would send the fake
# codex's empty inventory into the real Codex state.
unset CODEX_HOME CODEX_STATE_HOME CODEX_REAL_BIN CODEX_CACHE_SAFE_CHECK_ONLY \
      CODEX_CACHE_SAFE_TIMEOUT_SECONDS

fails=0
pass() { printf '  ok   %s\n' "$1"; }
fail() { printf '  FAIL %s\n' "$1"; fails=$((fails + 1)); }

# --- 1. no bash 4+ only syntax in hooks that every session runs ---------------
# grok_tmux_self_name.sh reads Linux /proc and runs only under Grok on Linux.
lint_targets=()
for f in "$CORE"/*.sh "$RAILS"/*.sh "$ROOT/plugins/harness-core/bin/codex-cache-safe"; do
    case "${f##*/}" in grok_tmux_self_name.sh) continue ;; esac
    lint_targets+=("$f")
done
bash4='(declare|local|typeset) -[a-zA-Z]*A|(^|[^a-z_])(mapfile|readarray)[[:space:]]|exec[[:space:]]+\{[a-z_]+\}[<>]|\$\{[A-Za-z_]+(,,|\^\^)\}|wait -n|(local|declare) -n |\[\[ -v '
if hits=$(grep -nHE "$bash4" "${lint_targets[@]}" | grep -vE '^[^:]+:[0-9]+:[[:space:]]*#'); then
    fail "bash 4+ syntax in runtime hooks:"; printf '%s\n' "$hits" | sed 's/^/       /'
else
    pass "runtime hooks use bash 3.2 syntax only"
fi

# --- 2. admission_reminder: catalog loads and matches ------------------------
out=$(printf '%s' '{"prompt":"credential leak found"}' | bash "$CORE/admission_reminder.sh" 2>"$FIXTURE/ar.err")
if [[ "$out" == *additionalContext* && ! -s "$FIXTURE/ar.err" ]]; then
    pass "admission_reminder emits a reminder"
else
    fail "admission_reminder: no reminder or stderr: $(head -c 200 "$FIXTURE/ar.err")"
fi
reminder_for() {
    jq -cn --arg p "$1" '{prompt:$p}' | bash "$CORE/admission_reminder.sh" 2>/dev/null \
        | jq -r '.hookSpecificOutput.additionalContext // empty'
}
# prompt<TAB>expected prefix. One sample per rule, plus the overlaps whose
# winner is fixed: leak before incident, 書こう after メモ and 復元, and
# autonomy after incident and behavioral (dev's relative order).
while IFS=$'\t' read -r prompt expect; do
    [ -n "$prompt" ] || continue
    got=$(reminder_for "$prompt")
    if [[ "$got" == "$expect"* ]]; then
        pass "admission [$prompt]"
    else
        fail "admission [$prompt]: expected [$expect] got [${got%%$'\n'*}]"
    fi
done <<'EOF'
credential leak found	値が漏れていれば
Credential leak reported in incident 123	値が漏れていれば
ちょうど書いたメモ	gh issue create
issue 化しとく？	Autonomy-scope
issue 化しとく？ behavioral remember	Structural rail へ昇格
issue 化しとく？ incident 7	Hook / wrapper を即実装
このメモを書こう	gh issue create
復元できないのでメモを書こう	gh issue create
メモしておいて	gh issue create
incident 7	Hook / wrapper を即実装
どうする？ (1)	1 つ推奨で出す方が user 楽.
放置している	即 catch up
壊れた behavioral remember を書こう	Structural rail へ昇格
復元できないので書こう	Persistent backup path
create a script	既存検索先:
behavioral remember	Structural rail へ昇格
沈黙が続く	Mailbox tail
EOF
printf '%s' '{"prompt":"ordinary question with no keyword"}' | bash "$CORE/admission_reminder.sh" >/dev/null 2>"$FIXTURE/ar2.err"
if [[ -s "$FIXTURE/ar2.err" ]]; then
    fail "admission_reminder: regex error on no-match: $(head -c 200 "$FIXTURE/ar2.err")"
else
    pass "admission_reminder no-match is quiet (no regex errors)"
fi
# 110 ordered pairs. Head matches dev 3922470 except leak-first, and except
# 書こう/作ろう moving behind メモ, behavioral, and 復元. bash 3.2 cannot run
# the dev hook (declare -A); that job still checks the fixture rows above.
if bash -c 'declare -A _t=([a]=1)' 2>/dev/null; then
    pairdir="$FIXTURE/admission-dev"
    mkdir -p "$pairdir"
    ln -s "$CORE/lib.sh" "$pairdir/lib.sh"
    ln -s "$CORE/../lib" "$FIXTURE/lib"
    if ! git -C "$ROOT" cat-file -e '3922470^{commit}' 2>/dev/null; then
        git -C "$ROOT" fetch --depth=1 origin 3922470 >/dev/null 2>&1 || true
    fi
    if git -C "$ROOT" show '3922470:plugins/harness-core/hooks/admission_reminder.sh' >"$pairdir/admission_reminder.sh"; then
        reminder_of() {
            jq -cn --arg p "$2" '{prompt:$p}' | bash "$1" 2>/dev/null \
                | jq -r '.hookSpecificOutput.additionalContext // empty'
        }
        samples=(
            'credential leak found'
            'メモしておいて'
            'incident 7'
            '書いた直後'
            'どうする？ (1)'
            '放置している'
            'behavioral remember'
            '復元できない'
            'create a script'
            'issue 化しとく？'
            '沈黙が続く'
        )
        pair_bad=0
        i=0
        while [ "$i" -lt "${#samples[@]}" ]; do
            j=0
            while [ "$j" -lt "${#samples[@]}" ]; do
                if [ "$i" -ne "$j" ]; then
                    prompt="${samples[$i]} ${samples[$j]}"
                    dev=$(reminder_of "$pairdir/admission_reminder.sh" "$prompt")
                    got=$(reminder_of "$CORE/admission_reminder.sh" "$prompt")
                    if [[ "$got" == "$dev" ]]; then
                        :
                    elif [[ "$got" == "値が漏れていれば"* && "$prompt" == *leak* ]]; then
                        :
                    elif [[ "$dev" == "既存検索先:"* && ( "$got" == "gh issue create"* || "$got" == "Structural rail へ昇格"* || "$got" == "Persistent backup path:"* ) ]]; then
                        :
                    else
                        fail "admission pair [$prompt] dev=[${dev%%$'\n'*}] head=[${got%%$'\n'*}]"
                        pair_bad=$((pair_bad + 1))
                    fi
                fi
                j=$((j + 1))
            done
            i=$((i + 1))
        done
        [ "$pair_bad" -eq 0 ] && pass "admission 110 pairs match dev except leak-first and 書こう"
    else
        fail "admission pairs: cannot read dev hook at 3922470"
    fi
else
    pass "admission pair check skipped (bash has no declare -A)"
fi

# --- 3. temporal_anchor: project age is a number -----------------------------
repo="$FIXTURE/repo"
git init -q "$repo"
GIT_AUTHOR_DATE='2020-01-01T12:00:00' GIT_COMMITTER_DATE='2020-01-01T12:00:00' \
    git -C "$repo" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m init
# Exercise the plugin, a legacy hooks-only copy and the same copy after sync.
flat="$FIXTURE/flat/hooks"
rotate="$FIXTURE/rotate"
mkdir -p "$rotate" "$flat"
cp "$CORE"/{lib,sops_edit_wrapper,temporal_anchor}.sh "$flat/"
touch -t 202001011200 "$repo/feedback_sample.md"
cat >"$rotate/sops" <<'SHIM'
#!/bin/bash
case "$1" in
    edit) echo edit >>"$TMPDIR/edits"; touch -t 202001010000 "$2" ;;
    exec-env)
        test -s "$TMPDIR"/credential_scrub_build.*/baseline || exit 1
        echo rebuild >>"$TMPDIR/builds"
        /bin/sh -c "$3" ;;
    *) exit 1 ;;
esac
SHIM
chmod +x "$rotate/sops" || exit 1
for layout in plugin legacy flat; do
    hooks="$flat"
    [[ "$layout" != plugin ]] || hooks="$CORE"
    if [[ "$layout" == flat ]]; then
        cp "$CORE/../lib/portable.sh" "$flat/"
        echo 'echo "${BASH_SOURCE[1]##*/}" >>"$TMPDIR/loads"' >>"$flat/portable.sh"
    fi
    tmp="$rotate/$layout"
    mkdir -p "$tmp"
    if [[ "$layout" == legacy ]]; then
        ln -s "$(command -v dirname)" "$tmp/dirname"
        ln -s "$(command -v mkdir)" "$tmp/mkdir"
        PATH="$tmp" "$BASH" -ec 'source "$1/lib.sh"; ! declare -F timeout >/dev/null' _ "$flat" \
            || fail "legacy lib.sh installed a timeout without a backend"
    fi
    out=$(printf '{"cwd":"%s"}' "$repo" | HARNESS_TEMPORAL_MEMORY_DIR="$repo" \
        TMPDIR="$tmp" bash "$hooks/temporal_anchor.sh" 2>"$tmp/err")
    if [[ "$out" =~ project\ age\*\*:\ [0-9]+\ days && "$out" == *'feedback_sample (2020-01-01)'* && ! -s "$tmp/err" ]]; then
        pass "temporal_anchor computes age and memory date ($layout)"
    else
        fail "temporal_anchor: missing age, date or unexpected stderr ($layout)"
    fi
    ln -s "$hooks/sops_edit_wrapper.sh" "$tmp/sops-rotate"
    printf 'FIXTURE: ENC[AES256_GCM,data:fake,type:str]\nsops:\n  version: 3.9.4\n' >"$tmp/test.enc.yaml"
    HOME="$tmp" python3 "$CORE/credential_scrub_build.py" --init-salt 2>/dev/null || exit 1
    for run in 1 2; do
        HOME="$tmp" BUILD_PY="$CORE/credential_scrub_build.py" \
        TMPDIR="$tmp" PATH="$rotate:$PATH" "$tmp/sops-rotate" "$tmp/test.enc.yaml" \
            >/dev/null || fail "sops-rotate run $run ($layout)"
    done
    [[ "$(cat "$tmp/edits" 2>/dev/null)" == $'edit\nedit' && "$(cat "$tmp/builds" 2>/dev/null)" == rebuild ]] \
        && pass "sops-rotate rebuilds only after mtime changes ($layout)" \
        || fail "sops-rotate did not edit twice and rebuild once ($layout)"
done
TMPDIR="$tmp" bash -c 'source "$1/lib.sh" && declare -F h_timeout >/dev/null' _ "$flat" \
    || fail "flat lib.sh did not load h_timeout"
[[ "$(cat "$tmp/loads" 2>/dev/null)" == $'temporal_anchor.sh\nsops-rotate\nsops-rotate\nlib.sh' ]] \
    && pass "flat hooks load the adjacent portable.sh" \
    || fail "missing flat portable.sh load"

# --- 4. preflight/phase gates honor a fresh ack ------------------------------
gate_rc() {  # $1 = hook, $2 = command; HOME is the fixture
    jq -cn --arg c "$2" '{tool_name:"Bash",tool_input:{command:$c}}' \
        | HOME="$FIXTURE/home" bash "$1" >/dev/null 2>&1
    echo $?
}
mkdir -p "$FIXTURE/home/.local/state/pipeline-preflight" "$FIXTURE/home/.local/state/phase-review"
cmd='vastai create instance 123'
[[ "$(gate_rc "$RAILS/pipeline_preflight_gate.sh" "$cmd")" == 2 ]] \
    && pass "pipeline_preflight_gate blocks without ack" \
    || fail "pipeline_preflight_gate did not block without ack"
touch "$FIXTURE/home/.local/state/pipeline-preflight/cloud-instance-create.ack"
[[ "$(gate_rc "$RAILS/pipeline_preflight_gate.sh" "$cmd")" == 0 ]] \
    && pass "pipeline_preflight_gate honors a fresh ack" \
    || fail "pipeline_preflight_gate ignored a fresh ack"
cmd='bash scripts/phase3_load.sh'
[[ "$(gate_rc "$RAILS/phase_review_gate.sh" "$cmd")" == 2 ]] \
    && pass "phase_review_gate blocks without ack" \
    || fail "phase_review_gate did not block without ack"
touch "$FIXTURE/home/.local/state/phase-review/phase3.ack"
[[ "$(gate_rc "$RAILS/phase_review_gate.sh" "$cmd")" == 0 ]] \
    && pass "phase_review_gate honors a fresh ack" \
    || fail "phase_review_gate ignored a fresh ack"

# --- 5. sanada_autobackup: layout and logical size on any userland -----------
sanada() {  # $1 = workdir, $2 = command; HOME is fresh per call
    local home="$FIXTURE/sanada-home-$RANDOM$RANDOM"
    mkdir -p "$home"
    jq -cn --arg c "$2" --arg w "$1" '{tool_input:{command:$c},cwd:$w}' \
        | HOME="$home" bash "$CORE/sanada_autobackup.sh" >/dev/null 2>&1
    printf '%s\n' "$home/sanada_backup_persistent"
}
work="$FIXTURE/sanada-work"
mkdir -p "$work/d"
printf 'a\n' >"$work/d/a"; printf 'b\n' >"$work/d/b"
bk=$(sanada "$work" 'rm -rf d/a d')   # file first, then its parent dir
if [[ -f "$(echo "$bk"/auto_*/tree/d/a)" && -f "$(echo "$bk"/auto_*/tree/d/b)" && ! -e "$(echo "$bk"/auto_*/tree/d/d)" ]]; then
    pass "sanada keeps dir layout when a child was backed up first"
else
    fail "sanada nested or lost the dir layout: $(cd "$bk" 2>/dev/null && find . -type f | tr '\n' ' ')"
fi
mkdir -p "$work/sparse"
# Numeric seek: GNU dd rejects BSD's lowercase `m` suffix.
dd if=/dev/zero of="$work/sparse/big" bs=1 count=0 seek=62914560 2>/dev/null
bk=$(sanada "$work" 'rm -rf sparse')  # 60 MiB logical, ~0 blocks allocated
if [[ "$(wc -c <"$work/sparse/big" 2>/dev/null | tr -d ' ')" != 62914560 ]]; then
    fail "could not create the 60 MiB sparse fixture"
elif [[ -n "$(find "$bk" -name big 2>/dev/null)" ]]; then
    fail "sanada copied a sparse dir past the 50 MiB logical cap"
else
    pass "sanada measures the logical size of a sparse dir"
fi

mkdir -p "$work/linked"
dd if=/dev/zero of="$work/linked/a" bs=1048576 count=30 2>/dev/null
ln "$work/linked/a" "$work/linked/b"  # one 30 MiB inode, two names
bk=$(sanada "$work" 'rm -rf linked')
copied_a=$(find "$bk" -name a 2>/dev/null | head -1)
if [[ "$(wc -c <"$work/linked/a" | tr -d ' ')" != 31457280 ]]; then
    fail "could not create the hard-linked fixture"
elif cp --version >/dev/null 2>&1; then
    # GNU cp -a keeps the link: 30 MiB written, under the cap, so it is copied.
    if [[ -n "$copied_a" && "$copied_a" -ef "${copied_a%/a}/b" ]]; then
        pass "sanada (GNU) backs up a hard-linked dir with the link kept"
    else
        fail "sanada (GNU) did not back up the hard-linked dir as one inode"
    fi
elif [[ -n "$copied_a" ]]; then
    fail "sanada (BSD) copied a hard-linked dir past the 50 MiB cap"
else
    pass "sanada (BSD) counts each hard link toward the cap"
fi
rm -rf "$work/linked"

mkdir -p "$work/slashed/sub"
printf 's\n' >"$work/slashed/sub/f"
bk=$(sanada "$work" 'rm -rf slashed//')
if [[ -f "$(echo "$bk"/auto_*/tree/slashed/sub/f)" ]]; then
    pass "sanada keeps the dir itself for a target with trailing slashes"
else
    fail "sanada lost the dir level for slashed//: $(cd "$bk" 2>/dev/null && find . -type f | tr '\n' ' ')"
fi

# A symlink copied by an earlier operand must not redirect a later copy out of
# BK_DIR (BSD has no --parents; mkdir -p and cp would follow it).
mkdir -p "$work/esc/d" "$work/esc/outside"
ln -s ../.. "$work/esc/d/link"
printf 'x\n' >"$work/esc/outside/x"
bk=$(sanada "$work/esc" 'rm -rf d d/link/esc/outside/x')
# A copy that followed the link lands inside the run dir too (tree/d/link is
# ../..), so require the one copy of x to be the flattened one, with its map row.
run=$(ls -d "$bk"/auto_* 2>/dev/null | head -1)
xs=$(find "$bk" -name '*x' -type f 2>/dev/null)
if [[ -n "$(printf '%s\n' "$xs" | grep -v "^$run/flattened/" | grep .)" ]]; then
    fail "sanada wrote a copy through a copied symlink: $xs"
elif [[ "$(printf '%s\n' "$xs" | grep -c .)" != 1 ]] \
     || ! grep -q "^${xs##*/}	.*/esc/d/link/esc/outside/x\$" "$run/flattened.tsv" 2>/dev/null; then
    fail "sanada skipped the target behind a copied symlink"
else
    pass "sanada keeps a copy behind a copied symlink inside BK_DIR"
fi

# Fallback names are flattened (a/b and a_b meet); neither copy may overwrite
# the other, and each records where it came from.
mkdir -p "$work/col/d" "$work/col/a"
ln -s .. "$work/col/d/link"
printf 'underscore\n' >"$work/col/a_b"
printf 'nested\n' >"$work/col/a/b"
bk=$(sanada "$work/col" 'rm -rf d d/link/a_b d/link/a/b')
flat=$(cat "$bk"/auto_*/flattened/*-d_link_a_b 2>/dev/null | sort | tr '\n' ' ')
if [[ "$flat" != "nested underscore " ]]; then
    fail "sanada flattened copies overwrote each other: '$flat'"
elif (( $(grep -c "$work/col/d/link/a" "$bk"/auto_*/flattened.tsv 2>/dev/null || echo 0) != 2 )); then
    fail "sanada did not record the origin of each flattened copy"
else
    pass "sanada keeps colliding flattened copies apart and records origins"
fi

# Normal copies cannot reach the flattened copies or their map, in any order and
# whatever the target is named: `./flattened.tsv`, `flattened/x` or `.` itself.
mkdir -p "$work/res/d" "$work/res/flattened"
ln -s .. "$work/res/d/link"
printf 'mine\n' >"$work/res/flattened.tsv"
printf 'mine-too\n' >"$work/res/flattened/x"
printf 'flat\n' >"$work/res/f"
for order in 'd d/link/f ./flattened.tsv flattened/x' './flattened.tsv flattened/x d d/link/f' 'd d/link/f .'; do
    bk=$(sanada "$work/res" "rm -rf $order")
    run=$(ls -d "$bk"/auto_* 2>/dev/null | head -1)
    if [[ -z "$run" ]]; then
        fail "sanada made no backup for 'rm -rf $order'"
    elif grep -q mine "$run/flattened.tsv" 2>/dev/null || [[ -e "$run/flattened/x" ]]; then
        fail "sanada let a normal copy into its flattened area for 'rm -rf $order'"
    elif ! grep -q "/res/d/link/f\$" "$run/flattened.tsv" 2>/dev/null \
         || ! grep -qx flat "$run/flattened/$(cut -f1 "$run/flattened.tsv" | head -1)" 2>/dev/null; then
        fail "sanada lost the flattened d/link/f for 'rm -rf $order'"
    elif [[ "$(cat "$run/tree/flattened.tsv" 2>/dev/null)" != mine ]] \
         || [[ "$(cat "$run/tree/flattened/x" 2>/dev/null)" != mine-too ]]; then
        fail "sanada lost the user's own flattened* files for 'rm -rf $order'"
    else
        pass "sanada keeps its map apart from normal copies ('rm -rf $order')"
    fi
done

# The map records the absolute origin; a credential-shaped ancestor of the
# working directory (never seen by the relative-path screen) must not reach it.
shaped="ghp_$(printf 'Z%.0s' $(seq 1 30))"
mkdir -p "$work/$shaped/cr/d"
ln -s .. "$work/$shaped/cr/d/link"
printf 'f\n' >"$work/$shaped/cr/f"
bk=$(sanada "$work/$shaped/cr" 'rm -rf d d/link/f')
if grep -rqs "ghp_" "$bk"/auto_*/flattened.tsv 2>/dev/null; then
    fail "sanada wrote a credential-shaped origin into flattened.tsv"
elif [[ -n "$(ls -A "$bk"/auto_*/flattened 2>/dev/null)" ]]; then
    fail "sanada kept a flattened copy without its map entry"
else
    pass "sanada screens the absolute origin before the flattened map"
fi

# Map records stay one per line whatever the origin holds: TAB, newline and
# backslash are escaped (\t, \n, \\) so the origin can be restored exactly.
odd="$work/odd"$'\t'"tab"$'\n'"nl\\bs"$'\n'   # a trailing newline too
mkdir -p "$odd/d"
ln -s .. "$odd/d/link"
printf 'odd\n' >"$odd/f"
bk=$(sanada "$odd" 'rm -rf d d/link/f')
want=$(cd "$odd" && pwd -P && printf x); want="${want%x}"; want="${want%$'\n'}/d/link/f"
want="${want//\\/\\\\}"; want="${want//$'\t'/\\t}"; want="${want//$'\n'/\\n}"
if [[ "$(cat "$bk"/auto_*/flattened.tsv 2>/dev/null | wc -l | tr -d ' ')" != 1 ]] \
   || [[ "$(cut -f2- "$bk"/auto_*/flattened.tsv 2>/dev/null)" != "$want" ]]; then
    fail "sanada map record for an origin with TAB/newline/backslash: $(cat "$bk"/auto_*/flattened.tsv 2>/dev/null)"
else
    pass "sanada escapes TAB, newline and backslash in the map"
fi

# A flattened name must fit one path component even behind a 255-byte name.
long=$(printf 'n%.0s' $(seq 1 255))
mkdir -p "$work/ln/real"
printf 'deep\n' >"$work/ln/real/f"
ln -s real "$work/ln/$long"   # `$long/` is flattened: the old name was 256 bytes
bk=$(sanada "$work/ln" "rm -rf $long/")
if grep -rqx deep "$bk" 2>/dev/null; then
    pass "sanada backs up behind a 255-byte name with a bounded flattened name"
else
    fail "sanada lost the target behind a 255-byte name"
fi

# `link/` names the directory behind a symlink: back up what is in it, which is
# what gets deleted, not just the link.
mkdir -p "$work/sl/real"
printf 'inside\n' >"$work/sl/real/f"
ln -s real "$work/sl/link"
bk=$(sanada "$work/sl" 'rm -rf link/')
if grep -rqx inside "$bk" 2>/dev/null; then
    pass "sanada backs up the contents behind 'link/'"
else
    fail "sanada saved only the symlink for 'rm -rf link/'"
fi

# The size check follows the cp in use: GNU du with BSD cp must count every link.
mixbin="$FIXTURE/mixed-bin"
mkdir -p "$mixbin"
cat >"$mixbin/du" <<'SHIM'
#!/bin/bash
# GNU-flavoured du: logs its flags, reports a tiny size.
echo "$1" >>"${0%/*}/du.log"
case "$1" in -s*b) for last; do :; done; printf '1\t%s\n' "$last" ;; *) exit 1 ;; esac
SHIM
cat >"$mixbin/cp" <<SHIM
#!/bin/bash
[ "\$1" = --version ] && exit 1   # look like BSD cp
exec $(command -v cp) "\$@"
SHIM
chmod +x "$mixbin/du" "$mixbin/cp"
mkdir -p "$work/mixed/tree"
printf 'x\n' >"$work/mixed/tree/f"
PATH="$mixbin:$PATH" sanada "$work/mixed" 'rm -rf tree' >/dev/null
if grep -qx -- '-slb' "$mixbin/du.log" 2>/dev/null; then
    pass "sanada counts hard links when cp is BSD, even with GNU du"
else
    fail "sanada sized a BSD copy with GNU du without -l: $(tr '\n' ' ' <"$mixbin/du.log" 2>/dev/null)"
fi

# A host without timeout must still back up, with or without Homebrew.
notimeout="$FIXTURE/no-timeout-bin"
mkdir -p "$notimeout"
real_timeout="$(command -v timeout || command -v gtimeout)"
for d in /usr/bin /bin /usr/sbin /sbin "$(dirname "$(command -v jq)")"; do
    for f in "$d"/*; do
        name="${f##*/}"
        [[ -x "$f" && ! -e "$notimeout/$name" && "$name" != timeout && "$name" != gtimeout ]] \
            && ln -s "$f" "$notimeout/$name"
    done
done
printf 'x\n' >"$work/target.txt"
for fallback in python3 gtimeout; do
    if [[ "$fallback" == gtimeout ]]; then
        # uutils coreutils dispatches on argv0, so use a wrapper instead of a symlink.
        printf '#!/bin/sh\nexec %s "$@"\n' "$real_timeout" >"$notimeout/gtimeout"
        chmod +x "$notimeout/gtimeout"
    fi
    home="$FIXTURE/$fallback-home"; mkdir -p "$home"
    jq -cn --arg w "$work" '{tool_input:{command:"rm target.txt"},cwd:$w}' \
        | HOME="$home" PATH="$notimeout" "$BASH" "$CORE/sanada_autobackup.sh" >/dev/null 2>&1
    if [[ -n "$(find "$home/sanada_backup_persistent" -name target.txt 2>/dev/null)" ]]; then
        pass "sanada backs up with the $fallback fallback"
    else
        fail "sanada skipped the backup with the $fallback fallback"
    fi
done

# --- 6. codex-cache-safe leaves the caller's fds alone -----------------------
# The generation lock used to take fd 9 by number; a caller passing fd 9 (for
# example `codex exec -o /dev/fd/9`) lost it.
chome="$FIXTURE/codex-home"
mkdir -p "$chome/.codex/plugins"
printf '[]\n' >"$chome/.codex/plugins/harness-local-inventory.json"
cat >"$FIXTURE/fake-codex" <<'FAKE'
#!/bin/bash
case "$*" in
  'plugin marketplace list --json') echo '{"marketplaces":[]}' ;;
  'plugin list --json'*) echo '{"installed":[]}' ;;
  'exec write-fd9') echo through-fd9 >&9; echo through-fd10 >&10 ;;
esac
FAKE
chmod +x "$FIXTURE/fake-codex"
HOME="$chome" CODEX_REAL_BIN="$FIXTURE/fake-codex" \
    "$ROOT/plugins/harness-core/bin/codex-cache-safe" exec write-fd9 \
    9>"$FIXTURE/fd9.out" 10>"$FIXTURE/fd10.out" >/dev/null 2>"$FIXTURE/fd9.err"
if [[ "$(cat "$FIXTURE/fd9.out" 2>/dev/null)" == through-fd9 &&
      "$(cat "$FIXTURE/fd10.out" 2>/dev/null)" == through-fd10 ]]; then
    pass "codex-cache-safe passes the caller's fds 9 and 10 through"
else
    fail "codex-cache-safe clobbered a caller fd: $(head -c 200 "$FIXTURE/fd9.err")"
fi

# --- 7. lib.sh reverse_lines (tac is GNU-only) -------------------------------
printf '1\n2\n3\n' >"$FIXTURE/lines"
got=$(bash -c 'source "$1/lib.sh"; reverse_lines "$2" | tr "\n" " "' _ "$CORE" "$FIXTURE/lines")
[[ "$got" == "3 2 1 " ]] && pass "reverse_lines reverses" || fail "reverse_lines gave [$got]"

# --- 8. hippocampus inject hooks keep their budget without timeout(1) ---------
# Before h_timeout both hooks exited 127 on a Mac without coreutils and injected nothing.
# A hooks-only copy (README manual install) has no portable.sh and uses timeout(1).
inj="$FIXTURE/inject"
mkdir -p "$inj/bin" "$inj/legacy-bin" "$inj/hooks-only"
for tool in jq python3 dirname mkdir cat; do
    ln -s "$(command -v "$tool")" "$inj/bin/$tool"
    ln -s "$(command -v "$tool")" "$inj/legacy-bin/$tool"
done
printf '#!/bin/sh\n[ "$1" = exec-env ] && exec /bin/sh -c "$3"\n' >"$inj/bin/sops"
cp "$inj/bin/sops" "$inj/legacy-bin/sops"
printf '#!/bin/sh\n/bin/cat >/dev/null; echo INJECTED\n' >"$inj/fast"
printf '#!/bin/sh\n: >"%s/started"; /bin/sleep 30; echo LATE\n' "$inj" >"$inj/slow"
chmod +x "$inj/bin/sops" "$inj/legacy-bin/sops" "$inj/fast" "$inj/slow"
printf 'fake: 1\n' >"$inj/fake.enc.yaml"
cp "$CORE"/{lib,ghost_inject,recent_topics_inject}.sh "$inj/hooks-only/"
layouts="plugin"
native_timeout=$(command -v timeout 2>/dev/null || command -v gtimeout 2>/dev/null || :)
if [[ -n "$native_timeout" ]]; then
    ln -s "$native_timeout" "$inj/legacy-bin/timeout"
    layouts="plugin hooks-only"
else
    pass "hooks-only inject case skipped (no timeout(1) on this runner)"
fi
for layout in $layouts; do
    dir="$CORE" path="$inj/bin"
    [[ $layout == plugin ]] || { dir="$inj/hooks-only"; path="$inj/legacy-bin"; }
    for hook in ghost_inject recent_topics_inject; do
        for py in fast slow; do
            rm -f "$inj/started"
            start=$(date +%s)
            out=$(printf '{"cwd":"%s"}' "$FIXTURE" | PATH="$path" \
                HARNESS_HIPPOCAMPUS_INJECT_DISABLE=0 HIPPOCAMPUS_PERSONAL_INJECT_DISABLE=0 \
                HARNESS_HIPPOCAMPUS_PYTHON="$inj/$py" HARNESS_HIPPOCAMPUS_SECRETS="$inj/fake.enc.yaml" \
                SOPS_AGE_KEY_FILE="$inj/fake.enc.yaml" HARNESS_GHOST_INJECT_SCRIPT="$inj/fake.enc.yaml" \
                HARNESS_RECENT_TOPICS_SCRIPT="$inj/fake.enc.yaml" "$BASH" "$dir/$hook.sh" 2>"$inj/err")
            rc=$? elapsed=$(( $(date +%s) - start ))
            if [[ $py == fast ]]; then
                [[ $rc == 0 && "$out" == *INJECTED* ]] \
                    && pass "$hook injects ($layout)" \
                    || fail "$hook ($layout) rc=$rc out=[$out] err=[$(head -c 200 "$inj/err")]"
            else
                [[ $rc == 0 && -z "$out" && -f "$inj/started" && $elapsed -lt 15 ]] \
                    && pass "$hook stops a slow inject at its budget ($layout)" \
                    || fail "$hook ($layout) slow inject rc=$rc elapsed=${elapsed}s started=$([[ -f "$inj/started" ]] && echo y || echo n) out=[$out]"
            fi
        done
    done
done

if [[ "$fails" -gt 0 ]]; then
    echo "test_portable_userland: $fails FAIL"
    exit 1
fi
echo "test_portable_userland: PASS"
