---
name: feature
description: >-
  用於方向已明確的小功能開發、Bug 修復或補充測試。包含 Generator（實作與測試）與 Evaluator（獨立驗收與產出 QA Report、更新 CHANGELOG）兩階段。
---

# Feature Development Workflow

用於已討論清楚範圍的小型功能、修復 Bug 或補充測試。

## 流程規範

### Phase 1: Generator（實作與測試）

1. **明確假設與成功標準**：在開始前清楚陳述假設與成功標準。
2. **Bug 重現測試先行**：若為修復 Bug，必須先寫一個能重現該 Bug 的失敗測試。
3. **最小精準變更（Surgical Changes Only）**：
   - 僅修改與需求直接相關的程式碼。
   - 不「順手改進」無關的程式碼。
4. **本地測試驗證**：
   ```bash
   PYTHONPATH=src uv run pytest tests/ -v
   PYTHONPATH=src uv run pytest tests/test_local_integration.py -v
   ```
   若有修改 `infra/template.yaml`，執行：
   ```bash
   sam validate --region ap-northeast-1 --lint
   ```

### Phase 2: Evaluator（驗收與報告）

1. **獨立驗證**：
   - 評估者須親自執行測試，不可僅引用 Generator 自報的數據。
   - 檢查測試覆蓋邊界與防回歸保護。
2. **產出 QA Report**：
   - 在 `docs/qa-reports/<feature-name>.md` 建立報告。
   - 格式應包含：
     - **需求 checklist**（項目 / Status / Note）
     - **Test results**（指令、通過數、既有 suite regression 確認）
     - **獨立重測**（關鍵函式/檢索/API 的獨立測試輸出）
     - **Findings**（🔴 Critical / 🟡 Warnings / 🟢 Suggestions / ✅ What looks good）
     - **結論**（是否可合併、後續建議）
3. **更新 CHANGELOG**：
   - 在 `docs/changelog.d/<YYYY-MM-DD>-<feature-name>.md` 建立獨立碎片檔（合併進 `main` 後由 GitHub Actions 自動彙整至 `docs/CHANGELOG.md`）。CHANGELOG 只記錄改動原因、主要變更與方案取捨，詳細測試數據留在 QA Report：
   ```markdown
   ## YYYY-MM-DD — <feature-name> — evaluator — ✅ Pass (或 ⚠️ Pass with issues / 🔴 Fail)
   - 連結：docs/qa-reports/<feature-name>.md
   - 決策：（選填；僅在涉及架構或方案取捨時填寫，2~3 句講清楚前因後果與代價）
   - 備註：為什麼有這次改動、主要變更摘要與後續工作（若有）
   ```
4. **交付**：Feature workflow 預設不自動 commit 或開 PR，留待開發者檢視；待使用者確認要交付上線後，呼叫 `ship` skill（`.agents/skills/ship/SKILL.md`）完成建分支、逐檔 commit、開 `auto-merge` PR 並接棒 `ci-watcher` 自動部署上線。
