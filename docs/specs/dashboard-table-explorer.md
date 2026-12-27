# Spec: Dashboard 全資料表唯讀瀏覽器（Data Table Explorer）

- **Sprint Slug**: `dashboard-table-explorer`
- **Date**: 2026-12-27
- **Status**: Draft (Planned)
- **沿用決策**: [ADR-0015](../decisions/0015-local-readonly-workflow-trace-dashboard.md)（本機掛載 `local_server.py`、零建置純靜態前端、強制 `DASHBOARD_READ_ONLY=1` 唯讀護欄、有界查詢不輪詢；本次擴展完全遵循 ADR-0015，無需新增 ADR）
- **前序基線**: [workflow-trace-dashboard.md](./workflow-trace-dashboard.md)

---

## 1. 背景與問題（Background）

目前專案已在 `src/agent/dashboard/`（掛載於 `src/agent/local_server.py`）建立本機唯讀的 **Workflow & Trace 觀測台**，維護者可透過 `make dashboard`（本機 SQLite）與 `make dashboard-prod`（AWS 線上 DynamoDB，`DASHBOARD_READ_ONLY=1`）檢視三大任務流程圖與 `traces` 紀錄。

然而，若維護者想查看其餘 10 張 DynamoDB 資料表（例如確認目前活躍 `subscribers`、`watchlist` 內容、`earnings-calendar` 同步結果、`news` 新聞與每日摘要快取、`company-summaries` 前瞻摘要、`corrections` 使用者糾正、`rate-limits` 限流計數、`conversations` 對話紀錄、`earnings-notifications` 推播去重或 `processed-updates` 去重），仍需在終端機逐一執行 `make ddb-tables` / `make ddb-count TABLE=...` / `make ddb-scan TABLE=...` 或登入 AWS Console，缺乏統一的視覺化清單、筆數總覽、分頁篩選、TTL 台灣時間換算與結構化 JSON 檢視介面。

---

## 2. 目標（Goals）

1. **整合全資料表唯讀瀏覽器進既有 Dashboard**：
   - 在現有觀測台頂部新增主導覽頁籤切換 **「Workflows & Traces」** 與 **「Data Tables」**，不破壞任何既有 Workflow 藍圖與 Trace 觀測功能。
   - 完整支援專案全部 **11 張 DynamoDB 資料表**，並在 SQLite 模式下妥善對應全部 **12 張本機資料表**（含 SQLite 獨有的 `market-summaries` 表）。
2. **零成本、低延遲的筆數統計策略**：
   - **DynamoDB 模式**：總覽 (`GET /api/tables`) 預設透過 `DescribeTable` 取得免費近似筆數（0 RCU、毫秒級，標示 `count_mode: "approx"`）；另提供單表按需即時精確計數端點 (`GET /api/tables/{table_name}/count`)，僅於使用者主動點擊「精確計數」按鈕時以有界分頁 `Scan(Select="COUNT")` 執行。
   - **SQLite 模式**：直接執行 `SELECT COUNT(*)` 回傳精確筆數（`count_mode: "exact"`）。
3. **安全、有界且易用的資料瀏覽體驗**：
   - 嚴格表名白名單、參數化查詢、`limit` 預設 25 / 硬上限 50、不透明 `cursor` 分頁、有 GSI 的表優先走 GSI/主鍵查詢、不自動背景輪詢。
   - 自動遞迴序列化 DynamoDB `Decimal` 為 JSON 原生 `int`/`float`，並將 SQLite 內嵌 JSON 字串欄還原為結構化物件。
   - 前端將 `ttl` Unix timestamp 轉為台灣時間（`Asia/Taipei`, `UTC+8`），並於 `ttl < now` 時標註「已過期（待 AWS 清理）」。
   - 右側提供重點欄位摘要表格＋點擊單列展開完整 JSON Drawer/檢視面板與一鍵複製。
4. **維持零雲端成本與零外部依賴**：
   - 維持本機啟動（`make dashboard` / `make dashboard-prod`），同步擴展 `DASHBOARD_READ_ONLY=1` 白名單（僅放行 `GET`/`HEAD`）。
   - `infra/template.yaml`、`Dockerfile`、`pyproject.toml`、`src/agent/db/backend.py` 皆零變動。

---

## 3. Non-goals（明確不做）

- **不做任何寫入、編輯、刪除或觸發任務操作**：不提供新增/修改/刪除列、更新 `corrections` 狀態、手動觸發同步或清除快取按鈕；純唯讀。
- **不上雲公開部署**：不新增 API Gateway 路由、不改 Lambda container、不新增認證層。
- **不新增前後端第三方套件或建置步驟**：維持零建置純靜態前端（禁 CDN、禁 npm、禁動態 `innerHTML`）。
- **不做跨表 JOIN、任意 SQL 查詢或全表無上限匯出**：所有查詢嚴格限於單表白名單與有界分頁。
- **不自動背景輪詢（auto-polling）**：所有重新整理與精確計數皆由使用者手動觸發，避免對線上 DynamoDB 產生非預期讀取費用。
- **不修改 `StorageBackend` Protocol 或既有資料庫 Schema**：`src/agent/db/backend.py` 與 `infra/template.yaml` 零變動。

---

## 4. 已核對的雙後端資料表清單與對應（Verified Schema Matrix）

以下 12 個 canonical `table_name`（短表名，對齊 `make ddb-tables`）為系統唯一合法白名單：

| # | Canonical `table_name` | 中文顯示名 | DynamoDB 實體表（`config.py`） | SQLite 表名 | DynamoDB PK / SK | DynamoDB GSI | TTL 說明 | 摘要表格預設重點欄位 |
|---|---|---|---|---|---|---|---|---|
| 1 | `company-summaries` | 個股財報摘要快取 | `company_summaries_table()` (`earnings-agent-company-summaries`) | `company_summaries` | `symbol` (S) / `earning_date` (S) | — | 30 天（SQLite 無 `ttl`） | `symbol`, `earning_date`, `created_at`, `summary`, `ttl` |
| 2 | `conversations` | 對話紀錄 | `conversations_table()` (`earnings-agent-conversations`) | `conversations` | `chat_id` (S) / `timestamp` (S) | — | 30 天 | `chat_id`, `timestamp`, `role`, `content`, `ttl` |
| 3 | `corrections` | 使用者糾正審核 | `corrections_table()` (`earnings-agent-corrections`) | `corrections` | `correction_id` (S) | `status-index` (`status` / `created_at`) | 90 天 | `status`, `created_at`, `chat_id`, `correction_text`, `ttl` |
| 4 | `earnings-calendar` | 財報行事曆快取 | `earnings_calendar_table()` (`earnings-agent-earnings-calendar`) | `earnings_calendar` | `symbol` (S) / `earning_date` (S) | `earning-date-index` (`earning_date`) | 45 天（SQLite 無 `ttl`） | `symbol`, `earning_date`, `extended_hour`, `eps_estimate`, `revenue_estimate`, `updated_at`, `ttl` |
| 5 | `earnings-notifications` | 推播去重紀錄 | `earnings_notifications_table()` (`earnings-agent-earnings-notifications`) | `earnings_notifications` | `chat_id` (S) / `notify_key` (S) | —（SQLite PK: `chat_id, symbol, earning_date`） | 30 天（SQLite 無 `ttl`） | `chat_id`, `notify_key`, `symbol`, `earning_date`, `sent_at`, `ttl` |
| 6 | `news` | 新聞與摘要快取 | `news_table()` (`earnings-agent-news`) | `news` | `headline` (S) | `published-at-index` (`bucket` / `published_at`) | 14 天（摘要 2 天；SQLite 無 `ttl`） | `published_at`, `bucket`, `category`, `symbol`, `headline`, `source`, `ttl` |
| 7 | `processed-updates` | Telegram Update 去重 | `processed_updates_table()` (`earnings-agent-processed-updates`) | `processed_updates` | `update_id` (N) | — | 1 小時 | `update_id`, `ttl` |
| 8 | `rate-limits` | 速率限制計數 | `rate_limits_table()` (`earnings-agent-rate-limits`) | `rate_limits` | `chat_id` (S) / `window_key` (S) | — | 2 分鐘 / 26 小時 | `chat_id`, `window_key`, `hit_count`, `notified`, `ttl` |
| 9 | `subscribers` | 訂閱者清單 | `subscribers_table()` (`earnings-agent-subscribers`) | `subscribers` | `chat_id` (S) | — | 無 TTL | `chat_id`, `active`, `subscribed_at` |
| 10 | `traces` | 對話與任務 Trace | `traces_table()` (`earnings-agent-traces`) | `traces` | `chat_id` (S) / `sk` (S) | `trace-time-index` (`bucket` / `ts`) | 30 天 | `ts`, `chat_id`, `outcome`, `total_ms`, `iterations`, `user_message`, `ttl` |
| 11 | `watchlist` | 使用者追蹤股票 | `watchlist_table()` (`earnings-agent-watchlist`) | `watchlist` | `chat_id` (S) / `symbol` (S) | — | 無 TTL | `chat_id`, `symbol`, `position` |
| 12 | `market-summaries` | 每日摘要快取（Local 專屬） | *(僅 Local SQLite；DynamoDB 存於 `news` 表 `bucket="market_summary"`)* | `market_summaries` | *(SQLite-only)* `id` (INTEGER PK) | — | 無 TTL | `id`, `summary_date`, `days_back`, `created_at`, `summary` |

### 雙後端差異處理原則
1. **清單範圍**：
   - `STORAGE_BACKEND=local`：`GET /api/tables` 回傳全部 **12 張表**（含 `market-summaries`）。
   - `STORAGE_BACKEND=dynamodb`：`GET /api/tables` 回傳全部 **11 張表**（不含 `market-summaries`）；直接存取 `/api/tables/market-summaries/*` 回傳 `404 Not Found`，訊息明確提示 DynamoDB 模式下每日摘要快取存放於 `news` 表之 `bucket="market_summary"`。
2. **摘要欄位動態收斂**：
   - `earnings-notifications` 在 DynamoDB 具 `notify_key`、在 SQLite 具 `symbol` + `earning_date`；每個表定義可分別宣告 `ddb_columns` / `sqlite_columns`（或前端僅渲染該後端對應清單），避免出現整欄空白。
   - SQLite 沒有 `ttl` 欄的表（`company_summaries`、`earnings_calendar`、`earnings_notifications`、`news`）在 SQLite 模式下不顯示 `ttl` 欄。
3. **零修改 `backend.py` 的安全讀取方式**：
   - `DynamoDBBackend` 已於 `__init__` 建立全部 11 個 `boto3` Table handles（`self._conversations`、`self._subscribers`、…、`self._corrections`），新增的 `tables_service.py` 透過 `get_backend()` 取得既有 handle 執行唯讀 `describe_table` / `get_item` / `query` / `scan`，天然相容 `moto` 測試與線上 AWS 憑證。
   - `LocalSQLiteBackend` 已於 `__init__` 確保全部 12 張表 schema 就緒；`tables_service.py` 透過 `get_backend()._connect()` 取得連線並先執行 `PRAGMA query_only = ON`，從 SQLite 引擎層保證零寫入。

---

## 5. 使用者情境（User Stories）

1. **一覽全系統資料健康度**：身為維運者，我啟動 `make dashboard-prod` 並切換到「Data Tables」頁籤，立即在左側看到 11 張線上 DynamoDB 表的近似筆數（0 RCU）、TTL 設定與 GSI 標記；想確認精確數字時，點擊該表的「精確計數」按鈕即可取得即時總數。
2. **免 CLI 排查業務資料**：身為開發者，跑完本機 `make sync-earnings` 或 `make daily-summary` 後，我切到「Data Tables」點選 `earnings-calendar` 或 `news`（切換 `bucket=market_summary`），直接看到最新同步資料與台灣時間 TTL，不必下 `sqlite3` 或 `make ddb-scan`。
3. **快速定位特定使用者或標的資料**：我點選 `watchlist`、`conversations` 或 `earnings-notifications`，在 PK 欄輸入 `chat_id`（或在 `earnings-calendar` 輸入 `symbol` / `earning_date`），立即以低成本 PK/GSI Query 查出該筆資料。
4. **檢視並複製完整 JSON**：點選表格中任一列（例如長文 `company-summaries`、`corrections` 或 `traces`），右側/下方立即展開格式化後的完整 JSON（`Decimal` 已轉為乾淨數字、SQLite JSON 欄已反序列化），且可一鍵複製到剪貼簿供除錯或貼入工單。

---

## 6. 系統架構與模組設計（Architecture）

```text
src/agent/
├── local_server.py               # 擴展 DASHBOARD_READ_ONLY 白名單納入 /api/tables 與 /api/tables/*
└── dashboard/
    ├── __init__.py
    ├── service.py                # 既有 Workflow & Trace 查詢服務（不更動既有 API 契約）
    ├── tables_service.py         # 新增：純 Python（無 fastapi 依賴），白名單註冊表、雙後端唯讀查詢、Cursor 編解碼、Decimal/SQLite 正規化
    ├── router.py                 # 擴展：新增 /api/tables, /api/tables/{table_name}/rows, /api/tables/{table_name}/count；ALLOWED_ASSETS 加入 tables.js
    └── static/
        ├── index.html            # 新增頂部主導覽（Workflows & Traces / Data Tables）與 Data Tables 視圖容器
        ├── styles.css            # 新增 Data Tables 雙欄、摘要表、TTL 徽章、JSON Drawer 樣式
        ├── workflows.js          # 既有（零變動）
        ├── tables.js             # 新增：Data Table Explorer 互動控制器（純 DOM API 防 XSS）
        └── app.js                # 擴展：頂部主導覽切換與 URL hash 同步，Data Tables 首次切換時 lazy-init
```

**設計原則**：
- `tables_service.py` 維持**零 FastAPI 依賴**，與 `service.py` 一致，確保純單元測試可直接呼叫且絕不把 Web 框架帶進 Lambda。
- 不使用過度抽象（不建 Factory/Repository/Strategy 類別階層），以單一宣告式 `dataclass(frozen=True) TableSpec` + 固定 `TABLE_REGISTRY: dict[str, TableSpec]` 白名單字典描述 12 張表的所有後端差異（表名、PK/SK、GSI、預設排序欄、摘要欄、可搜尋欄），所有查詢函式直接讀表驅動。

---

## 7. API 介面設計（Read-Only REST API）

所有端點皆僅支援 `GET`（以及 middleware 層的 `HEAD`），錯誤統一遵守：
- 未知表名或當前不適用之 `market-summaries`（DynamoDB 模式）→ `404 Not Found`
- 參數驗證失敗（`limit` 超界、非法 `cursor`、非法 `gsi_key`、`processed-updates` 非整數 `pk`）→ `422 Unprocessable Entity`
- 後端連線／憑證／權限失敗 → `503 Service Unavailable`（訊息經 `_truncate_error()` 遮罩，無敏感金鑰與堆疊）

### 7.1 `GET /api/tables` — 取得資料表總覽與筆數

- **行為**：
  - DynamoDB 模式：依白名單對 11 張表呼叫 `describe_table(TableName=...)`（0 RCU），單表失敗不中斷整體回應（該表 `item_count: null`、`error: "..."`）。
  - SQLite 模式：依白名單對 12 張表執行 `SELECT COUNT(*)`（`PRAGMA query_only = ON`）。
- **Response `200 OK`**：
  ```json
  {
    "backend": "dynamodb",
    "read_only": true,
    "count_mode": "approx",
    "count_note": "DynamoDB 預設使用 DescribeTable 近似筆數（0 RCU，每 ~6 小時更新）；可於單表點擊「精確計數」即時計算。",
    "tables": [
      {
        "name": "news",
        "label": "新聞與摘要快取",
        "physical_name": "earnings-agent-news",
        "description": "科技股個股新聞 + AI 產業新聞快取（DynamoDB 另以 bucket=market_summary 存每日摘要快取）",
        "item_count": 142,
        "count_mode": "approx",
        "size_bytes": 98304,
        "has_ttl": true,
        "ttl_note": "14 天（摘要快取 2 天）",
        "key_schema": { "pk": "headline", "pk_type": "S", "sk": null, "sk_type": null },
        "gsi": {
          "name": "published-at-index",
          "pk": "bucket",
          "sk": "published_at",
          "filter_param": "gsi_key",
          "filter_label": "Bucket",
          "options": ["news", "market_summary", "all"],
          "default": "news"
        },
        "summary_columns": ["published_at", "bucket", "category", "symbol", "headline", "source", "ttl"],
        "error": null
      }
    ]
  }
  ```

### 7.2 `GET /api/tables/{table_name}/count` — 單表即時精確計數

- **行為**：
  - SQLite 模式：執行 `SELECT COUNT(*) FROM <table_name>`，`count_mode: "exact"`、`capped: false`、`pages_scanned: 1`。
  - DynamoDB 模式：有界分頁執行 `table.scan(Select="COUNT")`，硬上限為 `EXACT_COUNT_MAX_PAGES = 20` 頁或累計 `EXACT_COUNT_MAX_ITEMS = 50_000` 筆。
    - 完整掃完（無 `LastEvaluatedKey`）：`count_mode: "exact"`、`capped: false`。
    - 達上限仍未掃完：`count_mode: "capped"`、`capped: true`。
- **Response `200 OK`**：
  ```json
  {
    "table": "news",
    "physical_name": "earnings-agent-news",
    "backend": "dynamodb",
    "count": 148,
    "count_mode": "exact",
    "capped": false,
    "pages_scanned": 1,
    "limits": { "max_pages": 20, "max_items": 50000 }
  }
  ```

### 7.3 `GET /api/tables/{table_name}/rows` — 有界分頁讀取資料列

- **Query 參數**：
  - `limit: int = Query(25, ge=1, le=50)`（預設 `25`，硬上限 `50`）
  - `cursor: str | None = None`（最大長度 `4096`；不透明 Base64URL JSON）
  - `pk: str | None = None`（依該表主鍵精確查詢；空白 strip 後視同 `None`）
  - `gsi_key: str | None = None`（僅對有 GSI 的表生效，詳見下方策略表；不支援 GSI 的表忽略或空白視同 `None`）
  - `q: str | None = None`（輕量關鍵字子字串篩選，case-insensitive）

- **DynamoDB 查詢策略（依序擇一）**：

| 優先序 | 條件 | DynamoDB 操作 | `query_strategy` | 說明 |
|---|---|---|---|---|
| 1 | 指定 `pk` 且為複合主鍵表 | `table.query(KeyConditionExpression=Key(pk).eq(val), ScanIndexForward=..., Limit=limit)` | `"pk_query"` | `watchlist` 採正序；其餘採倒序（最新在前） |
| 2 | 指定 `pk` 且為單主鍵表 | `table.get_item(Key={pk: typed_val})` | `"get_item"` | `processed-updates` 驗證 `pk` 為整數（否則 `422`） |
| 3 | 未指定 `pk`，且命中預設/指定 GSI | `table.query(IndexName=..., KeyConditionExpression=..., ScanIndexForward=False, Limit=limit)` | `"gsi_query"` | `traces` 預設 `bucket="trace"`；`news` 預設 `bucket="news"`（可選 `"market_summary"`）；`corrections` 指定 `status`（`pending`/`reviewed`/`applied`/`dismissed`）時走 `status-index`；`earnings-calendar` 指定 `earning_date`（`YYYY-MM-DD`）時走 `earning-date-index` |
| 4 | 其他（小表無篩選，或 `news` 選 `gsi_key="all"`） | `table.scan(Limit=limit, ExclusiveStartKey=...)` | `"bounded_scan"` | 嚴格有界單頁（有 `q` 時最多翻 `MAX_FILTER_PAGES = 3` 頁） |

- **SQLite 查詢策略**：
  - 依 `TableSpec` 預定義的 `sqlite_order_by`（例如 `traces`: `ts DESC`、`news`: `published_at DESC`、`conversations`: `timestamp DESC`、`earnings_calendar`: `earning_date ASC, symbol ASC`、`watchlist`: `chat_id ASC, position ASC` 等）排序。
  - 若帶 `pk`：加入 `WHERE <pk_col> = ?`（`processed-updates` 驗證整數，否則 `422`）。
  - 若帶 `gsi_key`（如 `corrections` 的 `status`、`earnings-calendar` 的 `earning_date`）：加入對應白名單欄位 `WHERE <col> = ?`（`news` 表在 SQLite 不含 `market_summary`，若 `gsi_key="market_summary"` 直接回 0 筆並附註引導改看 `market-summaries` 表）。
  - 若帶 `q`：對該表白名單文字欄位組合 `LOWER(CAST(<col> AS TEXT)) LIKE ?`，採 `LIMIT limit + 1 OFFSET offset` 判斷是否有下一頁。
  - `query_strategy` 固定回傳 `"sqlite_query"`。

- **Cursor 規範與安全驗證**：
  - 編碼：Base64URL（無換行）編碼之精簡 JSON：
    - SQLite：`{"v": 1, "b": "local", "t": "<table_name>", "offset": <int>}`
    - DynamoDB：`{"v": 1, "b": "dynamodb", "t": "<table_name>", "lek": <normalized LastEvaluatedKey>}`
  - 驗證：長度 > 4096、Base64/JSON 解析失敗、`v != 1`、`b != current_backend`、`t != table_name`、`offset < 0`（SQLite）或 `lek` 非非空 dict（DynamoDB）一律回 **`422 Unprocessable Entity`**。

- **關鍵字 `q` 有界篩選（DynamoDB 模式）**：
  - 避免對大表無上限掃描：在既定 `pk_query` / `gsi_query` / `bounded_scan` 路徑上，最多抓取 `MAX_FILTER_PAGES = 3` 頁（每頁 `Limit=limit`，累計最多讀取 `limit * 3 <= 150` 筆）並於記憶體進行 case-insensitive 子字串比對（比對整列序列化後的字串值）；一旦湊滿 `limit` 筆或無下一頁或達 3 頁上限即停。
  - 回應中標示 `filter_bounded: true`（當 `q` 非空且後端為 DynamoDB 時），前端顯示提示「關鍵字篩選於 DynamoDB 模式採有界掃描（單次最多 3 頁），可按「下一頁」繼續往下找」。

- **Response `200 OK`**：
  ```json
  {
    "table": "news",
    "physical_name": "earnings-agent-news",
    "backend": "dynamodb",
    "query_strategy": "gsi_query",
    "limit": 25,
    "count": 25,
    "scanned_count": 25,
    "has_more": true,
    "next_cursor": "eyJ2IjoxLCJiIjoiZHluYW1vZGIiLCJ0IjoibmV3cyIsImxlayI6ey4uLn19",
    "filter_bounded": false,
    "filters": { "pk": null, "gsi_key": "news", "q": null },
    "summary_columns": ["published_at", "bucket", "category", "symbol", "headline", "source", "ttl"],
    "items": [
      {
        "headline": "NVIDIA announces...",
        "bucket": "news",
        "category": "company",
        "symbol": "NVDA",
        "published_at": "2026-12-27T01:30:00+08:00",
        "source": "Reuters",
        "high_credibility": true,
        "ttl": 1799635200
      }
    ]
  }
  ```

---

## 8. 資料正規化與 TTL 顯示規範

### 8.1 後端正規化（`tables_service.py`）
1. **DynamoDB `Decimal` 遞迴轉換**：
   - `Decimal`：`value.is_finite()` 且 `value % 1 == 0` → `int(value)`；其餘有限值 → `float(value)`；非有限值 → `str(value)`。
   - `dict` / `list` / `tuple`：遞迴轉換。
   - `set` / `frozenset`：遞迴轉換後轉排序 `list`。
   - `bytes` / `bytearray`：轉 Base64 ASCII 字串。
2. **SQLite 欄位型別還原**：
   - JSON 字串欄位（`traces`: `playbook_hits`, `tools`, `usage`, `usage_by_iteration`；`market_summaries`: `news_ids`）嘗試 `json.loads()`，失敗時保留原字串。
   - 布林整數欄位（`subscribers.active`、`news.high_credibility`、`rate_limits.notified`、`traces.fast_path`）轉為 `bool`。

### 8.2 前端 `ttl` 欄位呈現（`tables.js`）
- 表格與 JSON Drawer 頂部 TTL 資訊列偵測 `ttl` 為有限正整數（Unix epoch 秒）時：
  - 使用 `Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", ... })`（或明確偏移 `UTC+8` 計算，確保跨瀏覽器一致性）格式化為 `YYYY-MM-DD HH:MM:SS (UTC+8)`。
  - 若 `ttl < Math.floor(Date.now() / 1000)`：附加狀態徽章 **`已過期（待 AWS 清理）`**（琥珀/紅提示色）。
  - 完整 JSON 檢視區仍保留原始數值 `ttl`（方便除錯與複製）。

---

## 9. 前端互動設計（Zero-Build-Step, Zero-CDN）

1. **頂部主導覽切換（Topbar View Tabs）**：
   - 在現有頂部列加入兩個主視圖切換按鈕：`Workflows & Traces`（預設）與 `Data Tables`。
   - 切至 `Workflows & Traces` 時顯示既有三大任務 Tab、Workflow 流程圖與 Trace 列表；切至 `Data Tables` 時隱藏三大任務子 Tab 並顯示 Data Tables 雙欄工作區。
   - 透過 `window.location.hash`（`#workflows` / `#tables` / `#tables/<table_name>`）記憶目前頁籤與選中表名，重新整理不遺失視圖。
   - **延遲載入（Lazy Load）**：僅在首次切換至 `Data Tables` 時呼叫 `GET /api/tables`，避免在只看 Workflow/Trace 時產生額外 `DescribeTable` 呼叫。
2. **左側資料表清單（Sidebar）**：
   - 顯示全部可用資料表卡片：中文名稱、canonical slug、筆數徽章（DynamoDB 顯示 `~N` + `近似`；SQLite 顯示 `N`）、TTL/GSI 小標籤。
   - 頂部提供「重新整理清單」手動按鈕。
3. **右側資料檢視與篩選面板**：
   - **表頭卡片**：表名、實體表名、說明、PK/SK/GSI/TTL Schema 摘要、目前查詢策略徽章（`GSI Query` / `PK Query` / `GetItem` / `Bounded Scan` / `SQLite`）、筆數顯示 + **「精確計數」按鈕**（點擊呼叫 `GET /api/tables/{table_name}/count`，顯示精確筆數或上限警示）。
   - **動態篩選列**：PK 查詢欄（標註 PK 欄位名）、GSI 篩選欄（僅該表有 GSI 時顯示）、關鍵字 `q` 欄、每頁筆數（`10` / `25` / `50`）、「查詢」與「重設」按鈕。
   - **摘要表格與分頁**：僅呈現該表重點欄位（長文字截斷至 ~90 字加 `…`，`ttl` 轉台灣時間＋過期標註），底部提供「上一頁」（前端歷史堆疊）/「下一頁」（使用 `next_cursor`）按鈕。
4. **完整 JSON 檢視 Drawer / 面板**：
   - 點擊表格任一列即高亮該列並於右側（窄螢幕為下方/滑出面板）展開完整格式化 JSON（`JSON.stringify(item, null, 2)`）。
   - 若該列包含 `ttl`，於面板上方顯示換算後的台灣時間與是否已過期狀態。
   - 提供 **「複製 JSON」** 一鍵複製按鈕（成功顯示「已複製」，失敗優雅提示）與關閉按鈕（支援 `Esc` 關閉）。
5. **離線／錯誤降級**：
   - 若 API 回傳 `503` 或無法連線，顯示清楚錯誤訊息橫幅與重試按鈕，不白屏。

---

## 10. 安全邊界（Security Boundaries）

| 風險 | 緩解措施 |
|---|---|
| **SQL Injection / 任意表讀取** | 所有表名、欄位名、ORDER BY 子句 100% 來自不可變常數 `TABLE_REGISTRY` 白名單，非白名單表名回 `404`；所有篩選值使用 `?` 參數化綁定；SQLite 連線強制執行 `PRAGMA query_only = ON`。 |
| **誤寫線上 Production DynamoDB** | `local_server.py` 之 `DASHBOARD_READ_ONLY=1` 中介層僅放行 `GET`/`HEAD` 至 `/api/tables` 與 `/api/tables/*`（並先經 `_has_parent_traversal` 檢查）；所有新增路由皆為純 `@router.get`；後端只呼叫 `describe_table` / `get_item` / `query` / `scan`。 |
| **XSS 注入** | 資料庫內容包含使用者自由輸入（`conversations.content`、`corrections.correction_text`、`news.headline` 等）；`tables.js` 與 `app.js` **嚴禁**使用 `innerHTML` / `outerHTML` / `insertAdjacentHTML`，所有動態內容一律透過 `createElement` + `textContent` 渲染。 |
| **DynamoDB RCU 爆量 / DoS** | 總覽採 `DescribeTable`（0 RCU）；`/rows` 硬上限 `limit <= 50` 且有界查詢（`q` 篩選最多 3 頁）；`/count` 僅手動觸發且硬上限 `20` 頁 / `50,000` 筆；無自動輪詢。 |
| **偽造或跨表 Cursor** | `cursor` 長度上限 `4096`，必須通過 Base64URL + JSON + `version` + `backend` + `table_name` 五重驗證，否則回 `422`。 |
| **憑證或錯誤資訊外洩** | 所有後端例外於 `router.py` 統一回 `503`，並經 `_truncate_error()`（含 `_sanitize_error()`）遮罩 token/secret，絕不回傳 traceback。 |
| **靜態檔 Path Traversal** | `router.py` `ALLOWED_ASSETS` 採固定白名單 `{"styles.css", "workflows.js", "tables.js", "app.js"}`，非白名單一律 `404`。 |
