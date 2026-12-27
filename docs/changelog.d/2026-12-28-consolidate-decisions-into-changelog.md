## 2026-12-28 — consolidate-decisions-into-changelog — evaluator — ✅ Pass
- 連結：docs/qa-reports/consolidate-decisions-into-changelog.md
- 決策：將獨立的 `docs/decisions/`（ADR）目錄整合進 `docs/CHANGELOG.md` 各條目的選填 `- 決策：` 欄位並移除舊目錄，同時移除 CHANGELOG 的 `- 驗證：` 欄位改由 QA Report 承載測試細節。原因是多數決策屬單次 Sprint 的方案取捨，與執行紀錄拆開維護造成分散，而測試明細重複寫在 CHANGELOG 徒增雜訊，合併於時間軸上更能聚焦「為何改動與取捨」。代價是無法再以獨立編號檔全文詳列底層設計細節（細節留存於對應 Spec／Contract／QA Report），且既有歷史 Spec／Contract／QA Report 中的舊 ADR 路徑維持歷史原貌不再逐一改寫。
- 備註：原 `docs/decisions/0001`～`0015` 全部 15 份 ADR 已完整整合至 `docs/CHANGELOG.md` 對應條目並移除 `docs/decisions/` 目錄，同步移除 `docs/CHANGELOG.md` 歷史條目的 `- 驗證：` 欄位並更新 `docs/changelog.d/README.md`、`.agents/skills/{feature,sprint}/SKILL.md`、`AGENTS.md`、`CLAUDE.md`、`docs/TASKS.md`、`docs/local-daily-schedule.md` 及 3 處程式碼／測試 docstring。
