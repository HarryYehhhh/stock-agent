# QA Report: trace-receipt-show

- **需求來源**：補齊 Request Trace 收據資料（`reply` 全文截斷、每輪 LLM 耗時/動作/重試錯誤、工具證據與摘要預覽、每日市場摘要 3 條出口路徑 trace）、擴充 SQLite/DynamoDB `reply` 儲存與 `get_trace()` 查詢（含舊版自動遷移與向後相容），以及新增 `python -m agent.trace show` Harbor Receipt 時間線檢視指令
- **Date**: 2026-12-24
- **Worktree / Branch / Base SHA**: `/Users/yehhungwei/stock-agent-worktrees/trace-receipt-show` / `feature/trace-receipt-show` / `af1b209`
- **Verdict**: ✅ Pass（Round 3 追補驗收通過：單元測試 600/600 + 本地整合測試 28/28，總計 628/628 全數通過；獨立 CLI Smoke / 舊 DB 遷移 / 資安與 Non-goal 稽核皆通過；零 Product Defect / Test Defect / Critical）
- **問題分類**: `Pass`（無阻擋問題）

---

## 需求 Checklist

| 模組 | 驗收項目 | 狀態 | 檢核證據 |
|---|---|---|---|
| 1. `src/agent/agent.py` | 純可觀測性：無任何 trace 欄位回灌至 Groq `messages`；`save_trace()` 例外由 `try/except` 捕獲並 `log.warning`，不影響回傳值 | ✅ | `src/agent/agent.py:321-355`；`test_zero_invasion_messages_and_reply_unaffected_by_trace` 與 `test_non_news_tools_record_compact_summary_preview` 驗證 Groq `messages` 不含 trace 欄位 |
| 1. `src/agent/agent.py` | `TRACE_MAX_REPLY_CHARS = 4000`，超長 `reply` 乾淨截斷（`len <= 4000` 且以 `"..."` 結尾），`reply_char_count` 保留原長 | ✅ | `src/agent/agent.py:34, 139-142, 346-347`；單元測試與獨立 Smoke 實測 4110 字回覆截斷至 4000 字且 `reply_char_count == 4110` |
| 1. `src/agent/agent.py` | `usage_by_iteration` 每輪記錄 `iteration`、`duration_ms`、`prompt`、`completion`、`action`（`tool_calls` / `final_reply`），`response.usage` 缺失時仍補記 `0/0` | ✅ | `src/agent/agent.py:420, 481-493`；`test_usage_by_iteration_records_entry_when_usage_is_missing` 通過 |
| 1. `src/agent/agent.py` | `tool_use_failed` 重試與 `APIStatusError`（`groq_error`）皆記錄 `iteration`、`duration_ms`、`prompt: 0`、`completion: 0`、`action="error"`、`event`、`status_code` 及遮罩並截斷之 `error` | ✅ | `src/agent/agent.py:428-442, 460-471`；單元測試與獨立 Smoke 驗證 `token=***` 遮罩與 `<= 300` 字截斷 |
| 1. `src/agent/agent.py` | `_summarize_tool_trace_extras()` 保留 `published_dates`、`date_range`、`error`；新聞清單記錄 `evidence_preview`（上限 5 筆、台北日期 fallback 原值、`source`、`headline <= 120` 並遮罩）；非新聞成功工具記錄遮罩後 `summary_preview`（`<= 200` 字） | ✅ | `src/agent/agent.py:191-278`；覆蓋 `get_quote`、`get_earnings_calendar`、`search_knowledge_base`、`get_market_summary`、空清單與新聞清單；實測複雜多輪 trace JSON 僅 `14,581 bytes`（遠低於 DynamoDB 400KB 上限） |
| 2. `src/agent/market_summary.py` | `generate_market_summary()` 3 條出口路徑（`completed`、`cache_hit`、`no_news`）皆以 `try/except` + `log.warning` 寫入 `chat_id="__market_summary__"` trace，含 `select_news`（`date_range`、`evidence_preview` 上限 20 筆、`headline <= 100`）、`reply`、`usage`、`total_ms`、`outcome` | ✅ | `src/agent/market_summary.py:367-468, 514-552`；3 條出口與 `save_trace` 失敗降級皆通過單元測試與獨立 CLI Smoke 驗證 |
| 2. `src/agent/market_summary.py` | 既有回傳 dict 結構與傳送給 Groq 的 `messages` / `user_content` 完全不變 | ✅ | 逐行比對 `git diff af1b209 -- src/agent/market_summary.py` 確認零改動；既有 byte-for-byte baseline 與全部 `test_market_summary.py` 測試全綠 |
| 3. `src/agent/db/backend.py` | `LocalSQLiteBackend` schema 增列 `reply TEXT`，並於啟動時以 `PRAGMA table_info(traces)` 自動執行 `ALTER TABLE traces ADD COLUMN reply TEXT` 遷移舊 DB | ✅ | `src/agent/db/backend.py:383, 390-394`；`test_local_sqlite_migrates_legacy_traces_table_missing_reply` 與獨立舊 DB CLI Smoke 皆驗證通過 |
| 3. `src/agent/db/backend.py` | `DynamoDBBackend.save_trace()` 安全寫入 `reply`（非 `None` 才寫）；`_item_to_trace()` 使用 `item.get("reply")` 確保舊 item 不會 `KeyError` | ✅ | `src/agent/db/backend.py:1652-1653, 1673`；`test_dynamodb_reads_legacy_trace_item_without_reply` 通過 |
| 3. `src/agent/db/backend.py` | `StorageBackend` Protocol 與雙後端實作 `get_trace(trace_id, chat_id=None)`；DynamoDB 不新增 GSI，依 `chat_id` 查主表或查 `trace-time-index`（`bucket="trace"`, `ScanIndexForward=False`），支援 `LastEvaluatedKey` 分頁且上限 `MAX_GET_TRACE_PAGES=10` | ✅ | `src/agent/db/backend.py:43, 158-160, 987-998, 1703-1734`；確認 `infra/template.yaml` 之 `trace-time-index` 為 `ProjectionType: ALL` 且 `SchedulerFunction`/`ProcessorFunction` 皆已有 `TracesTable` CRUD 權限；分頁與上限測試全過 |
| 4. `src/agent/trace/__main__.py` | `list` 顯示 `trace_id` 與截斷（24 字、單行化）之 `user_message` 預覽 | ✅ | `src/agent/trace/__main__.py:26-33, 53-65`；多行訊息單行化與 `...` 截斷驗證通過 |
| 4. `src/agent/trace/__main__.py` | `show` 支援 `<trace_id>` 與 `--latest`（互斥，皆給或皆不給回傳 exit code 2 並輸出 stderr）、`--chat-id`、`--json`；查無紀錄回傳 exit code 1 並輸出 stderr | ✅ | `src/agent/trace/__main__.py:190-214, 228-233`；所有正常與錯誤 exit code 皆於單元測試及 subprocess Smoke 實測通過 |
| 4. `src/agent/trace/__main__.py` | 預設 Receipt 格式完整呈現 Header（trace_id、台北/UTC 時間、chat_id、outcome、model、total_ms、tokens）、User、Route、Timeline（依 iteration `1..N` 排序、LLM 耗時/tokens/action/錯誤、`iterations=0` 如 `market_summary` 顯示 `#1 (no LLM call)` 與工具縮排明細）、Reply（無 `reply` 時降級提示） | ✅ | `src/agent/trace/__main__.py:69-178`；涵蓋多輪代理、重試錯誤、`market_summary`（`completed`/`cache_hit`/`no_news`）與舊版無 `reply` / 無 `duration_ms` trace |
| 5. Non-goals 與回歸稽核 | `infra/template.yaml` 與 `docs/CHANGELOG.md` 零變更；既有測試無弱化；無 Secret 洩漏 | ✅ | `git diff af1b209 -- infra/template.yaml docs/CHANGELOG.md` 輸出為 0 行；`tests/test_trace_instrumentation.py` 修改為強化斷言（詳見下方核對） |

---

## 既有測試檔修改審查

| 測試檔案 | 修改內容摘要 | 評估 |
|---|---|---|
| `tests/test_trace_instrumentation.py` | 1) `test_completed_outcome_with_tool_call_saves_full_trace` 原僅比對 `usage_by_iteration` 之 `prompt`/`completion`，改為逐欄斷言 `iteration`、`duration_ms >= 0`、`prompt`、`completion`、`action` 及 `reply`；2) 新增 6 項新測試覆蓋截斷、無 usage、`tool_use_failed`、`APIStatusError`、`evidence_preview` 與 `summary_preview` | ✅ 強化斷言，絕無測試弱化 |
| `tests/test_trace_backend.py` | `_sample_trace` 預設補上 `reply` 並於 round-trip 驗證 `reply`；新增 5 項測試（SQLite/DDB `get_trace`、DDB 分頁與上限、SQLite 舊表自動遷移、DDB 舊 item 相容） | ✅ 合理擴充並補強相容性覆蓋 |
| `tests/test_trace_cli.py` | `test_list_prints_table_for_saved_traces` 補驗 `trace_id` 與 `user_message` 輸出；新增 6 項測試覆蓋多行截斷與 `show` 全部功能與錯誤退出碼 | ✅ 合理擴充 |
| `tests/test_market_summary.py` | 僅於檔尾新增 3 項 trace 測試（`completed`/`cache_hit`、`no_news`、`save_trace` 失敗降級），既有測試 0 修改 | ✅ 純新增，零改動既有斷言 |

---

## Test Results（獨立重跑結果）

### 1. 單元測試（預設時區）
```bash
cd /Users/yehhungwei/stock-agent-worktrees/trace-receipt-show && \
PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/ --ignore=tests/test_local_integration.py -o cache_dir=/tmp/pytest_cache -v
```
- **結果**：**`598 passed in 16.00s`**（0 failed, 0 skipped；相較 `af1b209` 既有 578 項單元測試新增 20 項全過）

### 2. 單元測試（`TZ=UTC` 模擬 Lambda / CI 時區）
```bash
cd /Users/yehhungwei/stock-agent-worktrees/trace-receipt-show && \
TZ=UTC PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/ --ignore=tests/test_local_integration.py -o cache_dir=/tmp/pytest_cache -q
```
- **結果**：**`598 passed in 15.29s`**（0 failed, 0 skipped；時區行為具確定性）

### 3. 本地整合測試（`tests/test_local_integration.py`）
```bash
cd /Users/yehhungwei/stock-agent-worktrees/trace-receipt-show && \
PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/test_local_integration.py -o cache_dir=/tmp/pytest_cache -v
```
- **結果**：**`28 passed in 9.32s`**（0 failed, 0 skipped；含 `ThreadingHTTPServer` Finnhub stub 邊界測試）
- **全套合計**：**`626 / 626 passed`**（0 failed, 0 skipped）

---

## 獨立重測（CLI Smoke / 遷移 / 邊界實測）

使用臨時 SQLite 資料庫 `/tmp/eval_trace_smoke.sqlite3`（測試完成後已刪除），直接以 subprocess 執行 `python -m agent.trace` 驗證端對端行為：

1. **舊版 SQLite Schema 自動遷移與降級顯示**：
   - 手動建置不含 `reply` 欄位之舊版 `traces` 資料表並寫入 `legacy-001`（`usage_by_iteration` 不含 `duration_ms`/`action`、`tools` 不含 `evidence_preview`）。
   - 執行 `python -m agent.trace show legacy-001`：exit code `0`，自動 `ALTER TABLE traces ADD COLUMN reply TEXT` 成功，正確轉換 `2026-07-01 10:00:00+08:00`，LLM 耗時降級顯示 `?ms`，`[Reply]` 顯示 `（舊版 trace 未記錄回覆全文，reply_char_count=66）`。
2. **多輪 `run_agent()` + `tool_use_failed` + `APIStatusError(429)` + 超長回覆**：
   - 觸發 3 輪互動（`#1` 並行呼叫 `get_stock_news` 6 筆與 `get_quote` → `#2` `tool_use_failed` 400 含 `token=SECRET_SMOKE_123` → `#3` 回傳 4110 字回覆）及一筆 429 `groq_error`（含 `token=SECRET_SMOKE_456`）。
   - 驗證 `show --latest --chat-id smoke-chat --json`：`reply` 長度剛好 4000 且以 `"..."` 結尾、`reply_char_count == 4110`、`evidence_preview` 截斷至 5 筆且標題 `<= 120`、`published_at` 轉為台灣日期 `2026-12-24`、`summary_preview` 為 `AAPL price=235.5 (+1.85%)`、所有敏感 token 皆遮罩為 `token=***`、整筆 JSON 僅 `14,581 bytes`（遠低於 DynamoDB 400KB 上限）。
   - 驗證 `show <trace_id>` 正確依 `#1 LLM` → 工具明細 → `#2 LLM ERROR (tool_use_failed status=400)` → `#3 LLM` 順序輸出。
3. **每日市場摘要 3 條出口路徑（`__market_summary__`）**：
   - 實測 `no_news`、`completed`（22 筆新聞，截斷至 20 筆 `evidence_preview`）、`cache_hit`（`iterations=0`）皆成功寫入 trace。
   - `show --latest --chat-id __market_summary__` 正確顯示 `Outcome: cache_hit`、`#1 (no LLM call)`、`-> select_news({"days_back": 1})` 與完整摘要回覆。
4. **CLI `list` 與錯誤退出碼**：
   - `list` 欄位包含 `trace_id` 與單行化截斷之 `user_message` 預覽。
   - `show does-not-exist-999` → exit code `1` + stderr；`show`（無參數）→ exit code `2` + stderr；`show <id> --latest`（互斥）→ exit code `2` + stderr。

---

## Findings

### 🔴 Critical（Must Fix）
無。

### 🟡 Warnings（Should Fix / 上線注意）
1. **DynamoDB `get_trace()` 無 `--chat-id` 時之掃描視窗上限（設計權衡，非 Bug）**：
   - 遵循不新增 GSI 的 Non-goal，`DynamoDBBackend.get_trace(trace_id)`（`src/agent/db/backend.py:1703-1734`）在未提供 `chat_id` 時透過 `trace-time-index` 分頁查詢最多 `MAX_GET_TRACE_PAGES = 10` 頁（`Limit=100`，最多檢視最近 1,000 筆 trace）。
   - 若未來線上 30 天 TTL 內總請求數超過 1,000 筆，查詢較舊的 `trace_id` 時可能因達分頁上限而回傳 `Trace not found`；操作人員搭配 `--chat-id <id>` 即可將視窗縮限至該單一使用者的最近 1,000 筆。屬合理的零成本架構取捨，建議於 runbook/使用說明補充即可。

### 🟢 Suggestions
1. **Secret 遮罩一致性與防禦深度**：
   - `src/agent/market_summary.py:383` 組裝 `evidence_preview[].headline` 時尚未比照 `src/agent/agent.py:265` 套用 `_sanitize_error()`；雖然 Finnhub 公開新聞標題風險極低，後續可統一呼叫以保持一致。
   - `src/agent/agent.py:39` 之 `_TOKEN_RE` 目前僅遮罩 `token=[^&\s]+`（Finnhub 認證格式）；後續可視需要擴充涵蓋 `Bearer\s+\S+`、`api_key=[^&\s]+` 以增強防禦深度。
2. **Harbor Receipt 呈現細節（可選優化）**：
   - `market_summary` 的 `completed` 路徑中 `select_news` 採 `iteration=1`，因此在 Receipt 中排在 `#1 LLM` 下方（實際執行順序為先 `select_news` 再呼叫 Groq）；目前分組清晰可讀，若未來想完全呈現執行先後可考慮將前置檢索獨立標註。
   - 當 `reply` 被截斷（`len(reply) < reply_char_count`）時，可在 `[Reply]` 標題旁附註 `（已截斷：4000 / 原長 N 字）`，排障時更能一眼辨識。
3. **`_build_summary_preview()` 邊界微調**：
   - `src/agent/agent.py:211` 的 `isinstance(pct, (int, float))` 在 Python 中會將 `bool` 視為 `int`；未來可加上 `and not isinstance(pct, bool)`，並在財報 list 迴圈（`src/agent/agent.py:202`）中防禦非 dict 元素。

### ✅ What looks good
- **零侵入純可觀測設計**：所有新增欄位皆與業務邏輯及 Groq `messages` 完全解耦，且 `save_trace()` 失敗時皆降級記 warning 而不影響主流程。
- **向後相容與零 IaC 變動**：SQLite 自動偵測並遷移 `reply` 欄位、DynamoDB 妥善處理舊 item 缺失欄位、CLI 對舊 trace（缺 `reply` / `duration_ms` / `action` / `evidence_preview`）優雅降級，且零 `infra/template.yaml` 異動即複用既有 `trace-time-index`（`ProjectionType: ALL`）與 `SchedulerFunction` IAM 權限。
- **測試覆蓋全面且精準**：新增 20 項高品質測試涵蓋雙後端一致性、DynamoDB `FilterExpression` 空頁分頁邏輯、舊表自動遷移、3 條 `market_summary` 出口、錯誤重試/遮罩與 CLI 各種邊界退出碼。

---

## Follow-up Round 2 獨立驗收（`6e9bf08` 之上追加：`llm_ms` 與 `ts (UTC+8)` 對齊）

- **變更範圍**：僅 `src/agent/trace/__main__.py` 與 `tests/test_trace_cli.py`（DB schema、`src/agent/db/backend.py`、`infra/template.yaml` 與 `docs/CHANGELOG.md` 皆 0 變動）。

### 追補需求 Checklist

| 驗收項目 | 狀態 | 檢核證據 |
|---|---|---|
| `list` 首欄顯示對齊之台灣時間 `ts (UTC+8)`（`YYYY-MM-DD HH:MM:SS`，移除微秒避免錯位），空值轉 `"-"`、無法解析截斷至 19 字；`--json` 維持原 UTC `ts` 不變 | ✅ | `src/agent/trace/__main__.py:48-57, 81, 91`；單元測試與 `TZ=UTC` subprocess Smoke 實測 `2026-12-23T19:36:39.079196+00:00` → `2026-12-24 03:36:39` 且 `--json` 保留原值 |
| `list` 新增 `llm_ms` 欄、`show` Header 顯示 `Latency : <total_ms>ms (LLM <llm_ms>ms)`（或 `(LLM -)`）；加總 `usage_by_iteration[].duration_ms`（含重試錯誤輪）、`iterations==0` 顯示 `0`、舊版缺 `duration_ms` 或 `iterations>0` 空 usage 顯示 `"-"`、正確排除 `bool` | ✅ | `src/agent/trace/__main__.py:60-73, 83, 89-90, 109-116`；`test_list_formats_taipei_timestamp_aligned_and_displays_llm_ms` 與 `test_total_llm_ms_and_list_ts_edge_cases` 全過，實測 `1355ms (LLM 1080ms)`、`12ms (LLM 0ms)`、`400ms (LLM -)` |

### Round 2 獨立重跑測試結果

- **單元測試（預設時區）**：**`600 passed in 15.68s`**（0 failed, 0 skipped；新增 2 項 CLI 測試全過）
- **單元測試（`TZ=UTC`）**：**`600 passed in 15.54s`**（0 failed, 0 skipped）
- **本地整合測試（`tests/test_local_integration.py`）**：**`28 passed in 9.17s`**（0 failed, 0 skipped）
- **全套合計**：**`628 / 628 passed`**
- **獨立 CLI Smoke（`TZ=UTC` + `/tmp/eval_trace_followup_smoke.sqlite3`，測後已刪）**：驗證 `list` 對齊表頭與 `multi-01`（`1080`/`1355`）、`cache-01`（`0`/`12`）、`legacy-01`（`-`/`400`），`list --json` 保留原 UTC 微秒時間戳，以及 `show` Header 三種 `LLM` 呈現格式全數符合預期。

---

## Follow-up Round 3 獨立驗收（`c292dd1` 之上追加：`started_at` 與 `llm_start (UTC+8)`）

- **變更範圍**：僅 `src/agent/agent.py`、`src/agent/market_summary.py`、`src/agent/trace/__main__.py` 與對應 3 個測試檔（`src/agent/db/backend.py`、DB schema、`infra/template.yaml` 與 `docs/CHANGELOG.md` 皆 0 變動）。

### Round 3 需求 Checklist

| 驗收項目 | 狀態 | 檢核證據 |
|---|---|---|
| `agent.py` 於每輪 Groq 呼叫前擷取 `datetime.now(timezone.utc).isoformat()`，並在正常回傳、`tool_use_failed`、`APIStatusError` 皆寫入 `usage_by_iteration[].started_at`，且不回灌至 Groq `messages` | ✅ | `src/agent/agent.py:421, 436, 466, 492`；`tests/test_trace_instrumentation.py` 驗證三路徑皆含 timezone-aware `started_at` 且 Groq `messages` 不含 `"started_at"` |
| `market_summary.py` 僅於 `completed` 路徑寫入 `usage_by_iteration[0].started_at`，`cache_hit` 與 `no_news` 維持 `usage_by_iteration=[]` | ✅ | `src/agent/market_summary.py:515, 547`；`tests/test_market_summary.py` 與獨立 Smoke 驗證三條出口 |
| `list` 新增 `llm_start (UTC+8)` 欄，採與 `ts (UTC+8)` 相同之 `YYYY-MM-DD HH:MM:SS`（台北時間）對齊格式，無 LLM 執行或舊版 trace 顯示 `"-"`；`--json` 維持原始資料不變 | ✅ | `src/agent/trace/__main__.py:76-82, 90, 101-103`；`test_list_formats_taipei_timestamp_aligned_and_displays_llm_ms`、`test_total_llm_ms_and_list_ts_edge_cases` 與 `TZ=UTC` Smoke 全過 |
| `show` Timeline 於正常與 `LLM ERROR` 條目顯示 `@ YYYY-MM-DD HH:MM:SS`（台北時間），舊版缺 `started_at` trace 優雅降級不印 `@` | ✅ | `src/agent/trace/__main__.py:170-188`；實測 `#1 LLM @ ...`、`#2 LLM ERROR @ ...`、`#3 LLM @ ...` 及舊版 `#1 LLM (?ms \| 50→10 tok)` 無 `@` |

### Round 3 獨立重跑測試結果

- **單元測試（預設時區）**：**`600 passed in 17.82s`**（0 failed, 0 skipped）
- **單元測試（`TZ=UTC`）**：**`600 passed in 17.93s`**（0 failed, 0 skipped）
- **本地整合測試（`tests/test_local_integration.py`）**：**`28 passed in 9.38s`**（0 failed, 0 skipped）
- **全套合計**：**`628 / 628 passed`**
- **獨立 CLI Smoke（`TZ=UTC` + `/tmp/eval_trace_r3_smoke.sqlite3`，測後已刪）**：實測 `run_agent()`（3 輪含 `tool_use_failed` + 429 `groq_error`）、`generate_market_summary()`（`no_news`/`completed`/`cache_hit`）與舊版缺 `started_at` trace；驗證 `list` 兩時間欄對齊（`2026-12-24 04:05:45` 與 `"-"`）、`show` 時間線 `@` 標註與舊版降級皆符合預期。

---

## 結論

- **判定**：**✅ Pass**（Round 3 追補完成：單元測試 600/600、整合測試 28/28、總計 628/628、獨立 CLI Smoke 與舊 DB 遷移全數通過，🔴 0 Critical）
- **是否可合併**：可合併。

---

## 建議 CHANGELOG 條目（供 Chief of Staff 寫入 `docs/CHANGELOG.md`）

```markdown
## 2026-12-24 — trace-receipt-show — evaluator — ✅ Pass
- 連結：docs/qa-reports/trace-receipt-show.md
- 驗證：Unit 600/600 passed（預設 TZ 與 `TZ=UTC` 皆全過，`pytest tests/ --ignore=tests/test_local_integration.py`）；Integration 28/28 passed（`tests/test_local_integration.py` 全綠，合計 628/628 passed）；CLI Smoke pass（`TZ=UTC` 獨立實測舊 SQLite DB 自動遷移 `reply` 欄位、`list` 對齊台灣時間 `ts (UTC+8)` / `llm_start (UTC+8)` 與 `llm_ms`、`show <trace_id>` 含 `Latency (LLM ...)` 與逐輪 `@ YYYY-MM-DD HH:MM:SS`、`show --latest`、`--chat-id __market_summary__`、`--json` 保留原 UTC 時間戳、token 遮罩與錯誤退出碼 1/2）；External Smoke not requested（blocking: false）
- 備註：實作完整 Request Trace 收據與 `python -m agent.trace show`（`agent.py` 補齊 `reply` 截斷至 4000 字、每輪 LLM `started_at`/耗時/動作/錯誤事件、`evidence_preview` 與 `summary_preview`；`market_summary.py` 3 條出口路徑寫入 `__market_summary__` trace 並於 `completed` 記錄 `started_at`；SQLite 自動遷移 `reply` 欄位並於雙後端實作 `get_trace()`，DynamoDB 複用 `trace-time-index` 支援有上限分頁；CLI `list` 顯示對齊之 `ts (UTC+8)`、`llm_start (UTC+8)`、`trace_id`、`llm_ms` 與訊息預覽，新增 `show` Harbor Receipt 時間線含 `LLM` 總耗時、逐輪執行時間點與舊 trace 優雅降級）；`infra/template.yaml` 零變動。循環次數 3（含 Round 2 `llm_ms`/`ts (UTC+8)` 與 Round 3 `started_at`/`llm_start (UTC+8)` 追補驗收）；🔴 0、🟡 1（DynamoDB 無 `--chat-id` 查詢受 10 頁上限權衡）、🟢 3。可合併。
```
