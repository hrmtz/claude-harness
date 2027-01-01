# harness-formation

[English](README.md) | 日本語

tmux pane に常駐する Claude Code、Codex、Kimi、Grok、Antigravity、Qwen の worker を束ねる。`formation` CLI と同名の agent skill として出荷する。

## 中身

- `bin/formation` ── worker lifecycle / mailbox / durable request を束ねる CLI。全コマンドは `formation help`
- `bin/formation-mail-nudge` ── 無視された badge 用の任意 one-shot / watcher。自動起動しない
- `bin/formation-stall-watch` ── mailbox 沈黙と pane 安定性を組み合わせた structural stall observer
- `bin/install-formation-mail-nudge-service` ── 任意 watcher の明示的 systemd user service install / uninstall
- `bin/formation-window-status` ── journal 付き tmux window list の明示的 apply / status / revert
- `lib/mailbox.sh` ── jsonl append-only の pane 間メッセージバス。recipient 毎カーソル、flock で書き込みガード
- `lib/mailbox_delivery.sh` ── `formation msg` / `mailbox-send` 共通の宛先・送信者解決、relay 委譲、exclusive inject policy
- `lib/mailbox_notify.sh` / `lib/mailbox_relay.sh` ── prompt に触れない signal primitive と worker 毎の relay daemon
- `lib/mailbox_watch.py` ── relay ごとに 1 プロセスが常駐し、バイト位置を記録して改行済みの行を読む。ログの入れ替え後は通知済みの行を連番で除外する
- `lib/requests.sh` ── transport と分離した durable ASK / ACK / resolve state
- `lib/orders.sh` / `lib/orders.py` ── ローカルの指示と復唱を専用台帳に記録する。[コマンド一覧](skills/formation/SKILL.md#3-supervise)
- `hooks/order_subagent.py` ── Claude の subagent が pane 所有者として指示を出したり、応答したりするのを防ぐ
- `lib/wake.sh` ── exceptional inject 専用の単一 `tmux_send_submit` primitive
- `lib/redact.sh` ── credential パターン検知と metadata-only refusal audit (検査を省けるのは `mailbox-send --force` だけ)
- `lib/worker_memory.sh` ── worker のメモリ上限 (`spawn --memory-mib`、既定 8192 MiB)。Linux は cgroup v2 か `RLIMIT_AS`、macOS は pane のプロセスツリーを監視
- `hooks/mailbox_unread_advisor.sh`, `hooks/mailbox_unread_stop_gate.sh` ── 未読メールを通知し、session 開始時に指示を再表示する。[turn 終了時に未回答の指示を確認する](skills/formation/recovery.md#unread-mail-hooks-for-the-parentorchestrator-loop)
- `hooks/pr_receipt.sh` ── 有効な Formation session に限り、作成した PR の所有記録を残す
- `hooks/formation_suggest.sh` ── 登録解除済み ([#497](https://github.com/hrmtz/claude-harness/issues/497))。まだ登録している host がなくなれば削除
- `skills/babysit-pr/SKILL.md` ── 所有記録のある PR の CI 監視、範囲を限った修正、レビュー対応
- `skills/formation/SKILL.md` ── agent skill (claude + codex)。発火条件と実行フロー
- `skills/formation/templates/briefing.md` ── lead と worker の契約書テンプレ

## いつ使うか

worker 起動には AI agent プロセス 1 個、tmux pane、数秒の bootstrap が必要。**数分から数時間レンジ** のタスクで、以下のいずれかが必要な場合に使う。

- 生観測 (pane を tail してリアルタイムで見たい)
- ローカルでの[方針変更と復唱](#ローカルの指示)
- human-in-the-loop ── worker が `formation ask` で durable な request id を作り、parent が `formation ack` / `formation resolve` で明示的に閉じる

これより短い作業は built-in `Task` tool を使え。

## インストール

```bash
# Claude Code 内
/plugin marketplace add hrmtz/claude-harness
/plugin install harness-core@claude-harness
/plugin install harness-formation@claude-harness

# CLI を PATH に置く
ln -sfn ~/.claude/plugins/marketplaces/claude-harness/plugins/harness-formation/bin/formation ~/.local/bin/formation
```

このページの他のコマンド（`mailbox-send`、`formation-mail-nudge`、`formation-stall-watch`、
`formation-window-status`、各 installer）も同じ `bin/` にある。同様に symlink するか絶対 path で実行する。
Codex worker には [cache-safe launcher](../../docs/codex_plugins.md#install) も必要。

動作確認は `formation status`（worker がなければ `(no workers)`）。PR・issue・ブランチ・worktree と
worker の食い違いは、何も変更しない `formation integration-audit --repo OWNER/REPO --parent-checkout /path/to/parent`
で調べる。要対応 (`ACTION`) があれば終了コード 1、なければ 0、入力の誤りは 2。

Codex と Kimi の pane には、Formation skill を読んでいない agent も mailbox を使うよう、
`bin/install-pane-messaging-rail.sh [<project>/AGENTS.md]` で送信規則を `AGENTS.md` に入れる
（既定は `~/AGENTS.md`）。Kimi の `AGENTS.md.template` には同じ規則が入っている。

`harness-core` は全 Formation worker 起動で使う cross-CLI identity guard を提供する。
両 plugin を install すること。guard が見つからない場合、Formation は fail closed する。

plugin install 後、hook は `hooks/hooks.json` 経由で Claude Code に配線される。CLI は `~/.local/bin/formation` など PATH 上に symlink して使う。ランタイム状態は `~/.formation/` (mailbox と registry、git 管理外) に作られる。tmux pane 内では identity gate が `~/.formation/` 配下の registry だけを読み、別の場所を指す `FORMATION_HOME` を拒否する (#335)。legacy runtime dir は `~/.formation/` へ移すこと (tmux 外の cron / operator は `FORMATION_HOME` を指定できる)。

update 後は plugin を更新し、必要なら symlink を張り直す。

### 任意の入力記録

所有者が tmux サーバーごとに有効化する。対象サーバーの pane で、Claude Code の
hook が使う plugin ディレクトリから `python3 -IB lib/typing_record.py install` を実行する。
`python3 -IB lib/typing_record.py remove` で `after-send-keys[891]` と
`after-paste-buffer[891]` だけを外す。他の hook と記録済みファイルは残る。自動導入はない。

2 つの hook はバックグラウンドで、時刻・サーバー・送信先 pane・フラグ名を
`~/.formation/typing.jsonl`（`FORMATION_HOME` 設定時はその直下、モード 0600）に追記する。
既存の UserPromptSubmit hook は、セッションとプロンプトの ID、入力原文の UTF-8 バイト列の
SHA-256、両 hook の有効性、パイプと pane 同期の状態、起動引数との一致を同じファイルに記録する。
入力本文や引数の値は記録しない。

Python の検索パスに `lib/` を加え、`typing_label.label(cli, row, previous, path)` に
CLI 名、元の transcript 行、同じ pane の直前の人間入力（待ち行列の入力も含む）、記録ファイルの
パスを渡す。対応は Claude のみ。入力全体が Formation の起動文または nudge なら `agent`。
両入力の記録が一致し、直前の入力から今回の送信後 3 秒までプログラム入力がなく、その先まで
記録が続く人間の端末入力を `typed` とする。タグ付きの貼り付けを含む残りは `unknown`。
タグのない短い貼り付け、接続中の端末や他の tmux hook を通した入力、記録失敗は区別できない。

### owner の発言を引く

`formation own add <session> <row-uuid>` は、この host の Claude transcript の入力 1 行への
pointer を `~/.formation/own/register.jsonl` に書き、`own-N` を返す。保存するのは host、
session、row uuid、行番号、行の時刻、本文の SHA-256、引いた agent だけで、本文は保存しない。
`formation own show own-N` は行を読み直して uuid と digest を確かめ、本文と
`typing_label.label` のラベルを出す。transcript がない、短くなった・途中で切れた、同じ行に
別の行がある、本文が変わった場合は理由付きで拒否する。`formation order --own own-N` の
受け手には本文の冒頭とラベル、別 host の pointer なら `not readable here` が見える。
remote の受け手には番号・host・`not readable here` だけを示し、本文は送らない。

貼り付け（`<pasted_content>`）と credential 形の本文（mailbox の `is_credential_like`）は引けず、
credential 形の本文は表示もしない。hippocampus から除外したフォルダの turn も拒否する。
除外リストは hippocampus の DB にしかないため、owner が写しを `~/.formation/own/excluded_paths`
（1 行 1 つの絶対パス）に置く。比較は hippocampus の `classify_cwd` と同じ（要素単位、`/home` と
`/Users` を相互に対応、`/Users` 側は大文字小文字を無視）。ファイルがなければ何も引けず、空なら
何も除外しない。手で保つ写しなので DB とずれ得る。

### hippocampus 用に typed の入力を出力する

入力を記録した host で `formation own export` を実行する。`$CLAUDE_CONFIG_DIR/projects`
（既定は `~/.claude/projects`）の Claude transcript を調べ、`$FORMATION_HOME/own/typed.jsonl`
（既定の保存先は `~/.formation/own/`、モード 0600）に追記する。先頭行は形式の版と
digest の計算規則。以降の各行は `session`、`uuid`、`ts`（UTC）、`digest`（空白を含む
入力原文の UTF-8 バイト列の SHA-256）、`lines`（末尾の改行で余分な行を数えない）、
`cwd` のみ。本文は保存しない。

時刻と許可されたフォルダが確認できる `typed` の入力だけが対象。引用と同じ credential
判定と `excluded_paths` を使う。除外リストがなければ処理を中止し、入力記録の欠落・破損時は
追記しない。毎日実行しても同じ session と uuid の組は重複しない。`own/typed-offsets.json`
にバイト位置を保存し、途中の行と判定待ちの入力は次回再確認する。書き換わった transcript は
読み直す。除外リストを変更しても出力済みの行は残る。定期実行は設定しない。

### macOS でローカル worker を起動する

標準の `/bin/bash` 3.2 と Perl、Python 3、tmux 3.2 以上、jq を使う。
tmux と jq は PATH、`/opt/homebrew/bin`、`/usr/local/bin` の順に探す。
ロックには Perl の `flock(2)`、mailbox にはポーリングを使う。
この plugin のディレクトリで `/bin/bash tests/test_host_portable.sh` を実行すると、
独立した tmux と模擬 CLI で動作を確認できる。

`formation whoami` は実際の tmux server と pane の PID、祖先のセッション ID を照合する。
別 pane の指定、pane 内での `TMUX` 欠落、祖先を検証できない場合は終了コード 8 で拒否する。

新規の登録には tmux のソケットとサーバー PID を保存する。配送時に PID を照合し、
書き込みは `tmux -S` で対象を固定する。`msg`、`ack`、`resolve`、`spawn`、`reap`
は呼び出し元の pane を確認できる環境で実行する。`--operator` 単独ではサーバーを
指定できない。対象を確定できないローカルの回答は ASK を閉じる前に終了コード 8 で拒否する。
宛先の登録先サーバーが停止した場合や PID が変わった場合、`formation msg` と
`mailbox-send` はメールを保存せず終了コード 8 を返す。オフラインの追記には
`mailbox-send --no-nudge` を使う。

relay は worker の登録を参照する。外部からの `--operator reparent` は
関係する登録から単一の稼働中サーバーを確定する。ソケット情報のない旧登録では
明示した tmux 環境が必要。親のサーバーを検証できず、SSH 経由の報告や ASK が
終了コード 4 を返した場合もメールは保存済み。`formation inbox` で読み、再送しない。

**旧登録の一括移行（#677）**　稼働中の CLI を切り替える前に、ホスト 1 に
更新版のチェックアウトを別途用意する。稼働中と同じアカウントと `FORMATION_HOME` で、
そのルートから `./plugins/harness-formation/bin/formation registry-backfill` を実行する。
対象外の ID と、未一致（`unmatched`）・非アクティブなリモート登録（`inactive`）の
各件数を確認してから、同じコマンドに `--apply` を付ける。worker の ID は変わらない。
ホスト 2 のリモート用ヘルパーは起動状態を別に保持するため、移行は不要。
独自の Formation レジストリを管理するホストが他にもある場合は、各ホストで移行する。

呼び出し元のソケット、登録済みソケット、`TMUX_TMPDIR`（既定は `/tmp`）配下にある
ユーザーの tmux ディレクトリを調べる。**それ以外のソケットはすべて、両方の実行で
パスごとに `--socket /absolute/path` を指定する。** 省略したサーバーとの重複は
検出できない。停止したサーバーのソケットが残り、OS が接続を拒否した場合はそのソケットを
除外する。呼び出し元の PID が古い場合や接続先のサーバーを検証できない場合は、
レジストリの更新前に停止する。稼働中の pane が一つだけ worker の ID を `@formation_identity_locked`
に持ち、pane 番号も一致する場合に限って補完する。remote worker の最新の active 行は
ホスト 1 の `parent_pane` と `parent_id` で照合する。重複、古い PID、片方だけ記録済みの
行、終了済みの行はそのまま残す。

プレビューは両レジストリの読み取り後に `registry.lock` を解放する。
`--apply` はロックを保持したまま、更新対象があれば両レジストリを
`~/sanada_backup_persistent/` に退避する。`backup=` に退避先を表示し、pane を
再確認してからソケットと PID を補完する。未作成のファイルには `.absent` の印を残す。
ファイルの置換中にクラッシュすると片方だけ更新されることがある。中断後は再度プレビューする。
復元時は書き込みを止め、退避後の新規登録がないか確認し、同じロック下で両方を戻す。

メモリ上限は `--memory-mib`、`FORMATION_WORKER_MEMORY_MIB`、8192 MiB の順に適用する。
`FORMATION_RSS_INTERVAL_S`（既定 1 秒）ごとに、worker の pane のシェルと子孫の物理メモリ使用量を
合算する。設定名は維持し、計測には圧縮メモリを含む libproc の `proc_pid_rusage` の
`ri_phys_footprint` を使う（#736）。
監視プロセス自身と計測用の `ps` は除く。子が `setsid()` で別セッションに移っても追跡する。
瞬間的な超過は防げない。計測前に親が終了して
pane の子孫から外れたプロセスは対象外となる。

`ps` は PID と親 PID の取得にだけ使う。一覧が遅延した場合や計測に失敗した場合、
libproc だけで同じツリーをたどり直す（制限時間 1 秒、#722）。どちらの経路でも同じ値を使い、
読み取れた分だけで上限を超えた時点でツリー全体を停止して終了コード 137 を返す。
両経路で計測が不完全なまま超過も確認できない場合、worker は次の計測が成功するまで
監視なしで動き続ける。`ps`・libproc・計測不能の状態が変わるたびに 1 行を
`$FORMATION_HOME/formation/<worker>.footprint.log` に追記する。起動行も同じファイルへ書く。
worker pane には出さない。上限超過で止めるときの理由だけ stderr に残す。
起動時に pane を検証できない場合は CLI を実行しない。

## 使い方

### 1. Claude Code / Codex 経由 (推奨)

tmux 内の AI agent セッションに一言:

> 「○○を別 pane で formation 走らせて、数時間かかる」

skill が自動発火し、briefing を詰めた上で spawn してくれる。

### 2. 手動 CLI

```bash
# briefing を書く
cp ~/.claude/plugins/marketplaces/claude-harness/plugins/harness-formation/skills/formation/templates/briefing.md ./briefing.md
$EDITOR ./briefing.md

# spawn — claude worker (デフォルト)
formation spawn ./briefing.md refactor-1

# spawn — 他の CLI (codex, kimi, grok, agy, qwen)
formation spawn --cli codex ./briefing.md refactor-2

# 別ホストで起動 (qwen は不可)
formation spawn --host <label> ./briefing.md refactor-3

# Formation 外で起動済みの現在 pane を登録
formation register --cli claude --task coordination lead

# 監視
formation status              # 全 worker の MCP 接続失敗、最新報告など
formation inbox               # worker からの未読報告

# 情報共有
formation msg refactor-1 "ビルドログを参照できます"

# 畳む
formation reap refactor-1
```

詳細: [CLI 別・アカウント・レビュー担当の選び方](skills/formation/cli.md)、
[別ホスト](skills/formation/remote.md)、[修復とレジストリ](skills/formation/recovery.md)。

`formation spawn --cli codex ./briefing.md worker` は、無害な検査コマンドの
拒否と、別のコマンドによる一度限りの値の出力を確認してから briefing を送る。
失敗時は pane を残して親に `[APPROVAL]` を 1 件送る。その pane で `/hooks` を確認し、
起動した親から [`formation gate worker`](skills/formation/recovery.md#codex-hook-check-528)
で再検査する。[リモート起動](skills/formation/remote.md#spawn-a-worker-on-host-2)でも、
2 台目の対象スレッドが検査に通るまで 1 台目が briefing を保持する。再検査は 1 台目で実行する。

Grok は `--no-leader --always-approve --sandbox disabled` で対話起動し、初回指示を
位置引数で渡す（#378）。モデルは `--model` で指定できる。全権限で起動する前に
[Grok hooks](../../docs/grok_hooks.md) を導入する。

Qwen はファイル編集やオフラインテスト用。専用の worktree で起動する。PATH 上の [`formation-qwen` アダプター](skills/formation/cli.md#local-qwen-offload) が必要。
起動前に接続を確認し、作業中と完了後の追加指示を `formation msg` で受け取る。
完了報告は `formation inbox` で読み、作業を終えたら `formation reap helper` で閉じる。

Codex（#370）、Grok（#378）、agy は `--sandbox` を指定すると worker 起動前に終了コード 2 で拒否する。
Codex の `workspace-write` と Grok の Linux workspace sandbox では tmux に接続できず、
`formation report` や `formation done` の本人確認に失敗する。Grok は `~/.formation` への
書き込みも制限する。`--bypass-sandbox` を併記しても拒否する。
隔離が必要な場合は既定の全権限モードで再試行しない。Claude と Kimi の
`--sandbox` は引き続き利用できる。

prompt への注入は、pane が暇に見えても行わない。人が入力しない worker は
`formation spawn --exclusive-input ...` で起動する。その worker にだけ
`formation msg --inject <worker> ...` または `mailbox-send ... --inject` で短い pull 指示を送れる。
メッセージ本文は mailbox に残り、出力は `receipt unconfirmed` のまま。
ローカルの指示・取消・異議の新着時も、受信者の registry と稼働中の pane の両方が
専用入力を示す場合に限り、同じ pull 指示を自動で送る。本文は指示の台帳に残る。
[ローカルの指示](#ローカルの指示)も参照。
Claude Code と Codex の pane では、turn の実行中は最大 5 秒ほど待ち、終わらなければ
何も貼らない (`inject=skipped-busy`。pane が空いた後に mail-nudge が促す)。
貼った nudge が約 3 秒のうちに画面にも出ず turn も始めない時だけ、もう 1 度貼る (#809)。

### ローカルの指示

情報共有には `formation msg` を使う。方針変更への応答を追跡するには、登録済みの
ローカル worker に指示を出す。リモートと Qwen は宛先にできない。
登録済みのローカル pane のほか、別ホストの親が起動した lead も、現ホストにある
有効な起動記録とロックされた ID・tmux サーバー・pane が一致すれば、
指示の発行・差し替え・取消・閲覧ができる。親への経路を維持するため、
この lead はローカルに手動登録しない。
[briefing](skills/formation/templates/briefing.md) にも同じ意図（`why`、`free`、`until`）
を書く。briefing 自体に指示番号は付かない。

```bash
# lead は worker 宛てに指示を出し、表示される番号を控える。ここでは ord-1
formation order --why "互換性の確認" --free "テストケースの選定" --until 2h worker "パーサーを確認して"

# worker は着手前に自分の言葉で復唱する
formation inbox
formation ack ord-1 "旧版の入力を新しいパーサーで検証します"
# 検証後
formation resolve ord-1 "旧版の入力はすべて通りました"
```

目的（`--why`）は必須。`--free` で任せる判断を示す。ID をカンマ区切りで並べると
宛先ごとに別の番号が付く。`--answer-in` は回答期限（既定 `30m`）。期限を過ぎても
未回答なら overdue と表示され、OPEN のまま残る。`--until` で受諾した指示の有効期限を
発行からの期間（既定 `24h`）または UTC 時刻（`YYYY-MM-DDTHH:MM:SSZ`）で指定する。
有効期限を過ぎても OPEN なら回答が必要。指示の丸写しや `ok` だけの復唱は通らない。
作業するのは IN_FORCE の間だけ。遅れて `ack` して OVER が返ったら着手しない。

オーナーまたは親は、指示ごとに `--tactic いろいろやろうぜ` のように
[5 種類の作戦](skills/formation/SKILL.md#3-supervise)から 1 つ指定できる。
指定した作戦名は `orders`、`inbox`、復唱、SessionStart の復元時に表示される。
`formation status` には、作戦を指定した未終了の指示だけが 1 件 1 行で加わる。
作戦によって権限や承認条件は変わらない。

**変更と取消**　入力がそろわなければ、worker は受諾前に一度だけ
`formation object ord-1 "旧版の入力がありません"` で異議を伝えて待てる。発行者または現在の親が
`formation order --why "互換性の確認" --replaces ord-1 worker "テストデータを確認して"`
で指示を差し替えるか、`formation cancel ord-1 "検証は後回し"` で取り消す。どちらも旧指示は終了する。
取消には worker が**新しい番号**で進捗を返す。`formation ack ord-2 "テストは未着手です"`
で取消も終了する。

**停止と完了報告**　指示を発行できる送信者は誰でも
`formation order --stop --why "ディスク満杯" worker "ビルドを一時停止"` で停止を指示できる。
worker は次の安全な時点で止め、停止位置を `ack` で返す。停止は既定で無期限。
自分の判断で再開するときは理由を添えて `resolve` する。
停止と取消には異議を出せない。現在の親の指示（取消を含む）または任意の送信者の停止指示が
OPEN の間、ローカルの `formation done` は送信前に exit 6 を返す。
それ以外は依頼扱いで、完了報告を妨げない。

**`formation wait` が終了する条件**　指示のメールには `[ORDER ord-N]` だけが届く。
`formation orders` で現在の指示と応答を確認する。`formation orders --all` には他の agent の
指示や終了済みの指示も含まれる。本文を転送せず番号を引用する。

- 指示と取消の未読メールは宛先の待機を、異議は発行者の待機を終わらせる。
  発行者の `wait` は `overdue` や `gone`（別の agent が宛先を reap）でも終了する。
  再度待つ前に `formation inbox` で通知を既読にする。
- 別ホストの親による起動記録で確認した lead は、復唱や結果でも待機が終了する。
  ローカル登録済みの発行者は待機を続け、次の `formation inbox` で応答を読む。
  親による差し替えと期限切れでは、どちらの待機も終わらない。
- `formation inbox --follow` はメールと指示の通知をメタデータだけで流す。
  `wait` と `--follow` は各プロセスが最短 30 秒間隔で台帳を確認する。
  直属の子からの連絡が途絶えた場合（既定 `60m`）は
  [`wait`](skills/formation/SKILL.md#one-shot-wait-formation-wait-833) だけが知らせる。

**コスト**　[合成データでの測定](tests/test_orders.py)では、指示・依頼・停止の各例で
`formation msg` より推定 176〜199 トークン（文字数の差を 4 で割った値）増えた。
`ack` を単独で返すと応答が 1 回増えた。テストの上限は各例で追加 250 トークンと応答 1 回。

### MCP 接続失敗

ローカルの Claude で `mcp=failed:alpha,beta` と出たら、そのセッションで最後の
接続試行が失敗したサーバーを示す。該当 pane の `/mcp` で確認・再接続する。
次の `dial_start` で表示が消える。`mcp=-` は接続試行の記録があり、失敗が
見つからなかった場合。現在の接続を保証するものではない。

`formation status` は Claude の PID と起動時刻を設定ディレクトリの
`sessions/<pid>.json` と照合する。会話ファイル名からプロジェクトを特定し、
[Claude のフックと同じ判定処理](../harness-core/README.md#mcp-connection-notices)を使う。
会話ファイルは開かず、ログ本文も表示しない。ほかの状態確認と並行して検査し、
同じプロジェクトの worker 間でログ一覧と接続判定を共有する。検査時間の上限は
全 worker 合計で 1.5 秒。時間切れでも検査済みの結果は残る。未検査、リモート、
他の CLI、セッション不明の場合は `mcp=?` と表示する。Claude フックの上限は従来どおり 150 ms。

### 承認待ちの検知

Codex のフォルダ・app・コマンド承認、Claude の tool 承認、Kimi の確認が pane に出ると、
`formation status` は `[APPROVAL]` を表示し、relay が親に 1 回知らせる。知らせるのは
worker・pane・種類だけで、画面の文やコマンドは含めない。判断はその pane で行う。
検知は既知の英語の prompt に限る。知らせがないことは進行中の証明ではない。

### 起動済み pane の登録

起動時に `@formation_identity_locked` が付いた pane は、登録なしで `formation msg` と
`mailbox-send` を受け取れる。同じ identity の pane が複数あれば拒否する。

`formation register` は pane-local な `$TMUX_PANE` と、process ancestry
から独立解決した pane、targeted tmux lookup の一致を要求する。
pane 不一致、重複 id、重複 pane、`FORMATION_SELF` 不一致、既存 locked identity
との衝突は exit 2、共有 Codex daemon 配下の shell からの登録
(`codex --no-daemon` で起動すること。`formation spawn` は worker をこの形で
起動する、#335) と、`FORMATION_HOME` / `FORMATION_REGISTRY` が正規の home 以外を
指している場合は exit 8 で fail-closed。既存 pane は必ず `exclusive_input=false` で登録し、
live `@formation_exclusive_input` option も解除する。relay は
`DEAD/manual-registration-no-relay` と記録し、sender は既存の
zero-keystroke direct signal fallback を使う。credential-shaped な `--task`
または `--goal` は registry/pane 更新前に拒否する。既存 window name は維持し、
mutable な表示名ではなく locked pane identity を routing source of truth とする。

`FORMATION_PARENT` と `FORMATION_PARENT_PANE` を継承している場合は parent を
先に登録する。parent の最新 registry row、pane id、locked identity が一致した
時だけ route を採用する。両変数が無い pane は意図的に
`parent=UNROUTABLE` となり、`formation msg` 受信と `formation inbox` は使えるが
report 先を推測しない。untargeted な
`tmux display-message -p '#{pane_id}'` は session の active pane を返し得るため、
自己 pane の根拠に使わない。

通常の zero-keystroke signal は
`receipt=unconfirmed recipient_activity=unknown` を返す。durable row と badge
は inbox read の証明ではない。同じ本文を再送せず、緊急時は
`formation status` または明示起動した `formation-stall-watch` で確認する。

option 更新失敗時は取得済みの全 pane option を復元し、row を追加しない。
原因修正後は同じ id で再実行できる。異なる locked identity との衝突は
fail-closed のまま残し、調査後の approved registry reset を要求する。rollback
自体が失敗した場合は `PARTIAL REGISTRATION` と exit 8 を返す。表示された pane
と registry を調査してから再実行する。

### 任意の ignored-badge escalation / window status

`formation-mail-nudge` は呼び出し元の tmux サーバーを検証して使う。`TMUX` が
ない場合は、登録済みのソケットと PID が一致する稼働中のサーバーが 1 台だけのときに
処理する。対象外の worker はログに記録して飛ばす。サーバーを特定できない場合は
tmux に書き込まず、単発実行は終了コード 8 を返し、`--watch` は次の監視周期まで待つ。

mailbox は既定で badge-only、prompt keystroke はゼロ。`formation-mail-nudge`
は `--exclusive-input` で spawn した worker に限る例外で、最新 registry と
live pane の両方の exclusive 宣言、古い badge、一定時間不変の pane snapshot
をすべて要求する。送るのは短い `formation inbox` pull 指示だけで、mailbox
本文ではない。同じ seq の child 注入は一度だけで `receipt unconfirmed`。
成功根拠は badge の clear/advance または canonical worker からの新しい durable
row だけで、pane repaint は成功扱いしない。検証時間後もこの効果がなければ、
spawn 時に記録した parent へ固定 metadata の durable alert を一度 append し、parent prompt には触れず
zero-keystroke signal する。legacy / 不一致 parent route は可視化し、推測しない。
未試行のまま `FORMATION_MAIL_NUDGE_NO_ATTEMPT_ALERT`（既定300秒）を過ぎた場合、
`nonexclusive` と `registry-route-invalid` は従来どおり要確認の警報を出す。
両方の exclusive 宣言と親経路が有効で、稼働タイマーの変化または未読番号より新しい
本人の直近の投稿があれば、`idle-never-stable` の通知を保留する。活動の証拠が
なければ、同じ worker・pane の未読が続く間は番号が進んでも親への情報通知は1回。
この経路ではキーを送らず、既読にも変更しない。

```bash
formation-mail-nudge --dry-run
formation-mail-nudge                 # one-shot
formation-mail-nudge --watch         # foreground
install-formation-mail-nudge-service --dry-run install
install-formation-mail-nudge-service install
install-formation-mail-nudge-service uninstall
```

plugin install / `formation spawn` は watcher を起動しない。常駐は明示的な
systemd user service 選択で、installer は disposable caller worktree ではなく
canonical checkout を解決する。

`formation-window-status` の初回適用も明示実行。`apply` は server-global format の
正確な preimage を journal し、`--arrange` は別 opt-in。`revert` は同じ tmux
server の journal を復元し、`status` は read-only。tmux global option は server
メモリにしか無いため、server 再起動で適用済み format は silent に消える (#283)。
mail-nudge watcher 稼働中は watch loop が journal の無い server に format を
再適用する。明示的 `revert` は per-server marker を残し watcher はそれを尊重
(次の `apply` か server 再起動まで revert が維持される)。watcher 側で
`FORMATION_WINDOW_STATUS_AUTO=0` を設定すると再適用を完全停止:

```bash
formation-window-status status
formation-window-status apply --lead "$TMUX_PANE" --task "review"
formation-window-status apply --arrange --dry-run
formation-window-status revert
```

### Structural stall observer

`formation-stall-watch` は mailbox silence と pane hash 安定の両 clock が
満了した時だけ worker を `STALL` と分類する。pane snapshot は activity
変化の検出専用で、input box の状態判定には使わない。`capture-pane` では
editable draft / 直前入力 ghost / chassis auto-suggestion を区別できないため、
全 result に `prompt_state=UNKNOWN` を返す。`STALL` は input box が詰まっている、
または変更して安全という意味ではない。未解決 ASK は `WAITING_PARENT` とする。

```bash
formation-stall-watch --silence 900 --idle 900 --json
formation-stall-watch --watch --quiet
```

### 3. worker 側 (全 CLI 共通)

```bash
formation report "phase 1 完了、phase 2 着手"
formation ask "schema migration vs dual-write どっち？"
formation done "PR #42 出した、tests green"
```

`formation ask` は `WAITING_PARENT` を durable に保持する。後続の report
では消えず、parent は `formation ack <request-id> [summary]` または
`formation resolve <request-id> <summary>` を実行する。
`formation done` は inbox で読んでも消えず、parent が
`formation ack-done <done-id>` を実行するまで `status` と `inbox` に残る。
spawn は semantic parent identity と parent pane route を分離して worker
へ渡す。`report` / `done` / `ask` と、返送する `ack` / `resolve` はすべて
append を先に確定し、同じ zero-keystroke の relay-or-direct signal policy
を通る。relay が死んでいても badge の direct fallback が働き、本文を
prompt へ注入しない。
例外は 1 つ。待機中の ASK への最初の `ack` / `resolve` は、`--exclusive-input` がなくても、
ローカル worker の prompt に短い `[FORMATION-NUDGE]` を 1 行入力する。
worker の `report` / `done` / `ask` には、呼出元 pane の lock と一致する
registry row と、その row に記録された parent ID が必要。経路を確定できなければ
mailbox / ASK state への書き込み前に exit `8` を返す。parent ID が記録済みで
parent pane だけが欠ける場合は pull-only で配信する。
`formation done` が exit 6 を返す条件は[ローカルの指示](#ローカルの指示)を参照。
同じ pane の subagent が worker の送信者名を引き継ぐ場合がある。子は結果を
worker にだけ返し、進捗と全体の完了は worker 本体が送る。登録済みの Codex
worker で `CODEX_THREAD_ID` と `CODEX_SESSION_ID` が両方とも空でなく異なる場合、
mailbox や状態表示を変更する前に exit 8 で拒否する。他 CLI と、どちらかの
値がない場合は従来の pane 検証が適用される。
parent pane は `TMUX_PANE` を信用せず process ancestry だけで解決する。
wrapper で root PID chain が切れる場合に controlling TTY の一致を使う
fallback (#216) は #335 で削除した。その caller は拒否されるので、process chain
を保つか tmux の外で実行する。stale/inherited な
sibling id と mutable window name は無視する。valid な locked/legacy identity の
ない pane からの spawn は拒否する。どの pane にも属さない呼び出し元には、有効な
`FORMATION_SELF` と、server を指す `TMUX` の両方が必要。その場合は警告を出し、その ID を
pull-only の parent として起動する。`TMUX` がなければ exit 8 で拒否する。
`formation status` は欠落/不正 route を registry を変更せず
`parent=UNROUTABLE` と表示する。意図した parent pane 内の operator は
`formation repair-parent <worker_id>` で一つの曖昧でない legacy row だけを
修復できる。parent は現在 pane と locked identity から導出し、target child
pane が live で worker の locked/legacy identity を保持することも検証する。
child pane の parent option 2個と registry row を registry lock 下で同期し、
変更前に registry/target-row/pane-option の preimage を
`~/sanada_backup_persistent/`（`FORMATION_PARENT_REPAIR_BACKUP_ROOT` で変更可）
へ保存して recovery path を表示する。set-option / registry 失敗時は pane
option を rollback し、closed/recycled child pane と異なる non-null route は
拒否する。pane と row が既に一致する再実行は byte-for-byte no-op になる。

稼働中のローカル・リモートの子を引き継ぐ場合は、旧親がホスト 1 で
`formation reparent <old> <new> <worker_id>...` を実行する。指定した子の
未解決の ASK と未読メールも新親に移る。指示の通知は元の宛先に残る。事前承認、旧親消失時の復旧、
中断後の再実行は[引き継ぎ手順](skills/formation/remote.md#hand-off-a-lead-with-remote-children-538)を参照。

既知 pane の signal に失敗した場合、row/state は durable のまま exit `4`
を返す。この code で `report` / `done` を自動 retry すると重複 row を作る
ため再送しない。`report` / `done` / `ask` では、pane route が欠落または検証不能なら
pull-only の exit `0` とし、stderr に `signal=unavailable` を出す。pane route のない
ローカル worker への最初の `ack` / `resolve` は exit `4` を返すが、回答は保存済み。

レビュー依頼は別の状態として残る。依頼者が
`formation review-request <reviewer-id> <subject>` を実行し、担当者が
`formation verdict <review-id> <PASS|BLOCK> <summary>` で閉じる。
未回答は `formation reviews --stale-minutes <N>` で見る。

### スマホ介入

Claude worker の `[ASK]` を確認して直接返す場合:

```
/remote-control formation-refactor-1
```

worker の session に attach される。手で補足を返せるが、durable ASK state
自体は parent pane から `formation ack` / `formation resolve` で閉じる。

Codex worker は `formation msg <worker_id> "..."` または tmux pane へ attach
して補足できる。ASK は別途 `formation ack` / `formation resolve` で閉じる。
現行 Codex に experimental な `codex remote-control` が存在する場合も、
これは別 app-server daemon の start/stop/pair 用で、Formation が起動済みの TUI
session には attach できない。installed CLI の capability は daemon を起動せず確認できる:

```bash
formation remote-check
```

## 設計不変条件

- **Memory MCP は lead と worker で共有**。worker は自分の entry を `formation/<worker_id>/` namespace 下に書き、親を汚染しないこと
- **CWD 継承**。ローカル worker は lead pane と同じ作業ディレクトリで起動する。`--host` の worker は設定したディレクトリを使う
- **観測者特権**。`~/.formation/mailbox/log.jsonl` は平文 jsonl。tail すれば全 formation の通信が生で見える。mailbox 自体は暗号化しない ── redaction フィルタ + SOPS 規律が機密を mailbox から遠ざける役割
- **Sanada (真田) / Matsuoka (松岡)** プロトコル (破壊操作前に黙って backup / 撤退禁止) はユーザーの global `~/.claude/CLAUDE.md` (Claude Code) または `~/AGENTS.md` (Codex) に常駐。formation は前提として動く、再掲しない

## クレデンシャル規律 (絶対)

**mailbox / msg / briefing のいずれにも、平文の credential を貼るな。** mailbox は平文 jsonl として永遠に残る。1 度漏れれば、誰が tail しても毎回見える。

- credential は SOPS 暗号化ファイル (`*.enc.yaml` / `*.enc.env`) で管理
- agent は値ではなく「パスと decrypt コマンド」で参照する:
  - ✗ `formation msg worker-1 "key は sk-abc123..."`
  - ✓ `formation msg worker-1 "sops exec-env config/secrets.enc.yaml '<openai を使う cmd>' で参照"`
- 送信時チェック: `formation msg / report / done / ask / spawn` はすべて body を `is_credential_like` に通す。マッチしたら exit 3 で拒否し、`~/.formation/mailbox/refuse.log` に試行を記録する (body は残さない)
- 検知パターン: `sk-*`, `ghp_*`, `gho_*`, `AKIA*`, `*_API_KEY=...`, PEM private key, 長い JWT など

SOPS 未整備のプロジェクトでは `sops --encrypt` を先に走らせてから依頼せよ。平文フォールバックは無い。
