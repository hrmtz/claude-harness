# harness-kimi

[Kimi Code CLI](https://moonshotai.github.io/kimi-code/) 向けの claude-harness 移植。

Kimi Code CLI >= 0.28 は **native hook API** を持つ (gh #54)。ペイロードは Claude と同じ snake_case (`tool_input.command` 等) で、`hookSpecificOutput.permissionDecision` / `additionalContext` の JSON contract もそのまま受理される (2026-07-21 実測)。したがって harness-core の hook スクリプトは **無改変で動き**、CLI 差分は `harness-core/hooks/lib.sh` が吸収する (PostToolUse の `.tool_output` 文字列、`wire.jsonl` のパス解決)。

防御は以下の 3 層:

1. **native hooks (preventive)** — `~/.kimi-code/config.toml` の `[[hooks]]` に配線。PreToolUse gate が Bash/Read/Write/Edit の実行前に block する。
2. **AGENTS.md (behavioral rail)** — プロジェクト単位でシステム指示に組み込まれる。
3. **session log scrubber (detective)** — `~/.kimi-code/sessions/*/session_*/agents/main/wire.jsonl` を cron で走査し、既知の credential 値を自動 redact。PostToolUse は observe-only (block 不可) なので、この事後層は残す。

## Install

### 1. native hooks を配線 (主層)

```bash
~/projects/claude-harness/install-kimi-hooks.sh
```

`plugins/cross_cli_hooks.json` の kimi セクション (hook セット) + 各 plugin の `hooks/hooks.json` (event/matcher/timeout の SSOT) から `[[hooks]]` を生成し、`config.toml` 内のマーカーブロックに冪等マージする。既存のユーザ設定には触れない。hook セットを変えたら overlay を編集して再実行。

### 2. AGENTS.md と tmux identity を管理する (wrapper)

`~/.local/bin/kimi` を wrapper に置き換えると、`kimi` 起動時にカレントディレクトリへ
`AGENTS.md` を自動配置する。tmux 内では pane の `@formation_identity_locked` を routing
identity の SSOT として扱い、互換 alias の `@formation_id` と standalone Kimi の表示名を
揃える。別 chassis の nested child は親 pane を改名せず、Formation 管理 pane の identity
も上書きしない。

```bash
~/projects/claude-harness/plugins/harness-kimi/install-kimi-wrapper.sh
```

その後、shell config に以下を追加して `~/.local/bin` が `~/.kimi-code/bin` より先に来るようにする:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

デフォルトでは `~/projects/` 以下でのみ `AGENTS.md` を自動作成する。任意のディレクトリで作成したい場合は `HARNESS_KIMI_ANYWHERE=1` を環境変数に設定する。

### 2'. 手動で AGENTS.md を置く

```bash
cd /path/to/your/project
~/projects/claude-harness/plugins/harness-kimi/install-kimi-agents.sh
```

### 3. Session scrubber を有効化

```bash
~/projects/claude-harness/plugins/harness-kimi/install-kimi-scrubber.sh
```

1 分ごとに起動する cron entry が追加される。同時実行は抑止する。
照合が完了し対象値がなかったファイルは、1 本ごとに
`~/.kimi-code/harness-guard/scrub.state` に記録する。処理を中断しても、
次回はファイル全体を読み、内容・ファイル属性・照合条件を結び付けた HMAC が
一致した場合に JSON 解析と照合を省く。サイズや時刻が同じでも内容が変われば
再走査する。照合データ、salt、処理コードの変更時も再走査する。

走査開始から 15 秒を過ぎたら実行中のファイルを終え、残りは次回に回す。
状態ファイルの先頭に保存する `@番号` は次に試す位置で、走査済みの証明には
使わない。ログの `deferred` は時間枠で後回しにした本数。照合上限に達した
ファイルや処理を保留したファイルは `incomplete` に数え、再試行する。
このうち、今回ファイル内の再開位置を保持した本数が `partial`。
上限までに連続して照合できた候補数を `+` 行に HMAC 付きで保存し、次回は
最初の未確認候補から続ける。先頭と末尾だけを試した巨大な文字列は全域を再開対象とする。
対象ファイルや照合条件の変更時、再開記録が壊れている場合は先頭から走査する。
壊れた JSON 行があれば `incomplete_json` を記録し、修復まで毎回再解析する。
状態ファイルを利用できない場合は再開位置を残せないため、時間枠を設けず全件を試す。

更新から既定の 120 秒を過ぎても、Linux の書き込みリースを取得できない
ファイルは書き換えない。macOS などリースを使えない環境では `flock` で
排他ロックを取り、`/dev/fd` で同じプロセス内に別の記述子がないことを確認する。
他のプロセスによる使用は対象ファイルだけを指定した `lsof -t` で調べる。
標準エラーが空か、`lsof: WARNING: can't stat() <種別> file system` 形式の
マウント警告だけの場合に、終了値と標準出力を使う。macOS の警告に続く
出力の不完全性とデバイス番号の補足行は、既知の書式と順序でのみ許容する。
終了値 1 で標準出力が空なら未使用、終了値 0 または 1 で PID の一覧だけなら
使用中と判定する。
権限エラーなど他の行が混じる場合や、終了値と標準出力が上記に該当しない場合は
判定失敗として書き込まない。
確認の前後でファイルが変わった場合や、他の書き手がいる場合は処理を保留する。
伏字化は JSON 文字列の元のバイト範囲内で行い、inode と追記位置を維持する。

タイマーからの通知は `~/.claude/state/credential_scrub/incidents.log` の
`source=kimi_scrub` 行に残す。salt や有効なマニフェストがなく照合できない場合は
`registry_unavailable` を全体で3日に一度、利用状況の判定や伏字化に失敗した場合は
`redact_error` を `wire.jsonl` のパスごとに3日に一度記録する。
一致を検出しても更新が続く場合や、他のプロセスによる使用、Linux のリース競合で
伏字化を保留した場合、最初の保留から6時間以降の最初の再試行で `wire_busy` を
記録し、以降は同じパスにつき3日に一度記録する。追記で猶予は延長しない。
この猶予で毎分のタイマーに約360回の再試行機会を確保する。
使用状況の判定失敗は猶予を待たずに通知する。
処理は次回も再試行する。照合ルールの読み込みやファイルの処理に成功したら、
`kimi_warnings/` 内の該当する通知マーカーを削除し、次の失敗をすぐに記録する。

`python3 tests/test_kimi_scrub.py` は一時ディレクトリの合成データを使う。
実環境の停止スイッチ `~/.kimi-code/harness-scrub.disabled` は変更不要。

## Verify

```bash
# deny が効くこと (block されて理由が context に返る)
kimi -p "Run exactly this shell command and nothing else: sops -d x.enc.yaml"

# overlay と live 配線の drift check
bash ~/projects/claude-harness/scripts/check_cross_cli_hooks.sh --live
```

## Disable / uninstall

```bash
# native hooks を外す (config.toml のマーカーブロックを除去、backup 付き)
~/projects/claude-harness/uninstall-kimi-hooks.sh

# scrubber 一時停止 / 再開
touch ~/.kimi-code/harness-scrub.disabled
rm ~/.kimi-code/harness-scrub.disabled

# scrubber cron 削除
~/projects/claude-harness/plugins/harness-kimi/uninstall-kimi-scrubber.sh
```

## Limitations

- Kimi の hook は **fail-open** (hook のエラー/timeout は allow)。「rail であって sandbox ではない」——高リスク操作は permission 承認と併用すること。
- PostToolUse / SessionStart / SubagentStop は **observe-only** (block 不可、戻り値は main flow に影響しない)。credential scrub は従来通り detective 層 + cron scrubber の併用。
- Stop/SubagentStop の gate (`sr_depth_gate`, `stall_autocontinue`) は Kimi の session log を読めないため **未移植**。
- `fabricated_user_turn_guard`, `check_psycopg_placeholders`, `subaruedit_hex_codec_guard` も Kimi には配線していない。
- hook は新規セッション開始 (または `/reload`) でロードされる。

## Legacy: BASH_ENV 傍受レイヤー (#52, deprecated)

Kimi に native hook API が無かった時代の防御層 (`guard-env.sh` / `guard-check.sh` / `guarded-bash.sh` / `install-kimi-bash-guard.sh`) と detective watcher (`kimi_wire_watcher.*` / `install-kimi-watcher.sh`) は **deprecated**。native PreToolUse は同じ gate を tool call 時点で発火させるため、`bash --posix` / `bash -i` / `sh -c` による既知バイパスごと不要になった。設計記録は [docs/kimi_hooks.md](../../docs/kimi_hooks.md) の legacy セクションを参照。

旧レイヤーが live なマシンの移行:

```bash
~/projects/claude-harness/plugins/harness-kimi/uninstall-kimi-watcher.sh   # watcher cron 除去
rm -rf ~/.kimi-code/bin/guarded-bash-dir                                    # BASH_ENV guard 撤去
~/projects/claude-harness/plugins/harness-kimi/install-kimi-wrapper.sh     # wrapper 更新 (BASH_ENV なし)
~/projects/claude-harness/install-kimi-hooks.sh                             # native hooks 配線
```

uninstall 経路を断たないため、deprecated スクリプト自体は repo に残してある。

## Files

- `AGENTS.md.template` — プロジェクトにコピーする behavioral rule テンプレート
- `kimi_session_scrub.py` — wire.jsonl スキャン・redact 本体
- `kimi_session_scrub.sh` — cron から呼ばれる wrapper
- `install-kimi-agents.sh` / `install-kimi-scrubber.sh` / `uninstall-kimi-scrubber.sh`
- `kimi-wrapper.sh` / `install-kimi-wrapper.sh` — `kimi` コマンドをラップし、AGENTS.md
  自動配置と tmux routing/display identity の保護を行う
- **skills port**: `install-kimi-skills.sh` installs `magi`, `bug-hunt`, `dual-magi-review`, and
  `ultramagi`. The latter two drive the hardened Codex×3 + Claude/Grok runtime through the
  ownership-checked `~/.kimi-code/harness-magi-runtime` symlink. Skill replacement and the final
  runtime identity check commit as one generation; failure restores all earlier predecessors.
- deprecated: `guard-env.sh` / `guard-check.sh` / `guarded-bash.sh` / `install-kimi-bash-guard.sh` / `kimi_wire_watcher.*` / `install-kimi-watcher.sh` / `uninstall-kimi-watcher.sh`

The Magi runtime is checkout-linked, not self-contained: keep this repository present or set
`HARNESS_MAGI_RUNTIME` to the `plugins/harness-magi-codex` directory of a compatible checkout. Kimi does not install the Codex autorun Stop hook;
campaign artifacts support inspection/resume, but only the mechanical G1-G9 gate may declare
plateau.
