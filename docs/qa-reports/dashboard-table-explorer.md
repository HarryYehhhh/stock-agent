# QA Report: dashboard-table-explorer

- **Sprint Slug**: `dashboard-table-explorer`
- **驗收日期**: `2026-12-27`
- **Branch**: `sprint/dashboard-table-explorer`
- **Base SHA**: `7b0114572b56e5071f7b849c82ad58cdb4d8a387`
- **對應 Spec**: [dashboard-table-explorer.md](../specs/dashboard-table-explorer.md)
- **對應 Contract**: [dashboard-table-explorer.md](../contracts/dashboard-table-explorer.md)
- **Verdict**: `✅ Pass`（`🔴 0 Critical` / `🟡 2 Warnings` / `🟢 2 Info`）

---

## 1. 驗收總結

本 Sprint 在既有本機唯讀 Dashboard（`src/agent/dashboard/` 與 `src/agent/local_server.py`）上新增全資料表唯讀瀏覽器（Data Table Explorer），支援 Local SQLite（12 張表）與 AWS DynamoDB（11 張表）雙後端，並維持零雲端成本、零外部依賴、零建置前端與嚴格 `DASHBOARD_READ_ONLY=1` 唯讀護欄。

經獨立核對 Contract Deliverables、逐條驗證 AC-1 ~ AC-7、重跑完整測試套件（預設時區、`TZ=UTC`、`tests/test_local_integration.py`）、執行前端靜態與 Node.js 斷言檢查，以及以 `TestClient` 對 SQLite 與 `moto` DynamoDB 雙後端實測煙霧與安全攻擊向量後，**所有 P1 核心交付項與 DoD 皆通過，無 🔴 Critical 缺陷**，判定為 **`✅ Pass`**。

---

## 2. 變更範圍與不變動邊界核對

### 修改與新增檔案清單（對照 Base SHA `7b01145`）
- **新增程式碼**：
  - `src/agent/dashboard/tables_service.py`（純 Python、無 FastAPI 依賴）
  - `src/agent/dashboard/static/tables.js`
  - `tests/test_dashboard_tables_api.py`
- **修改程式碼**：
  - `src/agent/dashboard/router.py`（`+62` 行）
  - `src/agent/local_server.py`（`+7 / -1` 行）
  - `src/agent/dashboard/static/index.html`（`+125 / -1` 行）
  - `src/agent/dashboard/static/app.js`（`+106 / -3` 行）
  - `src/agent/dashboard/static/styles.css`（`+490` 行）
- **規格與契約文件**：
  - `docs/specs/dashboard-table-explorer.md`
  - `docs/contracts/dashboard-table-explorer.md`

### 嚴格不變動邊界核對（P1-D）
| 禁止修改檔案 | 核對結果 |
|---|---|
| `infra/template.yaml` | ✅ 零變更 |
| `Dockerfile` | ✅ 零變更 |
| `pyproject.toml` | ✅ 零變更 |
| `src/agent/db/backend.py` | ✅ 零變更 |
| `src/agent/webhook_handler.py` | ✅ 零變更 |
| `src/agent/processor_handler.py` | ✅ 零變更 |
| `src/agent/scheduler_handler.py` | ✅ 零變更 |
| `docs/CHANGELOG.md` | ✅ 零變更 |

---

## 3. Contract Deliverables 逐條核對

| 編號 | 交付項目 | 狀態 | 驗收說明 |
|---|---|---|---|
| **P1-A** | `tables_service.py` 雙後端唯讀查詢、白名單、Cursor 與資料正規化 | ✅ 通過 | 零 FastAPI 依賴（AST 測試確認）；`TABLE_REGISTRY` 為 `MappingProxyType` 不可變白名單（12 表，含 SQLite 專屬 `market-summaries`）；`list_tables()` / `count_table_exact()` / `query_table_rows()` 完整實作雙後端策略、有界上限（`EXACT_COUNT_MAX_PAGES=20`、`EXACT_COUNT_MAX_ITEMS=50_000`、`MAX_FILTER_PAGES=3`、`MAX_LIMIT=50`）、SQLite `PRAGMA query_only = ON` 與參數化 `?` 綁定、DynamoDB `Decimal`/`set`/`bytes` 遞迴正規化與 SQLite JSON/bool 還原。 |
| **P1-B** | `router.py` 唯讀 API 與 `local_server.py` `DASHBOARD_READ_ONLY=1` 護欄 | ✅ 通過 | 新增 `GET /api/tables`、`GET /api/tables/{table_name}/count`、`GET /api/tables/{table_name}/rows`；錯誤映射 `404`/`422`/`503`（經 `_truncate_error()` 遮罩）；`ALLOWED_ASSETS` 加入 `tables.js`；`_READ_ONLY_EXACT_PATHS` 加入 `/api/tables` 且 `_is_read_only_allowed()` 放行 `GET`/`HEAD` 至 `/api/tables/*` 並維持 `_has_parent_traversal` 檢查。 |
| **P1-C** | 零建置前端 Data Table Explorer 與主導覽整合 | ✅ 通過 | 頂部主導覽切換 `Workflows & Traces` / `Data Tables` 並與 `#workflows` / `#tables` / `#tables/<name>` 同步；首次切至 Data Tables 才 lazy-load `GET /api/tables`，無自動輪詢；左側表清單、右側篩選列/摘要表/精確計數按鈕/Cursor 翻頁/JSON Drawer 與一鍵複製、`Esc` 關閉皆已實作；`ttl` 轉 `UTC+8` 並標示「已過期（待 AWS 清理）」；零 CDN、零動態 `innerHTML`。 |
| **P1-D** | 嚴格不變動邊界 | ✅ 通過 | 上表 8 個檔案全數零 diff。 |
| **P2-1** | `traces` 表跳轉至 `Workflows & Traces` 收據（選配） | ✅ 已實作 | 於 JSON Drawer 提供 `開啟 Trace 收據` 按鈕（`json-jump-trace-btn`），純唯讀切回主頁籤載入該 Trace。 |
| **P2-2** | `docs/runbook.md` 補充說明（選配） | ➖ 未實作 | 屬 P2 選配項，不阻擋 DoD，可於後續文件維護補上。 |

---

## 4. Acceptance Criteria 驗收矩陣

| AC | 驗收條件摘要 | 結果 | 驗證方式 |
|---|---|---|---|
| **AC-1** | 雙後端總覽與筆數策略（SQLite 12 表 `exact`；DDB 11 表 `approx` via `DescribeTable`；DDB 查 `market-summaries` 回 `404`） | ✅ Pass | `test_dashboard_tables_api.py` + 獨立 `TestClient` 煙霧驗證 |
| **AC-2** | 單表精確計數與上限保護（`EXACT_COUNT_MAX_PAGES` / `EXACT_COUNT_MAX_ITEMS` 觸頂回 `capped=True`） | ✅ Pass | `test_api_table_exact_count_symmetry`、`test_exact_count_dynamodb_caps_on_max_pages/items` + 獨立 `TestClient` |
| **AC-3** | 有界分頁（`limit` 預設 25 上限 50）、GSI 優先策略與 Cursor 安全驗證（`422`） | ✅ Pass | `test_multi_page_cursor_traversal_no_dupes_no_missing`、`test_limit_bounds_and_cursor_validation_422`、`test_dynamodb_query_strategies_and_filters` + 獨立 `TestClient` |
| **AC-4** | DynamoDB 巢狀 `Decimal`/`set`/`bytes` 正規化與 SQLite JSON/bool 還原 | ✅ Pass | `test_dynamodb_decimal_set_bytes_recursive_normalization`、`test_sqlite_json_and_bool_restoration` + 獨立 `TestClient` |
| **AC-5** | 非白名單/SQLi 回 `404`、`DASHBOARD_READ_ONLY=1` 放行 `GET` 阻擋 `POST/PUT/DELETE` 與非觀測路由回 `403`、Path Traversal 阻擋、`503` 脫敏 | ✅ Pass | `test_non_whitelisted_and_sqli_table_names_return_404`、`test_dashboard_read_only_guard_for_tables_routes`、`test_tables_api_backend_error_returns_503_and_masks_secrets` + 獨立 `TestClient` |
| **AC-6** | 前端零 CDN、零 `innerHTML`、TTL `UTC+8` 與過期標記、XSS payload 安全純文字渲染、既有 Workflows & Traces 無回歸 | ✅ Pass | `node --check`、正規表達式靜態掃描、Node.js `tables.js` helper 斷言測試、`test_dashboard_api.py` 全綠 |
| **AC-7** | 禁止變更檔零 diff、全套測試（含 `TZ=UTC`）與 `test_local_integration.py` 全數通過 | ✅ Pass | `git diff` 核對 + 完整測試實測 698 passed |

---

## 5. 獨立測試與驗證執行數據（Execution Evidence）

所有測試均由 Evaluator 於 `/Users/yehhungwei/stock-agent/.worktrees/dashboard-table-explorer` 親自獨立執行：

| 測試項目 | 執行指令 | 結果 |
|---|---|---|
| **Unit Tests（預設時區）** | `PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/ -v --ignore=tests/test_local_integration.py` | ✅ **670 passed in 15.26s** |
| **Unit Tests（`TZ=UTC`）** | `TZ=UTC PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/ -v --ignore=tests/test_local_integration.py` | ✅ **670 passed in 15.17s** |
| **Local Integration Tests**（非 sandbox 以允許 `ThreadingHTTPServer` 綁定本機埠） | `PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/test_local_integration.py -v` | ✅ **28 passed in 8.09s** |
| **Dashboard & Infra 專項回歸** | `PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/test_dashboard_tables_api.py tests/test_dashboard_api.py tests/test_dockerfile_deps.py tests/test_template_schedule.py -v` | ✅ **45 passed in 1.63s**（其中新增 `test_dashboard_tables_api.py` 22/22 passed） |
| **前端語法檢查** | `node --check src/agent/dashboard/static/{tables,app,workflows}.js` | ✅ **Pass**（0 語法錯誤） |
| **前端靜態安全掃描** | `grep -rnE "innerHTML\|outerHTML\|insertAdjacentHTML\|document\.write\|eval\(\|new Function\|https?://" src/agent/dashboard/static/` | ✅ **Pass**（僅命中 `app.js` 註解與 `SVG_NS = "http://www.w3.org/2000/svg"`，無任何 CDN 與不安全 DOM sink） |
| **Node.js `tables.js` Helper 邊界驗證** | 獨立腳本實測 `formatTtlTaipei`（未來時間、過期 1 秒、字串整數、`null`/`0`/負數/浮點/`NaN`/`Infinity`）、`truncateCell`、`formatBytes` | ✅ **Pass**（`NODE_UNIT_ASSERTIONS_PASSED`） |
| **獨立 `TestClient` 雙後端煙霧與安全驗證** | 以臨時 SQLite（寫入 XSS `<img src=x onerror=alert(1)>`、過期/未過期 TTL、`market_summaries` JSON 欄）與 `moto` DynamoDB（巢狀 `Decimal`/`set`/`bytes`）在 `DASHBOARD_READ_ONLY=1` 下實測全部新端點、`403` 護欄、Path Traversal、SQLi、Cursor 篡改 | ✅ **Pass**（`SQLITE_SMOKE_OK` + `DDB_SMOKE_OK`） |

---

## 6. 安全與程式碼品質審查（分級發現）

### 🔴 Critical（0 項）
無。

### 🟡 Warning（2 項，建議後續改進但不阻擋本次交付）

1. **DynamoDB 偽造 `lek` 鍵名之 Cursor 回傳 `503` 而非 `422`**（`src/agent/dashboard/tables_service.py` `_decode_cursor` / `_query_ddb_rows`）
   - **現象**：當攻擊者構造通過前五重結構檢查（長度、Base64/JSON、`v=1`、`b="dynamodb"`、`t="subscribers"`、`lek` 為非空 dict）但 `lek` 鍵名與表 schema 不符（如 `{"wrong_key": "abc"}`）的 cursor 時，DynamoDB 呼叫會拋出例外並由 `router.py` 捕捉為 `503 Service Unavailable`（於 `moto` 實測回傳 `503 {"detail":"Storage backend unavailable: 'NoneType' object is not iterable"}`）。
   - **風險評估**：低（僅本機工具、無敏感資訊外洩、不影響資料完整性），但語意上對無效輸入應回 `422`。
   - **建議修復**：在 `_decode_cursor()`（DynamoDB 模式）或 `_query_ddb_rows()` 驗證 `lek` 至少包含該表主鍵（`spec.pk`；若有 `sk` 則含 `spec.sk`），或將 `ClientError` 的 `ValidationException` 轉為 `ValueError` 回 `422`。

2. **DynamoDB 模式 `news` 表選擇 `gsi_key="market_summary"` 時，單頁有界掃描可能回傳 0 筆且未提示**（`src/agent/dashboard/tables_service.py` lines 900–965）
   - **現象**：Generator 正確發現 `DynamoDBBackend.insert_market_summary` 未寫入 `published_at`，因此 `published-at-index` 屬稀疏 GSI，無法查到 `market_summary` 項目，故正確改以 `ddb_table.scan(FilterExpression=Attr("bucket").eq("market_summary"))` 讀取。但當未填關鍵字 `q` 時，`max_pages = 1` 且 `filter_bounded = False`；若 `news` 表前 25 筆皆為一般新聞，第 1 頁可能顯示「查無符合條件的資料列」但「下一頁」可點，卻沒有 `filter_bounded` 提示橫幅說明需按「下一頁」繼續掃描。
   - **建議修復**：當使用 `FilterExpression`（即 `news` + `market_summary`）時，亦將 `max_pages` 設為 `MAX_FILTER_PAGES`（3 頁）並標示 `filter_bounded=True`，讓使用者立即看到提示橫幅。

### 🟢 Info（2 項）

1. **SQLite 模式下 `earnings-notifications` 的 `key_schema` 顯示沿用 DynamoDB 的 `sk: "notify_key"`**
   - `TableSpec` 宣告 `sk="notify_key"` 供 DynamoDB 使用，在 SQLite 模式下 `summary_columns` 已正確切換為 `("chat_id", "symbol", "earning_date", "sent_at")`，唯表頭 Schema 標籤仍顯示 `SK: notify_key (S)`。不影響任何查詢功能，屬輕微顯示細節。
2. **Design Pattern 邊界與架構評價（正面）**
   - `tables_service.py` 採用單一不可變 `@dataclass(frozen=True) TableSpec` + `MappingProxyType` 註冊表驅動雙後端查詢，未建立過度抽象的 Repository/Factory/Strategy 類別階層，完全符合專案極簡與零 FastAPI 耦合設計原則。
   - 前端 `tables.js` 嚴格以 `document.createElement` + `textContent` 建構所有 DOM 節點，徹底杜絕儲存型 XSS；且 `workflows.js` 零變更、`app.js` 僅精準擴展主導覽切換與 hash 同步，回歸風險極低。

---

## 7. 建議 CHANGELOG 條目

> 註：依單一寫入者原則，Evaluator 不直接修改 `docs/CHANGELOG.md`，以下條目交由主 Agent 審核後統一寫入。

### 建議 CHANGELOG 條目

- **Task Ledger 更新**：
  - `dashboard-table-explorer` | `✅ 完成` | `2026-12-27` | Dashboard 全資料表唯讀瀏覽器（SQLite 12 表 / DynamoDB 11 表、DescribeTable 近似計數 + 按需精確計數、有界分頁與 GSI 優先、TTL 台灣時間與 JSON Drawer）
- **演進紀錄（History）條目**：
  - `2026-12-27` — **feat(dashboard): 新增全資料表唯讀瀏覽器（Data Table Explorer）**（`dashboard-table-explorer`）：
    - 新增純 Python 唯讀查詢服務 `src/agent/dashboard/tables_service.py`（零 FastAPI 依賴、12 表不可變白名單、SQLite `PRAGMA query_only = ON` 與參數化查詢、DynamoDB `DescribeTable` 0 RCU 總覽與有界精確計數、GSI/PK 優先查詢、Cursor 五重驗證、巢狀 `Decimal`/`set`/`bytes` 正規化）。
    - 擴展 `src/agent/dashboard/router.py`（`GET /api/tables`、`GET /api/tables/{table_name}/count`、`GET /api/tables/{table_name}/rows`、`tables.js` 靜態白名單）與 `src/agent/local_server.py`（`DASHBOARD_READ_ONLY=1` 唯讀護欄）。
    - 擴展零建置純靜態前端（`index.html`、`styles.css`、`app.js`、新增 `tables.js`），提供頂部主導覽切換、左側表清單、右側篩選/分頁摘要表、TTL 台灣時間（`UTC+8`）過期標註、完整 JSON Drawer 與一鍵複製（零 CDN、零 `innerHTML`）。
    - 驗收結果：698 項測試全綠（Unit Tests 預設時區 670/670、`TZ=UTC` 670/670、Local Integration 28/28），QA Verdict `✅ Pass`（0 Critical, 2 Warnings）。
