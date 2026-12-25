# Contract: workflow-trace-dashboard

- **對應 Spec**: `docs/specs/workflow-trace-dashboard.md`
- **相關決策**: `docs/decisions/0013-request-trace-persistence.md`、`docs/decisions/0015-local-readonly-workflow-trace-dashboard.md`
- **Date**: 2026-12-25
- **交付順序建議**：P1-A（財報提醒全生命週期 Trace）→ P1-B（Dashboard 唯讀 API 與 `DASHBOARD_READ_ONLY` 護欄）→ P1-C（零建置前端 Workflow 視覺化 + Trace 雙向高亮連動）→ P1-D（Makefile 便捷指令）→ P2（選配增強）。所有 P1 皆為交付必備項。

---

## P1 — 核心交付項（Must Have）

### P1-A：財報提醒全生命週期 Trace（`src/agent/scheduler_handler.py`）

- [ ] 新增常數 `EARNINGS_REMINDER_TRACE_CHAT_ID = "__earnings_reminder__"` 與共用寫入函式 `_save_earnings_trace(...)`，沿用既有 `traces` schema（`chat_id`, `ts`, `trace_id`, `user_message`, `fast_path=False`, `playbook_hits=[]`, `history_msg_count=0`, `history_char_count=0`, `tools`, `iterations=0`, `usage` 全 0, `usage_by_iteration=[]`, `total_ms`, `outcome`, `reply`, `reply_char_count`, `model`, `ttl`, `bucket="trace"`）。
- [ ] `sync_earnings()` 完整儀表化：
  - `user_message = f"sync_earnings(days={SYNC_DAYS})"`
  - 依序記錄 `iteration=1` 工具步驟：`load_watchlist_symbols`、`fetch_earnings_calendar`（`symbols > 0` 時）、`cleanup_stale_earnings`（`symbols > 0` 時），各步驟皆含 `duration_ms`、`result_type`、`result_size`、`ok`、`summary_preview`（失敗時含遮罩後 `error`）。
  - 完整覆蓋 4 種 outcome：`sync_completed`、`sync_empty`、`sync_partial_error`、`sync_error`（前置 DB 例外先寫 Trace 再**原樣重拋**）。
  - `sync_earnings()` 回傳值維持原 `list[str]`（僅含抓取失敗標的，不含 cleanup 失敗標的），既有行為 100% 不變。
- [ ] `_notify_local(target_date: str)` 與 `_company_summary(...)` 完整儀表化：
  - `user_message = f"notify_earnings(date={target_date})"`
  - `trace_ts` 於寫入 Trace 前取得 `datetime.now(timezone.utc).isoformat()`，確保與 `sync_earnings()` 同秒執行時排序嚴格較新。
  - 依序記錄 `iteration=1` 工具步驟：`query_watchlist_earnings`（含 `stale` 狀態）、`check_unnotified`（有財報列時）、`fetch_company_news`（發生快取未命中需抓新聞時）、`generate_company_summaries`（含 `cache_hit` / `generated` / `fallback` 統計）、`push_earnings_notifications`（含 `sent` / `failed` 統計）。
  - 完整覆蓋 5 種 outcome：`notify_no_earnings`、`notify_already_notified`、`notify_completed`、`notify_partial_error`（推播部分失敗或摘要降級回退）、`notify_error`（關鍵 DB 操作例外先寫 Trace 再**原樣重拋**）。
  - `_company_summary` 呼叫 `run_agent(prompt, [])` 之 2 參數簽名**不得修改**，既有 `NON_CACHEABLE_FALLBACK_MESSAGES` 不快取、單訂閱者失敗隔離與 `_stale_banner` 行為 100% 不變。
- [ ] **純可觀測性與安全性**：
  - `save_trace()` 失敗由 `try/except` 捕獲並記 `logger.warning`，絕不中斷原本回傳或異常行為。
  - 所有 `error`、`summary_preview`、`reply` 皆經 `_sanitize_error()` 遮罩（無 Finnhub `token=` 或 Telegram `bot<id>:<token>` 洩漏）並嚴格截斷（`summary_preview <= 200`、`error <= 300`、`reply <= 4000`），單筆 JSON 體積遠低於 400KB。
- [ ] **CLI 相容性**：`python -m agent.trace list --chat-id __earnings_reminder__` 與 `python -m agent.trace show <trace_id>` 無需修改即可完整顯示表格與 Harbor Receipt。

### P1-B：唯讀 Trace API 與 `DASHBOARD_READ_ONLY` 防護（`src/agent/dashboard/` + `src/agent/local_server.py`）

- [ ] 新增純 Python 模組 `src/agent/dashboard/service.py`（不 import `fastapi`），實作：
  - `classify_trace_task(trace)`：`__market_summary__` → `"market_summary"`、`__earnings_reminder__` → `"earnings_reminder"`、其餘 → `"agent"`。
  - `get_meta()`：回傳 `backend`（`local` / `dynamodb`）、`read_only: true`、`read_only_enforced`、`timezone: "Asia/Taipei"`、`utc_offset: "+08:00"`、`storage_label`、`limits`（`default_limit=30`, `max_limit=100`, `max_scan_fetch=200`）與三大任務設定清單。
  - `query_traces(task, chat_id, outcome, since, limit)`：
    - 驗證 `task`、`limit`（1..100）與 `since`（`YYYY-MM-DD` 視為 Asia/Taipei 00:00:00+08:00 轉 UTC；完整 ISO8601 正規化為 UTC；非法格式拋 ValueError 由路由回 `422`）。
    - 嚴格有界查詢：不掃全表，最多向 `backend.list_traces()` 請求 `min(limit * 4, 200)` 筆（無需後過濾時直接傳 `limit`）；`task` 與 `chat_id` 衝突時回空陣列（0 DB 查詢）。
    - 每筆摘要預先算好 `task`、`ts_taipei`、`llm_start_taipei`、`llm_ms`、`tool_count`、`tool_names`、`user_message_preview`。
  - `get_trace_detail(trace_id, chat_id=None)`：查詢單筆完整收據，回傳標準化 `timeline`（依 `iteration` 分組之 `llm_calls` 與 `tools`，含 `started_at_taipei`）、`task`、`ts_taipei`（含 `+08:00`）、`llm_start_taipei`、`llm_ms`、`usage`、`reply`、`legacy_no_reply`；查無時回 `None`。
- [ ] 新增 `src/agent/dashboard/router.py`（掛載於 `src/agent/local_server.py`）：
  - `GET /` → `307` 導向 `/workflows`
  - `GET /workflows` → 回傳 `src/agent/dashboard/static/index.html`
  - `GET /workflows/assets/{filename}` → 嚴格白名單 `{"styles.css", "workflows.js", "app.js"}`，其餘回 `404`（防 Path Traversal）
  - `GET /api/meta` → 回傳 `get_meta()`
  - `GET /api/traces` → 支援 `task` / `chat_id` / `outcome` / `since` / `limit`；後端異常回 `503` 並經 `_sanitize_error()` 遮罩
  - `GET /api/traces/{trace_id}` → 支援選用 `chat_id` query param；查無回 `404`；後端異常回 `503` 並遮罩
- [ ] `src/agent/local_server.py` 新增 `DASHBOARD_READ_ONLY` 中介層（預設關閉，不影響既有 `make dev` 與整合測試）：
  - 當 `os.getenv("DASHBOARD_READ_ONLY", "").lower() in {"1", "true", "yes"}` 時，僅允許 `GET`/`HEAD` 存取 `/`、`/workflows`、`/workflows/assets/*`、`/api/meta`、`/api/traces`、`/api/traces/*`、`/health`；其餘路徑與方法一律回傳 `403 Forbidden`。

### P1-C：零建置互動式前端（`src/agent/dashboard/static/`）

- [ ] 檔案僅限純靜態資產（`index.html`、`styles.css`、`workflows.js`、`app.js`），**零外部 CDN URL**（不引用 Google Fonts、jsdelivr、unpkg、cdnjs 等），完全離線可正常渲染。
- [ ] **三大任務 Workflow 藍圖與節點詳細面板**：
  - 頂部 3 個 Tab 切換「每日新聞摘要」、「Agent 問答」、「財報提醒」。
  - 每個 Workflow 具備清晰分階段流程圖（SVG 連線 + 語意化節點卡片，對齊 Spec §7.3 全部節點），點擊任一節點即在詳細面板顯示 100% 忠於現有原始碼之檔案路徑、函式、排程時間、DynamoDB 表、外部 API、快取／早停／錯誤分支與可能 `outcome`。
- [ ] **Trace 列表、篩選與雙向高亮連動**：
  - 顯示後端環境徽章（明確區分 Local SQLite vs AWS DynamoDB 唯讀）。
  - 提供任務、Outcome、Chat ID、起始日期（Asia/Taipei）、筆數上限篩選與手動「重新整理」按鈕（不自動輪詢）。
  - 點選任一筆 Trace 時：呼叫 `GET /api/traces/{trace_id}?chat_id=...`，自動切換至對應任務 Tab，依據 `evaluateTracePath(task, trace)`（符合 Spec §7.3 對應表）在流程圖上高亮每個節點與邊線（成功綠 `success` / 早停快取藍或琥珀 `early_stop` / 錯誤紅 `error` / 未執行灰 `skipped`），並同步顯示 Harbor Receipt（KPI 卡片、Route 資訊、分輪次 Timeline、工具輸入輸出與 `evidence_preview`、`reply`）。
  - 提供「清除 Trace 選取」按鈕回到純藍圖檢視模式。
- [ ] **離線降級與資安鐵律**：
  - 當 `/api/meta` 或 `/api/traces` 不可達（如網路斷線或以 `file://` 開啟）時，清楚顯示離線提示橫幅並保留三大任務流程藍圖與節點說明瀏覽功能。
  - **嚴格防 XSS**：前端程式碼嚴禁將任何 API 回傳／Trace 內容寫入 `innerHTML` / `outerHTML` / `insertAdjacentHTML`，全面以 `document.createElement` + `textContent` 組裝 DOM。
  - **純唯讀 UI**：頁面不包含任何觸發同步、推播、寫入或刪除動作之按鈕或表單。

### P1-D：Makefile 指令與零回歸邊界

- [ ] `Makefile` 新增 `.PHONY` 目標 `dashboard`（本機 SQLite，綁定 `127.0.0.1:$(PORT)`，預設 `PORT ?= 8080`，無需 `.env` 金鑰即可啟動）與 `dashboard-prod`（設定 `STORAGE_BACKEND=dynamodb DASHBOARD_READ_ONLY=1 AWS_REGION=$(REGION)`，綁定 `127.0.0.1:$(PORT)`，啟動前印出唯讀警示訊息）。
- [ ] **嚴格不變動清單**：`infra/template.yaml`、`Dockerfile`、`pyproject.toml`、`src/agent/db/backend.py`、`src/agent/webhook_handler.py`、`src/agent/processor_handler.py`、`docs/CHANGELOG.md` 全數零變更。

---

## P2 — 選配增強（Nice to Have，不阻擋 DoD）

- [ ] 流程圖提供鍵盤上下左右或 `Esc`（清除選取）快捷鍵操作。
- [ ] Trace 詳情收據提供「複製 CLI 指令（`python -m agent.trace show <trace_id> --chat-id <chat_id>`）」純唯讀輔助按鈕。
- [ ] 在 `docs/runbook.md` 補充「使用 `make dashboard` / `make dashboard-prod` 進行線上觀測」簡短操作段落。

---

## Acceptance Criteria（可驗證驗收條件）

1. **AC-1（財報同步 4 出口 Trace）**：分別觸發 `sync_earnings()` 的正常完成、空追蹤清單、部分標的失敗（含抓取失敗與清理失敗）、以及 `get_active_watchlist_symbols` 拋例外，確認各落地 1 筆 `chat_id="__earnings_reminder__"` Trace，對應 `outcome` 為 `sync_completed` / `sync_empty` / `sync_partial_error` / `sync_error`，工具步驟與統計正確，`sync_error` 先存 Trace 後原樣重拋，且原回傳值契約完全不變。
2. **AC-2（財報推播 5 出口 Trace）**：分別觸發 `_notify_local()` 的無當日財報、全部已通知、正常推播完成（含全快取命中與新生成）、部分失敗（推播失敗與摘要降級／`NON_CACHEABLE_FALLBACK_MESSAGES`）、以及 DB 例外，確認對應 `outcome` 為 `notify_no_earnings` / `notify_already_notified` / `notify_completed` / `notify_partial_error` / `notify_error`，工具明細正確，`notify_error` 先存 Trace 後原樣重拋，且 `_company_summary` 維持 `run_agent(prompt, [])` 呼叫簽名。
3. **AC-3（Trace 失敗隔離與脫敏）**：`save_trace()` 拋例外時 `sync_earnings()` 與 `_notify_local()` 照常完成；含 Finnhub `token=SECRET` 與 Telegram `api.telegram.org/bot123:SECRET/sendMessage` 的錯誤在 Trace JSON 中 100% 遮罩為 `***`；單筆 Trace JSON < 10KB（遠低於 DynamoDB 400KB 上限）；`python -m agent.trace list --chat-id __earnings_reminder__` 與 `show <trace_id>` 正常輸出。
4. **AC-4（唯讀 API 契約與雙後端對稱）**：透過 FastAPI `TestClient` 針對 `LocalSQLiteBackend` 與 `moto` `DynamoDBBackend` 驗證 `GET /api/meta`、`GET /api/traces`（`task` / `chat_id` / `outcome` / `since` Asia/Taipei 日期轉 UTC / `limit` 邊界與 `422` 驗證 / `MAX_SCAN_FETCH=200` 上限）與 `GET /api/traces/{trace_id}`（含 `chat_id` 最佳化與 `404`），兩後端回應結構一致。
5. **AC-5（`DASHBOARD_READ_ONLY=1` 防護與靜態路由安全）**：啟用 `DASHBOARD_READ_ONLY=1` 時，`GET /`、`GET /workflows`、`GET /workflows/assets/app.js`、`GET /api/meta`、`GET /api/traces`、`GET /health` 回傳 2xx/3xx；`POST /webhook`、`GET /market-summary`、`GET /earnings`、`GET /news`、`GET /watchlist/111` 皆回 `403`。請求 `/workflows/assets/../../config.py` 或未列白名單檔名回 `404`。
6. **AC-6（前端互動、高亮映射與 XSS 防護）**：
   - `workflows.js` 的 `evaluateTracePath(task, trace)` 對三大任務所有代表性 `outcome`（成功／早停快取／錯誤／未執行）輸出與 Spec §7.3 一致的節點狀態。
   - 靜態檔零外部 CDN URL，無動態 `innerHTML` 寫入點；含 `<img src=x onerror=alert(1)>` 的 `user_message` 與 `reply` 渲染為純文字不執行腳本。
   - 離線（API 回 503 或斷線）時頁面顯示降級提示且三大 Workflow 藍圖與節點說明仍可正常點擊切換。
7. **AC-7（零回歸與零額外依賴）**：`infra/template.yaml`、`Dockerfile`、`pyproject.toml`、`src/agent/db/backend.py` 零 diff；`make test`（含 `TZ=UTC`）與 `tests/test_local_integration.py` 全數通過。

---

## 測試與驗證策略（Verification Plan）

### 1. Unit Tests
- **`tests/test_earnings_reminder_trace.py`**（或擴充 `tests/test_scheduler.py`）：
  - `sync_earnings` 4 種 outcome + `cleanup_failed` 行為不變 + `save_trace` 失敗隔離 + Finnhub token 遮罩。
  - `_notify_local` 5 種 outcome（含 `stale=True`、全快取命中不抓新聞、`fetch_company_news` 失敗降級、Groq 例外與 `NON_CACHEABLE_FALLBACK_MESSAGES` 降級、單一訂閱者推播失敗隔離與 Telegram bot token 遮罩、`save_trace` 失敗隔離）。
  - `moto` DynamoDB `save_trace` / `list_traces(chat_id="__earnings_reminder__")` round-trip + payload 體積斷言 + `python -m agent.trace` CLI 整合斷言。
- **`tests/test_dashboard_api.py`**：
  - `GET /api/meta`（local 與 moto dynamodb 兩種模式）。
  - `GET /api/traces`（`task=all/agent/market_summary/earnings_reminder`、衝突 `task+chat_id` 零查詢、`outcome` 過濾、`since=YYYY-MM-DD` 跨日界線 UTC+8 轉 UTC 測試、`limit` 1..100 邊界與 0 / 101 回 `422`、非法 `task`/`since` 回 `422`、`MAX_SCAN_FETCH=200` 呼叫參數斷言）。
  - `GET /api/traces/{trace_id}`（存在／`404`／帶 `chat_id` 透傳給 `backend.get_trace`／`timeline` 分組格式／舊版無 `reply` 時 `legacy_no_reply=True`／後端例外回 `503` 且遮罩密鑰）。
  - `GET /` 導向 `/workflows`、`GET /workflows` 回 HTML、`GET /workflows/assets/{styles.css,workflows.js,app.js}` 回 200、Path Traversal 與未知檔名回 `404`。
  - `DASHBOARD_READ_ONLY=1` 中介層測試（允許白名單端點、阻擋 `/webhook` / `/market-summary` / `/earnings` / `/news` / `/watchlist/1` 回 `403`）；未設時不影響既有路由。
- **既有回歸測試**：
  - `PYTHONPATH=src uv run pytest tests/ -v`（預設時區）
  - `TZ=UTC PYTHONPATH=src uv run pytest tests/ -v`（模擬 Lambda / CI UTC 時區）
  - `PYTHONPATH=src uv run pytest tests/test_local_integration.py -v`
  - `PYTHONPATH=src uv run pytest tests/test_dockerfile_deps.py tests/test_template_schedule.py -v`

### 2. Frontend Logic & Static Security Checks
- 若本機環境具備 `node`：直接載入 `workflows.js` 針對三大任務共 ≥ 12 種代表性 Trace fixture 執行 `evaluateTracePath` 單元斷言（驗證成功綠／早停藍琥珀／錯誤紅／未執行灰映射 100% 精準）。
- 靜態安全掃描：確認 `src/agent/dashboard/static/*` 不含外部 `http://`/`https://` 資源引用（`<script src=http`、`<link href=http`、`@import url(http`）且不含 `.innerHTML` / `.outerHTML` / `insertAdjacentHTML`。

### 3. Live Local Smoke / Browser 驗證
- 以臨時 SQLite（`LOCAL_STORE_PATH=/tmp/...`）寫入三大任務真實格式 Trace（含一筆帶有 `<img src=x onerror=alert(1)>` 惡意字串之 `agent` Trace 與各 1 筆 `market_summary` / `earnings_reminder` Trace），啟動本機 `uvicorn agent.local_server:app`：
  - `curl` 驗證 `/api/meta`、`/api/traces`、`/api/traces/{trace_id}`、`/workflows` 與 `DASHBOARD_READ_ONLY=1` 行為。
  - 若環境可用 headless browser（或瀏覽器檢視），確認頁面無 Console Error、三大 Tab 流程圖正確繪製、點擊 Trace 觸發節點高亮與 Harbor Receipt 顯示，且 XSS payload 以純文字安全渲染。

---

## Definition of Done（DoD）

1. 所有 P1 Deliverables（P1-A ~ P1-D）全部完成並符合 AC-1 ~ AC-7。
2. `PYTHONPATH=src uv run pytest tests/ -v`（預設時區與 `TZ=UTC`）及 `tests/test_local_integration.py` 全綠，無任何既有測試弱化。
3. 本機實機啟動 Dashboard Smoke 驗證通過（涵蓋三大任務 Trace 顯示、`DASHBOARD_READ_ONLY=1` 403 驗證、XSS 安全渲染與 `python -m agent.trace` CLI 驗證）。
4. `git diff` 確認 `infra/template.yaml`、`Dockerfile`、`pyproject.toml`、`src/agent/db/backend.py`、`docs/CHANGELOG.md` 均零變更。
5. Evaluator 獨立驗收產出 `docs/qa-reports/workflow-trace-dashboard.md` 且 Verdict 為 `✅ Pass`（0 Critical）。
