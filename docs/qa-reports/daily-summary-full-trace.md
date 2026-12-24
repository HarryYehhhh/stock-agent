# QA Report: daily-summary-full-trace

- **需求來源**：補齊每日市場摘要完整排程管線（`refresh_news` → `generate_market_summary` → `push_daily_summary`）之全生命週期 Request Trace 可觀測性，含新聞過濾統計、大盤與個股報價工具追蹤、Groq 呼叫失敗 trace 留存與原例外重拋、6 條推播出口分支追蹤、`evidence_preview` 標題遮罩，以及 `_sanitize_error()` Telegram Bot Token 遮罩
- **Date**: 2026-12-24
- **Worktree / Branch / Base SHA**: `/Users/yehhungwei/stock-agent-worktrees/daily-summary-full-trace` / `feature/daily-summary-full-trace` / `220ab3d`
- **Verdict**: ✅ Pass（單元測試預設時區 617/617 + `TZ=UTC` 617/617 + 本地整合測試 28/28，總計 645/645 全數通過；獨立 CLI Smoke、Regex 資安稽核、舊 DB 遷移與 Non-goal 檢查全數通過；零 Product Defect / Test Defect / Critical）
- **問題分類**: `Pass`（無阻擋問題）

---

## 需求 Checklist

| 模組 | 驗收項目 | 狀態 | 檢核證據 |
|---|---|---|---|
| 1. `refresh_news(days_back=1)` (`src/agent/market_summary.py`) | 以 `chat_id="__market_summary__"`、`user_message=f"refresh_news(days_back={days_back})"`、`iterations=0`、`usage` 全 0、`usage_by_iteration=[]` 記錄 trace | ✅ | `src/agent/market_summary.py:135-186, 235-238, 460-468`；單元測試 `test_refresh_news_saves_trace_sync_completed_with_filter_drop_counts` 與獨立 CLI Smoke 驗證通過 |
| 1. `refresh_news(days_back=1)` | 依序記錄 3 個 `iteration=1` 工具（`fetch_company_news`、`fetch_tech_news`、`insert_news`），各自計時 `duration_ms`，含過濾剔除統計（`junk`/`irrel`/`non_ai`/`nodate`/`stale`）、失敗標的與遮罩後錯誤訊息、`insert_news` 附帶 `date_range` | ✅ | `src/agent/market_summary.py:245-446`；`company_tool_entry` / `tech_tool_entry` / `insert_tool_entry` 皆正確計時並透過 `_truncate_error`（內含 `_sanitize_error`）與 `_truncate_text` 處理 |
| 1. `refresh_news(days_back=1)` | 4 種 outcome 完整覆蓋：`sync_completed`、`sync_empty`、`sync_partial_error`、`sync_error`（`insert_news` 拋例外時先存 trace 再 `raise` 原例外） | ✅ | `src/agent/market_summary.py:404-453`；對應 4 項單元測試全過，`sync_error` 驗證先寫入 trace 再重拋原例外 |
| 1. `refresh_news(days_back=1)` | `save_trace()` 失敗由 `try/except` 捕獲並記 `warning`，不中斷原回傳值（`inserted` int 不變） | ✅ | `src/agent/market_summary.py:181-186`；`test_refresh_news_survives_save_trace_failure` 驗證通過 |
| 2. `generate_market_summary(days_back=1)` (`src/agent/market_summary.py`) | `evidence_preview[].headline` 經 `_sanitize_error()` 遮罩並截斷至 `<= 100` 字 | ✅ | `src/agent/market_summary.py:639`；`test_generate_market_summary_sanitizes_evidence_preview_headline` 與獨立 Smoke（含 `token=LEAK_HEADLINE_TOK` 標題）實測遮罩為 `token=***` 且 `len <= 100` |
| 2. `generate_market_summary(days_back=1)` | 各出口路徑工具明細正確：`cache_hit` 僅 `[select_news]`；`no_news` 為 `[select_news, fetch_index_quotes]`；`completed` 與 `groq_error` 為 `[select_news, fetch_index_quotes, fetch_stock_quotes]`（含缺漏標的 `missing: ...` 與空報價降級格式） | ✅ | `src/agent/market_summary.py:189-228, 658-724, 770-832`；單元測試覆蓋完整、缺漏（`11/12 (missing: AMD)`）、`cache_hit`、`no_news` 與 `groq_error` |
| 2. `generate_market_summary(days_back=1)` | Groq 例外記錄 `outcome="groq_error"`、`iterations=1`、`usage_by_iteration` 含 `started_at`、`duration_ms`、`prompt=0`、`completion=0`、`action="error"`、`event="groq_error"`、`status_code`、遮罩後 `error`，保留全部 3 個工具並**原樣重拋**例外以維繫 Lambda 錯誤指標與告警 | ✅ | `src/agent/market_summary.py:761-796`；`test_generate_market_summary_saves_trace_groq_error_and_reraises` 與獨立 Smoke（`status_code=503` + `token=GROQ_SECRET_777`）驗證原例外重拋且收據呈現 `#1 LLM ERROR @ ... (0ms | groq_error status=503)` |
| 2. `generate_market_summary(days_back=1)` | 純可觀測性：送給 Groq 的 `messages` / `user_content` 與回傳 dict 結構 100% 未改動 | ✅ | 逐行比對 `git diff 220ab3d -- src/agent/market_summary.py` 確認零改動；獨立 Smoke 與全套既有測試驗證無任何 trace 欄位注入 |
| 3. `push_daily_summary(refresh=True)` (`src/agent/market_summary.py`) | 以 `chat_id="__market_summary__"`、`user_message="push_daily_summary"`、`iterations=0`、`usage` 全 0 記錄 trace，完整覆蓋全部 6 種 outcome（`non_trading_day`、`push_no_news`、`push_no_subscribers`、`push_already_notified`、`push_completed`、`push_partial_error`） | ✅ | `src/agent/market_summary.py:857-990`；6 條出口分支皆有對應單元測試覆蓋且實測通過 |
| 3. `push_daily_summary(refresh=True)` | 工具含計時 `check_trading_day` 與 `push_subscribers`（含 `total`、`sent`、`already_notified`、`failed` 及遮罩後 `error`，不洩漏 bot token 或私人摘要內文） | ✅ | `src/agent/market_summary.py:862-874, 908-917, 930-969`；`test_push_daily_summary_saves_trace_partial_error_and_sanitizes_bot_token` 與獨立 Smoke 驗證 `bot***` 遮罩且無私人摘要外洩 |
| 3. `push_daily_summary(refresh=True)` | `trace_ts` 排序驗證：`refresh=True` 連續執行 `refresh_news` → `generate_market_summary` → `push_daily_summary` 時，`list --chat-id __market_summary__` 由新至舊精準呈現 `push_*` → `completed` → `sync_*` | ✅ | `refresh_news` 與 `generate_market_summary` 於函式入口取 `trace_ts`，`push_daily_summary` 於寫入 trace 前取 `datetime.now(timezone.utc).isoformat()`（微秒精度），獨立 Smoke 實測微秒遞增（`.980177` → `.981360` → `.983772`）且排序完全正確 |
| 3. `push_daily_summary(refresh=True)` | 保留單一訂閱者失敗隔離與冪等性（失敗者不呼叫 `mark_summary_notified`，其餘訂閱者照常推播） | ✅ | `src/agent/market_summary.py:936-949`；既有測試 `test_push_daily_summary_send_failure_is_not_marked_notified_and_retries` 及獨立 Smoke 雙重驗證通過 |
| 4. Security & `_sanitize_error()` (`src/agent/agent.py`) | `_BOT_TOKEN_RE` 精準遮罩 Telegram Bot API token（含 `api.telegram.org/bot...`、`api.telegram.org/file/bot...`、`/bot<digits>:<token>`、含連字號/底線/query 參數），不誤殺 `/bottom`、`/bot`、`/bot/status` | ✅ | `src/agent/agent.py:40, 137`；獨立 8 組 Regex 邊界測試全數通過；所有 trace 欄位無任何 secret 洩漏 |
| 4. Payload 上限稽核 | 完整生命週期 trace JSON 體積遠低於 DynamoDB 400KB（409,600 bytes）上限 | ✅ | 獨立 Smoke 實測 5 筆全管線 trace 最大單筆 JSON 僅 **`3,400 bytes`**（< 0.9% 上限），且 `summary_preview <= 200`、`error <= 300`、`headline <= 100`、`evidence_preview <= 20`、`reply <= 4000` 皆有嚴格邊界上限 |
| 5. Non-goals 與零回歸 | `infra/template.yaml`、`src/agent/db/backend.py`、`docs/CHANGELOG.md` 零變更；無任何既有測試弱化；舊版 SQLite schema 遷移與舊版 trace 顯示相容性完好 | ✅ | `git diff 220ab3d -- infra/template.yaml src/agent/db/backend.py docs/CHANGELOG.md` 輸出為 0 行；獨立舊 DB 遷移 Smoke 通過 |

---

## 既有測試檔修改審查

| 測試檔案 | 修改內容摘要 | 評估 |
|---|---|---|
| `tests/test_agent.py` | 純新增 `test_sanitize_error_removes_telegram_bot_token`（+9 行），既有測試 0 修改 | ✅ 純新增，零弱化 |
| `tests/test_market_summary.py` | 僅調整 2 處既有 trace 斷言以反映新行為並強化驗證：1) `test_generate_market_summary_saves_trace_on_completed_and_cache_hit` 斷言 `len(traces) == 3`（補驗 `sync_completed`）與 3 個工具明細（`select_news` / `fetch_index_quotes` / `fetch_stock_quotes`）；2) `test_generate_market_summary_saves_trace_on_no_news` 補驗 `[select_news, fetch_index_quotes]`；另於檔尾新增 14 項測試覆蓋缺漏報價、`groq_error`、標題遮罩、`refresh_news` 全分支、`push_daily_summary` 全部 6 分支與 `save_trace` 失敗降級 | ✅ 強化斷言且大幅擴充覆蓋，絕無測試弱化 |
| `tests/test_trace_cli.py` | 純新增 2 項 CLI 測試（+254 行），驗證全生命週期 `list` 欄位對齊與 `sync_completed` / `groq_error` / `push_partial_error` Receipt 渲染 | ✅ 純新增，零弱化 |

---

## Test Results（獨立重跑結果）

### 1. 單元測試（預設時區）
```bash
PYTHONPATH=/Users/yehhungwei/stock-agent-worktrees/daily-summary-full-trace/src \
  /Users/yehhungwei/stock-agent/.venv/bin/pytest \
  /Users/yehhungwei/stock-agent-worktrees/daily-summary-full-trace/tests/ \
  --ignore=/Users/yehhungwei/stock-agent-worktrees/daily-summary-full-trace/tests/test_local_integration.py \
  -o cache_dir=/tmp/pytest_cache -v
```
- **結果**：**`617 passed in 15.93s`**（0 failed, 0 skipped）

### 2. 單元測試（`TZ=UTC` 模擬 Lambda / CI 時區）
```bash
TZ=UTC PYTHONPATH=/Users/yehhungwei/stock-agent-worktrees/daily-summary-full-trace/src \
  /Users/yehhungwei/stock-agent/.venv/bin/pytest \
  /Users/yehhungwei/stock-agent-worktrees/daily-summary-full-trace/tests/ \
  --ignore=/Users/yehhungwei/stock-agent-worktrees/daily-summary-full-trace/tests/test_local_integration.py \
  -o cache_dir=/tmp/pytest_cache -v
```
- **結果**：**`617 passed in 16.44s`**（0 failed, 0 skipped；跨時區行為具確定性）

### 3. 本地整合測試（`tests/test_local_integration.py`）
```bash
PYTHONPATH=/Users/yehhungwei/stock-agent-worktrees/daily-summary-full-trace/src \
  /Users/yehhungwei/stock-agent/.venv/bin/pytest \
  /Users/yehhungwei/stock-agent-worktrees/daily-summary-full-trace/tests/test_local_integration.py \
  -o cache_dir=/tmp/pytest_cache -v
```
- **結果**：**`28 passed in 9.20s`**（0 failed, 0 skipped；含 `ThreadingHTTPServer` Finnhub stub 邊界測試）
- **全套合計**：**`645 / 645 passed`**（0 failed, 0 skipped）

---

## 獨立重測（CLI Smoke / Regex 稽核 / 遷移實測）

使用獨立臨時 SQLite 資料庫 `/tmp/eval_daily_summary_smoke.sqlite3`（透過 `LOCAL_STORE_PATH` 隔離，測試完成後已刪除）進行實機端對端驗證：

1. **Regex 邊界稽核（8 組案例全過）**：
   - 驗證 `api.telegram.org/bot<id>:<token>/sendMessage`、`api.telegram.org/file/bot<id>:<token>/...`、`/bot<id>:<token>/sendMessage`、`bot<token>?chat_id=1`、以及 Finnhub `token=...` 與 Telegram `bot...` 混合字串皆完整遮罩，且 `https://example.com/bottom`、`/bot`、`/bot/status` 原文不受影響。
2. **舊版 SQLite Schema 自動遷移與降級渲染**：
   - 預建不含 `reply` 欄位之舊表並寫入 `legacy-001`；`LocalSQLiteBackend` 自動遷移成功，`python -m agent.trace show legacy-001` 回傳 exit code `0` 並正確顯示舊版降級提示。
3. **完整每日摘要管線 + `non_trading_day` + `groq_error` 端對端實測**：
   - 依序觸發 `non_trading_day` → 完整 `push_daily_summary(refresh=True)`（含 1 檔缺漏個股報價 `AMD`、新聞標題含 `token=LEAK_HEADLINE_TOK`、2 位訂閱者中 1 位成功且標記已通知、1 位失敗含 Telegram bot token `999888:TG_SECRET_XYZ` 且未標記通知）→ `groq_error`（`status_code=503` + `token=GROQ_SECRET_777`，驗證原例外重拋）。
   - 全庫 5 筆 trace **0 筆 Secret 洩漏**，最大單筆 JSON 為 **`3,400 bytes`**（遠低於 DynamoDB 400KB 上限）。
   - 查無紀錄 `python -m agent.trace show nonexistent-trace-id` 正確回傳 exit code `1` 與 stderr `Trace not found: nonexistent-trace-id`。

### 實測 CLI 輸出摘錄

```text
=== CLI: list --chat-id __market_summary__ ===
ts (UTC+8)           llm_start (UTC+8)    trace_id       chat_id            outcome                   prompt completion iter #tools  llm_ms  total_ms  user_message
2026-12-24 15:48:17  2026-12-24 15:48:17  5175aef88300   __market_summary__ groq_error                     0          0    1      3       0         0  market_summary(days_b...
2026-12-24 15:48:17  -                    03547eff0bff   __market_summary__ push_partial_error             0          0    0      2       0         3  push_daily_summary
2026-12-24 15:48:17  2026-12-24 15:48:17  616121da9aa1   __market_summary__ completed                   1234        321    1      3       0         0  market_summary(days_b...
2026-12-24 15:48:17  -                    b8fde5ca6a15   __market_summary__ sync_completed                 0          0    0      3       0         0  refresh_news(days_bac...
2026-12-24 15:48:17  -                    bf9a44025975   __market_summary__ non_trading_day                0          0    0      1       0         0  push_daily_summary
```

```text
=== CLI: show b8fde5ca6a15 (sync_completed) ===
[Timeline]
  #1 (no LLM call)
  -> fetch_company_news({"symbols": 12, "date_from": "2026-12-23", "date_to": "2026-12-24"}) -> ok (0ms, size=12)
     preview: ok=12/12, kept=12/24 (drop: junk=12, irrel=0, nodate=0, stale=0)
  -> fetch_tech_news({"date_from": "2026-12-23"}) -> ok (0ms, size=1)
     preview: kept=1/2 (drop: junk=0, non_ai=1, nodate=0, stale=0)
  -> insert_news({"candidates": 13}) -> ok (0ms, size=13)
     date_range: 2026-12-24
     preview: candidates=13, inserted=13, duplicates=0

[Reply]
同步完成：候選 13 則、新寫入 13 則（日期區間 2026-12-24），失敗標的：無
```

```text
=== CLI: show 03547eff0bff (push_partial_error) ===
[Timeline]
  #1 (no LLM call)
  -> check_trading_day({"ny_date": "2026-12-24"}) -> ok (0ms, size=1)
     preview: ny_date=2026-12-24, trading_day=True
  -> push_subscribers({"summary_date": "2026-12-24", "total": 2}) -> FAIL (0ms, size=1)
     date_range: 2026-12-24
     preview: total=2, sent=1, already_notified=0, failed=1
     error: Client error '403 Forbidden' for url 'https://api.telegram.org/bot***/sendMessage'

[Reply]
推播結果（2026-12-24，新聞區間 2026-12-24）：成功 1 / 已通知跳過 0 / 失敗 1（共 2 位活躍訂閱者）
```

```text
=== CLI: show 5175aef88300 (groq_error) ===
[Timeline]
  #1 LLM ERROR @ 2026-12-24 15:48:17 (0ms | groq_error status=503) Service unavailable https://api.groq.com/v1?token=***
  -> select_news({"days_back": 2}) -> ok (0ms, size=13)
     date_range: 2026-12-24
     - [2026-12-24] [NFLX] Reuters: NFLX beats Q4 expectations https://finnhub.io/n?token=***
     ...
  -> fetch_index_quotes({}) -> ok (0ms, size=4)
     preview: SPY 500.25 (+1.45%), QQQ 500.25 (+1.45%), DIA 500.25 (+1.45%), IWM 500.25 (+1.45%)
  -> fetch_stock_quotes({"symbols": 12}) -> ok (0ms, size=11)
     preview: 11/12 (missing: AMD)

[Reply]
Groq 呼叫失敗：Service unavailable https://api.groq.com/v1?token=***
```

---

## Findings

### 🔴 Critical（Must Fix）
無。

### 🟡 Warnings（Should Fix）
無。

### 🟢 Suggestions（可選優化 / 維運註記）
1. **`push_daily_summary` 的 `total_ms` 與 `trace_ts` 語意註記**：
   - 當 `push_daily_summary(refresh=True)` 執行完整鏈路時，`trace_start` 記於函式開頭（故 `total_ms` 代表整條排程端到端耗時，會大於其下 `check_trading_day` + `push_subscribers` 兩個工具的耗時總和），而 `trace_ts` 刻意於寫入前取完成時間，確保 `list --chat-id __market_summary__` 依時間倒序清楚呈現 `push_*` → `completed` → `sync_*`。行為合理，未來於 runbook 簡述即可避免判讀混淆。
2. **既有 CloudWatch 日誌防禦深度（非本次變更範圍）**：
   - `src/agent/market_summary.py:943` 之既有 `log.exception("failed to push market summary to %s", chat_id)` 在 `httpx` 例外訊息含 Telegram Bot URL 時仍可能將原始例外印至 CloudWatch Logs（trace 本身已完整遮罩為 `bot***`）；未來若進行日誌脫敏強化可一併套用 `_sanitize_error()`。
3. **`_BOT_TOKEN_RE` 尾端括號微調（極低優先）**：
   - 目前 `_BOT_TOKEN_RE` 使用 `[^/\s'\"]+`，若例外訊息將無尾斜線的 URL 包在括號中（如 `(https://api.telegram.org/bot123:abc)`）會一併遮掉結尾 `)`；屬安全側過度遮罩、無洩漏風險，未來若重視格式美觀可改為 `[^/\s'\"\)\]]+`。

### ✅ What looks good
- **高度一致的共用輔助函式**：`_save_pipeline_trace()`、`_index_quotes_tool_entry()`、`_stock_quotes_tool_entry()` 精簡消除重複，同時維持純可觀測性與失敗靜默降級（`try/except` + `log.warning`）。
- **完整保留既有故障語意與告警**：`insert_news` 失敗（`sync_error`）與 Groq 呼叫失敗（`groq_error`）皆在寫入完整 trace 後原樣重拋例外，不吞錯、不破壞 Lambda / CloudWatch 告警；`push_daily_summary` 單一訂閱者失敗隔離與冪等機制絲毫未動。
- **零 IaC / DB Schema 異動即開箱即用**：無需修改 `infra/template.yaml` 或 `src/agent/db/backend.py`，直接沿用既有 `traces` 表與 `python -m agent.trace` CLI 即可完整檢視整條每日摘要管線。

---

## 結論

- **Verdict**: **`✅ Pass`**
- **建議 CHANGELOG 條目**（交由 Chief of Staff 集中寫入 `docs/CHANGELOG.md`）：

```markdown
- **2026-12-24** `feat(trace)`: 補齊每日市場摘要全生命週期（`refresh_news`、`generate_market_summary`、`push_daily_summary`）Request Trace 可觀測性：新增新聞同步過濾統計與錯誤 trace（`sync_completed` / `sync_empty` / `sync_partial_error` / `sync_error`）、補齊大盤與個股報價工具追蹤及 Groq 失敗 trace（`groq_error` 先記錄後重拋）、新增推播全部 6 條出口分支 trace（`non_trading_day` / `push_no_news` / `push_no_subscribers` / `push_already_notified` / `push_completed` / `push_partial_error`），並擴充 `_sanitize_error()` 遮罩 Telegram Bot Token 與新聞標題敏感參數（QA: `docs/qa-reports/daily-summary-full-trace.md`）
```
