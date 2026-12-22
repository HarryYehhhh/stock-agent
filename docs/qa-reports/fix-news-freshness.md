# QA Report: fix-news-freshness

- **需求來源**：修復將舊新聞誤寫成近期／今日新聞的四層資料時效漏洞（來源與寫入層、Context 組裝層、快取與時區新鮮度邊界、Prompt 時效約束與最小 Debug Trace）
- **Date**: 2026-12-21
- **Worktree / Branch / Base SHA**: `/Users/yehhungwei/stock-agent/.worktrees/fix-news-freshness` / `fix/news-freshness` / `61965d8`
- **Verdict**: ⚠️ Pass with issues（產品與測試實作本身判定 **Pass**，零 Product Defect / Test Defect；惟受限於 **Environment Failure**：Evaluator 沙盒封鎖本機 `127.0.0.1` TCP connect 且 `BypassSandbox` 授權逾時，導致 `tests/test_local_integration.py` 中 14 項 Finnhub HTTP Stub 整合測試待於非沙盒終端補跑確認）
- **問題分類**: `Environment Failure`（產品程式碼與單元測試：`Pass`）

---

## 需求 Checklist

| 層級 | 驗收項目 | 狀態 | 檢核證據 |
|---|---|---|---|
| 1. 來源與寫入層 | `market_summary._published_at(item)` 缺 `datetime`（`None`/`0`/`<=0`/布林/無效字串/`NaN`/`Inf`）回傳 `None`，絕不 fallback `now()`，有效時回傳台灣時間（`Asia/Taipei`, `+08:00`）ISO8601 | ✅ | `src/agent/market_summary.py:81-82` 委派 `src/agent/time_utils.py:30-51`（`parse_epoch_seconds` + `format_taipei_iso`）；單元與獨立邊界測試皆通過 |
| 1. 來源與寫入層 | `refresh_news()` 丟棄無日期新聞並記 `log.info`，且 `_fetch_tech_news()` 在計入 `MAX_STORE_AI` 與寫入 DB 前先過濾早於 `date_from` 的舊聞 | ✅ | `src/agent/market_summary.py:145-158, 184-208` 先驗 `published_at is None`（`log.info`）與 `pub_date < date_from`（`log.info`）後才寫入與 `picked += 1` |
| 1. 來源與寫入層 | `tools/news.py:get_stock_news()` 過濾缺 `datetime` 與超 `[date_from, date_to]`（台灣日期）項目、依 `datetime` 由新到舊排序取前 5 筆、回傳含台灣時間（`+08:00`）`published_at` 並保留 `datetime` | ✅ | `src/agent/tools/news.py:158-183` 逐筆過濾 junk/無效 `datetime`/超區間（`pub_date < date_from or pub_date > date_to`），`valid_items.sort(..., reverse=True)` 後取 `[:5]`，輸出保留 `datetime` 並新增 `published_at` |
| 2. Context 組裝層 | `market_summary._format_news_block()` 每則個股與 AI 新聞附台灣時間 `[YYYY-MM-DD]` 與 `source`（若有），相容 DB 既有 `+00:00` UTC 時間戳與純日期字串 | ✅ | `src/agent/market_summary.py:306-346` 新增 `_format_news_item()` 透過 `to_taipei_date()` 轉換 `+00:00`/`+08:00`/純日期並附 `(source)` |
| 2. Context 組裝層 | `scheduler_handler._fetch_company_news_context()` 每則近 7 天新聞附台灣時間 `[YYYY-MM-DD]`（相容 `published_at` 與 fallback `datetime`） | ✅ | `src/agent/scheduler_handler.py:121-130` 先轉 `it.get("published_at")`，無值時 fallback `it.get("datetime")`，缺日期時不加空括號 |
| 2. Context 組裝層 | `conversations.build_messages()` 保留 `timestamp`，`agent._build_history_messages()` 有 `timestamp` 時附註台灣時間 `[YYYY-MM-DD HH:MM]`、無 `timestamp` 時維持原樣向後相容 | ✅ | `src/agent/db/conversations.py:122-133` 保留非空 `timestamp`；`src/agent/agent.py:205-220` 以 `format_taipei_datetime()` 格式化並保持無 `timestamp` 訊息原樣 |
| 3. 快取、時區與新鮮度邊界 | 消除 `market_summary.py`（`_date_from`, `refresh_news`, `generate_market_summary`, `push_daily_summary`）、`tools/news.py`、`agent.py`、`scheduler_handler.py`（`sync_earnings`, `_run`）之 `date.today()`，統一採 `Asia/Taipei`（美股休市維持 `_ny_today()`） | ✅ | 目標檔案皆已改用 `taipei_today()`，`market_summary._ny_today()` 維持 `America/New_York`；`TZ=UTC` 下 578 項單元測試全過 |
| 3. 快取、時區與新鮮度邊界 | `generate_market_summary(days_back=1)` 最新新聞日期早於預期日期時，明確於 `user_content` 標註實際 `date_range` 並禁止靜默以「本日」語氣包裝舊聞；新鮮新聞維持原 baseline | ✅ | `src/agent/market_summary.py:412-423` 以 `latest_news_date < summary_date` 條件附加 `coverage_clause`；既有 byte-for-byte baseline 測試與新增 stale-news 測試皆通過 |
| 4. Prompt 與 Debug Trace | `prompts.py` 之 `SYSTEM_INSTRUCTION`、`SUMMARY_SYSTEM_PROMPT_TEMPLATE`、`COMPANY_PROMPT_TEMPLATE` 皆強化比對 `[YYYY-MM-DD]` 與今日日期、非當日不得寫成「今日／剛剛／最新公布」、維持正確時態 | ✅ | `src/agent/prompts.py:23-25, 47-49, 132` 均已補強並由 `tests/test_news_freshness.py::test_prompts_contain_news_freshness_and_tense_rules` 驗證 |
| 4. Prompt 與 Debug Trace | `agent.py` `tool_trace` 記錄 `published_dates` / `date_range` 與 `tool_ok == False` 時經 `_sanitize_error()` 處理且長度 `<= 300` 之 `error`，不洩漏 `token=` | ✅ | `src/agent/agent.py:32-33, 177-202, 419-429` 實作 `_summarize_tool_trace_extras()`；單元測試與獨立 CLI 實測皆確認遮罩 `token=***` 且截斷 `<= 300` |
| 4. Prompt 與 Debug Trace | 獨立驗證 `python -m agent.trace list --json` 搭配 `/tmp` 臨時 SQLite 可輸出含 `published_dates`、`date_range` 與 sanitized `error` 的 JSON | ✅ | 獨立以 `STORAGE_BACKEND=local LOCAL_STORE_PATH=/tmp/...` 執行 `run_agent` + `python -m agent.trace list --json` 驗證通過並刪除臨時檔 |
| 5. Non-goals 與資安 | 未引入額外驗證用 LLM Agent | ✅ | Diff 僅含確定性時間處理、資料過濾、Prompt 強化與 trace 欄位摘要 |
| 5. Non-goals 與資安 | 未變更 DynamoDB / SQLite table schema 與 IaC | ✅ | `git diff 61965d8 -- src/agent/db/backend.py infra/template.yaml` 輸出為空（0 變更） |
| 5. Non-goals 與資安 | 無無關重構、無過度設計、無 Secret 洩漏、無 SSRF/注入風險 | ✅ | 變更集中於 7 個 `src/` 檔案（含新增純 stdlib `src/agent/time_utils.py`）；未新增任何外部 URL 或動態請求入口 |
| 5. Non-goals 與資安 | 8 個既有測試檔修改皆屬合理對齊而非弱化斷言 | ✅ | 逐檔審查 `git diff 61965d8 -- tests/` 確認（詳見下方核對表） |

---

## 既有測試檔修改審查（8 檔逐一核對）

| 測試檔案 | 修改內容摘要 | 評估 |
|---|---|---|
| `tests/test_db.py` | `test_history_isolated_per_chat` 改為逐欄斷言 `role`、`content` 與 `timestamp` 非空 | ✅ 合理對齊（因應 `build_messages` 新增 `timestamp` 欄位，未弱化且新增 `timestamp` 驗證） |
| `tests/test_local_storage.py` | `test_local_history_ordering_limit_and_build_messages`、`test_local_history_isolated_per_chat` 改為驗證 `role`、`content`、`timestamp` | ✅ 合理對齊 |
| `tests/test_local_integration.py` | 1) `today` 改 `taipei_today()`；2) `mock_finnhub_news` 補上 `"datetime": now_ts`；3) `FinnhubStubHandler` 支援 `routes` 與 list payload 並新增 `test_news_freshness_across_finnhub_http_stub_and_sqlite` | ✅ 合理對齊並強化端對端覆蓋 |
| `tests/test_market_summary.py` | `test_generate_summary_days_back_1_user_content_is_byte_for_byte_identical_to_baseline` 預期日期改 `taipei_today()` | ✅ 合理對齊（原 byte-for-byte 結構斷言完整保留） |
| `tests/test_prompts.py` | `_OLD_SUMMARY_SYSTEM_PROMPT` 補上第 5 條新聞時效與時態校對規則 | ✅ 合理對齊 |
| `tests/test_scheduler.py` | `TARGET_DATE`、`today`、`_run()` 預期日期改 `taipei_today()` | ✅ 合理對齊 |
| `tests/test_tools.py` | 4 個原以 `"datetime": 0` 建構假新聞的測試改用 `now_ts - i` | ✅ 合理對齊（原 top-5 與 junk 過濾斷言完整保留） |
| `tests/test_watchlist_notify_flow.py` | `TARGET_DATE` 改 `taipei_today()` | ✅ 合理對齊 |

---

## Test Results & 獨立重測證據

### 1. 單元測試（預設時區）
```bash
cd /Users/yehhungwei/stock-agent/.worktrees/fix-news-freshness && \
PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/ --ignore=tests/test_local_integration.py -v
```
- **結果**：**`578 passed in 11.18s`**（0 failed, 0 skipped；含 `tests/test_news_freshness.py` 18 項新測試）

### 2. 單元測試（`TZ=UTC` 模擬 Lambda / CI 環境）
```bash
cd /Users/yehhungwei/stock-agent/.worktrees/fix-news-freshness && \
TZ=UTC PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/ --ignore=tests/test_local_integration.py -q
```
- **結果**：**`578 passed in 10.94s`**（0 failed, 0 skipped）

### 3. 本地整合測試（`tests/test_local_integration.py`）
```bash
cd /Users/yehhungwei/stock-agent/.worktrees/fix-news-freshness && \
PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/test_local_integration.py -v
```
- **沙盒內執行結果**：**`14 passed, 14 failed in 7.55s`**
  - 通過（14 項）：不需 loopback TCP 連線的 FastAPI TestClient / SQLite / webhook / watchlist / market_summary 整合測試全數通過。
  - 失敗（14 項，含 `test_news_freshness_across_finnhub_http_stub_and_sqlite`）：皆為透過 `finnhub_stub` 連線 `127.0.0.1` 的測試，錯誤根因皆為沙盒封鎖本機 TCP 連線：`httpx.ConnectError: [Errno 1] Operation not permitted`。
- **非沙盒重試（`BypassSandbox: true`）**：發起授權請求後等待使用者回應逾時 60 秒未取得授權；依安全規範不嘗試繞過沙盒。
- **靜態審查確認**：已逐行檢查 `tests/test_local_integration.py:283-325` 與 `638-695`，`FinnhubStubHandler.routes`、時間戳計算（`now_ts` / `now_ts - 3600` / `now_ts - 20d`）與斷言邏輯正確，無跨午夜 flaky 風險。
- **建議於非沙盒終端補跑指令**：
  ```bash
  cd /Users/yehhungwei/stock-agent/.worktrees/fix-news-freshness && \
  PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/test_local_integration.py -v
  ```

### 4. 獨立重測：`python -m agent.trace list --json` CLI 實測
透過臨時 SQLite（`/tmp/eval_fix_news_freshness_<pid>.sqlite`，測後已刪除）寫入三筆實際跑過 `run_agent()`（mock Groq + stub `get_stock_news` / `get_market_summary` / 拋出含 `token=EVAL_SECRET_999` 與超過 350 字元錯誤之 `get_quote`）的 trace，並直接執行：
```bash
STORAGE_BACKEND=local LOCAL_STORE_PATH="$TMP_DB" PYTHONPATH=src \
/Users/yehhungwei/stock-agent/.venv/bin/python -m agent.trace list --json
```
關鍵輸出摘錄（驗證通過）：
- `eval-news` -> `tools[0].published_dates`: `["2026-12-19", "2026-12-21"]`
- `eval-summary` -> `tools[0].date_range`: `"2026-12-20 ~ 2026-12-21"`
- `eval-err` -> `tools[0].ok`: `false`，`tools[0].error`: `"Client error '401 Unauthorized' for url 'https://finnhub.io/api/v1/quote?symbol=NVDA&token=*** ZZZ..."`（確認 `EVAL_SECRET_999` 未洩漏、已替換為 `token=***` 且長度截斷至 `<= 300` 字元）

### 5. 獨立重測：`time_utils` 與跨時區邊界（`TZ=UTC`）
在 `TZ=UTC` 下獨立驗證：
- `ms._published_at({"datetime": bad})` 對 `None, 0, -1, False, True, "", "abc", nan, inf, -inf, 1e20` 皆回傳 `None`
- `to_taipei_date("2026-07-27T16:00:00Z") == "2026-07-28"`、`to_taipei_date("2026-07-27T15:59:59+00:00") == "2026-07-27"`
- `format_taipei_datetime("2026-07-27T16:00:00+00:00") == "2026-07-28 00:00"`、`format_taipei_datetime(None) is None`
- 結果：`ALL_EDGE_ASSERTIONS_PASSED`

---

## Findings

### 🔴 Critical（Must Fix）
無。

### 🟡 Warnings（Should Fix / 上線注意）
1. **沙盒阻擋 `tests/test_local_integration.py` 14 項 HTTP Stub 測試尚未於 Evaluator 實機完成（`Environment Failure`）**：
   - 因沙盒禁止 `127.0.0.1` TCP connect 且 `BypassSandbox` 授權逾時，`test_news_freshness_across_finnhub_http_stub_and_sqlite` 等 14 項跨 HTTP 邊界整合測試無法於本次 Evaluator 階段實跑完畢。建議合併前於非沙盒終端補跑一次 `tests/test_local_integration.py`（約 8 秒）。
2. **DB `published_at` 寫入格式由 `+00:00` 切換為 `+08:00` 之部署過渡期現象（架構已知權衡，非 Bug）**：
   - 依 Non-goal 未改動 `backend.py` schema 與查詢語句（`WHERE published_at >= ? ORDER BY published_at DESC` 與 DynamoDB GSI `Key("published_at").gte(published_from)`）。
   - 部署後既有 `+00:00` 新聞在 14 天 TTL 過期前，與新寫入的 `+08:00` 新聞混排時會依 ISO8601 字串字典序比較（跨 UTC 16:00~23:59 區間的新聞可能產生最多 8 小時排序/邊界偏移）；此為不改 DB schema 下可接受的短期過渡行為，1~14 天後即完全統一為 `+08:00`。

### 🟢 Suggestions
1. **未使用的 helper 與專案內其他非本次範圍之 `date.today()`**：
   - `src/agent/time_utils.py:26-27` 定義了 `ny_today()`，但 `src/agent/market_summary.py:103` 仍直接呼叫 `datetime.now(NY_TZ).date()`（全庫尚無其他呼叫點），未來可改由 `_ny_today()` 直接呼叫 `ny_today()` 或移除未用函式。
   - 全庫 grep 顯示非本次新聞時效範圍內仍有 4 處 `date.today()`（`src/agent/fast_path.py:133`、`src/agent/local_server.py:106`、`src/agent/audit/dump.py:244`、`src/agent/audit/judge.py:282`），後續可評估一併對齊 `taipei_today()` 以消除 Lambda UTC 環境下的跨日查詢落差（特別是 `fast_path.py`）。
2. **`refresh_news()` 未來時間戳防護與 company news 切片順序**：
   - `tools/news.py:168` 同時過濾 `pub_date < date_from or pub_date > date_to`，而 `market_summary.py:153, 189` 僅過濾 `pub_date < date_from`。若未來上游 Finnhub 異常回傳未來日期時間戳，寫入 DB 後可能長期排在 `ORDER BY published_at DESC` 最前；建議後續可加上 `pub_date > date_to` 檢查。
3. **既有 log 資安防禦（非本次引入）**：
   - `src/agent/market_summary.py:118, 136, 174, 262, 283` 在 `log.warning("... failed: %s", e)` 直接記錄例外物件；若 `httpx.HTTPStatusError` 訊息含 Finnhub `token=`，建議後續統一套用 `_sanitize_error(str(e))`。

### ✅ What looks good
- **模組拆分精準零循環依賴**：新增純 stdlib 的 `src/agent/time_utils.py` 統一處理時區、epoch 驗證（含 `bool`/`NaN`/`Inf`/負數/溢位防護）與 ISO8601 轉換，無引入第三方依賴亦無過度設計。
- **四層防線設計完整且向後相容**：從 Finnhub 寫入過濾 → Context 日期標註（相容舊 `+00:00` 與無 `timestamp` 對話）→ 台灣時區基準與 stale-news 警示 → Prompt 時態約束與精簡 trace 欄位，四層環環相扣且不破壞既有的 `days_back=1` 新鮮新聞 baseline。
- **防回歸測試品質極佳**：`tests/test_news_freshness.py` 完整覆蓋缺日期、零/負值、超窗、亂序、跨午夜 UTC→Taipei 換日、`MAX_STORE_AI` 預先過濾、全舊聞警示、對話歷史向後相容、以及透過 CLI `agent.trace list --json` 驗證 `published_dates`/`date_range` 與 `token=***` 遮罩。

---

## 結論

- **判定**：**⚠️ Pass with issues**（產品程式碼與單元/CLI 驗證全數達標，🔴 0 Critical；唯受限於 Evaluator 沙盒封鎖 loopback TCP 連線，需於非沙盒終端補跑 `tests/test_local_integration.py` 確認 28/28 全綠後即可合併）
- **是否可合併**：補跑 `tests/test_local_integration.py` 全綠後即可合併。
