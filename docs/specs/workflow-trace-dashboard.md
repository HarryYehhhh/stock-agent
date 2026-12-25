# Spec: Workflow 視覺化與 Trace 觀測網站 + 財報提醒全生命週期 Trace

- **Sprint Slug**: `workflow-trace-dashboard`
- **Date**: 2026-12-25
- **Status**: Draft (Planned)
- **相關決策**: [ADR-0013](../decisions/0013-request-trace-persistence.md)、[ADR-0015](../decisions/0015-local-readonly-workflow-trace-dashboard.md)
- **參考基線**: `docs/qa-reports/daily-summary-full-trace.md`（`daily-summary-full-trace` 設計慣例與安全上限）

---

## 1. 背景與問題（Background）

本專案（美股財報 AI 助理 Telegram Bot）包含三大核心任務管線：

1. **每日新聞摘要（`market_summary`）**：08:00 同步科技股／AI 新聞 → 10:00 交易日檢查、新聞挑選／快取、大盤與 12 檔科技股報價抓取、Groq 生成摘要 → Telegram 推播。已於 `daily-summary-full-trace` 完成全生命週期 Trace（`chat_id="__market_summary__"`）。
2. **Agent 問答（`agent`）**：Telegram Webhook → SQS → Processor（指令／10 分鐘 Replay）→ `run_agent()`（Watchlist 檢查 → Fast-Path → Playbook BM25 預注入／離題攔截 → Groq 10 輪工具迴圈 → 回覆）。已於 ADR-0013 完成請求 Trace。
3. **財報提醒（`earnings_reminder`）**：08:00 `sync_earnings()` 同步活躍訂閱者 Watchlist 未來 30 天財報日並清理改期舊列 → 10:00 `_notify_local()` 查當日財報、鮮度檢查、逐訂閱者去重、近 7 天新聞抓取、Groq 生成／快取個股前瞻摘要、Telegram 推播並標記已通知。**目前尚缺全生命週期 Trace**（僅 `_company_summary()` 呼叫 `run_agent()` 時會產生分散的 `chat_id="__none__"` 紀錄，無法看出同步失敗、去重跳過、快取命中、降級原始資料或推播失敗）。

同時，目前檢視系統運作需分頭閱讀原始碼與終端機執行 `python -m agent.trace list/show`，難以在同一個畫面裡「一邊看懂三條任務的真實程式碼流程，一邊對照某次實際執行究竟走過哪些節點、在哪裡快取早停或失敗」。

---

## 2. 目標（Goals）

1. **補齊財報提醒全生命週期 Trace（Part A / Step 2）**：
   - 在 `src/agent/scheduler_handler.py` 為 `sync_earnings()` 與 `_notify_local()` 寫入統一 `chat_id="__earnings_reminder__"` 的結構化 Trace，完整涵蓋所有正常、早停、快取命中、降級與錯誤出口分支。
   - 100% 相容既有 `traces` 資料表結構與 `python -m agent.trace list/show`，無需更動任何資料庫 Schema 或 AWS IaC。
2. **建立整合於 `local_server.py` 的互動式 Workflow 說明與 Trace 觀測網站（Part B / Step 1）**：
   - 新增唯讀 Trace API（`GET /api/meta`、`GET /api/traces`、`GET /api/traces/{trace_id}`）與零建置（zero-build-step）單頁前端（`GET /workflows`，`GET /` 導向 `/workflows`）。
   - 同一個介面支援切換「每日新聞摘要」、「Agent 問答」、「財報提醒」三大任務藍圖，節點資訊 100% 忠於現有程式碼；點選任一筆 Trace 時，於對應流程圖即時高亮實際執行路徑（成功／早停快取／錯誤／未執行）並呈現 Harbor Receipt 時間線與詳細指標。
   - 支援本機 SQLite（`make dashboard`）與直連 AWS 線上 DynamoDB 唯讀觀測（`make dashboard-prod`，含硬性唯讀中介層阻擋寫入／觸發端點）。

---

## 3. Non-goals（明確不做）

- **不上雲公開部署 Web 網站**：不新增 API Gateway 路由、不改 Lambda container、不新增認證系統，維持 AWS 費用 ~$0/月。
- **不新增第三方前後端依賴或建置鏈**：不修改 `pyproject.toml` 與 `Dockerfile`；不使用 React/Vite/Tailwind CLI 或外部 CDN（字型／圖示／JS 全部內嵌或純 CSS/SVG，離線可開啟）。
- **不更動資料庫 Schema 與 `StorageBackend` Protocol**：不改 `infra/template.yaml`、不動 SQLite/DynamoDB 表結構與索引。
- **不提供任何寫入或重跑觸發按鈕**：網站純唯讀，禁止觸發 `sync_earnings`、`refresh_news`、推播或修改任何資料。
- **不為前置閘道（Webhook / SQS / Slash Command / Replay）新增 Trace 寫入**：該些步驟於流程圖標示為「前置入口（不寫 Trace）」，不更動 `webhook_handler.py` 與 `processor_handler.py`。
- **不提供自動輪詢（auto-polling）**：僅提供手動「重新整理」按鈕，避免連線上 DynamoDB 時背景持續產生非預期讀取。

---

## 4. 已核對的程式碼與 IaC 事實（Verified Facts）

| 項目 | 核對位置 | 核對結果 |
|---|---|---|
| `SchedulerFunction` IAM 權限 | `infra/template.yaml:410-445` | 已具備 `DynamoDBCrudPolicy: TableName: !Ref TracesTable` 及全域環境變數 `TRACES_TABLE: !Ref TracesTable`。**IaC 零變動。** |
| EventBridge 排程設定 | `infra/template.yaml:446-466` | `SyncSchedule`：`cron(0 8 * * ? *)` (`Asia/Taipei`) `{"mode": "sync"}`；`NotifySchedule`：`cron(0 10 * * ? *)` (`Asia/Taipei`) `{"mode": "notify"}`。 |
| `TracesTable` 索引與上限 | `infra/template.yaml:234-262`、`src/agent/db/backend.py:1625-1745` | PK `chat_id` (S)、SK `sk` (`{ts}#{trace_id}`)、GSI `trace-time-index`（PK `bucket="trace"`、SK `ts`、`ProjectionType: ALL`）、TTL 30 天。`list_traces(chat_id, since, limit)` 為單頁 Query；`get_trace(trace_id, chat_id)` 最多翻 `MAX_GET_TRACE_PAGES=10` 頁（每頁 100 筆）。 |
| `Dockerfile` 與依賴檢查 | `Dockerfile:1-16`、`pyproject.toml:1-32`、`tests/test_dockerfile_deps.py` | `Dockerfile` 僅安裝 `[project].dependencies`（不含 `fastapi`/`uvicorn`），且 `test_dockerfile_deps.py` 強制比對兩者一致。`COPY src/agent/ ./agent/` 會複製靜態檔；只要 Lambda handler 不 import `fastapi` 或 `agent.dashboard.router`，Lambda 執行期與測試皆不受影響。 |
| 財報提醒目標日期語意 | `src/agent/scheduler_handler.py:229-231` | `_run()` 使用 `taipei_today().isoformat()`（Asia/Taipei 當日日期；於 10:00 UTC+8 = 02:00 UTC 對應美股當日財報日）。 |
| `_company_summary` 呼叫簽名 | `src/agent/scheduler_handler.py:163-171`、`tests/test_scheduler.py:429` | 呼叫 `run_agent(prompt, [])`（兩個位置參數）；既有測試 `test_local_per_subscriber_push_only_own_symbols` mock 簽名為 `def summary_for(prompt, _history):`，**嚴禁更改此呼叫簽名**。 |
| 錯誤脫敏工具 | `src/agent/agent.py:39-40, 136-147` | `_sanitize_error()` 已同時遮罩 Finnhub `token=...` 與 Telegram Bot Token；`_truncate_error()`（300 字）與 `_truncate_text()` 已可供 `scheduler_handler.py` 直接重用（該檔已 import `agent.agent`，無循環依賴風險）。 |

---

## 5. 使用者情境（User Stories）

1. **系統脈絡理解**：身為維護者，我想在單一網頁上切換檢視「每日新聞摘要」、「Agent 問答」、「財報提醒」三大任務的視覺化流程圖，點擊任何節點即可看到對應檔案、函式、排程時間、DynamoDB 資料表、外部 API 與快取／早停／錯誤分支，而不用翻找多個原始碼檔案。
2. **本機除錯與驗證**：身為開發者，我在本機跑完 `make sync-earnings`、`make notify-earnings`、`make daily-summary` 或 `make chat` 後，想啟動 `make dashboard` 直接從本機 SQLite 篩選並點選任一筆 Trace，立即看到流程圖高亮走過的節點、Harbor Receipt 時間線、Token 耗時與最終回覆。
3. **線上問題診斷（安全唯讀）**：身為維運者，早上 10:00 推播異常或使用者回報答覆怪異時，我想執行 `make dashboard-prod` 以**純唯讀模式**直連 AWS `earnings-agent-traces`，快速篩選 `earnings_reminder` / `market_summary` / `agent` 的異常 `outcome`，點擊 Trace 立即定位在哪一節點快取命中、降級或報錯，且確定不會誤觸任何寫入或推播端點。
4. **離線藍圖檢視**：即使 API 服務暫停或以純藍圖模式開啟，網頁仍能清楚提示連線狀態並保留完整流程圖與節點說明檢視功能。

---

## 6. Part A 規格：財報提醒全生命週期 Trace（`src/agent/scheduler_handler.py`）

### 6.1 共用 Trace 寫入慣例

比照 `src/agent/market_summary.py::_save_pipeline_trace`，於 `src/agent/scheduler_handler.py` 新增 `_save_earnings_trace(...)`：

- `chat_id`: 常數 `EARNINGS_REMINDER_TRACE_CHAT_ID = "__earnings_reminder__"`
- `fast_path`: `False`、`playbook_hits`: `[]`、`history_msg_count`: `0`、`history_char_count`: `0`
- `iterations`: `0`、`usage`: `{"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}`、`usage_by_iteration`: `[]`
  - 說明：`_company_summary()` 呼叫 `run_agent(prompt, [])` 時，LLM token 與工具細節已由 `run_agent()` 獨立寫入 `chat_id="__none__"`；`__earnings_reminder__` 層級聚焦整條財報提醒管線的標的、快取命中、新聞抓取、降級與推播狀態，且不改變 `run_agent(prompt, [])` 既有 2 參數呼叫方式。
- `reply`: 經 `_sanitize_error()` 遮罩並截斷至 `TRACE_MAX_REPLY_CHARS`（4000 字），僅記錄彙總結果（不含訂閱者私人全文或原始憑證）。
- `model`: `MODEL`（來自 `agent.agent`）、`ttl`: `int(time.time()) + TRACE_TTL_SECONDS`（30 天）、`bucket`: `"trace"`。
- **純可觀測性與失敗隔離**：`get_backend().save_trace(trace)` 以 `try / except Exception` 包覆並記 `logger.warning`，絕不拋出例外、不改變 `sync_earnings()` 回傳值（`list[str]`）或 `_notify_local()` 原本的例外重拋行為。
- **安全與體積上限**：所有 `summary_preview` 經 `_sanitize_error()` + `_truncate_text(..., TRACE_MAX_SUMMARY_PREVIEW_CHARS)`（200 字）；所有 `error` 經 `_truncate_error(...)`（300 字，內含 `_sanitize_error()`）；單筆 JSON 體積遠低於 DynamoDB 400KB 上限（預期 < 5KB）。

### 6.2 Stage 1：`sync_earnings()` Trace 規格

- `user_message`: `f"sync_earnings(days={SYNC_DAYS})"`（即 `"sync_earnings(days=30)"`）
- `trace_ts`: 於函式入口取 `datetime.now(timezone.utc).isoformat()`
- **工具步驟（皆 `iteration=1`）**：
  1. `load_watchlist_symbols`：
     - `args`: `{"days": SYNC_DAYS, "date_from": today.isoformat(), "date_to": date_to}`
     - `result_type`: `"list"`, `result_size`: `len(symbols)`
     - 成功時 `summary_preview`: `f"symbols={len(symbols)}" + (f" ({', '.join(symbol_names[:10])}{'...' if len > 10 else ''})" if symbols else "")`
     - 若 `backend.get_active_watchlist_symbols()` 拋例外：`ok=False`, `error=_truncate_error(str(e))`，寫入 `outcome="sync_error"` Trace 後**原樣重拋**例外。
  2. `fetch_earnings_calendar`（僅在 `len(symbols) > 0` 時執行）：
     - `args`: `{"symbols": len(symbols), "date_from": today.isoformat(), "date_to": date_to}`
     - 累計所有標的呼叫 `get_earnings_calendar()` 之 `duration_ms` 與總回傳筆數 `total_rows`
     - `result_type`: `"list"`, `result_size`: `total_rows`, `ok`: `len(failed) == 0`
     - `summary_preview`: `f"ok={synced}/{len(symbols)}, rows={total_rows}"`（有失敗時附加 `, failed=[...]`）
     - 有失敗時 `error`: `_truncate_error(f"failed={','.join(failed)}; {first_fetch_err}")`
  3. `cleanup_stale_earnings`（僅在 `len(symbols) > 0` 且至少有嘗試同步時執行）：
     - `args`: `{"attempted": synced, "date_from": today.isoformat()}`
     - 累計所有成功抓取標的呼叫 `delete_earnings_calendar_except()` 之 `duration_ms`、`cleanup_ok` 與 `cleanup_failed`
     - `result_type`: `"dict"`, `result_size`: `cleanup_ok`, `ok`: `len(cleanup_failed) == 0`
     - `summary_preview`: `f"cleaned={cleanup_ok}/{synced}"`（有失敗時附加 `, failed=[...]`）
     - 有失敗時 `error`: `_truncate_error(f"failed={','.join(cleanup_failed)}; {first_cleanup_err}")`
     - 注意：`cleanup_failed` 維持既有語意，**不加入** `sync_earnings()` 的回傳值 `failed`（相容 `test_sync_earnings_cleanup_failure_does_not_block_other_symbols`）。

- **`sync_earnings()` 所有 Outcome 分支**：

| Outcome | 觸發條件 | 記錄之工具步驟 | 例外行為 |
|---|---|---|---|
| `sync_completed` | `len(symbols) > 0` 且 `failed == []` 且 `cleanup_failed == []` | `[load_watchlist_symbols, fetch_earnings_calendar, cleanup_stale_earnings]` | 正常回傳 `[]` |
| `sync_empty` | `len(symbols) == 0`（無活躍訂閱者或追蹤清單皆空） | `[load_watchlist_symbols]` | 正常回傳 `[]` |
| `sync_partial_error` | `len(symbols) > 0` 且（`failed` 或 `cleanup_failed` 非空） | `[load_watchlist_symbols, fetch_earnings_calendar, cleanup_stale_earnings]` | 正常回傳 `failed` |
| `sync_error` | 讀取活躍追蹤標的等前置 DB 操作拋未預期例外 | `[load_watchlist_symbols(ok=False)]` | 先寫 Trace 再**原樣重拋** |

### 6.3 Stage 2：`_notify_local(target_date: str)` Trace 規格

- `user_message`: `f"notify_earnings(date={target_date})"`
- `trace_ts`: 於寫入 Trace 前取 `datetime.now(timezone.utc).isoformat()`（確保與 `sync_earnings` 同秒執行時時間序嚴格在後，對齊 `push_daily_summary` 慣例）。
- 透過傳給 `_company_summary(backend, row, target_date, _stats=stats)` 的選用內部統計容器（預設 `None` 保持向後相容）收集：新聞抓取次數／失敗次數／耗時／總篇數、摘要快取命中數、Groq 新生成數、降級原始資料次數與原因。
- **工具步驟（皆 `iteration=1`）**：
  1. `query_watchlist_earnings`：
     - `args`: `{"target_date": target_date}`
     - `result_type`: `"list"`, `result_size`: `len(earnings)`, `ok`: `True/False`
     - `summary_preview`: `f"rows={len(earnings)}, subscribers={len(by_chat)}, symbols={len(unique_symbols)}, stale={stale}"`
     - 若 `get_watchlist_earnings_for_date` 拋例外：記 `ok=False` + `error`，寫入 `outcome="notify_error"` 後**原樣重拋**。
  2. `check_unnotified`（僅在 `len(earnings) > 0` 時出現）：
     - `args`: `{"target_date": target_date, "subscribers": len(by_chat)}`
     - 累計每位訂閱者呼叫 `backend.unnotified_symbols()` 的耗時與結果（若中途 DB 拋例外，寫入 `outcome="notify_error"` 後**原樣重拋**）
     - `result_type`: `"dict"`, `result_size`: `pending_subscribers`, `ok`: `True/False`
     - `summary_preview`: `f"pending_subscribers={pending_subscribers}/{len(by_chat)}, already_notified={already_notified_subscribers}, pending_symbols={len(pending_unique_symbols)}"`
  3. `fetch_company_news`（僅在本次至少有 1 檔標的發生 company summary 快取未命中而執行 `_fetch_company_news_context` 時出現）：
     - `args`: `{"symbols": news_attempted, "days_back": 7}`
     - `result_type`: `"list"`, `result_size`: `news_items_total`, `ok`: `news_failed == 0`
     - `summary_preview`: `f"ok={news_attempted - news_failed}/{news_attempted}, items={news_items_total}"`（有失敗時附加失敗標的）
     - 有失敗時 `error`: 遮罩後首筆失敗錯誤
  4. `generate_company_summaries`（僅在 `pending_subscribers > 0` 時出現）：
     - `args`: `{"target_date": target_date, "lookups": total_summary_lookups}`
     - `result_type`: `"dict"`, `result_size`: `cache_hits + generated`, `ok`: `fallback_count == 0`
     - `summary_preview`: `f"cache_hit={cache_hits}, generated={generated}, fallback={fallback_count}"`（若有 fallback 附加標的清單）
     - 若 `fallback_count > 0`：`error` 記錄首筆失敗原因（遮罩後例外訊息或 `"non_cacheable_fallback"`）
  5. `push_earnings_notifications`（僅在 `pending_subscribers > 0` 時出現）：
     - `args`: `{"target_date": target_date, "subscribers": pending_subscribers}`
     - 追蹤 `send_message` 與 `mark_notified` 總耗時、`push_sent`、`push_failed`、首筆推播失敗遮罩錯誤（若 `mark_notified` 拋未預期 DB 例外，寫入 `outcome="notify_error"` 後**原樣重拋**）
     - `result_type`: `"dict"`, `result_size`: `push_sent`, `ok`: `push_failed == 0`
     - `summary_preview`: `f"sent={push_sent}/{pending_subscribers}, failed={push_failed}"`

- **`_notify_local()` 所有 Outcome 分支**：

| Outcome | 觸發條件 | 記錄之工具步驟 | 例外行為 |
|---|---|---|---|
| `notify_no_earnings` | `get_watchlist_earnings_for_date` 回傳空陣列（當日無符合標的或無活躍訂閱者） | `[query_watchlist_earnings]` | 正常 return |
| `notify_already_notified` | 有當日財報列，但所有訂閱者皆已通知（`pending_subscribers == 0`） | `[query_watchlist_earnings, check_unnotified]` | 正常 return |
| `notify_completed` | `pending_subscribers > 0`、`push_failed == 0` 且 `fallback_count == 0` | `[query_watchlist_earnings, check_unnotified, (fetch_company_news?), generate_company_summaries, push_earnings_notifications]` | 正常 return |
| `notify_partial_error` | `pending_subscribers > 0` 且（`push_failed > 0` 或 `fallback_count > 0`） | 同上 | 正常 return（維持既有單訂閱者失敗隔離與降級推播語意） |
| `notify_error` | `get_watchlist_earnings_for_date` / `unnotified_symbols` / `mark_notified` 等 DB 關鍵操作拋例外 | 截至失敗點為止之工具清單（失敗步驟 `ok=False`） | 先寫 Trace 再**原樣重拋**（維持 `_run_notify()` CloudWatch 告警） |

---

## 7. Part B 規格：Workflow 視覺化 + Trace 觀測網站

### 7.1 模組結構與架構設計

```text
src/agent/
├── local_server.py               # 掛載 dashboard router + 選用 DASHBOARD_READ_ONLY 中介層
└── dashboard/
    ├── __init__.py
    ├── service.py                # 純 Python（無 fastapi 依賴）：任務分類、UTC+8 格式化、有界查詢、Timeline 正規化
    ├── router.py                 # FastAPI APIRouter：/api/meta, /api/traces, /api/traces/{trace_id}, /workflows, /, /workflows/assets/{filename}
    └── static/
        ├── index.html            # 單頁 HTML（零外部 CDN、零 build step）
        ├── styles.css            # 觀測面板樣式（含高對比節點狀態色與深色/淺色可讀排版）
        ├── workflows.js          # 三大任務宣告式流程藍圖 + evaluateTracePath() 雙向高亮引擎
        └── app.js                # 互動控制器（純 DOM API 防 XSS、篩選、Harbor Receipt、離線降級）
```

**設計邊界**：
- `service.py` 複用 `agent.trace.__main__` 的時間與 LLM 耗時計算語意（`_format_taipei_ts`、`_format_taipei_list_ts`、`_total_llm_ms`、`_first_llm_started_at`）或共用小工具函式，確保 CLI 與 Web UI 顯示數據完全一致。
- `local_server.py` 支援環境變數 `DASHBOARD_READ_ONLY`（預設 `"0"`；值為 `"1"` / `"true"` 時啟用）：
  - 啟用後，FastAPI middleware 僅放行 `GET`（及 `HEAD`）請求至白名單路徑：`/`、`/workflows`、`/workflows/assets/{filename}`、`/api/meta`、`/api/traces`、`/api/traces/{trace_id}`、`/health`。
  - 其他一切路徑與方法（`POST /webhook`、`GET /market-summary`、`GET /earnings`、`GET /news`、`GET /watchlist/*` 等）一律回傳 **`403 Forbidden`**（`{"detail": "Server is running in read-only dashboard mode"}`），結構性防止 `make dashboard-prod` 意外寫入線上 DynamoDB 或呼叫外部 API。

### 7.2 唯讀 API 規格

#### 1) `GET /api/meta`
回傳系統環境與查詢邊界資訊：
```json
{
  "backend": "local",
  "read_only": true,
  "read_only_enforced": false,
  "timezone": "Asia/Taipei",
  "utc_offset": "+08:00",
  "storage_label": "Local SQLite (.local/earnings-agent.sqlite3)",
  "limits": {
    "default_limit": 30,
    "max_limit": 100,
    "max_scan_fetch": 200
  },
  "tasks": [
    {
      "id": "market_summary",
      "label": "每日新聞摘要",
      "chat_id": "__market_summary__",
      "outcomes": [
        "sync_completed", "sync_empty", "sync_partial_error", "sync_error",
        "completed", "cache_hit", "no_news", "groq_error",
        "non_trading_day", "push_no_news", "push_no_subscribers",
        "push_already_notified", "push_completed", "push_partial_error"
      ]
    },
    {
      "id": "agent",
      "label": "Agent 問答",
      "chat_id": null,
      "outcomes": [
        "completed", "fast_path", "off_topic", "tool_error",
        "groq_error", "tool_use_failed_exhausted", "loop_exceeded"
      ]
    },
    {
      "id": "earnings_reminder",
      "label": "財報提醒",
      "chat_id": "__earnings_reminder__",
      "outcomes": [
        "sync_completed", "sync_empty", "sync_partial_error", "sync_error",
        "notify_no_earnings", "notify_already_notified",
        "notify_completed", "notify_partial_error", "notify_error"
      ]
    }
  ]
}
```
- `dynamodb` 模式下，`storage_label` 顯示 `f"AWS DynamoDB ({traces_table()} @ {aws_region()})"`，絕不包含任何金鑰或帳號敏感資訊。
- `read_only` 固定 `true`（代表所有 `/api/*` 端點本身為純唯讀）；`read_only_enforced` 反映 `DASHBOARD_READ_ONLY` 中介層是否已啟用。

#### 2) `GET /api/traces`
- **Query 參數**：
  - `task`: `Literal["all", "agent", "market_summary", "earnings_reminder"] = "all"`（非法值回 `422`）
  - `chat_id`: `str | None = None`（空白自動 strip，空字串視同 `None`）
  - `outcome`: `str | None = None`（空白自動 strip，空字串視同 `None`）
  - `since`: `str | None = None`
    - 接受 `YYYY-MM-DD`（視為 Asia/Taipei 當日 `00:00:00+08:00` 並轉為 UTC ISO8601，確保 00:00~07:59 UTC+8 紀錄不會漏查）或完整 ISO8601 時間字串（帶時區轉 UTC，無時區視為 UTC）；格式不合法回 `422`。
  - `limit`: `int = Query(30, ge=1, le=100)`（硬上限 `100`）
- **DynamoDB 安全查詢策略（絕不 Scan、單次 Query 有界）**：
  - 任務分類規則（1 對 1 對應 `chat_id`）：
    - `chat_id == "__market_summary__"` → `"market_summary"`
    - `chat_id == "__earnings_reminder__"` → `"earnings_reminder"`
    - 其餘（含使用者數字 `chat_id` 與 `"__none__"`）→ `"agent"`
  - `task == "market_summary"` / `"earnings_reminder"`：若同時帶了不相符的 `chat_id` 直接回空陣列（0 DB 查詢）；否則直接對 `backend.list_traces(chat_id=<sentinel>, ...)` 走 DynamoDB 主表 PK Query。
  - `task == "agent"`：若帶入 sentinel `chat_id` 直接回空陣列；否則查詢後於記憶體排除 sentinel `chat_id`。
  - 需記憶體後過濾（`outcome` 非空或 `task == "agent"` 且未指定 `chat_id`）時，抓取上限 `fetch_limit = min(limit * 4, 200)`（`MAX_SCAN_FETCH = 200`）；否則 `fetch_limit = limit`。
- **Response `200 OK`**：
  ```json
  {
    "backend": "local",
    "count": 1,
    "limit": 30,
    "fetched": 1,
    "truncated": false,
    "filters": { "task": "all", "chat_id": null, "outcome": null, "since": null },
    "traces": [
      {
        "trace_id": "616121da9aa1",
        "chat_id": "__market_summary__",
        "task": "market_summary",
        "ts": "2026-12-25T02:00:05.123456+00:00",
        "ts_taipei": "2026-12-25 10:00:05",
        "llm_start_taipei": "2026-12-25 10:00:07",
        "outcome": "completed",
        "user_message": "market_summary(days_back=1)",
        "user_message_preview": "market_summary(days_back=1)",
        "fast_path": false,
        "iterations": 1,
        "tool_count": 3,
        "tool_names": ["select_news", "fetch_index_quotes", "fetch_stock_quotes"],
        "llm_ms": 2410,
        "total_ms": 3850,
        "usage": { "prompt_tokens": 1234, "completion_tokens": 321, "total_tokens": 1555 },
        "reply_char_count": 980,
        "model": "openai/gpt-oss-120b"
      }
    ]
  }
  ```

#### 3) `GET /api/traces/{trace_id}`
- **Query 參數**：`chat_id: str | None = None`（前端點選列表列時一律帶入 `chat_id`，使 DynamoDB 直接 Query 主表 PK 而非翻查 GSI）。
- **Response**：
  - 查無紀錄 → `404 Not Found` (`{"detail": "Trace not found"}`)。
  - 找到紀錄 → `200 OK`，包含完整欄位：
    - `backend`, `task`, `trace_id`, `chat_id`, `ts`, `ts_taipei`（含 `+08:00`）, `llm_start_taipei`, `outcome`, `model`, `user_message`, `fast_path`, `playbook_hits`, `history_msg_count`, `history_char_count`, `iterations`, `total_ms`, `llm_ms`, `usage`, `usage_by_iteration`, `tools`, `timeline`, `reply`, `reply_char_count`, `legacy_no_reply`（舊版無 `reply` 時為 `true`）。
    - `timeline`：依 `iteration` 升冪分組的清單，每組含 `iteration`, `llm_calls[]`（附加 `started_at_taipei`）, `tools[]`，與 `python -m agent.trace show` Harbor Receipt 語意完全對齊。
- **後端錯誤處理**：若 SQLite/DynamoDB 查詢拋例外（如 AWS 憑證過期、權限不足），統一回傳 `503 Service Unavailable`，訊息經 `_sanitize_error()` 遮罩且不洩漏堆疊。

#### 4) 頁面與靜態資源路由
- `GET /` → `307 Temporary Redirect` 至 `/workflows`
- `GET /workflows` → 回傳 `src/agent/dashboard/static/index.html`（`text/html; charset=utf-8`）
- `GET /workflows/assets/{filename}` → 僅放行白名單 `{"styles.css", "workflows.js", "app.js"}`，其餘一律 `404`（結構性杜絕 Path Traversal）。

---

### 7.3 三大任務 Workflow 藍圖與 Trace 高亮對應表

節點狀態色規範（所有圖表與圖例統一）：
- `success`（綠）：實際執行且成功通過
- `early_stop`（藍／琥珀）：合法早停、快取命中、去重跳過或無資料略過
- `error`（紅）：執行發生錯誤、工具短路、部分失敗或降級回退
- `skipped`（灰）：該筆 Trace 未執行或不在該次階段範圍內

#### A. 每日新聞摘要（`task = "market_summary"`, `chat_id = "__market_summary__"`）

| 階段 | Node ID | 節點名稱 | 對應原始碼與資源 | Trace 高亮判斷規則 |
|---|---|---|---|---|
| 08:00 同步 | `ms_fetch_company_news` | 抓取 12 檔科技股新聞 | `market_summary.py::refresh_news` → Finnhub `/company-news`（`TECH_SYMBOLS`, 上限 10/檔 + 4 重過濾） | `sync_*` Trace：依工具 `fetch_company_news.ok` → `success` / `error`；非 sync Trace → `skipped` |
| 08:00 同步 | `ms_fetch_tech_news` | 抓取 AI 產業新聞 | `market_summary.py::refresh_news` → Finnhub `/news?category=technology`（`_AI_PATTERN`, 上限 15） | `sync_*` Trace：依工具 `fetch_tech_news.ok` → `success` / `error`；非 sync Trace → `skipped` |
| 08:00 同步 | `ms_insert_news` | 寫入新聞快取表 | `backend.insert_news` → `earnings-agent-news`（PK `headline` 去重，TTL 14d） | `sync_*` Trace：`sync_error` 或 `!ok` → `error`；`sync_empty` → `early_stop`；其餘 `success` |
| 10:00 閘道 | `ms_check_trading_day` | 美股交易日檢查 | `push_daily_summary` → `_is_trading_day(_ny_today())` → Finnhub `/stock/market-holiday`（失敗 fail-open） | `push_*` / `non_trading_day` Trace：`non_trading_day` → `early_stop`；其餘 `success`；非 push Trace → `skipped` |
| 10:00 生成 | `ms_select_news_cache` | 挑選新聞與摘要快取檢查 | `generate_market_summary` → `select_news`（2/檔 + 8 AI）→ `get_cached_market_summary`（`bucket="market_summary"` / `market_summaries`） | `market_summary` Trace：`cache_hit` / `no_news` → `early_stop`；其餘 `success`；非生成 Trace → `skipped` |
| 10:00 生成 | `ms_fetch_quotes` | 抓取大盤 ETF 與 12 檔報價 | `fetch_index_quotes`（SPY/QQQ/DIA/IWM）+ `fetch_stock_quotes`（12 檔 `TECH_SYMBOLS`） | `market_summary` Trace：`cache_hit` → `skipped`；若任一報價工具 `!ok` → `error`；否則有執行報價工具 → `success` |
| 10:00 生成 | `ms_groq_synthesize` | Groq 摘要生成與快取寫入 | `openai/gpt-oss-120b` (`temp=0.5`) → `insert_market_summary`（TTL 2d） | `market_summary` Trace：`completed` → `success`；`groq_error` → `error`；`cache_hit` / `no_news` → `skipped` |
| 10:00 推播 | `ms_push_subscribers` | 去重檢查與 Telegram 推播 | `get_all_active` → `summary_notified` → `send_message` → `mark_summary_notified`（`earnings-notifications` TTL 30d） | `push_*` Trace：`push_completed` → `success`；`push_no_news`/`push_no_subscribers`/`push_already_notified` → `early_stop`；`push_partial_error` → `error`；`non_trading_day` → `skipped` |

#### B. Agent 問答（`task = "agent"`）

| 階段 | Node ID | 節點名稱 | 對應原始碼與資源 | Trace 高亮判斷規則 |
|---|---|---|---|---|
| 前置入口（不寫 Trace） | `ag_webhook_sqs` | Webhook 驗證、去重、限流與 SQS | `webhook_handler.py::handler`（Secret → `processed-updates` TTL 1h → `rate-limits` 3/分、15/日 → SQS `updates` + DLQ 3 次重試） | `chat_id !== "__none__"` → `success`（推論已通過入口）；`chat_id === "__none__"`（CLI/內部呼叫）→ `skipped` |
| 前置入口（不寫 Trace） | `ag_processor_routing` | 指令路由、Replay 與歷史載入 | `processor_handler.py::_process_update`（斜線指令、`/correct` 進 `corrections`、10 分鐘 Replay、`build_messages` 上限 10 則／6000 字） | 同上：`chat_id !== "__none__"` → `success`；`"__none__"` → `skipped` |
| Pre-LLM 路由 | `ag_watchlist_fast_path` | Watchlist 載入與 Fast-Path 捷徑 | `agent.py::run_agent` → `get_watchlist` → `fast_path.py::try_fast_answer`（空清單封鎖財報快徑；命中直接查 90 天財報） | `outcome === "fast_path"` 或 `fast_path === true` → `early_stop`；否則 `success` |
| Pre-LLM 路由 | `ag_playbook_offtopic` | Playbook BM25 預注入與離題攔截 | `_retrieve_playbook_hits`（`top_k=2, MIN_SCORE=3.5`）+ `_is_off_topic`（`EXCEPTION_MIN_SCORE=3.5`） | `fast_path` → `skipped`；`outcome === "off_topic"` → `early_stop`；否則 `success` |
| Tool-Use 迴圈 | `ag_groq_loop` | Groq LLM 推理迴圈（最多 10 輪） | `agent.py::run_agent`（`openai/gpt-oss-120b`, `temp=0.7`, `MAX_TOOL_LOOPS=10`, `tool_use_failed` 最多重試 3 次） | `fast_path`/`off_topic` → `skipped`；`groq_error`/`tool_use_failed_exhausted`/`loop_exceeded` → `error`；`iterations > 0` → `success` |
| Tool-Use 迴圈 | `ag_tool_exec` | 5 大工具執行與短路保護 | `_run_tool`（`get_earnings_calendar`/`get_stock_news`/`get_quote`/`get_market_summary`/`search_knowledge_base`；已知工具失敗立即短路） | `tools.length === 0` → `skipped`；`outcome === "tool_error"` 或任一工具 `!ok` → `error`；否則 `success` |
| 落地與回覆 | `ag_finalize_reply` | Trace 落地、對話持久化與回覆 | `finalize` → `save_trace`；`save_message`（`conversations` TTL 30d）→ `telegram_client.send_message`（4000 字分段 + 純文字降級） | `completed` → `success`；`fast_path`/`off_topic` → `early_stop`；其他錯誤 outcome → `error` |

#### C. 財報提醒（`task = "earnings_reminder"`, `chat_id = "__earnings_reminder__"`）

| 階段 | Node ID | 節點名稱 | 對應原始碼與資源 | Trace 高亮判斷規則 |
|---|---|---|---|---|
| 08:00 同步 | `er_load_symbols` | 讀取活躍訂閱者 Watchlist 標的 | `scheduler_handler.py::sync_earnings` → `get_active_watchlist_symbols`（`subscribers` ⋈ `watchlist`） | `sync_*` Trace：`sync_error` 或 `!ok` → `error`；`sync_empty` → `early_stop`；其餘 `success`；非 sync → `skipped` |
| 08:00 同步 | `er_fetch_calendar` | 逐檔抓取未來 30 天財報日 | `get_earnings_calendar(today, today+30d, symbol)` → Finnhub `/calendar/earnings` + `upsert_earnings_calendar`（TTL 45d） | 工具 `fetch_earnings_calendar` 不存在 → `skipped`；`!ok` → `error`；`ok` → `success` |
| 08:00 同步 | `er_cleanup_stale` | 清理改期殘留舊財報列 | `delete_earnings_calendar_except(symbol, keep_dates, today)` | 工具 `cleanup_stale_earnings` 不存在 → `skipped`；`!ok` → `error`；`ok` → `success` |
| 10:00 推播 | `er_query_earnings` | 查詢當日財報與快取鮮度檢查 | `_notify_local(taipei_today)` → `get_watchlist_earnings_for_date`（GSI `earning-date-index`）+ `_is_stale`（> 24h 加警語） | 工具 `query_watchlist_earnings` 不存在 → `skipped`；`!ok` → `error`；`notify_no_earnings` → `early_stop`；其餘 `success` |
| 10:00 推播 | `er_dedup_subscribers` | 逐訂閱者去重篩選未通知標的 | `backend.unnotified_symbols` → `earnings-notifications`（`{symbol}#{earning_date}`） | 工具 `check_unnotified` 不存在 → `skipped`；`!ok` → `error`；`notify_already_notified` → `early_stop`；其餘 `success` |
| 10:00 推播 | `er_fetch_company_news` | 抓取近 7 天個股新聞（防幻覺） | `_fetch_company_news_context` → `get_stock_news(symbol, days_back=7)`（最多 3 則，摘要限 150 字，失敗降級） | 工具 `fetch_company_news` 不存在 → `skipped`；`!ok` → `error`；`ok` → `success` |
| 10:00 推播 | `er_company_summary` | 個股前瞻摘要快取／Groq 生成 | `_company_summary` → `company-summaries`（TTL 30d，跨訂閱者共用）或 `run_agent(COMPANY_PROMPT_TEMPLATE, [])`（失敗／fallback 不快取） | 工具 `generate_company_summaries` 不存在 → `skipped`；`!ok` → `error`；`summary_preview` 顯示 `generated=0, fallback=0` 且 `cache_hit > 0` → `early_stop`；其餘 `success` |
| 10:00 推播 | `er_push_notify` | Telegram 推播與標記已通知 | `send_message` → `mark_notified`（TTL 30d；單一訂閱者失敗不標記以利重試） | 工具 `push_earnings_notifications` 不存在 → `skipped`；`!ok` 或 `outcome === "notify_error"` → `error`；`ok` → `success` |

### 7.4 前端互動與降級設計

1. **頂部列（Header）**：
   - 專案標題 + 三大任務切換 Tabs（每日新聞摘要 / Agent 問答 / 財報提醒）。
   - **後端環境徽章**：清楚以顏色區分 `LOCAL SQLite`（灰藍）與 `AWS DynamoDB · READ-ONLY`（琥珀警示色，含 table 名稱與 region）。
   - 若目前在連線中但 `/api/meta` 或 `/api/traces` 無法連通（例如以 `file://` 開啟或 server 關閉），顯示非阻斷式橫幅「目前為離線純藍圖模式（API 不可達），仍可自由檢視流程節點說明」，**不報白屏錯誤**。
2. **上半部：互動式流程圖 + 節點詳細面板**：
   - 使用內嵌 SVG + 語意化節點卡片呈現分階段流程與連線箭頭（無外部 CDN）。
   - 點擊任意節點 → 右側（窄螢幕自動折疊至下方）顯示該節點原始碼檔名、函式、排程時間、資料表、外部 API、早停／快取條件、可能 `outcome`；若目前有選中 Trace，一併顯示該筆 Trace 在此節點的執行狀態與對應工具摘要。
   - 提供「清除 Trace 選取（回到純藍圖模式）」按鈕。
3. **下半部：Trace 列表 + Harbor Receipt 檢視器**：
   - 篩選列：任務下拉選單（全部 / 每日新聞摘要 / Agent 問答 / 財報提醒，可與目前 Tab 聯動）、Outcome 下拉選單、Chat ID 輸入框、起始日期（`type="date"`，Asia/Taipei）、筆數上限（10/30/50/100）與**手動重新整理按鈕**。
   - 列表欄位：`時間 (UTC+8)`、`任務`、`Outcome` 徽章、`Chat ID`、`耗時 (total / LLM ms)`、`Tokens (in/out)`、`工具數`、`訊息 / 任務摘要`。
   - 點選列表任一筆 Trace：
     1. 呼叫 `GET /api/traces/{trace_id}?chat_id=...`
     2. 自動切換至對應任務 Tab（若目前在不同 Tab）並依 `evaluateTracePath(task, trace)` 即時高亮流程圖節點與邊線
     3. 同步渲染 Harbor Receipt：頂部 KPI 卡片（Outcome / Total ms / LLM ms / Prompt+Completion Tokens / Iterations / Model）、Route 區塊（`fast_path` / `playbook_hits` / `history`）、分輪次 Timeline（LLM 呼叫／錯誤 + 工具輸入輸出、`date_range`、`evidence_preview`、`summary_preview`、`error`）與最終 Reply 區塊（舊版無 reply 時顯示降級提示）。

### 7.5 Makefile 便捷指令

於 `Makefile` 新增兩個 `.PHONY` 目標（預設 `PORT ?= 8080`）：

```makefile
dashboard:
	@echo "==> Starting Workflow & Trace Dashboard (Local SQLite) at http://127.0.0.1:$(PORT)/workflows"
	PYTHONUNBUFFERED=1 uv run uvicorn agent.local_server:app --host 127.0.0.1 --port $(PORT)

dashboard-prod:
	@echo "==> Starting Workflow & Trace Dashboard (AWS DynamoDB READ-ONLY, region=$(REGION)) at http://127.0.0.1:$(PORT)/workflows"
	@echo "==> Read-only guardrail enabled: all write/trigger endpoints return 403."
	PYTHONUNBUFFERED=1 STORAGE_BACKEND=dynamodb DASHBOARD_READ_ONLY=1 AWS_REGION=$(REGION) uv run uvicorn agent.local_server:app --host 127.0.0.1 --port $(PORT)
```

- 兩者皆明確綁定 `127.0.0.1`（不對外網暴露）。
- `make dashboard` 不強制讀取 `.env`，無 API 金鑰也能開本機 SQLite 瀏覽 Trace。
- `make dashboard-prod` 強制開啟 `DASHBOARD_READ_ONLY=1` 並印出唯讀提醒。

---

## 8. 風險與資安邊界（Risks & Security Boundaries）

| 風險類別 | 風險描述 | 緩解措施 |
|---|---|---|
| **XSS 注入** | Trace 內含使用者自由輸入的 `user_message`、新聞標題、LLM `reply` 或錯誤訊息，若直接拼裝 `innerHTML` 將導致 Stored XSS | 前端**嚴禁**以任何動態資料拼裝 `innerHTML` / `outerHTML` / `insertAdjacentHTML`；所有文字一律使用 `document.createElement` + `textContent`（SVG 僅使用靜態宣告或 `createElementNS` + `textContent`），並於驗收進行靜態稽核與惡意 `<img src=x onerror=...>` payload 實測。 |
| **誤寫線上 Production DynamoDB** | `local_server.py` 同時帶有 `/webhook`、`/market-summary`、`/earnings` 等開發路由，在 `STORAGE_BACKEND=dynamodb` 下若誤觸將寫入線上表或打外部 API | 實作 `DASHBOARD_READ_ONLY=1` 中介層並由 `make dashboard-prod` 強制啟用，白名單之外一律 `403`；且伺服器僅綁定 `127.0.0.1`。 |
| **敏感憑證外洩** | Finnhub `token=...`、Telegram `bot<id>:<token>` 或 AWS 錯誤訊息可能出現在例外文字中 | Part A 所有錯誤／預覽／回覆皆經 `_sanitize_error()` 遮罩；Part B API 異常回 `503` 並經 `_sanitize_error()` 遮罩，不暴露堆疊與金鑰。 |
| **DynamoDB 掃爆／高延遲** | 篩選 `outcome` 或大 `limit` 若做全表 Scan 或無上限翻頁將耗盡免費額度或逾時 | `limit` 硬上限 `100`，記憶體後過濾抓取上限 `MAX_SCAN_FETCH = 200`（單次 Query，零 Scan）；點選單筆詳情一律帶 `chat_id` 走主表 PK Query；不啟用自動輪詢。 |
| **Path Traversal** | 靜態資產端點若直接拼接使用者檔名可能讀取本機任意檔案 | `/workflows/assets/{filename}` 採固定白名單字典 `{"styles.css", "workflows.js", "app.js"}`，非白名單直接 `404`。 |
| **既有測試與 Lambda 映像檔回歸** | 更改 `_company_summary` 呼叫簽名或引入新套件會破壞既有測試或 Lambda cold start | 保持 `run_agent(prompt, [])` 2 參數簽名不變；零新增依賴；`Dockerfile` / `pyproject.toml` / `infra/template.yaml` / `backend.py` 零變動。 |
