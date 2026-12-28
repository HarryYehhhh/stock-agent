## 2026-12-28 — ship-skill — evaluator — ✅ Pass
- 連結：docs/qa-reports/ship-skill.md
- 決策：將「建分支、逐檔 Conventional Commit、push、開立 `auto-merge` PR 並接棒 `ci-watcher` 上線」抽為獨立的 `ship` skill，讓 `feature` 與 `sprint` 共用同一條標準化交付路徑，而非在各 workflow 各自重複維護 git／PR 指令。原因是把「開發驗收」與「打包交付上線」解耦後，能統一收斂安全護欄（禁直推 `main`、禁 `--force`、禁 `git add .`）並支援隨時單獨觸發交付。代價是多一個 skill 交棒環節，需同步維持 `feature`、`sprint`、`ship` 與 `ci-watcher` 之間的文件對齊。
- 備註：新增 `.agents/skills/ship/SKILL.md`（五步驟交付流程與安全護欄），同步更新 `.agents/skills/{feature,sprint}/SKILL.md`、`AGENTS.md`、`CLAUDE.md` 串接 `ship` skill，並將 `.agents/skills/ci-watcher/SKILL.md` 的本機絕對路徑改為可攜反引號路徑。
