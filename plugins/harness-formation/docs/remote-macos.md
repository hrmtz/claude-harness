# Formation の 2 台目に Mac を使う（#398 S5）

1 台目の Linux が mailbox と registry を管理します。Mac には作業用の checkout と、Mac でログインした CLI が必要です。以下の `mac-worker` は既存の接続先の例です。ユーザー名、ホスト名、絶対パスは実際の値に置き換えてください。

## 1. 管理者が Mac の実行環境を準備する

1 台目から `ssh -T -o BatchMode=yes mac-worker true` が成功することを確認します。この向きの SSH は Mac 上の helper を実行します。両方向ともホスト鍵は事前に別経路で照合し、登録してください。秘密鍵・CLI の認証情報・mailbox をコピーしないでください。

Mac 上で、承認されたコミットの新規 checkout を用意します。既存の作業ディレクトリがある場合は上書きせず、別のパスを使います。例ではこの checkout を作業先にも使います。

```bash
(
  set -eu
  rev='<approved-commit-sha>'
  dst="$HOME/projects/claude-harness"
  test ! -e "$dst"
  git clone --no-checkout https://github.com/hrmtz/claude-harness.git "$dst"
  cd "$dst"
  git checkout --detach "$rev"
  test "$(git rev-parse HEAD)" = "$rev"
  /bin/bash --version | head -1
  /opt/homebrew/bin/tmux -V
  /usr/bin/perl -MFcntl=:flock -MMIME::Base64 -e 1
  /bin/bash plugins/harness-formation/tests/test_remote_portable.sh
)
```

Apple Silicon では Homebrew の tmux（3.2 以上）を想定しています。試験は Python 3、専用の一時ディレクトリ、独立した tmux と模擬 SSH を使います。CLI や実際の鍵は不要です。実行時に Mac で使うのは `plugins/harness-formation/bin/` の `formation-remote-pane.sh` と実行可能な `formation-remote.sh` です。1 台目の `formation` は Linux 上に残します。

## 2. オーナーが Mac の GUI でインストールとログインを行う

Mac 本体のターミナルで、SSH と同じユーザーとして操作します。使う CLI の行だけ実行してください。`spawn --host` は Claude Code、Codex CLI、Kimi Code、Grok、Antigravity (agy) に対応しています。後の 3 つは、接続先の設定の `clis` に書いたときだけ起動できます。作業フォルダの信頼確認も事前に済ませてください（[条件](../skills/formation/remote.md#prepare-host-2)）。

Claude の `--account <label>` を使う場合は、Mac 上の [アカウント設定](../../../docs/claude_accounts.md) に対象のラベルとログインを用意します。helper は Mac 上の Python 3 と `plugins/harness-formation/lib/claude_accounts.py` で確認します。指定を省くとログインシェルの環境を引き継ぎます。

Codex では両ホストに [#611 の対応版](../skills/formation/remote.md#prepare-host-2) が必要です。Mac では SSH とログインシェルから Python 3.9 以降を使えるようにし、helper と同じツリーの `lib/codex_gate.py` と `lib/remote_codex_gate.py`、`/usr/sbin/lsof`、[配布手順](../../../docs/runbooks/codex-deploy.md)に沿って検証した `codex-cache-safe` を用意します。検査で止まった場合は Mac 側の該当 pane で `/hooks` を確認してから、1 台目の元の親 pane で `formation gate <id>` を実行します。送達結果が不明な場合は再送しないでください。

```bash
cd "$HOME/projects/claude-harness"
/opt/homebrew/bin/brew install --cask claude-code
/opt/homebrew/bin/brew install --cask codex
```

- [Claude Code](https://code.claude.com/docs/en/setup) は `claude` を起動し、ブラウザでログインします。終了後、`claude auth status` で確認します。
- [Codex CLI](https://learn.chatgpt.com/docs/codex/cli) は `codex` を起動し、ChatGPT でログインします。終了後、`codex login status` で確認します。
- 実際に使う `cwd` で内容を確認し、信頼できる場合だけ初回の確認を完了します。起動時と同じログインシェルで `/bin/zsh -lc 'claude --version'` または `/bin/zsh -lc 'codex --version && codex --no-daemon --help >/dev/null'` が成功することを確認します。対話用の `.zshrc` だけに PATH を設定すると、起動時に CLI が見つかりません。

GUI のターミナルから既定の tmux サーバーを起動しておきます（`/opt/homebrew/bin/tmux new-session -d -s formation-owner`）。すでに起動済みなら、そのサーバーが GUI から起動され、ログイン状態を使えることを確認してください。既存のセッションは終了しないでください。SSH からも同じ既定ソケットを使います。

復路の専用鍵を管理するため、Mac に [SOPS](https://formulae.brew.sh/formula/sops) と [age](https://formulae.brew.sh/formula/age) が未導入なら、次の手順でインストールします。

```bash
/opt/homebrew/bin/brew install sops age
```

## 3. 管理者が Mac から 1 台目への復路を制限する

この変更はオーナー承認後に行います。Mac 専用の新しい公開鍵の指紋を照合します。秘密鍵は Mac 側の SOPS 管理下に置き、ローカルの専用 ssh-agent にロードします。既存のログイン鍵を兼用しないでください。

**1 台目** の Formation を実行するユーザーの `~/.ssh/authorized_keys` を退避します。次の 1 行の実行ファイルを信頼済みの絶対パスに、鍵部分を専用の公開鍵に置き換えて追記します。同じ鍵を制限なしで許可する行がないことを確認してください。

```text
restrict,command="/opt/claude-harness/plugins/harness-formation/bin/formation remote-ingest" ssh-ed25519 <public-key-base64> formation-ingest
```

[OpenSSH の鍵オプション](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT) の `restrict` で転送、PTY、ユーザーの SSH rc を無効にします。`command` は常に固定の受け口を実行し、`SSH_ORIGINAL_COMMAND` を展開・評価しません。登録・送信元・本文の検証は引き続き受け口が行います。

**Mac** の `~/.ssh/config` を退避し、共通設定より前に復路専用の別名を追加します。以下は公開鍵ファイルと、それに対応する鍵を保持する agent のソケットを指定する例です。`IdentityAgent` は実在するソケットに合わせます。tmux の [update-environment](https://man.openbsd.org/tmux.1#update-environment) で `SSH_AUTH_SOCK` が消えても使えるパスを選びます。

```sshconfig
Host formation-ingest
    HostName primary.example.net
    Port 2200
    User operator
    IdentityFile ~/.ssh/formation-ingest.pub
    IdentityAgent ~/.ssh/formation-agent.sock
    IdentitiesOnly yes
    PreferredAuthentications publickey
    BatchMode yes
    StrictHostKeyChecking yes
    ControlMaster no
    ControlPath none
    ForwardAgent no
    ClearAllForwardings yes
```

[ssh_config](https://man.openbsd.org/ssh_config.5) の `IdentityFile` は複数行が累積します。`ssh -G formation-ingest` で接続先ポートが 1 台目の sshd の待受ポート（この例では 2200）と一致し、専用鍵だけが選択され、接続共有が無効なことを確認します。次を Mac で実行します。

```bash
ssh -T formation-ingest /usr/bin/true </dev/null
echo "$?"
```

期待値は `refused=2 reason=header` と終了コード 2 です。固定の受け口に空の入力が届いた印です。終了コード 0 なら通常コマンドが実行されています。255 なら接続または認証に失敗しています。いずれも設定を直してから進めます。

## 4. 1 台目で接続先を登録し、疎通を確認する

`~/.formation/formation/remote_hosts.json` を退避し、次のエントリーを追加します。`ssh` は往路、`back` は制限した復路、`ingest` は上の固定コマンドと同じ 1 台目の実行ファイルです。他のパスは Mac 上のものです。`~` や環境変数は展開されません。

```json
{
  "mac-worker": {
    "ssh": "mac-worker",
    "back": "formation-ingest",
    "helper": "/Users/example/projects/claude-harness/plugins/harness-formation/bin/formation-remote-pane.sh",
    "client": "/Users/example/projects/claude-harness/plugins/harness-formation/bin/formation-remote.sh",
    "tmux": "/opt/homebrew/bin/tmux",
    "ingest": "/opt/claude-harness/plugins/harness-formation/bin/formation",
    "cwd": "/Users/example/projects/claude-harness"
  }
}
```

1 台目の名前付き親 pane で、未使用の ID と機密を含まない短い briefing を使います。受領報告後に `ask` を 1 回送り、`inbox` で ACK を読んだら `done` を送るように記載します。

以下は Claude の通常承認を使う例です。既定では両 CLI とも権限確認を省略します。Codex で試す場合は `--cli claude --sandbox` を `--cli codex` に変更します。Codex は `--sandbox` を受け付けないため、実行権限を確認した作業に限ります。

```bash
formation spawn --host mac-worker --cli claude --sandbox ./briefing.md mac-check-01
formation inbox
```

1. 親の `formation inbox` に受領報告と ASK が 1 件ずつ届いたら、表示された ID で `formation ack <request-id>` を実行します。
2. `formation inbox` で DONE を確認したら、同じ親から `formation remote-close mac-check-01` を実行します。閉じた ID は再利用できません。
3. 送信の終了コード 4 は記録済み、75 は結果不明です。再送せず親の inbox を調べます。spawn の結果が不明な場合は [復旧手順](../skills/formation/remote.md#spawn-timeouts-and-cleanup) に従ってください。

切り戻す場合は、先に対象の worker を閉じます。`host_cleanup=pending` は接続回復後に同じ close を再実行します。その後、追加したホスト設定、復路用の鍵の行、SSH の別名だけを取り除きます。
