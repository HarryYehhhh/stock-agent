# QA Report — `ship-skill`

- **日期**：2026-12-28
- **Evaluator**：獨立驗收工程師
- **工作區**：`/Users/yehhungwei/stock-agent`
- **Branch**：`main`（未執行 commit/push）
- **驗證循環**：Round 1
- **Verdict**：**✅ Pass**

---

## 1. 需求 Checklist

| # | 驗收項目 | Status | Note |
|---|---|---|---|
| 1 | `.agents/skills/ship/SKILL.md` YAML frontmatter（`name: ship`、`description`）格式合法 | ✅ Pass | PyYAML 解析驗證通過，`name == "ship"`、`description` 完整清晰 |
| 2 | 五步驟交付流程完整（Pre-flight → 逐檔 Commit → Push & `auto-merge` PR → 接棒 `ci-watcher` → 收尾回報） | ✅ Pass | Step 1～Step 5 結構完整，涵蓋已有 PR 補掛 `auto-merge` label 與收尾同步 `main` 提示 |
| 3 | 安全護欄完整（禁止直推 `main`、禁止 `--force`、禁止 `git add .`/`-A`、未過測試不強行 ship） | ✅ Pass | 四大護欄皆明確列於頂部「安全護欄」區塊並落實於步驟指令中 |
| 4 | 所有 `gh` 與 `git` 指令參數合法正確 | ✅ Pass | 以本機 `gh version 2.92.0` 獨立核對 `gh pr list --head --state --json number,url,labels`、`gh pr create --base --head --title --body --label auto-merge`、`gh pr edit --add-label auto-merge` 全數合法 |
| 5 | `.agents/skills/ci-watcher/SKILL.md` 移除寫死的本機 `file:///Users/...` 路徑 | ✅ Pass | 第 11–12 行已改為純反引號 `.github/workflows/deploy.yml` 與 `.github/workflows/auto-merge.yml`；全文檢查無 `file:///Users/` 殘留 |
| 6 | `.agents/skills/{sprint,feature}/SKILL.md`、`AGENTS.md`、`CLAUDE.md` 串接一致無矛盾 | ✅ Pass | `feature` 預設留待確認後呼叫 `ship`、`sprint` Phase 3 由 `ship` 接棒至 `ci-watcher`、`AGENTS.md`/`CLAUDE.md` 角色分工一致無斷鏈 |
| 7 | 單元測試無回歸 | ✅ Pass | `PYTHONPATH=src uv run pytest tests/test_merge_changelog_fragments.py -v` 16/16 passed |

---

## 2. Test Results

| 測試項目 | 指令 | 結果 |
|---|---|---|
| Changelog 碎片彙整單元測試 | `PYTHONPATH=src uv run pytest tests/test_merge_changelog_fragments.py -v` | **16 passed** in 0.07s |
| Frontmatter YAML 與可攜性檢查 | `uv run python -c "...yaml.safe_load + check file:///Users/..."` | **PASS**（`ship` 與 `ci-watcher` 皆合法且無本機絕對路徑） |
| `gh` CLI 參數驗證 | `GH_CONFIG_DIR=$(mktemp -d) gh pr list/create/edit --help / --json`（`gh 2.92.0`） | **PASS**（所有 flags 與 JSON 欄位皆存在） |

---

## 3. Findings

### 🔴 Critical
無（0 件）。

### 🟡 Warning
無（0 件）。

### 🟢 Info
無（0 件）。

### ✅ 亮點
- `feature`（開發與本地驗收）→ `ship`（安全檢查、建分支、逐檔 commit、開 `auto-merge` PR）→ `ci-watcher`（CI 監看、安全修復重推、追蹤 `deploy.yml` 上線）形成清晰可重複使用的三段式交付鏈路。
- `Step 3` 預先以 `gh pr list --head <branch> --state open` 檢查既有 PR，避免重複建 PR 並能在缺 label 時以 `gh pr edit --add-label auto-merge` 補掛，兼顧冪等性。

---

## 4. 結論

**✅ Pass** — 所有驗收項目皆獨立驗證通過（🔴 0、🟡 0、🟢 0），可進入收尾與合併流程。
