#!/bin/bash
# PreToolUse Bash hook: 真田 silent auto-backup (gh #35 — behavioral -> structural).
#
# Before a DESTRUCTIVE file command runs, silently snapshot the target(s) to
# ~/sanada_backup_persistent/. Structuralizes the global-CLAUDE.md 真田 protocol
# ("黙って backup を取る") so it no longer depends on the model remembering.
#
# Invariants:
#   - NEVER blocks; never exits non-zero. Insurance, not a guard. Always exit 0;
#     every fs op that could WALK a big tree (du/cp/find/chmod) is `timeout`-bounded.
#     (Basic stat/test/cd on a DEAD network mount can still block, but the user's own
#     command targeting that mount would block equally — the hook is not the added
#     bottleneck. codex #35 CRITICAL was the unbounded du/cp tree-walk, now bounded.)
#   - SILENT. No stdout. Mentioned only when a restore is needed ("こんなこともあろうかと").
#   - Backups are PRIVATE (umask 077 + chmod 700/go-rwx; copied files may hold secrets).
#   - Over-fire here is LOW-stakes (a harmless spurious copy), bounded by existence,
#     50MB/target cap, per-invocation file-count cap, glob-skip, and timeouts.
#
# Scope: rm / redirect-overwrite(> , >|) / sed -i / truncate / mv|cp (incl dir dest) /
# dd of= / tee / find -delete|-exec rm + git working-tree-destroying ops (reset --hard,
# clean -fdx [saves untracked], checkout/restore, stash drop|clear|pop [saves stash]).
# DB ops (DROP/TRUNCATE/DELETE) need a pg_dump and are OUT of scope here.

umask 077
source "$(dirname "$0")/lib.sh"
source "$(dirname "$0")/credential_patterns.sh"

# Cross-CLI: parse_tool_command reads Claude/Codex `.tool_input.command` AND Grok
# `.toolInput.command` — else the backup insurance silently no-ops under Grok.
HOOK_INPUT=$(cat)
CMD=$(parse_tool_command)
[ -z "$CMD" ] && exit 0
parse_tool_cwd || CWD=""
[ -n "$CWD" ] && cd "$CWD" 2>/dev/null

BK_ROOT="$HOME/sanada_backup_persistent"
MAX_BYTES=$((50 * 1024 * 1024))   # per-target size cap
MAX_FILES=60                      # per-invocation file-count cap (aggregate disk guard)
TO_FILE=5                         # timeout (s) for a single regular-file copy
TO_DIR=8                          # timeout (s) for directory size/copy
TS=$(date +%Y%m%d_%H%M%S)
# BK_DIR is DETERMINISTIC (computed in parent scope) so the end-of-script chmod can
# see it — the `printf | while` loops below run _backup in a SUBSHELL, so a lazily-
# assigned var would be lost. DISABLED is set if BK_ROOT is a symlink (codex #35-2:
# refuse to follow it into an arbitrary dir).
BK_DIR="$BK_ROOT/auto_${TS}_$$"
DISABLED=0
# refuse if the backup root, or a pre-existing BK_DIR, is a symlink / non-dir (codex
# #35-4: writes would follow it outside the intended tree). Checked in parent scope
# so DISABLED propagates into the subshell `| while` loops.
[ -L "$BK_ROOT" ] && { DISABLED=1; hook_log "sanada_autobackup" "BK_ROOT is a symlink — refusing"; }
[ -L "$BK_DIR" ] && { DISABLED=1; hook_log "sanada_autobackup" "BK_DIR is a symlink — refusing"; }
[ -e "$BK_DIR" ] && [ ! -d "$BK_DIR" ] && DISABLED=1

# GNU coreutils and BSD/macOS userland spell file metadata differently. Probe once
# instead of retrying each call: a retry after a GNU timeout would double the bound.
if du -sb /dev/null >/dev/null 2>&1; then _DU_GNU=1; else _DU_GNU=0; fi
if cp --version >/dev/null 2>&1; then _CP_GNU=1; else _CP_GNU=0; fi   # GNU-only flag
_mode() { stat -c %a -- "$1" 2>/dev/null || stat -f %Lp -- "$1" 2>/dev/null; }
_fsize() { stat -c %s -- "$1" 2>/dev/null || stat -f %z -- "$1" 2>/dev/null || echo 0; }
# Size what the copy will write. GNU cp -a keeps hard links (one copy per inode);
# BSD cp -a copies every name, so count each link then (du -l, in both dus). This
# follows the cp in use, not the du: a PATH can mix GNU du with BSD cp.
if [ "$_CP_GNU" = 1 ]; then _DU_LINKS=; else _DU_LINKS=l; fi
_du_bytes() {     # $1 = timeout (s), $2 = path; prints bytes, or nothing on error/timeout
    if [ "$_DU_GNU" = 1 ]; then
        timeout "$1" du -s${_DU_LINKS}b -- "$2" 2>/dev/null | cut -f1
    else          # BSD du has no -b. -A is the apparent (logical) size like -b; a sparse or
                  # compressed file allocates fewer blocks and would slip past the caps.
        timeout "$1" du -A${_DU_LINKS}sk -- "$2" 2>/dev/null | awk '{print $1 * 1024}'
    fi
}

# Layout of one run: tree/<path> keeps each target's own path (as GNU --parents
# does); flattened/ holds copies that cannot, with flattened.tsv mapping each back
# to its origin. A target's path only ever lands under tree/, so no operand, not
# even `.` or `./flattened.tsv`, can reach the flattened copies or their map.
TREE="$BK_DIR/tree"
FLAT="$BK_DIR/flattened"

_dest_has_symlink() {  # $1 = relative path; 0 if an existing component under TREE is a link
    local rest="$1" cur="$TREE" comp
    while [ -n "$rest" ]; do
        comp="${rest%%/*}"
        if [ "$comp" = "$rest" ]; then rest=""; else rest="${rest#*/}"; fi
        [ -z "$comp" ] && continue
        cur="$cur/$comp"
        [ -L "$cur" ] && return 0
        [ -e "$cur" ] || return 1   # nothing below a missing component exists yet
    done
    return 1
}

_copy() {         # $1 = timeout (s), $2 = path; keep the relative layout, as GNU --parents does
    local to="$1" p="$2" rel parent rc=1
    # Strip every trailing slash: BSD cp copies the contents of `dir/`, not dir.
    rel="$p"
    while [ "${rel%/}" != "$rel" ]; do rel="${rel%/}"; done
    if [ -z "$rel" ] || { [ "$rel" != "$p" ] && [ -L "$rel" ]; }; then
        # `link/` names the directory behind a symlink, and that is what was
        # measured and will be deleted. Copying `link` would save only the link;
        # the flattened copy below keeps the slash, so it copies the contents.
        rc=1
    elif _dest_has_symlink "$rel"; then
        # An earlier operand copied a symlink into TREE. Creating parents through
        # it (GNU --parents, or mkdir -p here) would write outside the backup.
        rc=1
    elif ! mkdir -p -- "$TREE" 2>/dev/null || [ -L "$TREE" ]; then
        rc=1
    elif [ "$_CP_GNU" = 1 ]; then
        timeout "$to" cp -a --parents -- "$p" "$TREE/" 2>/dev/null; rc=$?
    else
        # BSD cp has no --parents. `..` is already rejected, so $p stays under
        # TREE. Copy into the parent, not onto $TREE/$p: when an earlier target
        # already created $TREE/$p, cp would nest the tree deeper.
        parent="$TREE/$(dirname -- "$rel")"
        mkdir -p -- "$parent" 2>/dev/null \
            && { timeout "$to" cp -a -- "$rel" "$parent/" 2>/dev/null; rc=$?; }
    fi
    [ "$rc" = 0 ] && return 0
    # A timeout means the tree is too slow to copy: a second copy to the flattened
    # name would only add another full window to this pre-tool hook.
    [ "$rc" = 124 ] && return 1
    _copy_flat "$to" "$p"
}

_copy_flat() {    # $1 = timeout (s), $2 = path as given; copy to a fresh flattened name
    local to="$1" p="$2" flat dest n=1 origin entry
    # The map records the full origin, not the path _backup screened: a working
    # directory whose ancestors look like a credential must not land in it.
    if [ "${p#/}" != "$p" ]; then
        origin="$p"
    else
        # $(...) drops every trailing newline, and a directory name may end in
        # one: read past a sentinel, then drop it and pwd's own newline only.
        origin=$(pwd -P && printf x) || return 1
        origin="${origin%x}"; origin="${origin%$'\n'}/$p"
    fi
    if credential_label_has_shape "$origin"; then
        hook_log "sanada_autobackup" "credential-shaped origin: flattened backup suppressed: $(credential_redact_text "$origin")"
        return 1
    fi
    [ -L "$FLAT" ] && return 1
    mkdir -p -- "$FLAT" 2>/dev/null || return 1
    # A sequence number keeps names unique (flattening a/b and a_b would meet);
    # the hint is ASCII and at most 80 bytes, so the name always fits one path
    # component (255 bytes) however long the path. flattened.tsv keeps the path.
    flat=$(printf '%s' "$p" | LC_ALL=C tr -c 'A-Za-z0-9._-' '_' | tail -c 80)
    dest="$FLAT/$n-$flat"
    while [ -e "$dest" ] || [ -L "$dest" ]; do n=$((n + 1)); dest="$FLAT/$n-$flat"; done
    # One record per line: the origin escapes \ as \\, TAB as \t and newline as \n
    # (a directory name may hold either), so every path maps back exactly.
    entry="${origin//\\/\\\\}"; entry="${entry//$'\t'/\\t}"; entry="${entry//$'\n'/\\n}"
    # Cleanup is bounded like the copy: this runs before the tool call.
    timeout "$to" cp -a -- "$p" "$dest" 2>/dev/null || { timeout 5 rm -rf -- "$dest" 2>/dev/null; return 1; }
    # A copy is only a backup with its map entry: the name alone cannot restore
    # the path. If the entry cannot be written, drop the copy and report failure.
    if ! printf '%s\t%s\n' "${dest##*/}" "$entry" >>"$BK_DIR/flattened.tsv" 2>/dev/null; then
        timeout 5 rm -rf -- "$dest" 2>/dev/null
        hook_log "sanada_autobackup" "flattened map not written: copy dropped: $(credential_redact_text "$origin")"
        return 1
    fi
    return 0
}

_ensure_dir() {   # returns 0 ONLY if BK_DIR is a safe (real, non-symlink) private dir
    [ "$DISABLED" = 1 ] && return 1
    [ -d "$BK_DIR" ] || mkdir -p "$BK_DIR" 2>/dev/null
    chmod 700 "$BK_ROOT" "$BK_DIR" 2>/dev/null    # always (codex #35-5: a pre-existing dir was left un-tightened)
    # success ONLY if it is a real non-symlink dir whose mode is VERIFIED 700 (codex
    # #35-6: don't write secrets if chmod silently failed / was ineffective).
    [ -d "$BK_DIR" ] && [ ! -L "$BK_DIR" ] && [ "$(_mode "$BK_DIR")" = 700 ]
}

_cap_reached() {   # aggregate guard: stop after MAX_FILES copies this invocation
    [ "$DISABLED" = 0 ] || return 1
    local n; n=$(timeout 2 find "$BK_DIR" -type f 2>/dev/null | head -n $((MAX_FILES + 1)) | wc -l)
    [ "$n" -ge "$MAX_FILES" ]
}

TOTAL_CAP=$((200 * 1024 * 1024))   # per-invocation AGGREGATE byte budget (disk-fill guard)
MAX_DIR_FILES=5000                 # per-dir-target inode/file-count cap
_remaining() {     # bytes left under TOTAL_CAP for this invocation (0 if over)
    [ -d "$BK_DIR" ] || { echo "$TOTAL_CAP"; return; }
    local used; used=$(_du_bytes 2 "$BK_DIR")
    # An unmeasured backup dir is treated as full: a failed du must not reset the cap (#379).
    case "$used" in ''|*[!0-9]*) hook_log "sanada_autobackup" "du failed on $BK_DIR, budget treated as exhausted"; echo 0; return ;; esac
    local r=$((TOTAL_CAP - used)); [ "$r" -lt 0 ] && r=0; echo "$r"
}

_backup() {   # $1 = path to snapshot if it exists, named (no glob), size/time-bounded
    local p="$1" safe_p sz
    [ -z "$p" ] && return 0
    p="${p%\"}"; p="${p#\"}"; p="${p%\'}"; p="${p#\'}"          # strip surrounding quotes
    case "$p" in *[\*\?\[\]\{\}\$\~\`]*) return 0 ;; esac        # skip glob/expansion
    case "$p" in *..*) return 0 ;; esac                          # skip `..` (codex #35-2: cp --parents ../x escapes BK_DIR)
    [ -e "$p" ] || return 0
    # Issue #155: deletion/overwrite cannot eradicate a leaked value if this
    # hook recreates the plaintext in its persistent backup. Scan with the same
    # catalog as the transcript scrubber and fail closed on scan errors. Log the
    # path only; matched values never leave the credential path/name scanners.
    safe_p=$(credential_redact_text "$p")
    if credential_path_name_has_shape "$p" "$safe_p" \
        || credential_path_has_shape "$p"; then
        hook_log "sanada_autobackup" "credential-shaped target: backup suppressed: $safe_p"
        return 0
    fi
    _ensure_dir || return 0
    _cap_reached && { hook_log "sanada_autobackup" "cap: >=$MAX_FILES files, skip $p"; return 0; }
    local rem cap; rem=$(_remaining)
    [ "$rem" -le 0 ] && { hook_log "sanada_autobackup" "budget exhausted this run, skip $p"; return 0; }
    cap=$MAX_BYTES; [ "$rem" -lt "$cap" ] && cap=$rem   # never write past the remaining aggregate budget
    if [ -f "$p" ] && [ ! -L "$p" ]; then
        sz=$(_fsize "$p")                                          # cheap (no tree walk)
        [ "$sz" -gt "$cap" ] && { hook_log "sanada_autobackup" "skip (>cap/remaining): $p"; return 0; }
        _copy "$TO_FILE" "$p" || { hook_log "sanada_autobackup" "backup failed: $p"; return 0; }
    elif [ -d "$p" ] && [ ! -L "$p" ]; then
        sz=$(_du_bytes 3 "$p")                                     # bounded walk
        { [ -z "$sz" ] || [ "$sz" -gt "$cap" ]; } && { hook_log "sanada_autobackup" "skip dir (>cap/remaining/slow): $p"; return 0; }
        # inode guard: skip a dir with too many files (codex #35-8: 50MB can hold millions of tiny files)
        nf=$(timeout 2 find "$p" -type f 2>/dev/null | head -n $((MAX_DIR_FILES + 1)) | wc -l)
        [ "$nf" -gt "$MAX_DIR_FILES" ] && { hook_log "sanada_autobackup" "skip dir (>$MAX_DIR_FILES files): $p"; return 0; }
        _copy "$TO_DIR" "$p" || { hook_log "sanada_autobackup" "backup failed: $p"; return 0; }
    else
        return 0   # symlink / special: don't follow
    fi
    hook_log "sanada_autobackup" "backed up: $p"   # perms tightened once at script end (bounded)
}

# Normalize the clobber redirect `>|` to `>` FIRST, so the `|` in it is not mistaken
# for a pipe by the segment splitter below (which would strip the redirect target).
CMD_N=$(printf '%s' "$CMD" | sed -E 's/>\|/>/g')
# Split into segments on control operators; judge each by its leading verb so a mere
# mention/read (grep/echo/cat with these words as args) does not extract targets.
SEGMENTS=$(printf '%s' "$CMD_N" | sed -E 's/(\|\||&&)/\n/g; s/[;|]/\n/g')
while IFS= read -r seg; do
    [ -z "${seg//[[:space:]]/}" ] && continue

    # (R) redirect OVERWRITE — verb-independent. Neutralize append (`>>`), keep clobber
    # (`>|`) and fd/&  overwrites, then extract targets. Not `>>` (append).
    seg_r=$(printf '%s' "$seg" | sed -E 's/>>+/ __APPEND__ /g; s/>\|/> /g')
    printf '%s' "$seg_r" | grep -oE '([0-9]*|&)>[[:space:]]*[^[:space:]<>&|]+' | sed -E 's/^([0-9]*|&)>[[:space:]]*//' \
        | while IFS= read -r t; do _backup "$t"; done

    body=$(printf '%s' "$seg" | sed -E 's/^[[:space:]]*(env[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*[[:space:]]+)*//')
    v=$(printf '%s' "$body" | awk 'NR==1{print $1}'); v="${v##*/}"
    ops=$(printf '%s' "$body" | awk 'NR==1{for(i=2;i<=NF;i++) print $i}')

    case "$v" in
        rm)
            printf '%s' "$ops" | grep -vE '^-' | while IFS= read -r t; do _backup "$t"; done ;;
        truncate)
            # [+-@] spelled out: BSD grep rejects that range under a UTF-8 locale.
            printf '%s' "$ops" | grep -vE '^-|^[0-9]+[KMG]?$|^[-+,./0-9:;<=>?@]?%?[0-9]' | while IFS= read -r t; do _backup "$t"; done ;;
        sed)
            if printf '%s' "$body" | grep -qE '(^|[[:space:]])-i'; then
                printf '%s' "$ops" | grep -vE '^-' | while IFS= read -r t; do _backup "$t"; done
            fi ;;
        mv|cp|install)
            # back up the DESTINATION (last operand). If it is an existing dir and there
            # is a single source, the real overwrite target is dest/basename(src).
            d=$(printf '%s' "$ops" | grep -vE '^-' | tail -1)
            nsrc=$(printf '%s' "$ops" | grep -vE '^-' | wc -l)
            if [ -d "$d" ] && [ "$nsrc" -eq 2 ]; then
                s=$(printf '%s' "$ops" | grep -vE '^-' | head -1)
                _backup "${d%/}/$(basename "$s")"
            else
                _backup "$d"
            fi ;;
        dd)
            printf '%s' "$body" | grep -oE 'of=[^[:space:]]+' | sed 's/^of=//' | while IFS= read -r t; do _backup "$t"; done ;;
        tee)
            if ! printf '%s' "$body" | grep -qE '(^|[[:space:]])(-a|--append)([[:space:]]|$)'; then
                printf '%s' "$ops" | grep -vE '^-' | while IFS= read -r t; do _backup "$t"; done
            fi ;;
        find)
            if printf '%s' "$body" | grep -qE '(-delete([[:space:]]|$)|-exec[[:space:]]+rm)'; then
                root=$(printf '%s' "$ops" | grep -vE '^-' | head -1); [ -n "$root" ] && _backup "$root"
            fi ;;
        git)
            sub=$(printf '%s' "$ops" | grep -vE '^-' | head -1)
            # honor DISABLED (codex #35-3: git writes must not run when BK_ROOT is a
            # symlink) and bound rev-parse with a timeout (no unbounded git/fs op).
            if [ "$DISABLED" = 0 ] && timeout 3 git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
                case "$sub" in
                    reset|checkout|restore)
                        if printf '%s' "$body" | grep -qE 'reset[[:space:]].*--hard|checkout([[:space:]]|$)|restore([[:space:]]|$)'; then
                            _ensure_dir || continue; rem=$(_remaining); [ "$rem" -le 0 ] && continue
                            timeout 5 git diff HEAD 2>/dev/null | head -c "$rem" > "$BK_DIR/git_worktree_$$.patch"
                            timeout 5 git status --porcelain 2>/dev/null | head -c 1000000 > "$BK_DIR/git_status_$$.txt"
                            hook_log "sanada_autobackup" "git worktree patch saved (reset/checkout/restore)"
                        fi ;;
                    clean)
                        if printf '%s' "$body" | grep -qE 'clean[[:space:]].*-[a-zA-Z]*f'; then
                            _ensure_dir || continue; rem=$(_remaining); [ "$rem" -le 0 ] && continue
                            # clean destroys untracked (+ignored with -x); tar them (bounded)
                            # --null -T - reads a NUL-delimited file list (no xargs, no option injection from hostile filenames)
                            timeout "$TO_DIR" bash -c 'git ls-files -o --exclude-standard -z | tar --null -T - -cf - 2>/dev/null | head -c '"$rem"' > "'"$BK_DIR"'/untracked_$$.tar"' 2>/dev/null
                            timeout 5 git status --porcelain 2>/dev/null | head -c 1000000 > "$BK_DIR/git_status_$$.txt"
                            hook_log "sanada_autobackup" "git clean: untracked tarred (size-capped)"
                        fi ;;
                    stash)
                        if printf '%s' "$body" | grep -qE 'stash[[:space:]]+(drop|clear|pop)'; then
                            _ensure_dir || continue; rem=$(_remaining); [ "$rem" -le 0 ] && continue
                            timeout 5 git stash list 2>/dev/null | head -c 1000000 > "$BK_DIR/stash_list_$$.txt"
                            # per-iteration remaining-budget check (codex #35-9: 20×50MB could blow TOTAL_CAP)
                            timeout 8 bash -c '
                              i=0; bk="'"$BK_DIR"'"; cap='"$TOTAL_CAP"'; mx='"$MAX_BYTES"'; gnu='"$_DU_GNU"'
                              git stash list --format=%gd 2>/dev/null | while read s; do
                                if [ "$gnu" = 1 ]; then used=$(du -sb "$bk" 2>/dev/null | cut -f1)
                                else used=$(du -Alsk "$bk" 2>/dev/null | awk "{print \$1 * 1024}"); fi
                                case "$used" in ""|*[!0-9]*) break ;; esac   # unmeasured = full (#379)
                                rem=$((cap - used)); [ "$rem" -le 0 ] && break
                                [ "$rem" -gt "$mx" ] && rem="$mx"
                                git stash show -p --include-untracked "$s" 2>/dev/null | head -c "$rem" > "$bk/stash_${i}_$$.patch"
                                i=$((i+1)); [ $i -ge 20 ] && break
                              done' 2>/dev/null
                            hook_log "sanada_autobackup" "git stash diffs saved before drop/clear/pop"
                        fi ;;
                esac
            fi ;;
    esac
done <<EOF
$SEGMENTS
EOF

# Tighten backup perms ONCE, bounded (codex #35-2: per-copy `chmod -R` was an
# unbounded recursive walk that could block). BK_DIR is small (<= MAX_FILES).
[ "$DISABLED" = 0 ] && [ -d "$BK_DIR" ] && timeout 3 chmod -R go-rwx "$BK_DIR" 2>/dev/null

exit 0
