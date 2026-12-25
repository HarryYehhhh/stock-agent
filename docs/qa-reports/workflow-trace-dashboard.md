# QA Report: workflow-trace-dashboard

- **Sprint Slug**: `workflow-trace-dashboard`
- **Date**: `2026-12-25`
- **Evaluator**: Independent Evaluator Subagent
- **Worktree**: `/Users/yehhungwei/stock-agent/.worktrees/workflow-trace-dashboard` (`sprint/workflow-trace-dashboard`, base `8c4bb1e`)
- **對應文件**:
  - Spec: `docs/specs/workflow-trace-dashboard.md`
  - Contract: `docs/contracts/workflow-trace-dashboard.md`
  - ADR: `docs/decisions/0015-local-readonly-workflow-trace-dashboard.md`

---

## 1. 最終結論（Verdict）

- **Verdict**: **`✅ Pass`**（Round 1 + Round 2 複驗全數通過）
- **問題分類**: **`Pass`**
- **問題分級統計**: **🔴 0 Critical** ｜ **🟡 0 Warning** ｜ **🟢 1 Suggestion**（Round 1 提出的 S1/S2/S3 已於 Round 2 全數解決）

實作完整達成所有 P1 核心交付項（P1-A ~ P1-D）與 3 項 P2 選配增強（快捷鍵、複製 CLI 指令、`docs/runbook.md` 操作段落），AC-1 ~ AC-7 全數通過獨立實測與事實稽核；Round 2 併同完成 4 項前端顯示／排版修補與 S1/S2/S3 強化；所有禁止修改檔案皆零變動，既有測試零弱化；預設時區與 `TZ=UTC` 單元測試及本地整合測試合計 **676/676 全綠**。

---

## 2. Git Diff 與 Non-goal 邊界檢查

`git diff --stat 8c4bb1e` 與 `git status` 獨立檢查結果：

- **修改檔案（4 個）**：
  - `Makefile`（+11/-1）：新增 `PORT ?= 8080` 及 `.PHONY` 目標 `dashboard`、`dashboard-prod`
  - `docs/runbook.md`（+13）：補充本機唯讀觀測台操作說明（P2）
  - `src/agent/local_server.py`（+45）：掛載 `dashboard_router` 與 `DASHBOARD_READ_ONLY` 中介層（含 `_has_parent_traversal()` 防禦深度檢查）
  - `src/agent/scheduler_handler.py`（+596/-29）：補齊 `sync_earnings()` 與 `_notify_local()` 全生命週期 Trace
- **新增檔案**：
  - `docs/specs/workflow-trace-dashboard.md`、`docs/contracts/workflow-trace-dashboard.md`、`docs/decisions/0015-local-readonly-workflow-trace-dashboard.md`
  - `src/agent/dashboard/{__init__.py,service.py,router.py}`
  - `src/agent/dashboard/static/{index.html,styles.css,workflows.js,app.js}`
  - `tests/test_earnings_reminder_trace.py`、`tests/test_dashboard_api.py`
- **嚴格不變動清單核對（全數 0 diff）**：
  - `infra/template.yaml`：✅ 零變動
  - `Dockerfile`：✅ 零變動
  - `pyproject.toml`：✅ 零變動
  - `src/agent/db/backend.py`：✅ 零變動
  - `src/agent/webhook_handler.py`：✅ 零變動
  - `src/agent/processor_handler.py`：✅ 零變動
  - `docs/CHANGELOG.md`：✅ 零變動
- **既有測試檔修改審查**：
  - 所有既有測試檔（含 `tests/test_scheduler.py`、`tests/test_dockerfile_deps.py`、`tests/test_template_schedule.py`、`tests/test_local_integration.py` 等）皆 **0 行變動**，無任何弱化或跳過。
- **既有契約相容性核對**：
  - `src/agent/scheduler_handler.py:385-393`：`_company_summary()` 維持 `run_agent(COMPANY_PROMPT_TEMPLATE.format(...), [])` 2 參數呼叫簽名不變。
  - `src/agent/scheduler_handler.py:298`：`sync_earnings()` 回傳 `failed`（僅含抓取失敗標的，不含 `cleanup_failed`），回傳契約完全不變。
  - `src/agent/scheduler_handler.py:514-785`：`_notify_local()` 維持既有 `NON_CACHEABLE_FALLBACK_MESSAGES` 不快取、單訂閱者推播失敗隔離、`_stale_banner` 警語與 DB 關鍵例外重拋行為。

---

## 3. Contract 逐條 Checklist（含程式碼證據）

| 交付項 / AC | 狀態 | 程式碼與實測證據 |
|---|---|---|
| **P1-A / AC-1**：`sync_earnings()` 4 種 outcome 與工具步驟 | ✅ Pass | `src/agent/scheduler_handler.py:63, 66-121, 124-298`：定義 `EARNINGS_REMINDER_TRACE_CHAT_ID = "__earnings_reminder__"`、`_save_earnings_trace()`；完整記錄 `load_watchlist_symbols`、`fetch_earnings_calendar`、`cleanup_stale_earnings`，覆蓋 `sync_completed`、`sync_empty`、`sync_partial_error`、`sync_error`（先存 Trace 再 `raise`）。 |
| **P1-A / AC-2**：`_notify_local()` 5 種 outcome 與 `_company_summary()` | ✅ Pass | `src/agent/scheduler_handler.py:309-426, 429-481, 484-785`：完整記錄 `query_watchlist_earnings`（含 `stale`）、`check_unnotified`、`fetch_company_news`（僅 cache miss 時出現）、`generate_company_summaries`、`push_earnings_notifications`；覆蓋 `notify_no_earnings`、`notify_already_notified`、`notify_completed`、`notify_partial_error`、`notify_error`（先存 Trace 再 `raise`）；`trace_ts` 於寫入前取得（L507, L536, L612, L641, L689, L736, L773）；`run_agent(prompt, [])` 簽名未改（L385-393）。 |
| **P1-A / AC-3**：失敗隔離、Token 遮罩、體積上限與 CLI 相容 | ✅ Pass | `src/agent/scheduler_handler.py:114-121`（`try/except` 包覆 `save_trace` 記 warning）；全數 `error` / `summary_preview` / `reply` 經 `_sanitize_error()` / `_truncate_error()`（300 字）與 `_truncate_text()`（200 / 4000 字）；實測單筆最大 JSON 為 **1,923 bytes**（< 400KB 上限 0.5%）；`python -m agent.trace list/show --chat-id __earnings_reminder__` 實測通過。 |
| **P1-B / AC-4**：唯讀 `service.py`、`router.py` 與雙後端對稱 | ✅ Pass | `src/agent/dashboard/service.py:1-377`（零 `fastapi`/`starlette` import，AST 測試驗證）；實作 `classify_trace_task`（L93-100）、`parse_since_to_utc_iso`（L103-135，台北 `YYYY-MM-DD` 轉 `00:00:00+08:00` → UTC）、`get_meta`（L138-159）、`query_traces`（L199-294，`limit` 1..100、`MAX_SCAN_FETCH=200`、衝突 `(task, chat_id)` 0 DB 查詢）、`get_trace_detail`（L335-377，對齊 CLI timeline 與 `legacy_no_reply`）。`src/agent/dashboard/router.py:1-109` 實作全部路由與 `422`/`404`/`503` 遮罩。SQLite 與 moto DynamoDB 雙後端測試全過。 |
| **P1-B / AC-5**：`DASHBOARD_READ_ONLY=1` 與靜態白名單 | ✅ Pass | `src/agent/local_server.py:33-61`：啟用後僅放行白名單 `GET`/`HEAD`（`/`, `/workflows`, `/workflows/assets/*`, `/api/meta`, `/api/traces`, `/api/traces/*`, `/health`），其餘（`/webhook`, `/market-summary`, `/earnings`, `/news`, `/watchlist/*` 等）皆回 `403`；`src/agent/dashboard/router.py:25-29, 48-58` 採嚴格白名單 `{"styles.css", "workflows.js", "app.js"}`，traversal 與未知檔一律 `404`。 |
| **P1-C / AC-6**：零建置前端、藍圖高亮、離線降級與防 XSS | ✅ Pass | `src/agent/dashboard/static/{index.html,styles.css,workflows.js,app.js}`：0 外部 CDN URL、0 `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`eval`/`setInterval`；全數透過 `el()`/`svgEl()`（`createElement`/`createElementNS`/`textContent`）建構 DOM；`init()` 先繪製三大藍圖再呼叫 `bootstrapApi()`，離線或 `file://` 自動顯示非阻斷提示橫幅；`evaluateTracePath` 經 16 組單元 + 12 組獨立擴充測試 100% 通過。 |
| **P1-D / AC-7**：Makefile 指令與零回歸 | ✅ Pass | `Makefile:6, 23-30` 新增 `dashboard` 與 `dashboard-prod`（均綁定 `127.0.0.1:$(PORT)`，`dashboard-prod` 強制 `STORAGE_BACKEND=dynamodb DASHBOARD_READ_ONLY=1 AWS_REGION=$(REGION)`）；所有禁止異動檔案 0 diff；完整單元與整合測試全綠。 |
| **P2（選配）**：快捷鍵、複製 CLI、`docs/runbook.md` | ✅ Pass | `src/agent/dashboard/static/app.js:1303-1325`（`Esc` / `ArrowLeft` / `ArrowRight`）、`app.js:813-836`（複製 CLI 指令按鈕）、`docs/runbook.md:49-61`。 |

---

## 4. 程式碼事實稽核（Zero Hallucination Check）

逐一將 `src/agent/dashboard/static/workflows.js` 的 23 個節點描述與實際原始碼及 `infra/template.yaml` 交叉核對：

| 任務 | 核對項目 | 核對結果 | 實際原始碼依據 |
|---|---|---|---|
| **每日新聞摘要** (`market_summary`, 8 節點) | 12 檔 `TECH_SYMBOLS`、`MAX_STORE_PER_SYMBOL=10`、4 重過濾（junk/irrel/nodate/stale）、`MAX_STORE_AI=15`、`_AI_PATTERN`、08:00/10:00 `Asia/Taipei` 排程、`_ny_today()` 與 `_is_trading_day()`（半日市照常、失敗 fail-open）、`MAX_NEWS_PER_SYMBOL=2`/`MAX_AI_NEWS=8`、`(summary_date, days_back, news_ids_hash)` 快取、ETF `SPY/QQQ/DIA/IWM`、`openai/gpt-oss-120b` (`temp=0.5`)、TTL 14d/2d/30d、表名與全部 14 種 outcome | ✅ 100% 吻合 | `src/agent/market_summary.py:45-62, 72-129, 240-440, 488-524, 626-824, 860-989`、`infra/template.yaml:185-209, 446-466` |
| **Agent 問答** (`agent`, 7 節點) | Webhook Secret / `processed-updates` TTL 1h / 限流 3/分、15/日（2m/26h TTL，fail-open）/ SQS + DLQ 3 次重試 14 天保留（10s/300s Lambda timeout）；Processor 8 個斜線指令、`/correct` 存 `corrections` TTL 90d、10 分鐘 Replay、`build_messages` 10 則/6000 字；Watchlist 空清單封鎖 Fast-Path（90 天窗）；BM25 Playbook `top_k=2, MIN_SCORE=3.5` + `EXCEPTION_MIN_SCORE=3.5`；Groq `temp=0.7, MAX_TOOL_LOOPS=10, MAX_TOOL_USE_FAILED_RETRIES=3`；5 大工具與已知工具失敗短路；`TRACE_MAX_REPLY_CHARS=4000` | ✅ 100% 吻合 | `src/agent/webhook_handler.py:1-89`、`src/agent/db/rate_limit.py:19-22`、`src/agent/processor_handler.py:29-185`、`src/agent/db/conversations.py:11-12`、`src/agent/fast_path.py:22`、`src/agent/agent.py:27-97, 338-567`、`infra/template.yaml:285-410` |
| **財報提醒** (`earnings_reminder`, 8 節點) | 08:00 `SyncSchedule` `sync_earnings()` 未來 30 天（`SYNC_DAYS=30`）、`earnings-calendar` TTL 45d、改期清理不進 `failed` 回傳；10:00 `NotifySchedule` `_notify_local(taipei_today)`、GSI `earning-date-index`、`_is_stale` > 24h、`earnings-notifications` `{symbol}#{earning_date}`、`get_stock_news(days_back=7)` 最多 3 則/摘要限 150 字、`company-summaries` TTL 30d、`run_agent(COMPANY_PROMPT_TEMPLATE, [])`、`NON_CACHEABLE_FALLBACK_MESSAGES` 不快取、單訂閱者失敗隔離與全部 9 種 outcome | ✅ 100% 吻合 | `src/agent/scheduler_handler.py:61-63, 124-785`、`infra/template.yaml:120-183, 446-466` |
| **`evaluateTracePath()` 映射引擎** | 核對所有三類任務圖形拓撲（無孤立節點、所有邊指向合法節點）以及 `market_summary`（sync/gen/push 全出口含 `no_news`）、`agent`（含 `__none__`、`fast_path`、`off_topic`、`tool_error`、`groq_error`、`tool_use_failed_exhausted`、`loop_exceeded`）、`earnings_reminder`（含全快取命中 `early_stop` 與 `notify_error` 中途失敗） | ✅ 100% 吻合 | `src/agent/dashboard/static/workflows.js:615-839` + 獨立 Node.js 12 組額外邊界測試全部通過 |

---

## 5. 資安、隱私與容量邊界稽核

1. **前端 XSS 與離線純淨度**：
   - 靜態掃描 `src/agent/dashboard/static/{index.html,styles.css,workflows.js,app.js}`：**0 筆**外部 `http(s)://` URL（僅允許 W3C SVG namespace `http://www.w3.org/2000/svg`）、**0 筆** `innerHTML` / `outerHTML` / `insertAdjacentHTML` / `document.write` / `eval` / `Function` / `setInterval`。
   - 所有動態欄位（`user_message`、`reply`、`tools[].error`、`tools[].summary_preview`、`tools[].evidence_preview`、`chat_id`、`outcome`）一律透過 `document.createElement` + `textContent` / `createTextNode` 渲染，不受 Stored XSS 影響。
2. **Path Traversal 防護**：
   - `router.py:25-29, 48-58` 採固定字典白名單 `ALLOWED_ASSETS`，實測 `../../config.py`、`%2e%2e/router.py`、`index.html`、`sub/app.js` 皆回傳 `404`。
3. **唯讀護欄（`DASHBOARD_READ_ONLY=1`）**：
   - `local_server.py:33-61` 實測攔截 `POST /webhook`、`GET /market-summary`、`GET /earnings`、`GET /news`、`GET /watchlist/*`、`POST/DELETE /api/traces` 等全部非白名單端點並回傳 `403`，同時不影響 `/`、`/workflows`、`/workflows/assets/*`、`/api/meta`、`/api/traces*`、`/health`。
4. **Secret 遮罩與 DynamoDB 容量／查詢邊界**：
   - 實測包含 Finnhub `token=FINNHUB_EVAL_SECRET_999` 與 Telegram `bot998877:TELEGRAM_EVAL_SECRET_ABC` 的例外訊息，在落地 Trace JSON 及 CLI 輸出中均完全遮罩為 `token=***` / `api.telegram.org/bot***/sendMessage`，**0 secret 外洩**。
   - 實測單筆財報提醒 Trace 最大 JSON 體積為 **1,923 bytes**（遠低於 DynamoDB 400KB 上限）。
   - `service.py` 確認零 `fastapi`/`starlette` import、零 DynamoDB `scan()` 呼叫、`limit` 硬上限 100、`MAX_SCAN_FETCH = 200`、點選單筆詳情前端主動傳遞 `chat_id` 走主表 PK Query。

---

## 6. 獨立重跑測試結果

所有測試皆由 Evaluator 在 `/Users/yehhungwei/stock-agent/.worktrees/workflow-trace-dashboard` 使用 `/Users/yehhungwei/stock-agent/.venv/bin/pytest`（`PYTHONPATH=<WT>/src`、`-o cache_dir=/tmp/pytest_cache`）獨立重跑：

| 測試項目 | 指令摘要 | 結果 |
|---|---|---|
| **JS 語法檢查** | `node --check workflows.js && node --check app.js` | ✅ `JS syntax OK` |
| **單元測試（預設時區）** | `pytest tests/ --ignore=tests/test_local_integration.py -v` | ✅ **646 passed in 13.76s** |
| **單元測試（`TZ=UTC`）** | `TZ=UTC pytest tests/ --ignore=tests/test_local_integration.py -v` | ✅ **646 passed in 13.91s** |
| **本地整合測試（預設 Sandbox）** | `pytest tests/test_local_integration.py -v` | ⚠️ 14 passed / 14 failed（因沙箱禁止 loopback TCP `httpx.ConnectError: [Errno 1] Operation not permitted`） |
| **本地整合測試（`BypassSandbox: true`）** | `pytest tests/test_local_integration.py -v` | ✅ **28 passed in 9.23s**（含全部 in-process Finnhub HTTP stub 測試） |
| **獨立擴充 JS 邏輯與靜態資安掃描** | Node.js 12 組額外 `evaluateTracePath` + 圖拓撲驗證；Python AST/Regex 靜態安全掃描 | ✅ `EVAL_WORKFLOWS_OK`（12/12 + graph integrity）；`STATIC_AUDIT_FINDINGS: []` |

---

## 7. 獨立端對端 API / CLI Smoke 實測

使用臨時 SQLite `/tmp/eval_dashboard_smoke.sqlite3`（測試後已確認刪除）：

1. 實際執行 `scheduler_handler.sync_earnings()`（模擬 `NVDA` 報錯含 `token=FINNHUB_EVAL_SECRET_999`）與 `scheduler_handler._notify_local(today)`（模擬訂閱者 `1002` 推播報錯含 `bot998877:TELEGRAM_EVAL_SECRET_ABC`）：
   - 落地 2 筆 `chat_id="__earnings_reminder__"` Trace（`sync_partial_error`、`notify_partial_error`），0 secret 外洩，單筆最大 JSON 體積 **1,923 bytes**。
2. 寫入 `__market_summary__`（`completed`）與 2 筆 `agent` Trace（一筆位於台北時間 `2026-12-25 00:30:00+08:00` 並夾帶 `<script>alert(1)</script><img src=x onerror=alert(1)>` XSS payload；另一筆位於前一日 `23:59:00+08:00`）。
3. 透過 FastAPI `TestClient` 驗證：
   - `GET /` → `307 /workflows`；`GET /workflows` → `200 text/html`；`styles.css`/`workflows.js`/`app.js` → `200`；`../../config.py` / `%2e%2e/router.py` / `index.html` → `404`。
   - `GET /api/meta` → `backend="local"`, `read_only=True`, `read_only_enforced=False`。
   - `GET /api/traces` → `count=5`；`since=2026-12-25` 正確納入 `00:30+08:00` 並排除前日 `23:59+08:00`；衝突參數 `(task=market_summary, chat_id=556677)` 回傳 `count=0, fetched=0`。
   - `GET /api/traces/smoke-ag-xss?chat_id=556677` → `200`，回傳完整 `ts_taipei="2026-12-25 00:30:00+08:00"`、`timeline` 與未損毀之原始文字。
   - 開啟 `DASHBOARD_READ_ONLY=1`：`GET /api/meta`（`read_only_enforced=True`）、`/api/traces`、`/workflows`、`/health` 皆 `200`；`POST /webhook`、`GET /market-summary`、`GET /earnings`、`GET /news`、`GET /watchlist/1001`、`GET /watchlist/1001/earnings` 皆回 `403`。
4. 執行 `python -m agent.trace list --chat-id __earnings_reminder__` 與 `python -m agent.trace show <latest_id> --chat-id __earnings_reminder__`：兩者皆 `exit 0` 並正確輸出收據且無 secret 外洩。

---

## 8. 分級問題與改善建議（Findings）

### 🔴 Critical（0 項）
無。

### 🟡 Warning（0 項）
無。

### 🟢 Suggestion（1 項，不阻擋交付；Round 1 之 S1/S2/S3 已於 Round 2 全數修復）
1. **既有 `logger.exception` 備註（非本次引入）**：`scheduler_handler.py:207, 699` 既有錯誤日誌會將未遮罩例外印往 CloudWatch，本次新增的 Trace payload 皆已完整透過 `_sanitize_error()` 脫敏；若未來強化日誌衛生，可另案統一將 `scheduler_handler.py` 例外日誌改經 `_sanitize_error()` 處理。

---

## 9. Round 2 複驗紀錄（2026-12-25）

針對瀏覽器實測發現的 4 項前端顯示／排版修補與 Round 1 提出的 S1/S2/S3 改善建議進行獨立 diff 審查與全量重測：

### 變更核對
- **前端格式化與排版修補**（`service.py:165-193`、`workflows.js:846-935`、`app.js:760-1120`、`styles.css:835-1231`、`index.html:148-159`）：
  - `formatToolArgs()`、`formatPlaybookHit()`、`normalizeUsage()`（前後端對齊支援 `prompt_tokens`/`prompt`/`input_tokens`、`completion_tokens`/`completion`/`output_tokens`、`total_tokens`/`total`）、`formatCompactTaipeiTs()` 與表格／tool signature 換行排版皆純資料處理並經 `textContent` 渲染，零 `innerHTML`、零外部 CDN、無 XSS 風險。
- **S1 已解決**（`workflows.js:750-762`）：`sync_earnings()` 全數標的抓取失敗（`cleaned=0/0` 或 `"attempted": 0` 且 `result_size=0`）時，`er_cleanup_stale` 改標為 `skipped`；已新增 Node.js 案例 #17 驗證。
- **S2 已解決**（`workflows.js:914-916`、`app.js:843-876`）：新增 POSIX `shellQuote()` 跳脫 `trace_id`/`chat_id`，並為 `navigator.clipboard.writeText()` 補齊 `.catch()` 錯誤回饋與不支援剪貼簿 API 的降級提示。
- **S3 已解決**（`local_server.py:43-58`）：新增 `_has_parent_traversal()`（經 `unquote` 與反斜線正規化檢測 `".."` 路徑段），啟用 `DASHBOARD_READ_ONLY=1` 時在進入路由前即以 `403` 攔截；已新增單元測試 `test_read_only_guard_rejects_parent_traversal_defense_in_depth` 驗證。
- **Non-goal 邊界**：`infra/template.yaml`、`Dockerfile`、`pyproject.toml`、`src/agent/db/backend.py`、`src/agent/webhook_handler.py`、`src/agent/processor_handler.py`、`docs/CHANGELOG.md` 及所有既有測試檔仍為 **0 diff**。

### Round 2 獨立重跑數據
| 測試項目 | 結果 |
|---|---|
| `node --check workflows.js && node --check app.js` + 靜態資安掃描 | ✅ `JS_SYNTAX_AND_STATIC_SECURITY_OK findings=0` |
| 單元測試（預設時區，`pytest tests/ --ignore=tests/test_local_integration.py -v`） | ✅ **648 passed in 14.38s** |
| 單元測試（`TZ=UTC`） | ✅ **648 passed in 14.38s** |
| 本地整合測試（`tests/test_local_integration.py -v`，`BypassSandbox: true`） | ✅ **28 passed in 9.31s** |
| **總計** | ✅ **676/676 passed（0 failed, 0 skipped）** |
