#!/bin/bash
# Exercise the exact commands passed to tmux with harmless launchers.
set -euo pipefail
trap 'echo "FAIL: test_worker_memory line $LINENO" >&2' ERR
HERE="$(cd "$(dirname "$0")" && pwd)"
# Physical path: spawn resolves the briefing, and macOS temp dirs sit behind /var.
work="$(cd "$(mktemp -d)" && pwd -P)"
# Linux checks the address space limit. macOS binds a footprint monitor to the
# worker pane, so there each launch runs in a pane of a private tmux server (#878).
fixture_pane=%99 fixture_socket= real_tmux=
if [[ "$OSTYPE" == darwin* ]]; then
  real_tmux="$(type -P tmux)" || { echo "tmux required on macOS" >&2; exit 1; }
  fixture_socket="$work/pane.sock"
fi
stop_fixture_server() {
  # Only the server this test started, on its own socket. Never the live one.
  [[ -z "$fixture_socket" || ! -S "$fixture_socket" ]] ||
    "$real_tmux" -S "${fixture_socket:?}" kill-server 2>/dev/null || true
}
trap 'stop_fixture_server; rm -r "$work"' EXIT
export HOME="$work" FORMATION_HOME="$work/form" FORMATION_TEST_FIXTURE=1
# The driver runs outside any fixture pane (#400: declare it, TMUX unset alone
# is not an operator when the suite itself runs inside a tmux pane).
export FORMATION_TEST_OPERATOR=1
export FORMATION_SELF=fixture-lead TMUX_TMPDIR="$work" PATH="$work:$PATH"
unset TMUX TMUX_PANE CLAUDE_CODE_AUTO_COMPACT_WINDOW FORMATION_CLAUDE_LEAN FORMATION_CLAUDE_MCP_CONFIG
export TMUX="$work/socket,4242,0"
unset GROK_HOME GROK_CONFIG GROK_CONFIG_PATH GROK_DEFAULT_MODEL GROK_AUTO_COMPACT_THRESHOLD_PERCENT
unset KIMI_CODE_HOME AGY_CLI_AUTO_COMPACT_OVERRIDE FORMATION_QWEN_ENDPOINT
unset QWEN_PROBE_REPLY QWEN_PROBE_RC QWEN_CHECK_RC
source "$HERE/../bin/formation"
printf 'input\n' | /bin/bash "$LIB_DIR/worker_memory.sh" 256 /bin/bash -c \
  'read -r marker && [[ "$marker" == input && "$1" == "\$HOME" ]]' _ '$HOME'
printf '# fixture\n' >"$work/brief.md"
printf '#!/bin/bash\nexit 1\n' >"$work/systemd-run"
cat >"$work/guard" <<'SH'
#!/bin/bash
[[ "$1" == --target-pane && "$2" == "$FIXTURE_PANE" ]] || exit 1
while [[ "$1" != -- ]]; do shift; done
printf '%s\0' "${@:2}" >"$HOME/argv"
printf '%s\n' "$PWD" "$(command -v formation)" >"$HOME/context"
printf '%s\n' "${CLAUDE_CONFIG_DIR-unset}" >"$HOME/config-dir"
printf '%s\n' "${CLAUDE_CODE_AUTO_COMPACT_WINDOW-unset}" >"$HOME/compact-window"
printf '%s\n' "${GROK_AUTO_COMPACT_THRESHOLD_PERCENT-unset}" "${AGY_CLI_AUTO_COMPACT_OVERRIDE-unset}" \
  "${KIMI_CODE_HOME-unset}" >"$HOME/other-windows"
printf '%s\n' "${GROK_HOME-unset}" >"$HOME/grok-home"
exec python3 -I - "${@:2}" <<'PY'
import mmap, os, resource, subprocess, sys
if sys.platform == "darwin":
    # The pane-bound monitor logs the limit it enforces before starting the worker.
    with open(os.environ["FORMATION_FOOTPRINT_LOG"]) as log:
        last = log.read().splitlines()[-1]
    assert last.startswith(
        f"formation: monitoring worker tree footprint, {os.environ['EXPECTED_MIB']} MiB every "), last
else:
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    expected = int(os.environ["EXPECTED_MIB"]) * 1024**2
    assert (soft, hard) == (expected, expected), (soft, hard, expected)
    # Reserve virtual space only. Never touch host-sized allocations.
    try:
        mmap.mmap(-1, expected, prot=0)
    except OSError:
        pass
    else:
        raise AssertionError("over-limit mapping succeeded")
    subprocess.run([sys.executable, "-I", "-c",
        f"import resource; assert resource.getrlimit(resource.RLIMIT_AS) == ({expected}, {expected})"],
        check=True)
if sys.argv[1] == os.path.join(os.environ["HOME"], "formation-qwen"):
    os.execv(sys.argv[1], sys.argv[1:])
PY
SH
printf '#!/bin/bash\nexit 99\n' >"$work/grok"
chmod +x "$work/guard" "$work/systemd-run" "$work/grok"
cp "$work/grok" "$work/agy"
cat >"$work/formation-qwen" <<'PY'
#!/usr/bin/env python3
import http.client, os, sys
from pathlib import Path
from unittest.mock import patch

home = Path.home()
with (home / "qwen.calls").open("ab") as log:
    for arg in sys.argv[1:]:
        log.write(os.fsencode(arg) + b"\0")
assert sys.argv[1] == "--endpoint"
endpoint, args = sys.argv[2], sys.argv[3:]
if args == ["--print-endpoint"]:
    print(os.getenv("QWEN_PROBE_REPLY", endpoint))
    sys.exit(int(os.getenv("QWEN_PROBE_RC", "0")))
assert Path(args[-1]).is_file()
if args[:-1] == ["--check"]:
    # Capture the HTTP client's actual dial target without opening a socket.
    with patch("socket.create_connection") as dial:
        http.client.HTTPConnection(endpoint).connect()
    with (home / "qwen.dials").open("a") as log:
        for call in dial.call_args_list:
            host, port = call.args[0]
            print(f"[{host}]:{port}" if ":" in host else f"{host}:{port}", file=log)
    sys.exit(int(os.getenv("QWEN_CHECK_RC", "0")))
assert len(args) == 1
PY
chmod +x "$work/formation-qwen"
cat >"$work/tmux" <<'SH'
#!/bin/bash
[[ "$1" == list-panes ]] || exit 1
# The macOS memory monitor proves its pane on the private fixture server only.
if [[ -n "${FIXTURE_SOCKET:-}" && "$*" == 'list-panes -a -F #{pid} #{pane_id} #{pane_pid} #{pane_dead}' ]]; then
  exec "$FIXTURE_TMUX" -S "$FIXTURE_SOCKET" "$@"
fi
echo "0|taken|taken"
SH
chmod +x "$work/tmux"
if [[ -n "$fixture_socket" ]]; then
  mkfifo "$work/pane.request" "$work/pane.reply"
  cat >"$work/pane-runner" <<'SH'
#!/bin/bash
# Run each launch from this pane with the caller's environment and directory.
pane_tmux="$TMUX" pane_id="$TMUX_PANE"
while IFS= read -r -d '' dir <"$1"; do
  rc=0
  (
    # shellcheck source=/dev/null
    source "$3"
    export TMUX="$pane_tmux" TMUX_PANE="$pane_id"
    cd "$dir" && exec bash "$4"
  ) 2>"$5" || rc=$?
  echo "$rc" >"$2"
done
SH
  env -u TMUX -u TMUX_PANE "$real_tmux" -S "$fixture_socket" -f /dev/null new-session -d -s fixture \
    "exec /bin/bash $(printf '%q ' "$work/pane-runner" "$work/pane.request" "$work/pane.reply" \
      "$work/pane.env" "$work/launch" "$work/pane.err")"
  fixture_pane="$("$real_tmux" -S "$fixture_socket" list-panes -t fixture -F '#{pane_id}')"
  export FIXTURE_TMUX="$real_tmux" FIXTURE_SOCKET="$fixture_socket"
fi
export FIXTURE_PANE="$fixture_pane"
run_launch() {
  if [[ -z "$fixture_socket" ]]; then
    bash "$work/launch"
    return
  fi
  local rc
  # shortcut: if the pane runner dies, these FIFO opens block until the job timeout; add a deadline if that ever happens.
  export -p >"$work/pane.env"
  printf '%s\0' "$PWD" >"$work/pane.request"
  read -r rc <"$work/pane.reply"
  [[ "$rc" == 0 ]] || cat "$work/pane.err" >&2
  return "$rc"
}
resolve_orchestrator_admission() { ORCHESTRATOR_MODEL=opus; }
resolve_cross_cli_guard() { echo "$work/guard"; }
codex_cache_preflight() { touch "$work/preflight"; CODEX_LAUNCH_BIN=codex; }
codex_start_gate() { [[ -s "$work/launch" ]]; }
start_mailbox_relay() { echo "$1 $2" >"$work/relay"; }
tmux_send_submit() {
  [[ "$1" == "$fixture_pane" && "$2" == "Formation bootstrap."*"Briefing: $briefing"* && -s "$work/launch" ]] || return 1
  [[ -z "${failed_submit:-}" ]] || return "$failed_submit"
  printf '%s' "$2" >"$work/submitted"
}
tmux_send_kimi_bootstrap() { :; }
sleep() { :; }
record_launch() {
  local LC_ALL=C
  printf '%s %s %d\n' "$cli" "$1" "${#2}" >>"$work/launch-bytes"
}
tmux() {
  [[ "$1" != -S ]] || shift 2
  case "$1" in
    new-window|split-window)
      rm -f "$work/launch" "$work/pending"
      if [[ "${!#}" == *'/worker_memory.sh '* ]]; then
        record_launch argv "${!#}"
        printf 'set -- %s\n%s\n' "$fixture_pane" "${!#}" >"$work/pending"
      fi
      touch "$work/pane-created"; echo "$fixture_pane" ;;
    send-keys|wait-for)
      if [[ "$1" == wait-for ]]; then
        [[ "$2" == -S && "$3" == "formation-$cli-$(registry_get fixture | jq -r .session_id)" ]] || return 1
      fi
      if [[ "$1" == wait-for || "$cli" == qwen ]]; then
        registry_get fixture | jq -e --arg cli "$cli" '.cli == $cli' >/dev/null || return 1
        case "${failed_launch:-}" in
          fail) return 1 ;;
          replaced)
            registry_remove fixture
            registry_add fixture %100 replacement "$work/brief.md" new-session "$cli"
            return 1 ;;
        esac
      fi
      if [[ "$1" == wait-for ]]; then
        mv "$work/pending" "$work/launch"
      else
        record_launch send-keys "$4"
        printf '%s\n' "$4" >"$work/launch"
      fi ;;
    kill-pane) echo "$3" >"$work/killed" ;;
    display-message) [[ "${!#}" != '#{pane_pid}' ]] || echo 17 ;;
    capture-pane) echo '│ >' ;;
  esac
}

# A long checkout also grows Claude's statusline command, even though its
# briefing is pasted separately. Exercise commands beyond the tty limit (#550).
(
  part="$(printf '%0180d' 0)"
  deep="$work/$part/$part/$part"
  mkdir -p "$deep"
  ln -s "$HERE/.." "$deep/plugin"
  SCRIPT_DIR="$deep/plugin/bin"
  LIB_DIR="$SCRIPT_DIR/../lib"
  cp "$work/brief.md" "$deep/brief file.md"
  passed=0
  for cli in grok agy claude; do
    cmd_spawn --cli "$cli" --model "trial model; false" "$deep/brief file.md" fixture 2>"$work/err"
    read -r measured route bytes < <(tail -n1 "$work/launch-bytes")
    echo "$measured $route long launch $bytes bytes"
    if [[ "$measured" == "$cli" && "$route" == argv && "$bytes" -ge 1024 ]]; then
      EXPECTED_MIB=8192 run_launch
      grep -Fqxz 'trial model; false' "$work/argv"
      if [[ "$cli" == claude ]]; then
        grep -Fqx "Briefing: $deep/brief file.md" "$work/submitted"
      fi
      passed=$((passed + 1))
    fi
    registry_remove fixture
  done
  echo "$passed/3 long launches passed as tmux arguments"
  [[ "$passed" == 3 ]]
  rm "$work/launch-bytes"
)

before="$(ulimit -Sv) $(ulimit -Hv)"
for cli in codex kimi claude; do
  options=()
  expected=8192
  if [[ "$cli" != codex ]]; then options=(--sandbox --memory-mib 256 --split); expected=256; fi
  FORMATION_QWEN_ENDPOINT=invalid cmd_spawn --cli "$cli" "${options[@]}" "$work/brief.md" fixture
  [[ "$(<"$work/launch")" != *--endpoint* && ! -e "$work/qwen.calls" ]]
  EXPECTED_MIB="$expected" run_launch
  mapfile -d '' -t argv <"$work/argv"
  [[ "${argv[0]}" == "$cli" ]]
  [[ "$(<"$work/other-windows")" == $'unset\nunset\nunset' ]]
  case "$cli" in
    codex)
      [[ ${#argv[@]} == 4 && "${argv[*]:1:2}" == '--no-daemon --dangerously-bypass-approvals-and-sandbox' ]]
      [[ "${argv[3]}" == "Formation hook check "* && "${argv[3]}" != *"brief.md"* ]]
      cp "$work/argv" "$work/codex.argv" ;;
    kimi) [[ ${#argv[@]} == 2 && "${argv[1]}" == -y ]] ;;
  esac
  [[ "$(<"$work/launch")" != *CLAUDE_CONFIG_DIR* ]]
  registry_get fixture | jq -e 'has("account") | not' >/dev/null
  registry_remove fixture
done

# Exercise the actual pane command with a stale pane environment. The window
# only changes the environment, so Claude's NUL-delimited argv must match.
check_compact_window() {
  local window="$1" source="$2"
  shift 2
  cmd_spawn --sandbox "$@" "$work/brief.md" fixture 2>"$work/err"
  CLAUDE_CODE_AUTO_COMPACT_WINDOW=999999 EXPECTED_MIB=8192 run_launch
  [[ "$(<"$work/compact-window")" == "$window" ]]
  grep -Fq "window=$window tokens (source=$source)" "$work/err"
  registry_remove fixture
}
check_compact_window 1000000 standard
cp "$work/argv" "$work/standard.argv"
check_compact_window 100000 --compact-window --compact-window 100000
cmp "$work/standard.argv" "$work/argv"
FORMATION_CLAUDE_LEAN=1 check_compact_window 400000 lean
cp "$work/argv" "$work/lean.argv"
FORMATION_CLAUDE_LEAN=1 CLAUDE_CODE_AUTO_COMPACT_WINDOW=250000 \
  check_compact_window 250000 CLAUDE_CODE_AUTO_COMPACT_WINDOW
cmp "$work/lean.argv" "$work/argv"
for window in 400000 1000000; do
  FORMATION_CLAUDE_LEAN=1 CLAUDE_CODE_AUTO_COMPACT_WINDOW=250000 \
    check_compact_window "$window" --compact-window --cli claude --compact-window "$window"
  cmp "$work/lean.argv" "$work/argv"
done

# Lean settings are per worker launch and do not replace hook settings.
mcp_file="$work/worker MCP; fixture.json"
printf '{"mcpServers":{}}\n' >"$mcp_file"
for mode in worker orchestrator; do
  options=()
  [[ "$mode" != orchestrator ]] || options=(--orchestrator)
  FORMATION_CLAUDE_LEAN=1 FORMATION_CLAUDE_MCP_CONFIG="$mcp_file" \
    cmd_spawn --cli claude "${options[@]}" "$work/brief.md" fixture
  EXPECTED_MIB=8192 run_launch
  mapfile -d '' -t argv <"$work/argv"
  if [[ "$mode" == worker ]]; then
    [[ "$(<"$work/launch")" == *"CLAUDE_CODE_AUTO_COMPACT_WINDOW=${CLAUDE_CODE_AUTO_COMPACT_WINDOW:-400000} "* ]]
    [[ " ${argv[*]} " == *' --strict-mcp-config '* ]]
    config_seen=0 settings_seen=0
    for ((i=0; i<${#argv[@]}; i++)); do
      case "${argv[i]}" in
        --mcp-config) [[ "${argv[i+1]}" == "$mcp_file" ]]; config_seen=1 ;;
        --settings)
          jq -e '.statusLine and (.enabledPlugins | length == 3)
            and .skillOverrides.calendar == "name-only" and (has("hooks") | not)' \
            <<<"${argv[i+1]}" >/dev/null
          settings_seen=1 ;;
      esac
    done
    [[ "$config_seen" == 1 && "$settings_seen" == 1 ]]
  else
    [[ " ${argv[*]} " != *' --strict-mcp-config '* ]]
    [[ " ${argv[*]} " != *' --mcp-config '* ]]
    [[ "$(<"$work/launch")" == *"CLAUDE_CODE_AUTO_COMPACT_WINDOW=${CLAUDE_CODE_AUTO_COMPACT_WINDOW:-1000000} "* ]]
    for ((i=0; i<${#argv[@]}; i++)); do
      if [[ "${argv[i]}" == --settings ]]; then
        jq -e '(has("enabledPlugins") or has("skillOverrides")) | not' \
          <<<"${argv[i+1]}" >/dev/null
      fi
    done
  fi
  registry_remove fixture
done

# Exercise the pane shell, including its inherited directory and real quoting.
primary="$work/.claude"
second="$work/Claude b: user's dir; false"
mkdir -p "$primary" "$work/.config/harness"
touch "$primary/.credentials.json"
jq -n --arg dir "$primary" '{accounts:[{label:"acct-a",config_dir:$dir}]}' \
  >"$work/.config/harness/claude_accounts.json"
cmd_claude_account init acct-b "$second" --role worker >/dev/null
touch "$second/.credentials.json"
check_account() {
  local expected_label="$1" expected_dir="$2"
  shift 2
  cmd_spawn --cli claude "$@" "$work/brief.md" fixture
  CLAUDE_CONFIG_DIR="$work/stale" EXPECTED_MIB=8192 run_launch
  [[ "$(<"$work/config-dir")" == "$expected_dir" ]]
  registry_get fixture | jq -e --arg label "$expected_label" \
    '.cli == "claude" and (.account // "") == $label' >/dev/null
  [[ "$(cmd_status)" == *"[claude${expected_label:+@$expected_label}]"* ]]
  registry_remove fixture
}
check_account "" unset --orchestrator --model opus
check_account acct-b "$second" --split
check_account acct-a unset --account acct-a
cmd_claude_account init acct-b "$second" --role orchestrator >/dev/null
check_account acct-b "$second" --orchestrator --model opus
check_account acct-a unset --orchestrator --model opus --account acct-a

# Codex resolves the model window itself. Keep both -c options before the fresh probe.
mapfile -d '' -t base <"$work/codex.argv"
cmd_spawn --cli codex --model 'test model; false' --effort high --compact-window 1000000 \
  "$work/brief.md" fixture 2>"$work/err"
EXPECTED_MIB=8192 run_launch
mapfile -d '' -t current <"$work/argv"
[[ "${current[9]}" == "Formation hook check "* && "${current[9]}" != "${base[3]}" ]]
printf '%s\0' "${base[@]:0:3}" -m 'test model; false' -c model_reasoning_effort=high \
  -c model_auto_compact_token_limit=1000000 "${current[9]}" | cmp - "$work/argv"
grep -Fq 'window=1000000 tokens (source=--compact-window)' "$work/err"
grep -Fq '90%' "$work/err"
registry_remove fixture

# Qwen receives the briefing path in the launch directory, after registration.
qwen_brief="$work/user's brief; false.md"
cp "$work/brief.md" "$qwen_brief"
check_qwen_endpoint() {
  local expected="$1"
  cmd_spawn --cli qwen --memory-mib 256 "$qwen_brief" fixture 2>"$work/err"
  (cd "$work" && FORMATION_QWEN_ENDPOINT=stale EXPECTED_MIB=256 run_launch)
  [[ "$(<"$work/context")" == "$PWD"$'\n'"$SCRIPT_DIR/formation" ]]
  printf '%s\0' --endpoint "$expected" --print-endpoint \
    --endpoint "$expected" --check "$qwen_brief" --endpoint "$expected" "$qwen_brief" | cmp - "$work/qwen.calls"
  printf '%s\n' "$expected" | cmp - "$work/qwen.dials"
  grep -Fq "endpoint=$expected " "$work/err"
  rm "$work/qwen.calls" "$work/qwen.dials"
}
mailbox_append previous fixture stale >/dev/null
check_qwen_endpoint 100.69.47.90:8084
registry_get fixture | jq -e '.cli == "qwen" and .model_family == "qwen" and
  .session_name == "qwen-fixture" and .exclusive_input == false' >/dev/null
[[ -z "$(mailbox_read fixture pane-99)" ]]
mailbox_append fixture-lead fixture followup >/dev/null
[[ "$(mailbox_read fixture pane-99 | jq -r .body)" == followup ]]
registry_remove fixture
for endpoint in 100.64.0.0:1 100.127.255.255:65535 127.0.0.1:18084 '[::1]:18084'; do
  FORMATION_QWEN_ENDPOINT="$endpoint" check_qwen_endpoint "$endpoint"
  registry_remove fixture
done
rm "$work/pane-created"
for bad in '' 100.63.255.255:8084 100.128.0.0:8084 192.168.0.1:8084 127.0.0.256:80 \
  127.0.0.01:80 localhost:8084 '[::2]:8084' 127.0.0.1 127.0.0.1: 127.0.0.1:http \
  127.0.0.1:0 127.0.0.1:65536 '127.0.0.1:80;false' $'127.0.0.1:80\n'; do
  rc=0
  (FORMATION_QWEN_ENDPOINT="$bad" cmd_spawn --cli qwen "$qwen_brief" fixture) 2>"$work/err" || rc=$?
  [[ "$rc" == 2 && ! -e "$work/qwen.calls" && ! -e "$work/pane-created" && ! -s "$REGISTRY" ]]
  grep -Fq FORMATION_QWEN_ENDPOINT "$work/err"
done
# A failed or mismatched probe must not give the adapter a briefing or run --check.
for probe in QWEN_PROBE_RC=1 QWEN_PROBE_REPLY=100.69.47.90:8084; do
  rc=0
  (export "$probe"; FORMATION_QWEN_ENDPOINT=127.0.0.1:18084 cmd_spawn --cli qwen "$qwen_brief" fixture) 2>"$work/err" || rc=$?
  [[ "$rc" == 2 && ! -e "$work/qwen.dials" && ! -e "$work/pane-created" && ! -s "$REGISTRY" ]]
  printf '%s\0' --endpoint 127.0.0.1:18084 --print-endpoint | cmp - "$work/qwen.calls"
  rm "$work/qwen.calls"
done
for name in taken pane-99 ../outside; do
  rc=0
  (cmd_spawn --cli qwen "$qwen_brief" "$name") 2>"$work/err" || rc=$?
  [[ "$rc" == 2 && ! -e "$work/pane-created" && ! -s "$REGISTRY" ]]
done
for flag in --bypass-sandbox --exclusive-input --orchestrator '--model fake' '--effort low' '--compact-window 250000'; do
  read -r -a options <<<"$flag"
  rc=0
  (cmd_spawn --cli qwen "${options[@]}" "$qwen_brief" fixture) 2>"$work/err" || rc=$?
  [[ "$rc" == 2 && ! -e "$work/pane-created" && ! -s "$REGISTRY" ]]
done
rc=0
(QWEN_CHECK_RC=75 cmd_spawn --cli qwen "$qwen_brief" fixture) 2>"$work/err" || rc=$?
[[ "$rc" == 75 && ! -e "$work/pane-created" && ! -s "$REGISTRY" ]]
rc=0
(PATH="$work/missing" cmd_spawn --cli qwen "$qwen_brief" fixture) 2>"$work/err" || rc=$?
[[ "$rc" == 2 && ! -e "$work/pane-created" && ! -s "$REGISTRY" ]]
grep -q 'formation-qwen adapter' "$work/err"

# Without --compact-window even a broken managed layer must not affect launch.
mkdir -p "$work/etc/grok"
printf '[broken\n' >"$work/etc/grok/requirements.toml"
# Grok takes one positional bootstrap. Exercise actual shell quoting (#378).
for mode in default explicit; do
  options=()
  model='grok trial; false'
  if [[ "$mode" == explicit ]]; then
    options=(--bypass-sandbox --split --exclusive-input --model "$model")
  fi
  FORMATION_QWEN_ENDPOINT=invalid cmd_spawn --cli grok "${options[@]}" "$work/brief.md" fixture
  EXPECTED_MIB=8192 run_launch
  mapfile -d '' -t argv <"$work/argv"
  [[ "${argv[0]}" == "$work/grok" && "${argv[*]:1:4}" == '--no-leader --always-approve --sandbox disabled' ]]
  [[ "$(<"$work/other-windows")" == $'unset\nunset\nunset' ]]
  [[ "$(<"$work/grok-home")" == unset ]]
  if [[ "$mode" == explicit ]]; then
    [[ ${#argv[@]} == 8 && "${argv[5]}" == -m && "${argv[6]}" == "$model" ]]
    cp "$work/argv" "$work/grok.argv"
  else
    [[ ${#argv[@]} == 6 ]]
  fi
  [[ "${argv[-1]}" == "Formation bootstrap."*"identity is 'fixture'"*"Briefing: $work/brief.md"*"formation report"* ]]
  registry_get fixture | jq -e --arg mode "$mode" --arg pane "$fixture_pane" '
    .cli == "grok" and .session_name == "grok-fixture" and .pane_id == $pane
    and .parent_id == "fixture-lead" and .exclusive_input == ($mode == "explicit")' >/dev/null
  registry_remove fixture
done

rm "$work/etc/grok/requirements.toml"

# The selected context_window drives conversion, not the largest offered size.
mkdir "$work/.grok"
printf '{"models":{"grok trial; false":{"info":{"context_window":256000,"context_windows":[256000,500000]}}}}\n' \
  >"$work/.grok/models_cache.json"
check_grok_window() {
  local tokens="$1" capacity="$2" percent="$3"
  shift 3
  cmd_spawn --compact-window "$tokens" --cli grok "$@" "$work/brief.md" fixture 2>"$work/err"
  GROK_HOME="$work/stale" GROK_AUTO_COMPACT_THRESHOLD_PERCENT=99 EXPECTED_MIB=8192 run_launch
  cmp "$work/grok.argv" "$work/argv"
  [[ "$(<"$work/grok-home")" == "${GROK_HOME:-$HOME/.grok}" ]]
  [[ "$(<"$work/other-windows")" == "$percent"$'\nunset\nunset' ]]
  grep -Fq "window=$tokens tokens (source=--compact-window)" "$work/err"
  grep -Fq "$percent% of $capacity" "$work/err"
  registry_remove fixture
}
GROK_DEFAULT_MODEL=unknown check_grok_window 100000 256000 39 --model "$model"
other_grok="$work/other user's Grok; false"
mkdir "$other_grok"
cp "$work/.grok/models_cache.json" "$other_grok/"
GROK_HOME="$other_grok" GROK_DEFAULT_MODEL="$model" check_grok_window 128000 256000 50
printf '[models]\ndefault = "%s"\n[model."%s"]\ncontext_window = 200000\n' "$model" "$model" \
  >"$work/.grok/config.toml"
check_grok_window 100000 200000 50
check_grok_window 200000 200000 100 --model "$model"

# agy must keep run_command in the pane and pass exactly one interactive prompt.
for mode in default gemini claude gpt unknown; do
  options=()
  model=gemini-4-neon-high
  expected_family=google
  if [[ "$mode" != default ]]; then
    case "$mode" in
      gemini) model=gemini-4-carbon-low ;;
      claude) model='claude-sonnet-5-5-low; false'; expected_family=anthropic ;;
      gpt) model=gpt-oss-120b; expected_family=openai ;;
      unknown) model=custom; expected_family=unknown ;;
    esac
    options=(--split --exclusive-input --model "$model" --effort low)
  fi
  FORMATION_QWEN_ENDPOINT=invalid cmd_spawn --cli agy "${options[@]}" "$work/brief.md" fixture 2>"$work/err"
  (cd "$work" && PATH="$work/with spaces:$work:/usr/bin:/bin" EXPECTED_MIB=8192 run_launch)
  [[ "$(<"$work/context")" == "$PWD"$'\n'"$SCRIPT_DIR/formation" ]]
  mapfile -d '' -t argv <"$work/argv"
  [[ "${argv[0]}" == "$work/agy" && "${argv[*]:1:3}" == '--no-server --dangerously-skip-permissions --model' ]]
  [[ "$(<"$work/other-windows")" == $'unset\nunset\nunset' ]]
  [[ "${argv[4]}" == "$model" && "${argv[-2]}" == -i ]]
  [[ "${argv[-1]}" == "Formation bootstrap."*"identity is 'fixture'"*"Briefing: $work/brief.md"*"formation report"* ]]
  if [[ "$mode" == default ]]; then
    [[ ${#argv[@]} == 7 ]]
  else
    [[ ${#argv[@]} == 9 && "${argv[*]:5:2}" == '--effort low' ]]
  fi
  if [[ "$expected_family" != google ]]; then
    grep -q 'WARNING.*not family google' "$work/err"
  else
    [[ "$(<"$work/err")" != *'not family google'* ]]
  fi
  registry_get fixture | jq -e --arg mode "$mode" --arg family "$expected_family" --arg pane "$fixture_pane" '
    .cli == "agy" and .model_family == $family and .session_name == "agy-fixture" and .pane_id == $pane
    and .parent_id == "fixture-lead" and .exclusive_input == ($mode != "default")' >/dev/null
  registry_remove fixture
  if [[ "$mode" == gemini ]]; then
    cp "$work/argv" "$work/agy.argv"
    cmd_spawn --cli agy "${options[@]}" --compact-window 400000 "$work/brief.md" fixture 2>"$work/err"
    (cd "$work" && AGY_CLI_AUTO_COMPACT_OVERRIDE=999999 EXPECTED_MIB=8192 run_launch)
    cmp "$work/agy.argv" "$work/argv"
    [[ "$(<"$work/context")" == "$PWD"$'\n'"$SCRIPT_DIR/formation" ]]
    [[ "$(<"$work/other-windows")" == $'unset\n400000\nunset' ]]
    grep -Fq 'window=400000 tokens (source=--compact-window)' "$work/err"
    registry_remove fixture
  fi
done
[[ "$(ulimit -Sv) $(ulimit -Hv)" == "$before" ]]
# Keep the ordinary fixture counts comparable with #550, excluding fault injection.
awk '{
  k = $1 " " $2
  if (!n[k]++ || $3 < min[k]) min[k] = $3
  if ($3 > max[k]) max[k] = $3
  if ($2 == "send-keys" && $1 != "kimi" && $1 != "qwen") bad = 1
}
END {
  for (k in n) printf "%s n=%d min=%d max=%d bytes\n", k, n[k], min[k], max[k]
  exit bad
}' "$work/launch-bytes" | sort
# An inherited lower soft limit must survive as a hard ceiling too. macOS
# enforces the footprint instead of RLIMIT_AS, so this is Linux only.
[[ -n "$fixture_socket" ]] || (ulimit -Sv 131072; EXPECTED_MIB=128 run_launch)
rm "$work/preflight" "$work/launch"
for cli in codex grok agy claude qwen; do
  for failed_launch in fail replaced; do
    rc=0
    rm -f "$work/killed"
    (cmd_spawn --cli "$cli" "$work/brief.md" fixture) 2>"$work/err" || rc=$?
    [[ "$rc" == 1 && "$(<"$work/killed")" == "$fixture_pane" && ! -e "$work/launch" ]]
    if [[ "$failed_launch" == replaced ]]; then
      registry_get fixture | jq -e '.session_id == "new-session"' >/dev/null
      registry_remove fixture
    fi
    [[ ! -s "$REGISTRY" ]]
  done
done
unset failed_launch
rm "$work/preflight"
echo 'PASS: 10/10 launch failures closed the original pane and preserved any replacement row'
for submit_rc in "$TMUX_SUBMIT_NOT_PASTED" "$TMUX_SUBMIT_PASTED_UNCONFIRMED"; do
  rm -f "$work/killed" "$work/relay"
  rc=0
  (failed_submit="$submit_rc" cmd_spawn --cli claude "$work/brief.md" fixture) 2>"$work/err" || rc=$?
  [[ "$rc" == "$submit_rc" ]]
  grep -Fq "seed submission failed (rc=$submit_rc)" "$work/err"
  if [[ "$rc" == "$TMUX_SUBMIT_PASTED_UNCONFIRMED" ]]; then
    # The seed may be running in the pane: keep and register it, never close it (#818).
    [[ ! -e "$work/killed" && "$(<"$work/relay")" == "fixture $fixture_pane" ]]
    registry_get fixture | jq -e --arg pane "$fixture_pane" '.pane_id == $pane' >/dev/null
    grep -Fq "seed unconfirmed: check pane $fixture_pane" "$work/err"
    registry_remove fixture
  else
    [[ "$(<"$work/killed")" == "$fixture_pane" && ! -e "$work/relay" && ! -s "$REGISTRY" ]]
    grep -Fq 'review any folder trust' "$work/err"
  fi
  [[ ! -s "$REGISTRY" ]]
  rm "$work/launch"
done
echo 'PASS: 2/2 Claude seed failures kept the submit status; only an unpasted seed closed the worker'
rc=0
(cmd_spawn --cli agy --effort bogus "$work/brief.md" fixture) 2>"$work/err" || rc=$?
[[ "$rc" == 2 && ! -e "$work/launch" && ! -s "$REGISTRY" ]]
grep -q -- '--effort' "$work/err"
rc=0
(PATH="$work/missing" cmd_spawn --cli agy "$work/brief.md" fixture) 2>"$work/err" || rc=$?
[[ "$rc" == 2 && ! -e "$work/launch" && ! -s "$REGISTRY" ]]
grep -q 'agy executable required' "$work/err"
# Malformed options must not silently turn a sandbox request into full access.
for flag in --model --task --effort; do
  rc=0
  (cmd_spawn --cli grok "$flag" --sandbox "$work/brief.md" fixture) 2>"$work/err" || rc=$?
  [[ "$rc" == 2 && ! -e "$work/launch" && ! -s "$REGISTRY" ]]
done
rc=0
(cmd_spawn --cli grok "$work/brief.md" fixture --sandbox) 2>"$work/err" || rc=$?
[[ "$rc" == 2 && ! -e "$work/launch" && ! -s "$REGISTRY" ]]
rc=0
(cmd_spawn --cli codex --memory-mib) 2>"$work/err" || rc=$?
[[ "$rc" == 2 && ! -e "$work/preflight" && ! -e "$work/launch" ]]
for bad in '' 0 -1 1.5 01 10G '1+2' '5;true' 99999999999999999999999; do
  rc=0
  (cmd_spawn --cli codex --memory-mib "$bad" "$work/brief.md" invalid) 2>"$work/err" || rc=$?
  [[ "$rc" == 2 && ! -e "$work/preflight" && ! -e "$work/launch" ]]
  grep -q -- '--memory-mib' "$work/err"
done
rm "$work/pane-created"
reject_compact_window() {
  local rc=0
  (cmd_spawn "$@") 2>"$work/err" || rc=$?
  [[ "$rc" == 2 && ! -e "$work/preflight" && ! -e "$work/pane-created" && ! -e "$work/launch" && ! -s "$REGISTRY" ]]
  grep -q -- '--compact-window' "$work/err"
}
reject_compact_window --compact-window
for bad in '' 0 -1 99999 1000001 0100000 1.5 250k '1+2' '100000;true' 99999999999999999999999 --sandbox; do
  reject_compact_window --compact-window "$bad" "$work/brief.md" invalid
done
for cli in claude codex kimi grok agy; do
  reject_compact_window --compact-window 250000 --cli "$cli" --host fixture "$work/brief.md" invalid
  reject_compact_window --cli "$cli" --orchestrator --compact-window 250000 "$work/brief.md" invalid
  reject_compact_window --cli "$cli" --compact-window 99999 "$work/brief.md" invalid
done
reject_compact_window --cli kimi --compact-window 250000 "$work/brief.md" invalid
grep -Fq KIMI_CODE_HOME "$work/err"
[[ ! -e "$work/.kimi-code" ]]
reject_compact_window --cli grok --model unknown --compact-window 100000 "$work/brief.md" invalid
reject_compact_window --cli grok --compact-window 200001 "$work/brief.md" invalid
GROK_HOME="$work/empty" reject_compact_window --cli grok --compact-window 100000 "$work/brief.md" invalid
GROK_CONFIG='{}' reject_compact_window --cli grok --compact-window 100000 "$work/brief.md" invalid
printf '[model."grok trial; false"]\ncontext_window = 400000\n' >"$work/.grok/managed_config.toml"
reject_compact_window --cli grok --compact-window 100000 "$work/brief.md" invalid
grep -Fq 'managed_config.toml' "$work/err"
for bad in 0 true '"200000"' 20000000 'malformed-value'; do
  printf '[model."grok trial; false"]\ncontext_window = %s\n' "$bad" >"$other_grok/config.toml"
  GROK_HOME="$other_grok" reject_compact_window --cli grok --model 'grok trial; false' \
    --compact-window 100000 "$work/brief.md" invalid
  [[ "$(<"$work/err")" != *'malformed-value'* ]]
done

# The rest exercises systemd-run and RLIMIT_AS, which worker_memory.sh never
# reaches on macOS: it hands every worker to the footprint monitor first.
if [[ -n "$fixture_socket" ]]; then
  echo 'SKIP: systemd-run and RLIMIT_AS fallback cases are Linux only'
  printf 'test_worker_memory: PASS\n'
  exit 0
fi

# A manager accepting the request without applying it must leave a real limit.
cat >"$work/systemd-run" <<'SH'
#!/bin/bash
while [[ $# -gt 0 && "$1" != -- ]]; do shift; done
shift
exec "$@"
SH
rc=0
/bin/bash "$LIB_DIR/worker_memory.sh" 128 /bin/bash -c '
  if [[ "$(ulimit -Hv)" != 131072 ]]; then
    path="$(sed -n "s/^0:://p" /proc/self/cgroup)"
    max="$(cat "/sys/fs/cgroup$path/memory.max")"
    [[ "$max" =~ ^[0-9]+$ && "$max" -le 134217728 ]] || exit 1
  fi
  echo started >>"$HOME/runs"
  exit 17
' || rc=$?
[[ "$rc" == 17 && "$(wc -l <"$HOME/runs")" == 1 ]]

# A refused systemd-run probe is not retried. A timeout (124 or 137) is
# retried once. Two timeouts fall back with their own line (#724).
[[ -r /sys/fs/cgroup/cgroup.controllers ]] || {
  echo "linux cgroup controllers missing; probe cases not exercised" >&2
  exit 1
}
cat >"$work/timeout" <<'SH'
#!/bin/bash
printf '%s\n' "$*" >>"$HOME/timeout.calls"
n=$(grep -c . "$HOME/timeout.calls")
mode=$(sed -n "${n}p" "$HOME/timeout.mode")
case "$mode" in
  124|137) exit "$mode" ;;
esac
[[ "$1" == -k && "$2" == 1s && "$3" == 3s ]] || exit 97
shift 3
exec "$@"
SH
cat >"$work/systemd-run" <<'SH'
#!/bin/bash
printf '%s\n' "$*" | tr '\n' ' ' >>"$HOME/systemd-run.calls"
printf '\n' >>"$HOME/systemd-run.calls"
[[ "${SYSTEMD_RUN_MODE:-exec}" != refuse ]] || exit 1
while [[ $# -gt 0 && "$1" != -- ]]; do shift; done
[[ "$1" == -- ]] || exit 98
shift
exec "$@"
SH
chmod +x "$work/timeout" "$work/systemd-run"
linux_probe() {
  local modes="$1" systemd_mode="$2" check_ulimit="$3" rc
  rm -f "$HOME/timeout.calls" "$HOME/systemd-run.calls" "$HOME/probe.runs" \
    "$HOME/probe.err" "$HOME/probe.out"
  printf '%s\n' "$modes" >"$HOME/timeout.mode"
  rc=0
  SYSTEMD_RUN_MODE="$systemd_mode" /bin/bash "$LIB_DIR/worker_memory.sh" 128 \
    /bin/bash -c '
      if [[ "$1" == check ]]; then [[ "$(ulimit -Hv)" == 131072 ]] || exit 3; fi
      echo ran >>"$HOME/probe.runs"
      exit 17
    ' _ "$check_ulimit" >"$HOME/probe.out" 2>"$HOME/probe.err" || rc=$?
  [[ "$rc" == 17 && "$(grep -c . "$HOME/probe.runs")" == 1 ]]
}
linux_probe run refuse check
[[ "$(grep -c . "$HOME/timeout.calls")" == 1 ]]
[[ "$(grep -c . "$HOME/systemd-run.calls")" == 1 ]]
grep -F 'using per-process RLIMIT_AS=131072 KiB (no usable user memory scope)' \
  "$HOME/probe.err"
[[ "$(grep -c 'timed out twice' "$HOME/probe.err" || true)" == 0 ]]
linux_probe $'137\nrun' exec nocheck
[[ "$(grep -c . "$HOME/timeout.calls")" == 2 ]]
[[ "$(grep -c . "$HOME/systemd-run.calls")" == 2 ]]
grep -F '/bin/true' "$HOME/systemd-run.calls"
grep -F -- '--scoped' "$HOME/systemd-run.calls"
grep -F 'MemoryMax=128M' "$HOME/systemd-run.calls"
[[ "$(grep -c 'timed out twice' "$HOME/probe.err" || true)" == 0 ]]
linux_probe $'124\n137' exec check
[[ "$(grep -c . "$HOME/timeout.calls")" == 2 ]]
[[ ! -e "$HOME/systemd-run.calls" ]]
grep -F 'the tree memory limit was not applied because the systemd-run probe timed out twice, the per-process limit is used' \
  "$HOME/probe.err"
[[ "$(grep -c 'no usable user memory scope' "$HOME/probe.err" || true)" == 0 ]]
echo 'PASS: systemd-run refusal is not retried; a timeout is retried once (#724)'
printf 'test_worker_memory: PASS\n'
