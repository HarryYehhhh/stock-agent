# Changelog Fragments (`docs/changelog.d/`)

為避免多 PR 並行開發時在 `docs/CHANGELOG.md` 頂端發生合併衝突，各 PR 不直接修改 `docs/CHANGELOG.md`，改於本目錄新增獨立的碎片檔。

## 命名規範

- 一般功能／單一階段：`YYYY-MM-DD-<slug>.md`（例如 `2026-12-27-daily-news-push.md`）
- 多階段 Sprint：`YYYY-MM-DD-<slug>-<stage>.md`（例如 `2026-12-27-dashboard-table-explorer-planner.md`、`2026-12-27-dashboard-table-explorer-evaluator.md`）
- 檔名採字典序反向排序彙整，日期較新的條目會排在最上方。

## 條目格式

```markdown
## YYYY-MM-DD — <sprint 或 feature> — <agent> — <一句話結果>
- 連結：docs/qa-reports/<name>.md
- 驗證：Unit <result>；Integration <not required / pass / fail>；E2E <not required / pass / fail>；External Smoke <not requested / pass / fail>（blocking: <true/false>）
- 備註：循環次數、未解問題、後續工作（若有）
```

## 自動彙整機制

- **Auto Merge PR**：`.github/workflows/auto-merge.yml` 在 squash merge 完成後自動執行 `python3 scripts/merge_changelog_fragments.py`，將本目錄所有碎片檔（忽略 `README.md` 與點開頭隱藏檔）插入 `docs/CHANGELOG.md` 的 `<!-- 新條目從這裡開始 -->` 正下方並刪除已彙整的碎片檔。
- **手動合併 PR**：`.github/workflows/assemble-changelog.yml` 監聽 `main` 分支的 `docs/changelog.d/**` 變更，自動執行相同的彙整流程。
