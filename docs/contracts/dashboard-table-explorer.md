# Contract: dashboard-table-explorer

- **對應 Spec**: `docs/specs/dashboard-table-explorer.md`
- **沿用決策**: `docs/decisions/0015-local-readonly-workflow-trace-dashboard.md`
- **Date**: 2026-12-27
- **交付順序建議**：P1-A（`tables_service.py` 雙後端唯讀查詢與正規化）→ P1-B（`router.py` API 端點與 `local_server.py` `DASHBOARD_READ_ONLY` 白名單）→ P1-C（零建置前端 Data Table Explorer 與主導覽整合）→ P2（選配增強）。所有 P1 皆為交付必備項。

---

## P1 — 核心交付項（Must Have）

### P1-A：雙後端唯讀表瀏覽服務（`src/agent/dashboard/tables_service.py`）

- [ ] 建立純 Python 模組 `src/agent/dashboard/tables_service.py`（**零 FastAPI 依賴**），以不可變常數 `TABLE_REGISTRY` 定義全部 12 張表白名單：
  - 11 張雙後端共用表：`company-summaries`、`conversations`、`corrections`、`earnings-calendar`、`earnings-notifications`、`news`、`processed-updates`、`rate-limits`、`subscribers`、`traces`、`watchlist`。
  - 1 張 SQLite 專屬表：`market-summaries`（DynamoDB 模式下不列於總覽，直接存取拋 `TableNotFoundError` 回 `404` 並提示改看 `news` 表 `bucket="market_summary"`）。
- [ ] 實作 `list_tables()`：
  - SQLite 模式：對 12 張表以 `PRAGMA query_only = ON` 執行 `SELECT COUNT(*)`，回傳 `count_mode: "exact"`、`item_count: int`、`size_bytes: null`。
  - DynamoDB 模式：透過 `get_backend()` 既有 table handle 執行 `table.meta.client.describe_table(TableName=table.name)`（0 RCU），回傳 `count_mode: "approx"`、`item_count: int`、`size_bytes: int`；單表異常時記錄遮罩後 `error` 與 `item_count: null`，不中斷其餘表。
  - 每張表回傳完整 metadata：`name`, `label`, `physical_name`, `description`, `item_count`, `count_mode`, `size_bytes`, `has_ttl`, `ttl_note`, `key_schema`, `gsi`, `summary_columns`, `error`。
- [ ] 實作 `count_table_exact(table_name)`：
  - SQLite 模式：`SELECT COUNT(*)`，回傳 `count`, `count_mode="exact"`, `capped=False`, `pages_scanned=1`。
  - DynamoDB 模式：有界分頁 `table.scan(Select="COUNT")`，硬上限 `EXACT_COUNT_MAX_PAGES = 20`、`EXACT_COUNT_MAX_ITEMS = 50_000`；掃完回 `count_mode="exact", capped=False`，觸及上限回 `count_mode="capped", capped=True`。
- [ ] 實作 `query_table_rows(table_name, *, limit=25, cursor=None, pk=None, gsi_key=None, q=None)`：
  - `limit` 嚴格驗證 `1 <= limit <= 50`（預設 `25`），否則拋 `ValueError`（路由回 `422`）。
  - `cursor` 嚴格驗證：長度 `<= 4096`、Base64URL + JSON 解析、`v == 1`、`b == backend`、`t == table_name`、`offset >= 0`（SQLite）或非空 `dict` `lek`（DynamoDB），任一失敗拋 `ValueError`（路由回 `422`）。
  - `processed-updates` 之 `pk` 驗證為整數（非整數拋 `ValueError` 回 `422`）。
  - **DynamoDB 查詢優先序**：
    1. 有 `pk`：複合主鍵走 `table.query` (`pk_query`)；單主鍵走 `table.get_item` (`get_item`)。
    2. 無 `pk` 且符合 GSI：`traces` 預設走 `trace-time-index` (`bucket="trace"`, DESC)；`news` 預設 `gsi_key="news"` 走 `published-at-index` (DESC，可選 `"market_summary"`，選 `"all"` 才退回有界 Scan)；`corrections` 指定 `status` 走 `status-index` (DESC)；`earnings-calendar` 指定 `earning_date`（驗證 `YYYY-MM-DD`）走 `earning-date-index` → 皆回報 `query_strategy="gsi_query"`。
    3. 其餘小表走有界 `table.scan` (`bounded_scan`)。
    4. 若帶 `q` 關鍵字：於上述查詢路徑上最多翻 `MAX_FILTER_PAGES = 3` 頁做記憶體 case-insensitive 過濾，回應標示 `filter_bounded=True`。
  - **SQLite 查詢**：所有表名與欄位名來自 `TABLE_REGISTRY` 白名單，篩選值一律使用 `?` 參數化，連線強制 `PRAGMA query_only = ON`，採 `LIMIT limit + 1 OFFSET offset` 計算 `has_more` 與 `next_cursor`。
- [ ] **資料正規化**：
  - DynamoDB：`Decimal` 遞迴轉 `int`（整數值）或 `float`（小數值；非有限值轉 `str`）；`set`/`frozenset` 轉排序 `list`；`bytes` 轉 Base64 字串。
  - SQLite：將 `traces` 之 JSON 欄位（`playbook_hits`, `tools`, `usage`, `usage_by_iteration`）與 `market_summaries.news_ids` 反序列化為物件/陣列；布林欄位（`active`, `high_credibility`, `notified`, `fast_path`）轉為 `bool`。

### P1-B：唯讀 API 路由與 `DASHBOARD_READ_ONLY=1` 護欄（`src/agent/dashboard/router.py` + `src/agent/local_server.py`）

- [ ] `src/agent/dashboard/router.py` 新增三個唯讀 `GET` 端點：
  - `GET /api/tables` → 呼叫 `list_tables()`
  - `GET /api/tables/{table_name}/count` → 呼叫 `count_table_exact(table_name)`
  - `GET /api/tables/{table_name}/rows` → Query params `limit`（預設 25、1..50）、`cursor`、`pk`、`gsi_key`、`q`
  - 錯誤映射：表不存在回 `404`；參數/cursor 驗證錯回 `422`；後端例外回 `503` 且錯誤訊息經 `_truncate_error()`（含 `_sanitize_error()`）遮罩。
- [ ] `src/agent/dashboard/router.py` 的 `ALLOWED_ASSETS` 同步加入 `"tables.js": "application/javascript; charset=utf-8"`（維持嚴格白名單防 Path Traversal）。
- [ ] `src/agent/local_server.py` 同步更新 `DASHBOARD_READ_ONLY=1` 中介層：
  - `_READ_ONLY_EXACT_PATHS` 加入 `"/api/tables"`。
  - `_is_read_only_allowed()` 允許 `path.startswith("/api/tables/")`（限 `GET` / `HEAD`，且維持 `_has_parent_traversal(path)` 檢查）。
  - 任何非 `GET`/`HEAD` 方法（如 `POST` / `PUT` / `DELETE`）存取 `/api/tables*` 於唯讀模式回 `403 Forbidden`。

### P1-C：零建置前端 Data Table Explorer（`src/agent/dashboard/static/`）

- [ ] 維持**零外部 CDN、零建置步驟**；更新 `index.html`、`styles.css`、`app.js`，並新增 `tables.js`。
- [ ] **頂部主導覽切換**：
  - 新增「Workflows & Traces」（預設）與「Data Tables」主視圖頁籤，並與 URL hash（`#workflows` / `#tables` / `#tables/<table_name>`）同步。
  - 切至「Data Tables」時才首次載入 `GET /api/tables`（Lazy Load，不增加預設頁面載入成本，亦無自動輪詢）。
- [ ] **左側表清單面板**：
  - 列出全部可用資料表（DynamoDB 11 張 / SQLite 12 張），顯示中文名、slug、筆數（DynamoDB 標註 `~N 近似`，SQLite 顯示精確數）、TTL/GSI 徽章與手動「重新整理清單」按鈕。
- [ ] **右側摘要表格、篩選與精確計數**：
  - 顯示表名、實體表名、PK/SK/GSI/TTL Schema 摘要、查詢策略徽章與 **「精確計數」按鈕**（點擊呼叫 `/api/tables/{table_name}/count`，顯示精確數或達上限提示）。
  - 依所選資料表動態顯示 PK 查詢欄、GSI 篩選欄（有 GSI 之表）、關鍵字 `q`、每頁筆數（10 / 25 / 50）、「查詢」與「重設」按鈕。
  - 摘要表格呈現重點欄位；`ttl` 欄位自動格式化為台灣時間 `YYYY-MM-DD HH:MM:SS (UTC+8)`，且 `ttl < now` 時顯示 **「已過期（待 AWS 清理）」** 徽章。
  - 支援 `cursor` 翻頁（「上一頁」使用前端已讀 cursor 堆疊，「下一頁」使用 `next_cursor`）。
- [ ] **完整 JSON Drawer / 面板與一鍵複製**：
  - 點擊任一資料列展開完整格式化 JSON（若含 `ttl` 同步顯示台灣時間與過期狀態），提供「複製 JSON」一鍵複製按鈕與關閉按鈕（支援 `Esc`）。
- [ ] **嚴格 XSS 防護與純唯讀 UI**：
  - `tables.js` 與 `app.js` 嚴禁使用 `innerHTML` / `outerHTML` / `insertAdjacentHTML`，所有動態內容皆透過 `createElement` + `textContent` 建立。
  - 頁面無任何新增、編輯、刪除或觸發後端寫入任務之按鈕。

### P1-D：嚴格不變動邊界

- [ ] 以下檔案**零變更**：`infra/template.yaml`、`Dockerfile`、`pyproject.toml`、`src/agent/db/backend.py`、`src/agent/webhook_handler.py`、`src/agent/processor_handler.py`、`src/agent/scheduler_handler.py`、`docs/CHANGELOG.md`。

---

## P2 — 選配增強（Nice to Have，不阻擋 DoD）

- [ ] `traces` 表在 Data Tables 摘要列提供「於 Workflows & Traces 開啟此收據」純唯讀跳轉連結（直接帶 `trace_id` 與 `chat_id` 切回主頁籤高亮）。
- [ ] 在 `docs/runbook.md` 的 Dashboard 段落補充 Data Tables 頁籤與「精確計數」使用說明。

---

## Acceptance Criteria（可驗證驗收條件）

1. **AC-1（雙後端總覽與筆數策略）**：
   - SQLite 模式下 `GET /api/tables` 回傳 12 張表（含 `market-summaries`），皆為 `count_mode="exact"` 且筆數與實際寫入一致。
   - `moto` DynamoDB 模式下 `GET /api/tables` 回傳 11 張表（不含 `market-summaries`），透過 `DescribeTable` 回傳 `count_mode="approx"`；直接存取 `/api/tables/market-summaries/rows` 與 `/count` 回 `404`。
2. **AC-2（單表即時精確計數與上限保護）**：
   - SQLite 與 `moto` DynamoDB 模式下 `GET /api/tables/{table_name}/count` 皆回傳精確筆數與 `count_mode="exact", capped=False`。
   - 針對 DynamoDB 模式以測試驗證當分頁數或筆數觸及上限（`EXACT_COUNT_MAX_PAGES` / `EXACT_COUNT_MAX_ITEMS`）時提前停止並回傳 `capped=True, count_mode="capped"`。
3. **AC-3（有界分頁、GSI 優先與 Cursor 安全）**：
   - `limit` 預設 25、上限 50；`limit=0` 或 `limit=51` 回 `422`。
   - SQLite 與 `moto` DynamoDB 皆支援 `cursor` 連續翻頁直到 `has_more=False`，無重複或遺漏。
   - 偽造 cursor、超長 cursor、跨表 cursor（拿 `news` 的 cursor 查 `traces`）或跨後端 cursor 皆回 `422`。
   - `moto` DynamoDB 驗證：`news` 預設走 `published-at-index` (`gsi_query`)、`traces` 預設走 `trace-time-index` (`gsi_query`)、`corrections?gsi_key=pending` 走 `status-index` (`gsi_query`)、`earnings-calendar?gsi_key=2026-12-27` 走 `earning-date-index` (`gsi_query`)、帶 `pk` 走 `pk_query`/`get_item`、其餘小表走 `bounded_scan`。
4. **AC-4（Decimal 遞迴序列化與 SQLite 型別還原）**：
   - DynamoDB 內含巢狀 `Decimal("123")`、`Decimal("12.34")`、`set`、`bytes` 之資料列可無誤序列化為合法 JSON（整數為 `int`、小數為 `float`）。
   - SQLite `traces` 與 `market-summaries` 的 JSON 字串欄與布林欄正確還原。
5. **AC-5（安全邊界與 `DASHBOARD_READ_ONLY=1`）**：
   - 非白名單表名（含 `users`、`sqlite_master`、`news; DROP TABLE news`）回 `404`。
   - `DASHBOARD_READ_ONLY=1` 時：`GET /api/tables`、`GET /api/tables/news/rows`、`GET /api/tables/news/count`、`GET /workflows/assets/tables.js` 皆允許通過；`POST /api/tables`、`DELETE /api/tables/news/rows`、`POST /webhook`、`GET /market-summary` 皆回 `403`。
   - Path Traversal（`/api/tables/../webhook`、`/workflows/assets/../../config.py`）回 `403` / `404`。
   - 後端拋例外（含 Finnhub/Telegram token 或 AWS 錯誤）回 `503` 且敏感字串 100% 遮罩。
6. **AC-6（前端互動、TTL 台灣時間與 XSS 防護）**：
   - 靜態資產零外部 CDN URL，零 `.innerHTML` / `.outerHTML` / `insertAdjacentHTML`。
   - `ttl` 欄位在前端正確轉為 `UTC+8` 時間，且 `ttl < now` 時顯示「已過期（待 AWS 清理）」；含 `<img src=x onerror=alert(1)>` 的資料列於摘要表與 JSON Drawer 中皆安全渲染為純文字。
   - 既有 `Workflows & Traces` 頁籤所有功能 100% 正常無回歸。
7. **AC-7（零回歸與零額外依賴）**：
   - `infra/template.yaml`、`Dockerfile`、`pyproject.toml`、`src/agent/db/backend.py` 零 diff。
   - `make test`（含 `TZ=UTC`）與 `tests/test_local_integration.py` 全數通過。

---

## 測試與驗證策略（Verification Plan）

### 1. Unit Tests（`tests/test_dashboard_tables_api.py`）
- **總覽與筆數**：SQLite 12 表（`exact`）與 `moto` DynamoDB 11 表（`approx` via `DescribeTable`）、單表 `DescribeTable` 失敗隔離、`market-summaries` 於 DynamoDB 模式回 `404`。
- **精確計數**：SQLite 與 `moto` DynamoDB 正常精確計數、DynamoDB 觸及 `EXACT_COUNT_MAX_PAGES` / `EXACT_COUNT_MAX_ITEMS` 時回 `capped=True`（可透過 monkeypatch 上限常數做快速單元測試）。
- **查詢與分頁**：
  - `limit` 預設 25、1..50 邊界、`0` / `51` 回 `422`。
  - SQLite 與 `moto` DynamoDB 多頁 `cursor` 完整遍歷測試（例如寫入 35 筆、`limit=10` 翻 4 頁確認總數 35 筆不重不漏）。
  - Cursor 安全驗證：無效 Base64、非 JSON、跨表 cursor、跨後端 cursor、超長 cursor（> 4096）皆回 `422`。
  - DynamoDB 策略驗證：`news`（`news` / `market_summary` / `all`）、`traces`、`corrections`、`earnings-calendar`、`watchlist`（`pk`）、`subscribers`（`get_item`）、`processed-updates`（整數 `pk` 與非整數 `422`）、關鍵字 `q` 有界 3 頁篩選與 `filter_bounded=True`。
- **資料正規化**：巢狀 `Decimal`（整數／小數）、`set`、`bytes`、SQLite JSON 欄與 `bool` 還原。
- **安全邊界**：非白名單表名 / SQL injection 字串回 `404`；`DASHBOARD_READ_ONLY=1` 放行 `GET /api/tables*` 並阻擋 `POST/DELETE /api/tables*` 與其他寫入端點回 `403`；`/workflows/assets/tables.js` 回 `200`；後端例外回 `503` 且 token 遮罩。

### 2. 既有回歸測試
- `PYTHONPATH=src uv run pytest tests/ -v`（預設時區）
- `TZ=UTC PYTHONPATH=src uv run pytest tests/ -v`
- `PYTHONPATH=src uv run pytest tests/test_local_integration.py -v`
- `PYTHONPATH=src uv run pytest tests/test_dockerfile_deps.py tests/test_template_schedule.py -v`

### 3. 前端靜態稽核與本機 Smoke 驗證
- 靜態掃描 `src/agent/dashboard/static/*`：確認無外部 `http://`/`https://` CDN 引用，無 `.innerHTML` / `.outerHTML` / `insertAdjacentHTML`。
- 若環境具備 `node`：測試 `tables.js` 的 TTL 台灣時間格式化與過期判斷邏輯（含未過期、已過期、非數值邊界）。
- 本機 Smoke：以臨時 SQLite（`LOCAL_STORE_PATH=/tmp/...`）寫入多張表資料（含一筆過期 `ttl`、一筆未過期 `ttl`、以及一筆含 `<img src=x onerror=alert(1)>` 之資料），以 `DASHBOARD_READ_ONLY=1` 啟動 `uvicorn agent.local_server:app`，驗證 `/api/tables`、`/api/tables/{name}/rows`、`/api/tables/{name}/count`、`403` 護欄，並檢視頁面無 Console Error、可切換頁籤、檢視與複製 JSON。

---

## Definition of Done（DoD）

1. 所有 P1 Deliverables（P1-A ~ P1-D）皆完成並滿足 AC-1 ~ AC-7。
2. 全套測試（`tests/` 預設時區、`TZ=UTC` 與 `tests/test_local_integration.py`）全綠，無任何既有測試弱化。
3. 本機實機啟動 Dashboard（含 `DASHBOARD_READ_ONLY=1`）Smoke 驗證通過，靜態安全稽核無 CDN 與無 `innerHTML`。
4. `git diff` 確認 `infra/template.yaml`、`Dockerfile`、`pyproject.toml`、`src/agent/db/backend.py`、`docs/CHANGELOG.md` 均零變更。
5. Evaluator 獨立驗收產出 `docs/qa-reports/dashboard-table-explorer.md` 且 Verdict 為 `✅ Pass`（0 Critical）。
