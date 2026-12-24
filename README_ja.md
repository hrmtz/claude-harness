# claude-harness

> [English README](./README.md)

コーディング agent 用の hook・検査・道具。中心は [Claude Code](https://claude.com/claude-code) で、Codex、Kimi、Grok、Antigravity (`agy`) にも移植している。

LLM agent の失敗には型がある。認証情報を漏らす、復旧を繰り返して抜けられない、高くつく作業を早く始めすぎる。`CLAUDE.md` の規則で防げるものもあるが、同じ事故は繰り返す。このリポジトリは規則を hook にする。hook は agent が覚えていなくても動く。防ぐのは間違いであり、サンドボックスではない。

## プラグイン

| プラグイン | 内容 |
|---|---|
| [**harness-core**](plugins/harness-core/README.md) | 危険なシェルコマンドと認証情報ファイルの読み取りを拒否する。session log の認証情報を伏せる。ブランチとパスワード変更の規則を検査する。破壊的なコマンドの前にファイルを退避する。session の始めに情報を加える。 |
| [**harness-rails**](plugins/harness-rails/README.md) | 長時間ジョブ用。開始前のメモリ適合検査、heartbeat と cron の監視、大量処理や課金の前に小さな試行を求める hook。ジョブを自動で止めることはない。 |
| [**harness-formation**](plugins/harness-formation/README_ja.md) | 別の agent を tmux pane で起動し、mailbox ファイルで連携させる。このホストでも別ホストでも動く。 |
| [**harness-magi**](plugins/harness-magi/README.md) | Claude Code 用のレビュー skill。独立した複数のレビュー担当と、別系統のモデル 1 つを使う。単発の `magi` 事前審査だけは Claude Code では `ABORT` で止まり、Codex 版が必要。 |
| [**harness-magi-codex**](plugins/harness-magi-codex/README.md) | 同じレビューを Codex から実行する。機械的な判定と予算の上限がある。 |
| [**harness-kimi**](plugins/harness-kimi/README.md) | Kimi Code CLI 用。hook の installer、`AGENTS.md` の規則、session log の伏字化、レビュー skill。 |

harness-formation には harness-core が必要。

## CLI ごとの対応範囲

| CLI | hook の導入元 | 対象 | 対象外 |
|---|---|---|---|
| Claude Code | プラグイン | 上記のうち harness-magi-codex と harness-kimi 以外すべて | |
| Codex | プラグイン | Claude Code と同じ hook ファイル | Web 検索など、サーバー側で動く tool。**hook は `/hooks` で承認するまで動かない** |
| Kimi ≥ 0.28 | `install-kimi-hooks.sh` | シェルとファイル読み取りの guard、ファイル書き込みの検査 1 つ、認証情報の伏字化 2 種 | turn 終了時の検査 |
| Grok | `install-grok-hooks.sh` | シェルの guard、パターンによる伏字化 | ファイルの読み書き、turn 終了時の検査 |
| agy (1.6.2 で確認) | プラグイン | シェル・ファイル読み取り・書き込みの guard、turn 終了時の検査 | 通常の tool 結果の伏字化。agy は結果を hook に渡さない |
| Qwen | なし | Formation の worker としてのみ。別途 `formation-qwen` アダプターが必要 | hook すべて |

hook が異常終了や時間切れになると、多くの場合 tool はそのまま実行される。危険な作業では通常の権限確認を残す。

## 導入前に知っておくこと

- どのリポジトリでも `main` での `git commit` を拒否する。コマンドに `HARNESS_ACK_MAIN_COMMIT=1` か `--no-verify` があれば通る。`dev` より進んだ `main` の push には `HARNESS_ACK_MAIN_PUSH=1` が必要。
- Claude Code の PowerShell tool は拒否する。Windows では WSL2 を使う。
- 次の 2 つの hook は、有効にするまで動かない。[日本語以外の返答の差し戻し](plugins/harness-core/README.md#opt-in-japanese-reply-gate)と、Codex で `main` に push した後の[自動 tag・release](plugins/harness-rails/README.md#other-registered-hooks)。

hook には `bash` 3.2 以上、`jq`、`rg`、**PyYAML 入りの** `python3` 3.10 以上が必要。macOS には PyYAML も十分新しい `python3` もない。PyYAML がないと guard は `sops exec-env` をすべて拒否する。[依存関係](plugins/harness-core/README.md#dependencies)を参照。

## インストール

**Claude Code**

```text
/plugin marketplace add hrmtz/claude-harness
/plugin install harness-core@claude-harness
/plugin install harness-rails@claude-harness
/plugin install harness-formation@claude-harness
/plugin install harness-magi@claude-harness
```

必要なものだけ入れればよい。hook は自動で登録される。`~/.claude/settings.json` に同じスクリプトを書いてある場合は消す。残すと hook が 2 回動く。marketplace を使わない方法は [harness-core README](plugins/harness-core/README.md#manual-config-without-plugin-install) にある。

他の CLI は、置いたままにする clone を使う。

```bash
git clone https://github.com/hrmtz/claude-harness
cd claude-harness
```

| CLI | 手順 |
|---|---|
| Codex | [`docs/codex_plugins.md`](docs/codex_plugins.md) に従う (プラグイン、launcher、`/hooks` での承認)。共有ホストの更新は[配備手順](docs/runbooks/codex-deploy.md) |
| Kimi | `bash install-kimi-hooks.sh` を実行し、新しい session を始める。規則と伏字化は [harness-kimi README](plugins/harness-kimi/README.md) |
| Grok | `bash install-grok-hooks.sh` を実行し、`~/.grok/config.toml` の `[compat.claude]` に `hooks = false` を設定する。設定しないと hook が 2 回動く。詳細は [`docs/grok_hooks.md`](docs/grok_hooks.md) |
| agy | `agy plugin install "$PWD/plugins/harness-core"`、続けて `harness-rails` も同様に。詳細は [`docs/agy_hooks.md`](docs/agy_hooks.md) |

### 動作確認

agent に次のコマンドを実行させる。ファイルは存在しなくてよい。

```bash
sops -d secrets.enc.yaml
```

guard が理由を付けて拒否すれば正常。`sops` 自身のエラーが出たら hook は動いていない。

## 任意: 速いコマンド guard

シェルコマンドの guard には Go 版がある。有効にすると先に答え、答えられないときはシェル版が検査する。既定では無効で、ファイル 1 つで切り替える。[手順](plugins/harness-core/README.md#go-version-of-the-guard-optional)

## 予定

コピーして使う `CLAUDE.md` のひな形。

残作業は [issue](https://github.com/hrmtz/claude-harness/issues) にある。

## 文書

- [`docs/INDEX.md`](docs/INDEX.md): 全文書の一覧
- [`docs/CLAUDE_HARNESS_DISTILLED.md`](docs/CLAUDE_HARNESS_DISTILLED.md): hook が必要な理由。導入前に読むこと
- [`docs/releases/v2.0.0_ja.md`](docs/releases/v2.0.0_ja.md): v2.0.0 の変更点
- [`docs/ROADMAP.md`](docs/ROADMAP.md): 構成と設計判断

## ライセンス

MIT。[`LICENSE`](LICENSE) を参照。
