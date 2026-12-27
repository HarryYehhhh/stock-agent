# QA Report: `daily-news-push`

- **日期**：2026-12-27
- **Evaluator**：獨立驗收工程師
- **Worktree**：`/Users/yehhungwei/stock-agent/.worktrees/daily-news-push`
- **Branch**：`feature/daily-news-push`
- **Base SHA**：`7b0114572b56e5071f7b849c82ad58cdb4d8a387`
- **最終結論**：`✅ Pass`

---

## 1. 需求 Checklist

| # | 驗收項目 | Status | Note |
| :--- | :--- | :---: | :--- |
| 1 | 每日執行抓取與檢查（移除非交易日早停限制） | ✅ Pass | `push_daily_summary` 不再於 `_is_trading_day(_ny_today()) == False` 時早停；週末與美股休市日照常檢查並於有新新聞時推播，且 log 仍正確記錄 `ny_date`。 |
| 2a | 追蹤已推送新聞（SQLite & DynamoDB 雙後端一致，零 IaC 破壞） | ✅ Pass | `StorageBackend` 新增 `mark_news_pushed(headlines, pushed_date)`；SQLite 自動 `ALTER TABLE news ADD COLUMN pushed_date TEXT`（舊表升級安全），DynamoDB 使用 `ConditionExpression="attribute_exists(headline)"` 更新既有 item，零 `infra/template.yaml` 修改。 |
| 2b | 「有新的才推送」去重機制與 `push_no_new_news` outcome | ✅ Pass | `candidate_rows` 過濾 `pushed_date` 為先前日期的舊聞；若全為舊聞則跳過報價、Groq 與推播並寫入 `outcome="push_no_new_news"` trace；`mark_news_pushed` 標記所有 `candidate_rows`（非僅 `select_news` 截斷後的子集），避免超出 `MAX_NEWS_PER_SYMBOL` / `MAX_AI_NEWS` 的舊聞於隔日誤浮上重推。 |
| 2c | 雲端兩段式排程（08:00 `sync` → 10:00 `notify`） | ✅ Pass | `refresh_news` 不標記 `pushed_date`，重複 `insert_news`（SQLite `INSERT OR IGNORE` / DynamoDB `attribute_not_exists`）亦不會覆寫既有 `pushed_date`；`push_daily_summary(refresh=False)` 於 `sent > 0` 後才標記。 |
| 2d | 部分失敗同日重試語意（ADR-0007 §4） | ✅ Pass | `pushed_date == summary_date` 的新聞於當日仍維持候選資格，同日重跑時命中當日快取、略過已通知訂閱者，並成功補發給前次失敗者且不重呼 Groq。 |
| 2e | 全員失敗／無訂閱者不標記已推 | ✅ Pass | 僅在 `sent > 0` 時呼叫 `mark_news_pushed`；`sent == 0` 或無活躍訂閱者時 `pushed_date` 維持 `None`，避免漏推。 |
| 2f | `get_market_summary` 工具隔離與快取不互撞 | ✅ Pass | 工具呼叫維持預設 `include_quotes=True` 與 `exclude_pushed_before=None`，不受 `pushed_date` 影響亦不寫入已推狀態；`_news_ids_hash` 對 `include_quotes=False` 加前綴 `nq:`，確保純新聞版與完整版快取隔離。 |
| 3 | 非交易日純新聞摘要（Prompt 與報價略過） | ✅ Pass | 交易日維持完整版（大盤 ETF + 12 檔科技股報價 + 新聞）；非交易日 `include_quotes=False` 略過 `fetch_index_quotes` / `fetch_stock_quotes`、不輸出 `*📈 大盤收盤指標*`，並切換至 `SUMMARY_NEWS_ONLY_SYSTEM_PROMPT_TEMPLATE`（保留實體隔離、財報時態、禁止編造報價規則）。 |
| 4 | Trace 與 Dashboard 相容性 | ✅ Pass | `dashboard/service.py` 與 `dashboard/static/workflows.js` 同步納入 `push_no_new_news`（歸類 `early_stop`、`isPush` 走 `outcome.indexOf("push_") === 0`），且完整保留歷史 `non_trading_day` trace 相容；非交易日生成 trace 因無 quote tools 自動將 `ms_fetch_quotes` 標示為 `skipped`。 |

---

## 2. Test Results

| 測試項目 | 指令 | 結果 | Regression 確認 |
| :--- | :--- | :--- | :--- |
| Unit Tests（預設時區） | `PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/ --ignore=tests/test_local_integration.py -v` | **658 passed** (13.60s) | 全數通過，無 regression |
| Unit Tests（`TZ=UTC`） | `TZ=UTC PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/ --ignore=tests/test_local_integration.py -q` | **658 passed** (13.36s) | 跨時區日期邊界全數通過 |
| Integration Tests（HTTP Stub + SQLite） | `PYTHONPATH=src /Users/yehhungwei/stock-agent/.venv/bin/pytest tests/test_local_integration.py -v`（於 `BypassSandbox=true` 執行，因 sandbox 阻擋 loopback bind） | **29 passed** (8.66s) | 含新增 `test_daily_news_push_non_trading_day_and_dedup_across_http_stub_and_sqlite` 全數通過 |
| JS 語法檢查 | `node --check src/agent/dashboard/static/workflows.js` | **JS syntax OK** | 無語法錯誤 |

---

## 3. 獨立重測輸出

### 3.1 `git status` 與 `git diff --stat`（Surgical Changes 確認）
共修改 8 個檔案（+684 / -104），無未追蹤髒檔，**未修改 `infra/template.yaml`**：
- `src/agent/dashboard/service.py` (+1)
- `src/agent/dashboard/static/workflows.js` (+6 / -6)
- `src/agent/db/backend.py` (+36 / -4)
- `src/agent/market_summary.py` (+167 / -67)
- `src/agent/prompts.py` (+56 / -2)
- `tests/test_local_integration.py` (+75)
- `tests/test_market_summary.py` (+325 / -25)
- `tests/test_prompts.py` (+18)

### 3.2 獨立 Python Smoke 驗證
```text
SMOKE 1 PASS: legacy migration + mark_news_pushed + insert_news preserves pushed_date
SMOKE 2 PASS: summary_system_prompt include_quotes=False (days_back=1 & 7)
SMOKE 3 PASS: hash isolation true=f30f50fc859babd6 false=nq:f30f50fc859babd6
SMOKE 4 PASS: DynamoDBBackend mark_news_pushed + no orphan item + insert_news preserves pushed_date
```
驗證涵蓋：
1. 舊版 SQLite `news` 表（無 `pushed_date` 欄位）開啟時自動 migration，`mark_news_pushed` 忽略不存在 headline，且重複 `insert_news` 不會洗掉 `pushed_date`。
2. `summary_system_prompt(1, include_quotes=False)` 與 `summary_system_prompt(7, include_quotes=False)` 的標題與日期區間規則正確切換。
3. `_news_ids_hash` 在 `include_quotes=True` vs `False` 時產出不同 key（`nq:` 前綴隔離）。
4. `DynamoDBBackend.mark_news_pushed` 遇到不存在的 headline 時因 `attribute_exists(headline)` 不建立 orphan item，且 `insert_news` 重複寫入不覆寫 `pushed_date`。

---

## 4. Findings

### 🔴 Critical
- 無。

### 🟡 Warnings
- 無。

### 🟢 Suggestions
- `push_daily_summary()` 先呼叫一次 `list_stored_news(days_back=1)` 檢查候選新聞，隨後 `generate_market_summary()` 內的 `select_news()` 會再呼叫一次 `list_stored_news(days_back=1)`（DynamoDB 端會多執行一次 `published-at-index` GSI Query）。考量每日僅執行一次且資料量極小，目前維持 `generate_market_summary` 簽章簡潔是合理的極簡取捨，無須為此過度抽象。

### ✅ What looks good
- **邊界防呆嚴謹**：標記已推播的是視窗內所有 `candidate_rows`，而非僅 `select_news` 截斷後的子集，徹底避免單一標的超過 `MAX_NEWS_PER_SYMBOL` 的舊聞在隔天冒出來觸發誤推。
- **零 IaC 變動與雙後端一致**：SQLite 自動平滑遷移欄位、DynamoDB 沿用既有 `NewsTable` 並加上 `attribute_exists(headline)` 保護，無需動到 CloudFormation/SAM。
- **快取與工具隔離清楚**：透過 `nq:` hash 前綴隔離非交易日純新聞版與手動完整版摘要快取，避免互相污染。
- **資安審查無虞**：SQLite 使用 parameterized query，DynamoDB 使用 `ExpressionAttributeValues`，無 SQL/NoSQL 注入風險，無新增 token/secret 暴露或記錄。

---

## 5. 最終結論

**`✅ Pass`** — 所有需求、邊界條件、雙後端一致性、資安檢查與測試套件（658 unit + 29 local integration + 4 independent smoke checks）全數通過，可交付合併。
