# ADR-0015: 本機唯讀 Workflow 與 Trace 觀測網站（整合 `local_server.py`、零建置、唯讀護欄）

- **Date**: 2026-12-25
- **Status**: Accepted
- **相關**：ADR-0013（`traces` 表與 StorageBackend 雙實作）、`docs/specs/workflow-trace-dashboard.md`

## Context

專案已透過 `traces` 資料表（Local SQLite + AWS DynamoDB）與 `python -m agent.trace` CLI 完成 Agent 問答與每日新聞摘要的結構化觀測，並將於本次 Sprint 補齊財報提醒全生命週期 Trace（`chat_id="__earnings_reminder__"`）。然而，維護者仍需要一個能「同時看懂三大核心任務流程，並直接點選實際 Trace 在流程圖上高亮走過路徑」的視覺化介面，且需同時支援本機開發（SQLite）與線上診斷（DynamoDB）。

需要決定此觀測網站的部署與技術形態：
1. 整合在本機既有 `local_server.py`（FastAPI），搭配零建置純靜態前端與 `DASHBOARD_READ_ONLY=1` 護欄；
2. 獨立上雲部署（API Gateway + Lambda / S3 + CloudFront + 認證層）；
3. 使用第三方前端框架（React / Vite）建立獨立前端子專案。

## Decision

1. **本機掛載於 `local_server.py`，不上雲公開暴露**：
   - 觀測網站定位為維護者專用工具，直接由本機 `uvicorn agent.local_server:app` 綁定 `127.0.0.1` 提供服務（`make dashboard` 讀本機 SQLite；`make dashboard-prod` 設 `STORAGE_BACKEND=dynamodb` 經本機 AWS 憑證直連線上 `earnings-agent-traces`）。
   - 不新增雲端資源、不暴露公開 URL、不引入額外認證系統，維持 AWS 成本 ~$0/月 與 `infra/template.yaml` 零變更。
2. **零建置純靜態前端（Zero-Build-Step, Zero-CDN）**：
   - 前端靜態資源置於 `src/agent/dashboard/static/`（`index.html`、`styles.css`、`workflows.js`、`app.js`），零外部 CDN、零 npm/Node 建置步驟、不改 `pyproject.toml` 與 `Dockerfile`。
   - 所有動態文字嚴格透過 DOM API（`createElement` / `textContent`）組裝，禁止以動態資料寫入 `innerHTML` 以防 XSS。
3. **強制唯讀護欄（`DASHBOARD_READ_ONLY=1`）與有界查詢**：
   - 因 `local_server.py` 另含 `/webhook`、`/market-summary`、`/earnings` 等開發測試端點，`make dashboard-prod` 強制開啟 `DASHBOARD_READ_ONLY=1` 中介層，將非觀測白名單之所有路由與寫入方法回傳 `403 Forbidden`。
   - `/api/traces` 嚴格限定 `limit <= 100`、單次 Query 抓取上限 `200` 筆、絕不執行 DynamoDB Scan、不自動背景輪詢。
4. **財報提醒沿用 Sentinel `chat_id` 慣例**：
   - 採用 `chat_id="__earnings_reminder__"`（對齊 `"__market_summary__"` 與 `"__none__"`），零 Schema 變更且天然讓 `GET /api/traces?task=earnings_reminder` 走 DynamoDB 主表 PK Query。

## Consequences

- **正面**：零新依賴、零雲端費用、零 IaC 變更；同一份程式碼與 UI 無縫支援本機 SQLite 與線上 DynamoDB；離線時也能當純流程藍圖文件開啟。
- **正面**：`DASHBOARD_READ_ONLY=1` 從傳輸層結構性消除「開線上 Dashboard 不慎觸發寫入／推播」的操作風險。
- **負面 / trade-off**：需於本機透過 `uv` 啟動，無法直接從手機或公網分享連結；流程藍圖（`workflows.js`）與業務程式碼為宣告式對應，未來修改核心排程或節點時需同步維護藍圖定義。

## Alternatives Considered

- **上雲部署公開 Web App（S3/CloudFront 或 Lambda Web）**：可遠端免本機開機查看，但需新增登入認證（否則公開暴露對話 Trace 與使用者 `chat_id`）、新增 IaC 與維運成本，過度設計。否決。
- **React / Vite / Mermaid CDN 前端**：元件開發較快，但引入 npm toolchain 或外部 CDN 依賴，違反極簡原則與離線穩定要求。否決。
- **修改 `StorageBackend` 新增 `task` / `outcome` GSI**：可支援任意深度的跨任務 `outcome` 查詢，但須改 DynamoDB Schema 與 IaC；現階段以 `chat_id` sentinel 走主表 PK Query 搭配 `MAX_SCAN_FETCH=200` 記憶體過濾已完全足夠。否決。
