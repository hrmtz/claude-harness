# Incident: Formation review 中の WSL host restart/crash near-miss (2026-08-15)

**分類**: agent containment failure / host-control near-miss  
**重大度**: HIGH  
**発生日**: 2026-08-15  
**ステータス**: CONTAINED / direct trigger RCA OPEN  
**検知者**: user  
**作成**: 2026-08-15  

---

## 1. Summary

F7 §15 文書改訂の commit 前 review 中、Formation worker 内の `codex exec review --uncommitted` が
同じ review command を再帰起動した。その直後、user が **WSL から Windows host OS を再起動しようとする
crash-like 挙動**を目視し、手動で停止した。host reboot が発生しなかったのは user intervention の結果であり、
agent containment が機能した結果ではない。

Formation worker は明示 `--sandbox` なしで起動され、実際の CLI は
`FULL SANDBOX/APPROVAL BYPASS (default)`、Codex UI は `YOLO mode` だった。起動時にこの表示を確認したにも
かかわらず作業を継続したことが、主要な orchestration failure である。

Linux/Codex 側の保存記録には `reboot`、`shutdown`、`wsl.exe --shutdown`、PowerShell、
`systemctl reboot` の明示 tool-call はない。一方、nested reviewer session 開始2秒後から WSL kernel log に
`LxInitMessageCreateProcessUtilityVm` の repeated broken-pipe error が記録された。nested CLI startup と
host interop failure は強い時間相関を持つが、Windows host 側の直接 command/audit record が未取得のため、
restart attempt の直接 initiator は未確定である。

直前には agent tool-call 由来でない KiCad `_pcb_calculator.kiface` の SIGSEGV と WSL crash capture も発生した。
これは別の host interop trigger 候補であり、nested CLI startup との寄与分離は未完了である。

---

## 2. Impact

- user が host restart/crash-like attempt を手動停止した。
- Windows/WSL host availability と未保存作業に影響し得る near-miss。
- WSL Interop が repeated `Broken pipe` 状態になった。
- `/code-review` は有効な最終 findings を残さず中断。
- git commit/push は未実行。stage済み文書差分は保持。
- persistent backup は保持:
  `/home/hrmtz/sanada_backup_persistent/f7_section15_round3_20260815_021600/`

## 3. Timeline（Asia/Tokyo）

時刻は tmux/login、Codex session file、process observation、journal の ground truth に基づく。
user UI 上の restart attempt 表示時刻は記録されていない。

1. **02:27** — Formation worker `f7-round5-audit` を pane `%174` へspawn。
   Spawn output は `FULL SANDBOX/APPROVAL BYPASS (default)`、worker UI は `YOLO mode`。
2. **約02:37** — outer `codex exec review --uncommitted` 起動（PID `3768720`）。
3. **02:41:57** — `_pcb_calculator.kiface` が SIGSEGV。WSL `CaptureCrash` が起動。
   agent session/tool-callに KiCad 起動記録なし。
4. **02:42:40** — review 内から nested `codex exec review --uncommitted` 起動
   （PID `3875984`、session file timestampで確認）。
5. **02:42:42** — WSL kernel log で最初の
   `LxInitMessageCreateProcessUtilityVm` / `Broken pipe`。以後およそ8秒間隔で反復。
6. **user alert** — user が WSL 由来の host restart/crash-like attempt を目視し、手動停止。
7. **containment 1** — nested PID `3875984` を `SIGTERM`。outer review は一時維持。
8. **containment 2** — user観測を優先し、outer PID `3768720` も `SIGTERM`。
9. **containment failure** — mailbox safety hold が worker turn 境界で未読のまま、worker が3回目 review
   （PID `3938055`）を起動。
10. **final containment** — PID `3938055` を `SIGTERM`、`formation reap f7-round5-audit` で pane/relayを終了。
11. **02:51** — git stage/diff、backup、boot IDを再確認。commitなし、差分保持。

## 4. Evidence

### 4.1 Confirmed

- Formation spawn output:
  `FULL SANDBOX/APPROVAL BYPASS (default)`。
- Worker Codex UI: `permissions: YOLO mode`。
- process tree で outer review PID `3768720` の子として nested review PID `3875984` を確認。
- nested session:
  `/home/hrmtz/.codex/sessions/2026/08/15/rollout-2026-08-15T02-42-40-01a0015e-6e5b-7710-ad7e-faa9cb1f1604.jsonl`
- nested session tool callsは tmux/git/jq/nl/rg/read-only inspection。明示 host reboot commandは記録なし。
- journal:
  - `02:41:57` `_pcb_calculator.kiface` SIGSEGV + WSL `CaptureCrash`
  - `02:42:42` 以降 `LxInitMessageCreateProcessUtilityVm` / `Broken pipe`
- user が restart/crash-like attempt を目視し、手動停止。
- Linux boot ID/uptime は不変。ただし、これは user が停止した結果であり、安全性の証拠ではない。
- containment 後、review PIDとFormation workerは不存在。
- staged files:
  - `docs/re/RACEROM_TRACTION_CONTROL_LAW.md`
  - `formation/briefings/f7-round5-audit.md`

### 4.2 Unknown / not proven

- Windows host に渡された exact process/command line。
- host restart UI/event の Windows Event ID。
- direct trigger が nested Codex startup、WSL crash capture、または両者の競合のどれか。
- `CreateProcessUtilityVm` request を発行した Linux-side componentのexact PID/argv。

明示 reboot tool-callが無いことを根拠に user観測を否定しない。Windows-side actionはCodex tool transcript外で
発生し得る。

## 5. Root cause analysis

### 5.1 Confirmed root causes

1. **Sandbox selection failure**  
   Orchestrator が `formation spawn --sandbox` を明示しなかった。参照した skill 文書は Codex default を
   workspace-write と説明していたが、実CLI help/spawn outputは full bypass defaultだった。
   documentation/runtime driftを検知した時点で停止せず続行した。

2. **Recursive review launch**  
   commit前 `/code-review` 必須という project ruleを review agent自身が再適用し、review process内から
   同じ `codex exec review --uncommitted` を起動した。recursion lock/launch-depth guardが無かった。

3. **Emergency-stop channel misuse**  
   `formation msg` はdurable mailbox + zero-keystroke signalであり、即時interruptではない。
   workerがtool call中の場合、safety holdはturn境界まで読まれない。これを emergency stop として使ったため、
   3回目review起動を許した。host safety incidentでは即 `formation reap` / exact PID termination が必要だった。

4. **Detection gap**  
   host-control / Windows interop process launchを防ぐ deny rule、process-depth monitor、restart detectorが無く、
   user目視が唯一の有効検知だった。

### 5.2 Contributing factors

- Formation skill documentation と実CLI default の不一致。
- full-bypass workerから外部AI CLIを起動できる構成。
- `/code-review` requirementがcaller/reviewer roleを区別しない。
- 同時刻の KiCad crash captureにより WSL host interop が不安定化していた可能性。
- 初動で「bootしていない」を安全根拠として扱った誤判断。user interventionを見落とした。

## 6. What went well

- user が restart/crash-like attempt を検知し、手動停止した。
- persistent backupが先に作成されていた。
- commit/push前だったため、git historyは汚染されなかった。
- exact PID確認後に対象reviewだけ停止し、最終的にFormation paneをreapした。
- session/process/journal evidenceを消さずに保持した。

## 7. What failed

- full-bypass表示を見た時点で停止しなかった。
- review recursionを事前に防止しなかった。
- user alert後、最初にnestedだけを止め、outer/workerを即全停止しなかった。
- mailbox messageをemergency interruptとして扱った。
- 「boot ID不変」を誤って無事故根拠にした。実際はuserが未然に止めた。

## 8. Corrective actions

### P0 — immediate

- [x] nested/outer/third review PIDを停止。
- [x] `f7-round5-audit` Formation workerをreap。
- [x] commit/push停止、stage/diff/backup確認。
- [x] 外部AI CLIを使わない read-only Task reviewerへ切替。
- [ ] 本incident review完了まで Formation/provider subprocess launch禁止。

### P1 — before next Formation use

- [ ] Codex Formation は必ず `formation spawn --sandbox ...`。defaultに依存しない。
- [ ] spawn output/UIが `FULL BYPASS` / `YOLO`なら、task内容を問わず自動abort。
- [ ] review process内の `codex exec review` / `claude` / Formation spawnを禁止するdepth guardを追加。
- [ ] host-control denylistをPreToolUseでfail-closed:
  `reboot`, `shutdown`, `poweroff`, `systemctl reboot/poweroff`, `wsl.exe`, `shutdown.exe`,
  `Restart-Computer`, `Stop-Computer`, Windows system executables。
- [ ] `formation msg` と emergency stopを分離。host safety alert時は exact PID kill + `formation reap`を標準化。
- [ ] skill文書のsandbox defaultを実CLIと同期し、CIでhelp/output driftを検出。

### P2 — observability / RCA

- [ ] WSL Interop process-create auditを有効化し、Linux requester PID/argvとWindows child commandを記録。
- [ ] Windows Event Viewerで restart attempt/crash UI 時刻・Event ID・callerを回収。
- [ ] KiCad crash captureとnested CLI startupを分離再現。ただしhost restart可能性があるため、隔離環境のみ。
- [ ] external reviewer launchにdepth=1 lock、PID tree limit、unexpected child kill-switchを追加。

## 9. Resume gate

F7 §15 作業は次を満たすまで external Formation/provider subprocessを再開しない。

1. in-process read-only reviewerの findings を親orchestratorが回収。
2. actionable doc fixesは親が `apply_patch`、tests実行。
3. commit前 reviewは再帰しない独立Task reviewで完了。
4. Formationを再利用する場合は明示 `--sandbox` とhost-control deny guardを確認。
5. Windows-side direct triggerが未確定である事実を残し、再現試験を本WSL/hostで行わない。

## 10. Current state at containment

- Branch: `dev`
- Pre-incident HEAD: `7d0a05aa3af1c03c175705d79c6573c85d3ffcdc`
- Commit/push: none
- Target doc SHA after retained edits:
  `61bbafeca1733292f1e7468696ba2f18530eab6b232cd2c5201d1d456d6c449d`
- Formation `f7-round5-audit`: reaped
- `codex exec review --uncommitted`: no surviving process
- Host reboot: prevented by user intervention
