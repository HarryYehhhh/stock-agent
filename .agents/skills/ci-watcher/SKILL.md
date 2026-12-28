---
name: ci-watcher
description: >-
  開 PR 或推送更新後自動監看 GitHub Actions CI（Test & Deploy、Auto Merge）直到 PR 成功合併並完成部署；若 CI 失敗，自動撈取失敗日誌診斷根因，並在安全邊界內執行最小修復與重推（最多 2 次循環）。
---

# CI Watcher Workflow

負責在開立 PR 或推送 commit 後，持續追蹤 GitHub Actions 流水線直到 PR 合併（`MERGED`）且 `main` 的 `deploy` workflow 完成；遇測試失敗時於安全邊界內自動修復重推，超出邊界則立即停下並附證據回報。

## 參考設定
- `.github/workflows/deploy.yml`：`Test & Deploy`（PR 跑 `test` job；`main` push / `workflow_dispatch` 跑 `test` → `deploy`）。
- `.github/workflows/auto-merge.yml`：`Auto Merge`（`wait-checks` → `merge`：squash merge → 彙整 changelog 碎片 → dispatch `deploy.yml`）。

---

## 執行流程

### Stage 1：監看 PR Checks 與 Auto-Merge

1. 取得 PR 基本狀態與最新 commit SHA：
   ```bash
   gh pr view <PR_NUM> --json state,mergeStateStatus,mergedAt,headRefOid,headRefName,url
   ```
2. 監看 Checks（涵蓋 `Test & Deploy` 的 `test` job 與 `Auto Merge` 的 `wait-checks` → `merge`）：
   - 單次檢視：
     ```bash
     gh pr checks <PR_NUM>
     ```
   - 阻塞監看至全部 checks 結束（或搭配 `schedule` 定時檢查；**禁止使用 shell `sleep` 迴圈輪詢**）：
     ```bash
     gh pr checks <PR_NUM> --watch
     ```
3. 若所有 checks 通過且 PR 已掛 `auto-merge` label，持續確認直到 `state == "MERGED"`，接著進入 **Stage 4**。
4. 若任一 check 失敗，或 `mergeStateStatus == "DIRTY"`，進入 **Stage 2**。

---

### Stage 2：失敗診斷（Root Cause Analysis）

1. 依 PR 分支與對應 `headRefOid` 定位失敗的 workflow run：
   ```bash
   gh run list --branch <branch> --limit 5 --json databaseId,workflowName,conclusion,headSha,url
   ```
2. 撈取失敗步驟的完整日誌，從外層錯誤追出最深層根因（區分 `Surface Error` 與 `Root Cause`）：
   ```bash
   gh run view <run_id> --log-failed
   ```
3. 將失敗歸類：
   - **測試／程式錯誤**：本次 PR 引入的單元或整合測試失敗、lint／格式問題、明顯的測試寫法或時間凍結 bug。
   - **合併衝突（`DIRTY`）**：`Auto Merge` 回報 `mergeable_state=dirty` 或 PR 頁顯示與 `main` 衝突。
   - **環境／部署／基礎設施錯誤**：`deploy` job 失敗（SAM build/deploy、CloudFormation、IAM/Secrets、smoke test）、第三方服務異常或 GitHub Actions 平台故障。

---

### Stage 3：安全修復邊界與自動重推（最多循環 2 次）

#### ✅ 允許自動修復並重推
僅限以下低風險情境：
- 本次 PR 引入的單元／整合測試失敗。
- Lint／格式或型別標註等非業務邏輯修正。
- 明顯的測試寫法或硬編碼日期／時區凍結 bug。

執行步驟：
1. 做最小精準修正（Surgical Changes Only），不改動無關檔案。
2. 在本地重跑對應測試與相關回歸測試確認全綠：
   ```bash
   PYTHONPATH=src uv run pytest <failed_test_path> -v
   PYTHONPATH=src uv run pytest tests/ --ignore=tests/test_local_integration.py -v
   ```
3. 確認 `git status` 無髒檔案，逐檔 `git add <path>`（禁止 `git add .` 或 `-A`），以 Conventional Commits 提交並推送至該 PR 分支重觸發 CI：
   ```bash
   git add <file1> <file2>
   git commit -m "fix(test): <簡述根因修復>"
   git push origin <branch>
   ```
4. 記錄本次修復循環次數（1/2 或 2/2）與 commit SHA，回到 **Stage 1** 繼續監看。

#### ❌ 禁止自動修改（立即停下並回報使用者）
遇到以下任一情況，**不得自行修改或強行重試**，必須立即停下並附上 Run URL 與根因證據回報：
- 超過 **2 次**修復循環仍未通過 CI。
- **`deploy` job 失敗**（AWS SAM build/deploy、CloudFormation、IAM/Secrets、Post-deploy smoke test 失敗 → 移交 `infra-engineer` 或回報使用者）。
- **合併衝突**（`mergeStateStatus=DIRTY`）或需要更動核心業務邏輯／IaC（`infra/template.yaml`、`Dockerfile` 等）。
- 第三方外部服務異常或 GitHub Actions 基礎設施故障。

---

### Stage 4：Merge 後確認 Deploy 結果

1. 確認 PR 已正式合併（包含 `Auto Merge` 自動彙整 `docs/changelog.d/` 碎片檔）：
   ```bash
   gh pr view <PR_NUM> --json state,mergedAt,mergeCommit
   ```
2. 查詢 `main` 上由 `auto-merge` 透過 `workflow_dispatch` 觸發的 `Test & Deploy` workflow run：
   ```bash
   gh run list --workflow deploy.yml --branch main --limit 3 --json databaseId,event,status,conclusion,headSha,createdAt,url
   ```
3. 追蹤該 run 直到完成（使用 `gh run watch <run_id>` 或 `schedule` 定時檢查；禁止 shell `sleep`），確認 `test` 與 `deploy`（含 `Post-deploy smoke test`）兩個 job 皆為 `success`：
   ```bash
   gh run view <run_id> --json status,conclusion,jobs,url
   ```
4. 若 `deploy` 失敗，立即擷取 `gh run view <run_id> --log-failed` 摘要，依 Stage 3 邊界停止自動修改並回報（建議交由 `infra-engineer` 排查）。

---

## 最終回報格式

完成監看（或因邊界條件提前停止）時，輸出以下結構化摘要：

```markdown
### 🔭 CI Watcher 回報：PR #<PR_NUM>
- **PR 狀態**：`<MERGED | OPEN (Blocked)>`（URL：`<pr_url>`）
- **修復循環**：`<0/2 | 1/2 | 2/2>`
  - （若有修復）`Round N`：`<short_sha>` — <根因與最小修復摘要>
- **Test & Deploy 最終結果**：
  - `test` job：`<success | failure>`
  - `deploy` job：`<success | failure | not triggered>`
  - **Run URL**：`<workflow_run_url>`
- **後續建議 / Blocker**：<無（已上線），或明確列出需移交 infra-engineer／人工處理的具體問題>
```
