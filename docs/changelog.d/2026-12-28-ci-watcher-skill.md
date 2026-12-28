## 2026-12-28 — ci-watcher-skill — evaluator — ✅ Pass
- 連結：docs/qa-reports/ci-watcher-skill.md
- 決策：將 PR 開立後的 GitHub Actions CI 監看、安全邊界內自動修復重推（最多 2 次循環）與合併後部署確認抽成獨立的 `ci-watcher` skill，而非混入 `sprint` 的 `evaluator` 階段或無條件自動重試部署失敗。原因是拆分職責可讓本地驗收與遠端 CI／部署監控各自聚焦，並以明確的修復白名單與上限防止自動修改誤觸核心業務邏輯、IaC 或雲端部署。代價是交付流程多一段交棒步驟，超出安全邊界（如 `deploy` 失敗或合併衝突）時仍須人工或 `infra-engineer` 介入。
- 備註：新增 `.agents/skills/ci-watcher/SKILL.md`（涵蓋 Stage 1～4 監看、根因診斷、安全修復邊界與合併後 `deploy.yml` 追蹤），並同步串接 `.agents/skills/sprint/SKILL.md`（Phase 3 第 5 步）、`AGENTS.md` 與 `CLAUDE.md`；業務程式碼與 workflow YAML 零變動。
