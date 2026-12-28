---
name: sprint
description: >-
  用於需要完整規格 (Spec) 與契約 (Contract) 的大型功能或重構任務。包含 Planner → Generator → Evaluator 完整三階段與自動 PR 流程。
---

# Sprint Workflow

用於較大型的功能開發、跨模組重構或需要事前設計規格的變更。

## 流程規範

### Phase 1: Planner（規格與架構設計）

1. **撰寫 Spec**：
   - 建立 `docs/specs/<sprint-name>.md`，描述背景、目標、使用者情境與介面設計。
2. **撰寫 Contract**：
   - 建立 `docs/contracts/<sprint-name>.md`，定義精確的驗收條件、Deliverables（如 P1 核心功能 / P2 進階項目）、DoD（Definition of Done）與測試策略。
3. **追加 CHANGELOG（含架構／方案決策）**：
   - 在 `docs/changelog.d/<YYYY-MM-DD>-<sprint-name>-planner.md` 寫入 Planner 階段碎片檔（標註 spec/contract 連結；合併進 `main` 後自動彙整至 `docs/CHANGELOG.md`）。
   - 若涉及架構或方案取捨，直接在該碎片檔的 `- 決策：` 欄位以 2~3 句簡潔寫出前因後果與 trade-off（選了什麼、為何不選其他方案、取捨／代價為何），不另立獨立 ADR 檔案、不堆砌技術實作細節。

### Phase 2: Generator（實作與單元/整合測試）

1. **依據 Contract 實作**：
   - 嚴格依照契約中定義的 P1/P2 交付項目開發。
   - 保持最小代碼更動，避免過度設計。
2. **撰寫與執行測試**：
   - 編寫對應的單元測試與整合測試。
   - 驗證測試全部通過：
     ```bash
     PYTHONPATH=src uv run pytest tests/ -v
     PYTHONPATH=src uv run pytest tests/test_local_integration.py -v
     ```
   - 若動到 AWS SAM template，進行驗證：
     ```bash
     sam validate --region ap-northeast-1 --lint
     ```

### Phase 3: Evaluator（驗收、QA 報告與開 PR）

1. **對照 Contract 驗收**：
   - 逐條核對 Contract 中的 checklist 與可交付項目。
   - 執行獨立重測，記錄 P50/P95 數據或邊界條件。
2. **產出 QA Report**：
   - 在 `docs/qa-reports/<sprint-name>.md` 寫入完整 QA 報告。
3. **追加 CHANGELOG**：
   - 在 `docs/changelog.d/<YYYY-MM-DD>-<sprint-name>-evaluator.md` 寫入 Evaluator 階段碎片檔（合併進 `main` 後自動彙整至 `docs/CHANGELOG.md`）；只記錄改動原因、主要變更與方案取捨，詳細測試數據留在 QA Report。
4. **交付上線（`ship`）**：
   - 驗收通過後交由 `ship` skill（`.agents/skills/ship/SKILL.md`）執行安全檢查、建分支、逐檔 Conventional Commit、push、開立掛 `auto-merge` label 的 PR，並接棒 `ci-watcher` 追蹤直到自動合併與完成 AWS 部署上線。
