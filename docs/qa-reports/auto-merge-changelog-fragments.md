# QA Report — `auto-merge-changelog-fragments`

- **日期**：2026-12-27
- **Evaluator**：獨立驗收工程師
- **Worktree**：`/Users/yehhungwei/stock-agent/.worktrees/auto-merge-changelog-fragments`
- **Branch**：`feature/auto-merge-changelog-fragments`（Base SHA: `9bf5d1b`）
- **驗證循環**：Round 2（Round 1 檢出 1 項 Critical 並退回 Generator 修復，Round 2 獨立複驗全數通過）
- **Verdict**：**✅ Pass**

---

## 1. 需求 Checklist

| # | 驗收項目 | Status | Note |
|---|---|---|---|
| 1 | `.github/workflows/auto-merge.yml` 移除無效 `check_suite` trigger，拆為 `wait-checks` + `merge` | ✅ Pass | `wait-checks` 採 per-PR concurrency (`cancel-in-progress: true`) 與 `running-workflow-name: wait-checks`；`merge` 採 `needs: wait-checks` 與 `auto-merge-main` (`cancel-in-progress: false`) |
| 2 | `squash_merge` JS 語法、重試、跳過、衝突留言與安全性 | ✅ Pass | `node --check` 通過；6 種行為情境模擬全過；無 script injection 風險 |
| 3 | `Checkout main` / `Assemble changelog fragments` / `Dispatch deploy` 以 `merged == 'true'` 保護 | ✅ Pass | 三個 step 皆正確加上 `if: steps.squash_merge.outputs.merged == 'true'` |
| 4 | `.github/workflows/assemble-changelog.yml` 觸發條件、concurrency、最小權限與防遞迴 | ✅ Pass | `push` to `main` + `paths: ['docs/changelog.d/**']`，`permissions: { contents: write }`，共用 `auto-merge-main`，使用 `GITHUB_TOKEN` 不遞迴 |
| 5 | `scripts/merge_changelog_fragments.py` 純 stdlib、反向排序、刪檔、忽略規則、缺 marker fail-fast | ✅ Pass | 系統 `/usr/bin/python3` (3.9.6) 可直接執行，16 個單元測試全過 |
| 6 | 真實 `docs/CHANGELOG.md` 複本實跑合併無亂碼、無多餘空行、精準插在獨立 marker 下方 | ✅ Pass | Round 2 修復 `MARKER_LINE_RE` 獨立行匹配後，第 5 行標頭文字完全完好，2 份碎片依反向排序精準插在第 16 行獨立 marker 下方並刪除原碎片 |
| 7 | 文件一致性（`docs/changelog.d/README.md`、`docs/CHANGELOG.md`、`SKILL.md`、`AGENTS.md`、`CLAUDE.md`） | ✅ Pass | 改動精準、Surgical Changes，無無關修改 |

---

## 2. Test Results（Round 2）

| 測試項目 | 指令 | 結果 |
|---|---|---|
| 新增單元測試 | `PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/test_merge_changelog_fragments.py -v` | **16 passed** in 0.07s |
| 既有套件 Regression | `PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/ --ignore=tests/test_local_integration.py -q` | **696 passed** in 15.05s |

---

## 3. 獨立重測輸出

### 3.1 系統 `python3` 真實 `docs/CHANGELOG.md` 複本實測（Round 2）
使用系統 `/usr/bin/python3`（Python 3.9.6，非 venv）複製真實 `docs/CHANGELOG.md` 與 2 份測試碎片檔（`2026-12-27-feature-a.md`、`2026-12-27-feature-b.md`）執行：
```bash
/usr/bin/python3 scripts/merge_changelog_fragments.py \
  --fragments-dir "$TMPDIR_QA/changelog.d" \
  --changelog "$TMPDIR_QA/CHANGELOG.md"
```
輸出：
- Exit code：`0`（`Assembled 2 changelog fragment(s)...`）。
- 碎片目錄僅剩 `README.md`，兩份 `.md` 碎片已刪除。
- `diff -u` 輸出乾淨無亂碼與多餘空行，第 5 行標頭說明完好無損，新條目精準插在第 16 行獨立 `<!-- 新條目從這裡開始 -->` 正下方：
```diff
@@ -14,6 +14,14 @@
 ---
 
 <!-- 新條目從這裡開始 -->
+
+## 2026-12-27 — feature-b — evaluator — ✅ Pass
+- 連結：docs/qa-reports/feature-b.md
+- 備註：中文測試 B
+
+## 2026-12-27 — feature-a — evaluator — ✅ Pass
+- 連結：docs/qa-reports/feature-a.md
+- 備註：中文測試 A
 
 ## 2026-12-27 — daily-news-push — evaluator — ✅ Pass
 - 連結：docs/qa-reports/daily-news-push.md
```

### 3.2 `actions/github-script` JS 語法與行為驗證（`node v22.18.0`）
- `node --check` 抽驗 `.github/workflows/auto-merge.yml` 中 2 段 `github-script`（`Squash merge`、`Dispatch deploy`）：皆 `rc=0`, `stderr=''`。
- Node.js 行為模擬測試 6 情境全部通過：
  - Case 1 (already merged → skip, `merged=false`): PASS
  - Case 2 (label removed → skip, `merged=false`): PASS
  - Case 3 (`mergeable=null` → retry and merge, `merged=true`): PASS
  - Case 4 (`mergeable_state=dirty` → comment & fail, `merged=false`): PASS
  - Case 5 (HTTP 409 transient → retry and merge, `merged=true`): PASS
  - Case 6 (HTTP 405 concurrent merge → graceful skip, `merged=false`): PASS

---

## 4. Findings

### 🔴 Critical
- 無（Round 1 檢出之 `find(MARKER)` 誤中 `docs/CHANGELOG.md` 第 5 行行內說明文字缺陷，已於 Round 2 改採 `MARKER_LINE_RE = re.compile(rf"^[ \t]*{re.escape(MARKER)}[ \t]*$", re.MULTILINE)` 修復並補齊 3 項回歸測試，複驗通過）。

### 🟡 Warnings
- 無。

### 🟢 Suggestions
1. 在 `auto-merge.yml` 與 `assemble-changelog.yml` 的 `Assemble changelog fragments` 步驟中，若未來有手動 push 與 workflow `git push origin HEAD:main` 發生極短時間窗的競態，可視需要改為 push 前 `git pull --rebase origin main`；目前已有 `concurrency: group: auto-merge-main` 保護，維持極簡即可。

### ✅ What looks good
- `auto-merge.yml` 拆分為 `wait-checks`（per-PR concurrency, `cancel-in-progress: true`）與 `merge`（global `auto-merge-main`, `cancel-in-progress: false`），徹底解決原本多 PR 並發 merge 與無效 `check_suite` trigger 問題。
- `squash_merge` 的狀態檢查（`merged` / `state` / `auto-merge` label）、`mergeable === null` 與 HTTP 409/405 退避重試、`dirty` 衝突留言並阻斷後續步驟皆實作扎實，且零 script injection 風險。
- `assemble-changelog.yml` 權限最小化（僅 `contents: write`）、正確利用 `GITHUB_TOKEN` 防遞迴特性。
- `scripts/merge_changelog_fragments.py` 保持純 stdlib、以 `MARKER_LINE_RE` 精準匹配獨立行 marker、缺失 marker fail-fast 不刪檔，且具備完整單元與真實複本回歸測試。

---

## 5. 結論

**✅ Pass** — 所有需求與驗收條件皆已通過獨立驗證，🔴 0 Critical、🟡 0 Warnings、🟢 1 Suggestion，可進行提交與後續交付。
