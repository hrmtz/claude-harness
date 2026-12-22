#!/bin/bash
set -euo pipefail
export PATH=/usr/bin:/bin
portable="$(cd "$(dirname "$0")/../lib" && pwd)/portable.sh"
source "$portable"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"

fail() { printf 'FAIL %s\n' "$*" >&2; exit 1; }
expect_status() {
    local expected=$1 actual=0
    shift
    "$@" || actual=$?
    [[ "$actual" == "$expected" ]] || fail "$1 returned $actual, expected $expected"
}
wait_for_file() {
    local i=0
    while [[ ! -f "$1" ]]; do
        (( ++i <= 200 )) || fail "waiting for $1"
        sleep 0.025
    done
}

printf abc >"a file"
digest=ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad
[[ "$(h_sha256 'a file')" == "$digest" ]] || fail "file digest"
[[ "$(printf abc | h_sha256 -)" == "$digest" ]] || fail "stdin digest"
ln -s "a file" link
ln -s . dir
[[ "$(h_realpath link)" == "$(pwd -P)/a file" ]] || fail "symlink"
[[ "$(h_realpath dir/missing)" == "$(pwd -P)/missing" ]] || fail "missing leaf"
expect_status 1 h_realpath missing/leaf
python3 -I -c 'import os; os.utime("a file", (10, 1234567890.75))'
[[ "$(h_mtime link)" == 1234567890 ]] || fail "mtime"

expect_status 17 h_timeout 5s sh -c 'exit 17'
expect_status 0 h_timeout 0 sleep 0.2
expect_status 17 h_timeout 0s sh -c 'exit 17'
expect_status 125 h_timeout invalid true
expect_status 127 h_timeout 5 ./missing
[[ "$(printf abc | h_timeout 5 cat)" == abc ]] || fail "command stdin"
[[ "$(h_timeout 5 cat <(printf abc))" == abc ]] || fail "process substitution"
expect_status 124 h_timeout 0.5 sh -c 'echo $$ >pid; trap "" TERM; exec sleep 30'
[[ -s pid ]] && ! kill -0 "$(cat pid)" 2>/dev/null || fail "command survived deadline"

for sig in TERM INT; do
    expected=143
    [[ $sig != INT ]] || expected=130
    # A fresh Bash gives the foreground caller its own $$ and default traps.
    expect_status "$expected" "$BASH" -c '
        source "$1"
        h_timeout 0 sh -c "kill -$2 $$; sleep 1"
        echo AFTER
    ' _ "$portable" "$sig" >foreground
    [[ ! -s foreground ]] || fail "caller continued after $sig"

    expect_status "$expected" "$BASH" -c '
        source "$1"
        trap "echo HANDLED" "$2"
        h_timeout 0 sh -c "kill -$2 $$; sleep 1"
    ' _ "$portable" "$sig" >handled
    [[ "$(cat handled)" == HANDLED ]] || fail "saved $sig handler did not run"

    # A background function exposes a Bash PID via $!, distinct from the Python supervisor.
    for target in supervisor shell; do
        ready="$target-$sig"
        # Bash 3.2 ignores INT in asynchronous functions unless job control is on.
        if [[ $target == shell && $sig == INT ]]; then set -m; fi
        h_timeout 0 sh -c '
            trap "" TERM INT
            echo "$$ $PPID" >pids
            mv pids "$1"
            exec sleep 5
        ' sh "$ready" &
        runner=$!
        wait_for_file "$ready"
        read -r child supervisor <"$ready"
        pid=$supervisor
        [[ $target != shell ]] || pid=$runner
        kill -"$sig" "$pid"
        expect_status "$expected" wait "$runner"
        if kill -0 "$child" 2>/dev/null; then
            kill -KILL "$child" 2>/dev/null || :
            fail "command survived $sig to $target"
        fi
    done
done
set +m

# Keep the first holder inside its critical section until the second is waiting.
h_lock lock sh -c '
    touch held
    i=0
    while [ ! -f release ]; do
        i=$((i + 1)); [ "$i" -le 200 ] || exit 1
        sleep 0.025
    done
' &
first=$!
wait_for_file held
h_lock lock touch acquired &
second=$!
sleep 0.2
[[ ! -e acquired ]] || fail "overlapping lock holders"
touch release
wait "$first"
wait "$second"
[[ -f acquired ]] || fail "lock not released"
expect_status 23 h_lock lock sh -c 'exit 23'

# Two independent open descriptions of one file, as used by Formation.
(
    h_flock -s 201
    h_flock -s 202 0
    expect_status 1 h_flock -x 202 0.1
    h_flock -u 201
    h_flock -x 202 0
    expect_status 1 h_flock -s 201 0
) 201<lock 202>>lock
h_flock -x 201 0 201>>lock

# The child can finish only after the caller returns and creates the marker.
h_detach python3 -I -c '
import os, time
assert os.getpid() == os.getsid(0)
assert all(os.path.samestat(os.fstat(fd), os.stat(os.devnull)) for fd in (0, 1, 2))
for _ in range(200):
    if os.path.exists("returned"):
        open("done", "w").close()
        break
    time.sleep(0.025)
'
touch returned
wait_for_file done

mkdir edit
printf 'a b\n' >"edit/a file"
chmod 700 "edit/a file"
h_sed_inplace "edit/a file" 's/b/c/'
[[ "$(cat 'edit/a file')" == "a c" && -x "edit/a file" ]] || fail "sed edit or mode"
if h_sed_inplace "edit/a file" 's/b' 2>/dev/null; then fail "invalid expression accepted"; fi
[[ "$(cat 'edit/a file')" == "a c" && "$(ls -A edit)" == "a file" ]] || fail "sed failure cleanup"

export TZ=EST5
[[ "$(h_date_parse 1234567890)" == 1234567890 && "$(h_date_parse @0)" == 0 ]] || fail "epoch"
[[ "$(h_date_parse 1970-01-02)" == 104400 ]] || fail "local midnight"
[[ "$(h_date_parse 1970-01-02T00:00:00Z)" == 86400 ]] || fail "UTC timestamp"
before=$(date +%s)
later=$(h_date_parse '+30 minutes')
(( before + 1800 <= later && later <= $(date +%s) + 1800 )) || fail "relative minutes"
if h_date_parse invalid 2>/dev/null; then fail "invalid date accepted"; fi

echo "test_portable_helpers: PASS"
