---
name: ship
description: >-
  將已通過測試驗收的變更自動完成建分支、逐檔 Conventional Commit、push、開立含 auto-merge label 的 PR，並接棒 ci-watcher 追蹤直到合併與完成 AWS 自動部署上線。
---

# Ship Workflow

將「已通過測試與驗收的本地變更」安全、標準化地交付上線：從安全檢查、分支建立、逐檔 commit、開立 `auto-merge` PR，一路銜接 `ci-watcher` 完成合併與自動部署。

## 參考設定
- `.agents/skills/ci-watcher/SKILL.md`：PR 推送後的 CI 監看、安全邊界內修復重推與 `deploy.yml` 結果確認。
- `.github/workflows/auto-merge.yml`：`Auto Merge`（checks 全綠後 squash merge → 彙整 `docs/changelog.d/` → dispatch `deploy.yml`）。
- `.github/workflows/deploy.yml`：`Test & Deploy`（`test` → `deploy` 含 SAM build/deploy 與 smoke test）。

---

## 安全護欄（開始前必讀）

- **禁止直接 `git push origin main`**，所有變更一律透過 feature branch + PR 進入 `main`。
- **禁止使用 `--force` / `--force-with-lease`** 覆寫遠端歷史（除非使用者明確要求）。
- **禁止在未通過測試或存在未解 🔴 Critical Findings 時強行 ship**。
- **禁止 `git add .` 或 `git add -A`**，一律逐檔明確 stage。

---

## 執行流程

### Step 1：交付前安全檢查（Pre-flight Check）

1. 檢查工作區狀態，確認有待提交變更且無敏感或髒檔案（`.env`、credentials、`*.sqlite3` / 測試 DB、未預期暫存檔）：
   ```bash
   git status -s
   ```
2. 確認必要測試已通過；若為 `feature` 或 `sprint` 產出，確認對應的 `docs/qa-reports/<name>.md` 與 `docs/changelog.d/<YYYY-MM-DD>-<slug>.md` 碎片檔已就位。
3. 確認所在分支：
   - 若目前在 `main`，建立語意分支（`<type>/<slug>`，例如 `feat/<slug>`、`fix/<slug>`、`docs/<slug>`、`chore/<slug>`）：
     ```bash
     git checkout -b <type>/<slug>
     ```
   - 若已在非 `main` 的目標開發分支，直接沿用該分支。

---

### Step 2：逐檔 Stage 與 Conventional Commit

1. 逐檔將本次變更加入暫存區，並用 `git diff --cached --stat` 再次核對範圍：
   ```bash
   git add <path1> <path2> ...
   git diff --cached --stat
   ```
2. 依 Conventional Commits 格式提交（`<type>(<scope>): <subject>`；主旨 ≤ 50 字、祈使語氣；空行後以簡要內文說明 what & why）：
   ```bash
   git commit -m '<type>(<scope>): <subject>' -m '<簡述改動原因與核心變更>'
   ```

---

### Step 3：Push 與開立 `auto-merge` PR

1. 推送分支至遠端：
   ```bash
   git push -u origin <branch>
   ```
2. 檢查該分支是否已有開啟中的 PR：
   ```bash
   gh pr list --head <branch> --state open --json number,url,labels
   ```
   - **若尚無 PR**：開立 PR 並直接掛上 `auto-merge` label（使用單引號或 heredoc 避免 shell 誤展開反引號）：
     ```bash
     gh pr create \
       --base main \
       --head <branch> \
       --title '<type>(<scope>): <subject>' \
       --body '<PR 摘要：改動原因、變更項目、驗證結果>' \
       --label auto-merge
     ```
   - **若已有 PR**：確認是否已掛 `auto-merge` label；若缺少則補掛：
     ```bash
     gh pr edit <PR_NUM> --add-label auto-merge
     ```

---

### Step 4：接棒 `ci-watcher` 完成自動部署上線

開立或更新 PR 後，立即依照 `.agents/skills/ci-watcher/SKILL.md` 執行 **Stage 1～4**：
1. 監看 PR Checks（`Test & Deploy` 的 `test` job 與 `Auto Merge` 的 `wait-checks` → `merge`）。
2. 若測試失敗，於 `ci-watcher` 安全邊界內診斷並修復重推（最多 2 次循環）；若為 `deploy` 失敗、合併衝突 `DIRTY` 或超出邊界，立即停下並附證據回報。
3. 確認 PR 狀態變為 `MERGED`（含 `docs/changelog.d/` 自動彙整）。
4. 追蹤 `main` 上由 `Auto Merge` 觸發的 `deploy.yml`（`workflow_dispatch`），確認 `test` 與 `deploy`（含 `Post-deploy smoke test`）完成。

---

### Step 5：上線收尾回報

輸出最終交付摘要：

```markdown
### 🚀 Ship 回報：<任務名稱>
- **PR**：#<PR_NUM>（<pr_url>）— 狀態：`<MERGED | OPEN (Blocked)>`
- **Branch / Commit**：`<branch>` / `<short_sha>`
- **CI 與部署結果**：
  - `test` job：`<success | failure>`
  - `Auto Merge`：`<merged | blocked>`（changelog 碎片彙整：`<done | n/a>`）
  - `deploy.yml`（`main`）：`<success | failure | not triggered>`（Run URL：`<run_url>`）
- **本地同步指令（選用）**：
  ```bash
  git checkout main && git pull --ff-only origin main
  ```
```
