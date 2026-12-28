# QA Report — `ci-watcher-skill`

- **日期**：2026-12-28
- **Evaluator**：獨立驗收工程師
- **工作區**：`/Users/yehhungwei/stock-agent`
- **Branch**：`main`（Base SHA: `cc3fb45`，未執行 commit/push）
- **驗證循環**：Round 1
- **Verdict**：**✅ Pass**

---

## 1. 需求 Checklist

| # | 驗收項目 | Status | Note |
|---|---|---|---|
| 1 | `.agents/skills/ci-watcher/SKILL.md` YAML frontmatter（`name: ci-watcher`、`description`）格式合法 | ✅ Pass | 以 PyYAML 解析驗證通過，`name == "ci-watcher"`、`description` 完整清晰 |
| 2 | Workflow 名稱、檔名、Job 名稱與真實 `.github/workflows/deploy.yml` 及 `auto-merge.yml` 一致 | ✅ Pass | `Test & Deploy`（`deploy.yml`：`test`、`deploy` 含 `Post-deploy smoke test`）與 `Auto Merge`（`auto-merge.yml`：`wait-checks`、`merge`）逐字核對無誤 |
| 3 | 所有 `gh` CLI 指令與 `--json` 欄位參數正確 | ✅ Pass | 以本機 `gh version 2.92.0` 獨立核對 `pr view`、`pr checks --watch`、`run list`、`run view --log-failed`、`run watch` 與全部 `--json` 欄位皆合法 |
| 4 | 具備完整安全修復邊界與 Stage 4 追蹤 | ✅ Pass | 明確界定最多 2 次循環、允許 vs 禁止自動修復範圍、禁止 shell `sleep` 輪詢、Stage 4 追蹤至 `MERGED` 與 `deploy.yml` 的 `test` + `deploy` 完成 |
| 5 | `.agents/skills/sprint/SKILL.md`、`AGENTS.md`、`CLAUDE.md` 串接一致、無錯字或斷鏈 | ✅ Pass | 3 檔 diff 皆為精準增補，`.agents/skills/ci-watcher/SKILL.md` 路徑正確，語意一致 |
| 6 | 未誤動任何業務程式碼或 workflow YAML | ✅ Pass | `git status` 確認僅新增 `.agents/skills/ci-watcher/SKILL.md` 與更新 3 份指引文件，無其他檔案異動 |
| 7 | 單元測試無回歸 | ✅ Pass | `PYTHONPATH=src uv run pytest tests/test_merge_changelog_fragments.py -v` 16/16 passed |

---

## 2. Test Results

| 測試項目 | 指令 | 結果 |
|---|---|---|
| Changelog 碎片彙整單元測試 | `PYTHONPATH=src uv run pytest tests/test_merge_changelog_fragments.py -v` | **16 passed** in 0.07s |
| Frontmatter YAML 語法驗證 | `uv run python -c "...yaml.safe_load..."` | **PASS**（`name: ci-watcher`，無語法錯誤） |
| `gh` CLI 指令與欄位驗證 | `GH_CONFIG_DIR=$(mktemp -d) gh ... --json / --help`（`gh 2.92.0`） | **PASS**（全數 subcommands、flags 與 `--json` 欄位皆存在） |

---

## 3. 獨立重測輸出

### 3.1 Workflow 與 Job 名稱逐項比對
- `.github/workflows/deploy.yml`：
  - `name: Test & Deploy` ↔ `SKILL.md` 引用 `Test & Deploy`（`deploy.yml`）✅
  - `jobs: test`、`deploy`（step `Post-deploy smoke test`）↔ `SKILL.md` Stage 1 / Stage 3 / Stage 4 完全一致 ✅
- `.github/workflows/auto-merge.yml`：
  - `name: Auto Merge` ↔ `SKILL.md` 引用 `Auto Merge` ✅
  - `jobs: wait-checks`、`merge`（squash merge → `Assemble changelog fragments` → `Dispatch deploy` 呼叫 `workflow_id: 'deploy.yml'`）↔ `SKILL.md` 參考設定、Stage 1、Stage 4 完全一致 ✅

### 3.2 `gh` CLI 參數核對結果（`gh version 2.92.0`）
- `gh pr view --json`：`state`、`mergeStateStatus`、`mergedAt`、`headRefOid`、`headRefName`、`url`、`mergeCommit` 皆為合法欄位。
- `gh pr checks --help`：支援 `--watch`。
- `gh run list --help` / `--json`：支援 `--workflow`、`--branch`、`--limit`；`databaseId`、`workflowName`、`event`、`status`、`conclusion`、`headSha`、`createdAt`、`url` 皆為合法欄位。
- `gh run view --help` / `--json`：支援 `--log-failed`；`status`、`conclusion`、`jobs`、`url` 皆為合法欄位。

---

## 4. Findings

### 🔴 Critical
無（0 件）。

### 🟡 Warning
無（0 件）。

### 🟢 Info / 建議
1. **參考連結可攜性**：`.agents/skills/ci-watcher/SKILL.md` 第 11–12 行的 workflow 連結使用了本機絕對路徑 `file:///Users/yehhungwei/stock-agent/.github/workflows/...`。若日後在不同路徑或機器上檢視，改用純反引號路徑（如 `.github/workflows/deploy.yml`）或相對路徑會更具可攜性（不影響 skill 執行，非阻塞）。

### ✅ 亮點
- 四階段（監看 → 根因診斷 → 安全邊界內最小修復重推 → Merge 後確認 Deploy）分工明確，且嚴格區分「允許自動修復」與「必須停下移交（如 `deploy` 失敗、合併衝突、超過 2 次循環、改核心業務/IaC）」。
- 完整對齊專案既有 `auto-merge.yml` 的 `workflow_dispatch` 觸發 `deploy.yml` 機制，避免遺漏合併後的實際部署結果確認。

---

## 5. 結論

**✅ Pass** — 所有驗收項目皆獨立驗證通過（🔴 0、🟡 0、🟢 1 建議），可進入收尾與合併流程。
