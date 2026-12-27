/* Declarative workflow blueprints (100% aligned with Python source & SAM IaC)
 * plus evaluateTracePath(task, trace) highlighting engine.
 * Works both in browser (window.WorkflowBlueprints) and Node.js (module.exports).
 */
(function (root) {
  "use strict";

  var WORKFLOWS = {
    market_summary: {
      id: "market_summary",
      label: "每日新聞摘要",
      chatId: "__market_summary__",
      subtitle:
        "08:00 同步 12 檔科技股與 AI 新聞 → 10:00 美股交易日檢查、新聞挑選／快取、大盤與個股報價、Groq 彙整與 Telegram 推播",
      stages: [
        {
          id: "ms_stage_sync",
          title: "08:00 同步階段",
          sub: 'EventBridge {"mode":"sync"}',
          nodes: ["ms_fetch_company_news", "ms_fetch_tech_news", "ms_insert_news"],
        },
        {
          id: "ms_stage_gate",
          title: "10:00 交易日閘道",
          sub: 'EventBridge {"mode":"notify"}',
          nodes: ["ms_check_trading_day"],
        },
        {
          id: "ms_stage_generate",
          title: "10:00 摘要生成",
          sub: "generate_market_summary",
          nodes: ["ms_select_news_cache", "ms_fetch_quotes", "ms_groq_synthesize"],
        },
        {
          id: "ms_stage_push",
          title: "10:00 推播落地",
          sub: "push_daily_summary",
          nodes: ["ms_push_subscribers"],
        },
      ],
      nodes: {
        ms_fetch_company_news: {
          id: "ms_fetch_company_news",
          stage: "08:00 同步階段",
          title: "抓取 12 檔科技股新聞",
          summary:
            "對 TECH_SYMBOLS（AAPL, MSFT, GOOGL, AMZN, NVDA, META, TSLA, AVGO, AMD, TSM, ORCL, NFLX）逐檔向 Finnhub 抓取最近新聞，每檔最多保留 10 則並執行 4 重過濾（空白/junk、標題相關性、缺漏時間、過期新聞）。",
          file: "src/agent/market_summary.py",
          func: "refresh_news() -> _fetch_company_news()",
          schedule: "每日 08:00 Asia/Taipei（或本機 make daily-summary refresh=True）",
          tables: ["earnings-agent-news（寫入準備）"],
          apis: ["Finnhub GET /company-news"],
          cacheOrEarlyStop: "單檔抓取失敗不中斷其餘標的，記錄 failed_symbols 並降級為 sync_partial_error。",
          outcomes: ["sync_completed", "sync_partial_error", "sync_empty"],
          toolNames: ["fetch_company_news"],
          writesTrace: true,
        },
        ms_fetch_tech_news: {
          id: "ms_fetch_tech_news",
          stage: "08:00 同步階段",
          title: "抓取 AI 產業新聞",
          summary:
            "向 Finnhub 抓取一般科技新聞後，以 _AI_PATTERN 正則篩選 AI / LLM / OpenAI / Anthropic / Gemini 等關鍵字，最多保留 15 則並套用時間與 junk 過濾。",
          file: "src/agent/market_summary.py",
          func: "refresh_news() -> _fetch_tech_news()",
          schedule: "每日 08:00 Asia/Taipei",
          tables: ["earnings-agent-news（寫入準備）"],
          apis: ["Finnhub GET /news?category=technology"],
          cacheOrEarlyStop: "API 失敗不中斷主流程，將 tech_error 寫入 Trace 並標記 sync_partial_error。",
          outcomes: ["sync_completed", "sync_partial_error"],
          toolNames: ["fetch_tech_news"],
          writesTrace: true,
        },
        ms_insert_news: {
          id: "ms_insert_news",
          stage: "08:00 同步階段",
          title: "寫入新聞快取表",
          summary:
            "將過濾後的個股與 AI 新聞以 headline 為主鍵寫入快取表（重複標題自動略過），TTL 14 天，並記錄實際涵蓋日期區間 date_range。",
          file: "src/agent/market_summary.py",
          func: "backend.insert_news(items)",
          schedule: "每日 08:00 Asia/Taipei",
          tables: ["earnings-agent-news（PK headline, GSI published-at-index, TTL 14d）"],
          apis: ["無外部 API"],
          cacheOrEarlyStop: "候選新聞為 0 筆時寫入 sync_empty；DB 寫入拋例外時寫入 sync_error 後重拋。",
          outcomes: ["sync_completed", "sync_empty", "sync_partial_error", "sync_error"],
          toolNames: ["insert_news"],
          writesTrace: true,
        },
        ms_check_trading_day: {
          id: "ms_check_trading_day",
          stage: "10:00 交易日閘道",
          title: "美股交易日檢查",
          summary:
            "以美東日期 _ny_today()（台灣 10:00 對應美東前一日 22:00 收盤後）判斷是否為美股交易日：交易日輸出完整版（含大盤 ETF + 12 檔科技股報價 + 新聞）；非交易日（週末或 Finnhub 全日休市）略過大盤與個股報價，僅整理純新聞摘要。",
          file: "src/agent/market_summary.py",
          func: "push_daily_summary() -> _is_trading_day(_ny_today())",
          schedule: "每日 10:00 Asia/Taipei（NotifySchedule）",
          tables: ["earnings-agent-traces"],
          apis: ["Finnhub GET /stock/market-holiday?exchange=US"],
          cacheOrEarlyStop: "Finnhub 查詢失敗採 fail-open 視為交易日；非交易日不早停，改以純新聞模式生成摘要（歷史 Trace 仍相容 non_trading_day）。",
          outcomes: ["non_trading_day", "push_completed", "push_no_news", "push_no_new_news", "push_no_subscribers", "push_already_notified", "push_partial_error"],
          toolNames: ["check_trading_day"],
          writesTrace: true,
        },
        ms_select_news_cache: {
          id: "ms_select_news_cache",
          stage: "10:00 摘要生成",
          title: "挑選新聞與摘要快取檢查",
          summary:
            "讀取時間窗內最新新聞（每檔最多 2 則 + AI 最多 8 則），計算 news_ids_hash 查詢 (summary_date, days_back, news_ids_hash) 快取，避免相同素材重複呼叫 Groq。",
          file: "src/agent/market_summary.py",
          func: "generate_market_summary() -> select_news() / get_cached_market_summary()",
          schedule: "每日 10:00 Asia/Taipei（或 Agent 呼叫 get_market_summary 工具）",
          tables: [
            "earnings-agent-news（GSI published-at-index；DynamoDB 另借 bucket='market_summary' 存快取）",
            "SQLite: news + market_summaries",
          ],
          apis: ["無外部 API"],
          cacheOrEarlyStop: "無新聞時早停 no_news（仍抓大盤報價）；快取命中立即早停 cache_hit，跳過報價與 Groq。",
          outcomes: ["cache_hit", "no_news", "completed", "groq_error"],
          toolNames: ["select_news"],
          writesTrace: true,
        },
        ms_fetch_quotes: {
          id: "ms_fetch_quotes",
          stage: "10:00 摘要生成",
          title: "抓取大盤 ETF 與 12 檔報價",
          summary:
            "先抓取四大指數 ETF 代理報價（SPY, QQQ, DIA, IWM），再抓取 12 檔 TECH_SYMBOLS 最新收盤與漲跌幅，供 Groq 摘要與頂部指數區塊使用。",
          file: "src/agent/market_summary.py",
          func: "fetch_index_quotes() + fetch_stock_quotes(TECH_SYMBOLS)",
          schedule: "僅在摘要快取未命中時執行",
          tables: ["無"],
          apis: ["Finnhub GET /quote（透過 tools/quote.py::get_quote）"],
          cacheOrEarlyStop: "摘要 cache_hit 時略過；單檔報價失敗會跳過該檔，若全部失敗則該工具標記 ok=False。",
          outcomes: ["completed", "no_news", "groq_error"],
          toolNames: ["fetch_index_quotes", "fetch_stock_quotes"],
          writesTrace: true,
        },
        ms_groq_synthesize: {
          id: "ms_groq_synthesize",
          stage: "10:00 摘要生成",
          title: "Groq 摘要生成與快取寫入",
          summary:
            "組合大盤數據、12 檔科技股報價與精選新聞呼叫 Groq（openai/gpt-oss-120b, temperature=0.5）產出繁體中文主題摘要，並寫入快取（TTL 2 天）。",
          file: "src/agent/market_summary.py",
          func: "generate_market_summary() -> _client().chat.completions.create() + insert_market_summary()",
          schedule: "僅在有新聞且摘要快取未命中時執行",
          tables: ["earnings-agent-news（bucket='market_summary', TTL 2d） / SQLite market_summaries"],
          apis: ["Groq Chat Completions API（openai/gpt-oss-120b）"],
          cacheOrEarlyStop: "Groq 例外時寫入 groq_error Trace（含 status_code 與遮罩錯誤）後重拋。",
          outcomes: ["completed", "groq_error"],
          toolNames: [],
          writesTrace: true,
        },
        ms_push_subscribers: {
          id: "ms_push_subscribers",
          stage: "10:00 推播落地",
          title: "去重檢查與 Telegram 推播",
          summary:
            "讀取所有活躍訂閱者，逐一檢查 summary_notified 去重後發送 Telegram 推播並寫入 mark_summary_notified（TTL 30 天）。單一訂閱者失敗不影響其餘訂閱者且不標記已通知。",
          file: "src/agent/market_summary.py",
          func: "push_daily_summary() -> get_all_active() / send_message() / mark_summary_notified()",
          schedule: "每日 10:00 Asia/Taipei（NotifySchedule）",
          tables: [
            "earnings-agent-subscribers",
            "earnings-agent-earnings-notifications（TTL 30d）",
          ],
          apis: ["Telegram Bot API /sendMessage"],
          cacheOrEarlyStop: "無新聞（push_no_news）、候選新聞皆已推送過（push_no_new_news）、無訂閱者（push_no_subscribers）或全已通知（push_already_notified）皆早停；部分失敗記 push_partial_error。",
          outcomes: ["push_completed", "push_no_news", "push_no_new_news", "push_no_subscribers", "push_already_notified", "push_partial_error"],
          toolNames: ["push_subscribers"],
          writesTrace: true,
        },
      },
      edges: [
        { from: "ms_fetch_company_news", to: "ms_fetch_tech_news" },
        { from: "ms_fetch_tech_news", to: "ms_insert_news" },
        { from: "ms_insert_news", to: "ms_select_news_cache", dashed: true },
        { from: "ms_check_trading_day", to: "ms_select_news_cache" },
        { from: "ms_select_news_cache", to: "ms_fetch_quotes" },
        { from: "ms_fetch_quotes", to: "ms_groq_synthesize" },
        { from: "ms_groq_synthesize", to: "ms_push_subscribers" },
        { from: "ms_select_news_cache", to: "ms_push_subscribers", dashed: true },
      ],
    },

    agent: {
      id: "agent",
      label: "Agent 問答",
      chatId: null,
      subtitle:
        "Telegram Webhook → SQS 解耦 → Processor（指令／10 分鐘 Replay）→ Watchlist 範圍、Fast-Path、Playbook BM25／離題攔截 → Groq 10 輪工具迴圈 → 回覆",
      stages: [
        {
          id: "ag_stage_ingress",
          title: "前置入口（不寫 Trace）",
          sub: "Webhook + SQS + Processor",
          nodes: ["ag_webhook_sqs", "ag_processor_routing"],
        },
        {
          id: "ag_stage_prellm",
          title: "Pre-LLM 路由",
          sub: "run_agent() 前置保護",
          nodes: ["ag_watchlist_fast_path", "ag_playbook_offtopic"],
        },
        {
          id: "ag_stage_loop",
          title: "Tool-Use 推理迴圈",
          sub: "Groq + 5 大工具",
          nodes: ["ag_groq_loop", "ag_tool_exec"],
        },
        {
          id: "ag_stage_finalize",
          title: "落地與回覆",
          sub: "Trace + DB + Telegram",
          nodes: ["ag_finalize_reply"],
        },
      ],
      nodes: {
        ag_webhook_sqs: {
          id: "ag_webhook_sqs",
          stage: "前置入口（不寫 Trace）",
          title: "Webhook 驗證、去重、限流與 SQS",
          summary:
            "驗證 X-Telegram-Bot-Api-Secret-Token、依 update_id 條件寫入去重、檢查每 chat_id 分鐘窗（3 則）與日窗（15 則）限流後投遞至 SQS 佇列，1 秒內回 200 避免 Telegram 逾時。",
          file: "src/agent/webhook_handler.py",
          func: "handler(event, context)",
          schedule: "Telegram Webhook 即時觸發（Lambda 10s timeout）",
          tables: [
            "earnings-agent-processed-updates（TTL 1h）",
            "earnings-agent-rate-limits（2m / 26h TTL）",
          ],
          apis: ["AWS SQS SendMessage（含 DLQ 3 次重試、14 天保留）", "Telegram send_plain_message（超限提示）"],
          cacheOrEarlyStop: "本節點不寫 Trace；限流表異常時採 fail-open；CLI / 內部呼叫（chat_id='__none__'）不經此入口。",
          outcomes: ["（前置入口，不獨立寫入 Trace）"],
          toolNames: [],
          writesTrace: false,
        },
        ag_processor_routing: {
          id: "ag_processor_routing",
          stage: "前置入口（不寫 Trace）",
          title: "指令路由、Replay 與歷史載入",
          summary:
            "處理斜線指令（/start, /help, /subscribe, /unsubscribe, /watchlist, /watch, /unwatch, /correct），檢查 10 分鐘內同題 Replay，否則載入歷史對話（最多 10 則 / 6000 字）交給 run_agent()。",
          file: "src/agent/processor_handler.py",
          func: "_process_update(body)",
          schedule: "SQS 觸發（Lambda 300s timeout）",
          tables: [
            "earnings-agent-conversations（TTL 30d）",
            "earnings-agent-subscribers",
            "earnings-agent-watchlist",
            "earnings-agent-corrections（TTL 90d）",
          ],
          apis: ["Telegram send_typing_action / send_message"],
          cacheOrEarlyStop: "斜線指令與 10 分鐘內同題 Replay 直接回覆不呼叫 LLM；本節點不獨立寫入 Trace。",
          outcomes: ["（前置入口，不獨立寫入 Trace）"],
          toolNames: [],
          writesTrace: false,
        },
        ag_watchlist_fast_path: {
          id: "ag_watchlist_fast_path",
          stage: "Pre-LLM 路由",
          title: "Watchlist 載入與 Fast-Path 捷徑",
          summary:
            "載入使用者追蹤清單作為系統範圍約束（空清單完全封鎖財報查詢與快徑）；若問題符合「<TICKER> 財報日期」高信心模式，直接查未來 90 天財報回覆，完全跳過 Groq。",
          file: "src/agent/agent.py + src/agent/fast_path.py",
          func: "run_agent() -> get_watchlist() + try_fast_answer()",
          schedule: "每次進入 run_agent() 時執行",
          tables: ["earnings-agent-watchlist", "earnings-agent-earnings-calendar"],
          apis: ["Finnhub GET /calendar/earnings（透過 get_earnings_calendar）"],
          cacheOrEarlyStop: "命中 Fast-Path 立即早停（outcome=fast_path, 0 LLM tokens）；查詢失敗或語意模糊則回落正常 LLM 流程。",
          outcomes: ["fast_path"],
          toolNames: [],
          writesTrace: true,
        },
        ag_playbook_offtopic: {
          id: "ag_playbook_offtopic",
          stage: "Pre-LLM 路由",
          title: "Playbook BM25 預注入與離題攔截",
          summary:
            "僅針對「當次問題」執行 BM25 檢索（防歷史汙染）：比對 knowledge/playbooks（top_k=2, MIN_SCORE=3.5）注入系統指引；若無 playbook 命中且命中 exceptions/off-topic（>= 3.5）則直接攔截。",
          file: "src/agent/agent.py + src/agent/knowledge/retrieval.py",
          func: "_retrieve_playbook_hits() + _is_off_topic()",
          schedule: "Fast-Path 未命中時執行",
          tables: ["本地知識庫 knowledge/playbooks/*.md & knowledge/exceptions/*.md"],
          apis: ["無外部 API"],
          cacheOrEarlyStop: "無 playbook 命中且判定離題時早停（outcome=off_topic），直接回覆「非美股相關問題無法回答」。",
          outcomes: ["off_topic"],
          toolNames: [],
          writesTrace: true,
        },
        ag_groq_loop: {
          id: "ag_groq_loop",
          stage: "Tool-Use 推理迴圈",
          title: "Groq LLM 推理迴圈（最多 10 輪）",
          summary:
            "呼叫 Groq openai/gpt-oss-120b（temperature=0.7）進行最多 MAX_TOOL_LOOPS=10 輪推理；遇到 tool_use_failed 自動引導模型修正參數重試最多 3 次。",
          file: "src/agent/agent.py",
          func: "run_agent() -> _client().chat.completions.create()",
          schedule: "通過 Pre-LLM 路由後執行",
          tables: ["無"],
          apis: ["Groq Chat Completions API（openai/gpt-oss-120b）"],
          cacheOrEarlyStop: "413/429/5xx 記 groq_error；tool_use_failed 超限記 tool_use_failed_exhausted；超過 10 輪記 loop_exceeded。",
          outcomes: ["completed", "groq_error", "tool_use_failed_exhausted", "loop_exceeded"],
          toolNames: [],
          writesTrace: true,
        },
        ag_tool_exec: {
          id: "ag_tool_exec",
          stage: "Tool-Use 推理迴圈",
          title: "5 大工具執行與短路保護",
          summary:
            "透過 _run_tool() 執行模型請求之工具：get_earnings_calendar、get_stock_news、get_quote、get_market_summary、search_knowledge_base。已知工具執行失敗立即短路，防止模型捏造數據。",
          file: "src/agent/agent.py + src/agent/tools/*",
          func: "_run_tool(name, tool_input)",
          schedule: "當 LLM 回傳 tool_calls 時執行",
          tables: ["earnings-agent-earnings-calendar", "earnings-agent-news", "本地 knowledge/*.md"],
          apis: ["Finnhub API（calendar / company-news / quote）"],
          cacheOrEarlyStop: "已知工具發生例外立刻短路為 tool_error；未知工具名稱錯誤會回傳給模型自行修正重試。",
          outcomes: ["tool_error", "completed"],
          toolNames: [
            "get_earnings_calendar",
            "get_stock_news",
            "get_quote",
            "get_market_summary",
            "search_knowledge_base",
          ],
          writesTrace: true,
        },
        ag_finalize_reply: {
          id: "ag_finalize_reply",
          stage: "落地與回覆",
          title: "Trace 落地、對話持久化與回覆",
          summary:
            "run_agent() 出口呼叫 finalize() 寫入請求 Trace（失敗僅記 warning 不影響回覆），隨後 processor 持久化對話紀錄並透過 Telegram（4000 字分段 + 純文字降級）送出。",
          file: "src/agent/agent.py + src/agent/processor_handler.py + src/agent/telegram_client.py",
          func: "finalize() -> save_trace(); save_message() + send_message()",
          schedule: "每次請求結束時執行",
          tables: [
            "earnings-agent-traces（TTL 30d）",
            "earnings-agent-conversations（TTL 30d）",
          ],
          apis: ["Telegram Bot API /sendMessage"],
          cacheOrEarlyStop: "reply 上限 4000 字；save_trace() 失敗被安全吞掉以確保不干擾使用者回覆。",
          outcomes: ["completed", "fast_path", "off_topic", "tool_error", "groq_error", "tool_use_failed_exhausted", "loop_exceeded"],
          toolNames: [],
          writesTrace: true,
        },
      },
      edges: [
        { from: "ag_webhook_sqs", to: "ag_processor_routing" },
        { from: "ag_processor_routing", to: "ag_watchlist_fast_path" },
        { from: "ag_watchlist_fast_path", to: "ag_playbook_offtopic" },
        { from: "ag_watchlist_fast_path", to: "ag_finalize_reply", dashed: true },
        { from: "ag_playbook_offtopic", to: "ag_groq_loop" },
        { from: "ag_playbook_offtopic", to: "ag_finalize_reply", dashed: true },
        { from: "ag_groq_loop", to: "ag_tool_exec" },
        { from: "ag_tool_exec", to: "ag_groq_loop", dashed: true },
        { from: "ag_groq_loop", to: "ag_finalize_reply" },
        { from: "ag_tool_exec", to: "ag_finalize_reply", dashed: true },
      ],
    },

    earnings_reminder: {
      id: "earnings_reminder",
      label: "財報提醒",
      chatId: "__earnings_reminder__",
      subtitle:
        "08:00 同步活躍訂閱者 Watchlist 未來 30 天財報日並清理改期舊列 → 10:00 查當日財報、鮮度檢查、逐訂閱者去重、新聞佐證、個股摘要快取／生成與推播",
      stages: [
        {
          id: "er_stage_sync",
          title: "08:00 財報同步",
          sub: "sync_earnings()",
          nodes: ["er_load_symbols", "er_fetch_calendar", "er_cleanup_stale"],
        },
        {
          id: "er_stage_query",
          title: "10:00 篩選與去重",
          sub: "_notify_local()",
          nodes: ["er_query_earnings", "er_dedup_subscribers"],
        },
        {
          id: "er_stage_summary",
          title: "10:00 摘要與佐證",
          sub: "_company_summary()",
          nodes: ["er_fetch_company_news", "er_company_summary"],
        },
        {
          id: "er_stage_push",
          title: "10:00 推播與標記",
          sub: "Telegram + Dedup",
          nodes: ["er_push_notify"],
        },
      ],
      nodes: {
        er_load_symbols: {
          id: "er_load_symbols",
          stage: "08:00 財報同步",
          title: "讀取活躍訂閱者 Watchlist 標的",
          summary:
            "聯集查詢所有 active 訂閱者的追蹤股票清單（跨訂閱者去重，每檔只抓一次），作為未來 30 天財報同步標的集合。",
          file: "src/agent/scheduler_handler.py",
          func: "sync_earnings() -> backend.get_active_watchlist_symbols()",
          schedule: "每日 08:00 Asia/Taipei（SyncSchedule / make sync-earnings）",
          tables: ["earnings-agent-subscribers", "earnings-agent-watchlist"],
          apis: ["無外部 API"],
          cacheOrEarlyStop: "無活躍訂閱者或追蹤清單皆空時早停 sync_empty；DB 失敗記 sync_error 後重拋。",
          outcomes: ["sync_completed", "sync_empty", "sync_partial_error", "sync_error"],
          toolNames: ["load_watchlist_symbols"],
          writesTrace: true,
        },
        er_fetch_calendar: {
          id: "er_fetch_calendar",
          stage: "08:00 財報同步",
          title: "逐檔抓取未來 30 天財報日",
          summary:
            "逐一呼叫 get_earnings_calendar(today, today+30d, symbol) 向 Finnhub 取得最新財報行事曆並 upsert 進快取表（TTL 45 天）。",
          file: "src/agent/scheduler_handler.py + src/agent/tools/earnings.py",
          func: "sync_earnings() -> get_earnings_calendar()",
          schedule: "每日 08:00 Asia/Taipei",
          tables: ["earnings-agent-earnings-calendar（TTL 45d）"],
          apis: ["Finnhub GET /calendar/earnings"],
          cacheOrEarlyStop: "單檔失敗不中斷其他標的，納入回傳 failed 清單並使 Trace outcome 標為 sync_partial_error。",
          outcomes: ["sync_completed", "sync_partial_error"],
          toolNames: ["fetch_earnings_calendar"],
          writesTrace: true,
        },
        er_cleanup_stale: {
          id: "er_cleanup_stale",
          stage: "08:00 財報同步",
          title: "清理改期殘留舊財報列",
          summary:
            "對抓取成功的標的刪除快取中不再存在於 Finnhub 最新清單的舊財報日期（防止公司改期後在舊日期誤發提醒）。",
          file: "src/agent/scheduler_handler.py",
          func: "backend.delete_earnings_calendar_except(symbol, keep_dates, today)",
          schedule: "每日 08:00 Asia/Taipei",
          tables: ["earnings-agent-earnings-calendar"],
          apis: ["無外部 API"],
          cacheOrEarlyStop: "清理失敗只記錄 cleanup_failed（Trace 標 sync_partial_error），不阻擋其餘標的且不影響 sync_earnings 回傳值。",
          outcomes: ["sync_completed", "sync_partial_error"],
          toolNames: ["cleanup_stale_earnings"],
          writesTrace: true,
        },
        er_query_earnings: {
          id: "er_query_earnings",
          stage: "10:00 篩選與去重",
          title: "查詢當日財報與快取鮮度檢查",
          summary:
            "以台灣當日日期 taipei_today()（10:00 UTC+8 = 02:00 UTC 對應美股當日財報日）透過 GSI 查當日財報列，並檢查快取是否超過 24 小時未更新（_is_stale 成立時附加警語）。",
          file: "src/agent/scheduler_handler.py",
          func: "_notify_local(target_date) -> get_watchlist_earnings_for_date() + _is_stale()",
          schedule: "每日 10:00 Asia/Taipei（NotifySchedule / make notify-earnings）",
          tables: ["earnings-agent-earnings-calendar（GSI earning-date-index）"],
          apis: ["無外部 API"],
          cacheOrEarlyStop: "當日無符合標的早停 notify_no_earnings；查詢拋例外記 notify_error 並重拋觸發告警。",
          outcomes: ["notify_no_earnings", "notify_already_notified", "notify_completed", "notify_partial_error", "notify_error"],
          toolNames: ["query_watchlist_earnings"],
          writesTrace: true,
        },
        er_dedup_subscribers: {
          id: "er_dedup_subscribers",
          stage: "10:00 篩選與去重",
          title: "逐訂閱者去重篩選未通知標的",
          summary:
            "依訂閱者分組並查詢 earnings-notifications（key={symbol}#{earning_date}），濾掉已推播過的標的以確保重跑冪等。",
          file: "src/agent/scheduler_handler.py",
          func: "backend.unnotified_symbols(chat_id, symbols, target_date)",
          schedule: "有當日財報列時執行",
          tables: ["earnings-agent-earnings-notifications"],
          apis: ["無外部 API"],
          cacheOrEarlyStop: "所有訂閱者皆已通知時早停 notify_already_notified，不抓新聞也不呼叫 Groq。",
          outcomes: ["notify_already_notified", "notify_completed", "notify_partial_error", "notify_error"],
          toolNames: ["check_unnotified"],
          writesTrace: true,
        },
        er_fetch_company_news: {
          id: "er_fetch_company_news",
          stage: "10:00 摘要與佐證",
          title: "抓取近 7 天個股新聞（防幻覺）",
          summary:
            "僅在個股摘要快取未命中時，抓取近 7 天最多 3 則個股新聞（單篇摘要限 150 字）注入 prompt，防止模型憑空捏造產品或新聞。",
          file: "src/agent/scheduler_handler.py",
          func: "_fetch_company_news_context(symbol, max_items=3)",
          schedule: "僅在個股摘要 cache miss 時執行",
          tables: ["無"],
          apis: ["Finnhub GET /company-news（透過 get_stock_news）"],
          cacheOrEarlyStop: "全數命中 company-summaries 快取時完全略過；新聞抓取失敗則安全降級為「（近期無相關新聞）」。",
          outcomes: ["notify_completed", "notify_partial_error"],
          toolNames: ["fetch_company_news"],
          writesTrace: true,
        },
        er_company_summary: {
          id: "er_company_summary",
          stage: "10:00 摘要與佐證",
          title: "個股前瞻摘要快取／Groq 生成",
          summary:
            "優先讀取 company-summaries 跨訂閱者共用快取（TTL 30 天）；未命中時呼叫 run_agent(COMPANY_PROMPT_TEMPLATE, [])（該呼叫本身另寫入 chat_id='__none__' Trace）並寫入快取。",
          file: "src/agent/scheduler_handler.py",
          func: "_company_summary(backend, row, target_date)",
          schedule: "有待通知訂閱者時執行",
          tables: ["earnings-agent-company-summaries（TTL 30d）"],
          apis: ["Groq API（透過 run_agent(prompt, [])）"],
          cacheOrEarlyStop: "全快取命中標記 early_stop；若例外或回傳 NON_CACHEABLE_FALLBACK_MESSAGES 則降級原始財報數據且不快取（notify_partial_error）。",
          outcomes: ["notify_completed", "notify_partial_error", "notify_error"],
          toolNames: ["generate_company_summaries"],
          writesTrace: true,
        },
        er_push_notify: {
          id: "er_push_notify",
          stage: "10:00 推播與標記",
          title: "Telegram 推播與標記已通知",
          summary:
            "將各訂閱者所追蹤標的的摘要（及過期警語）組合送出 Telegram，成功後寫入 mark_notified（TTL 30 天）。單一訂閱者發送失敗不標記，下次重試可補發。",
          file: "src/agent/scheduler_handler.py",
          func: "send_message() + backend.mark_notified()",
          schedule: "有待通知訂閱者時執行",
          tables: ["earnings-agent-earnings-notifications（TTL 30d）"],
          apis: ["Telegram Bot API /sendMessage"],
          cacheOrEarlyStop: "部分訂閱者發送失敗記 notify_partial_error；mark_notified DB 例外先寫 notify_error Trace 再重拋。",
          outcomes: ["notify_completed", "notify_partial_error", "notify_error"],
          toolNames: ["push_earnings_notifications"],
          writesTrace: true,
        },
      },
      edges: [
        { from: "er_load_symbols", to: "er_fetch_calendar" },
        { from: "er_fetch_calendar", to: "er_cleanup_stale" },
        { from: "er_cleanup_stale", to: "er_query_earnings", dashed: true },
        { from: "er_query_earnings", to: "er_dedup_subscribers" },
        { from: "er_dedup_subscribers", to: "er_fetch_company_news" },
        { from: "er_dedup_subscribers", to: "er_company_summary", dashed: true },
        { from: "er_fetch_company_news", to: "er_company_summary" },
        { from: "er_company_summary", to: "er_push_notify" },
      ],
    },
  };

  function indexToolsByName(trace) {
    var map = Object.create(null);
    var tools = Array.isArray(trace && trace.tools) ? trace.tools : [];
    for (var i = 0; i < tools.length; i++) {
      var t = tools[i];
      if (t && t.name) {
        if (!map[t.name]) {
          map[t.name] = [];
        }
        map[t.name].push(t);
      }
    }
    return map;
  }

  function firstTool(toolMap, name) {
    var list = toolMap[name];
    return list && list.length > 0 ? list[0] : null;
  }

  /**
   * Evaluate node states for a given workflow task and trace payload.
   * Returns a map of { [nodeId]: "success" | "early_stop" | "error" | "skipped" }
   * strictly aligned with Spec section 7.3.
   */
  function evaluateTracePath(task, trace) {
    if (!trace || !WORKFLOWS[task]) {
      return {};
    }
    var outcome = String(trace.outcome || "");
    var userMsg = String(trace.user_message || "");
    var chatId = String(trace.chat_id || "");
    var tools = Array.isArray(trace.tools) ? trace.tools : [];
    var toolMap = indexToolsByName(trace);

    if (task === "market_summary") {
      var isSync = outcome.indexOf("sync_") === 0 || userMsg.indexOf("refresh_news") === 0;
      var isPush =
        outcome === "non_trading_day" ||
        outcome.indexOf("push_") === 0 ||
        userMsg === "push_daily_summary";
      var isGen = !isSync && !isPush;

      var fetchCompTool = firstTool(toolMap, "fetch_company_news");
      var fetchTechTool = firstTool(toolMap, "fetch_tech_news");
      var insertNewsTool = firstTool(toolMap, "insert_news");
      var idxQuoteTool = firstTool(toolMap, "fetch_index_quotes");
      var stockQuoteTool = firstTool(toolMap, "fetch_stock_quotes");

      var res = {
        ms_fetch_company_news: "skipped",
        ms_fetch_tech_news: "skipped",
        ms_insert_news: "skipped",
        ms_check_trading_day: "skipped",
        ms_select_news_cache: "skipped",
        ms_fetch_quotes: "skipped",
        ms_groq_synthesize: "skipped",
        ms_push_subscribers: "skipped",
      };

      if (isSync) {
        res.ms_fetch_company_news = fetchCompTool
          ? fetchCompTool.ok === false
            ? "error"
            : "success"
          : "skipped";
        res.ms_fetch_tech_news = fetchTechTool
          ? fetchTechTool.ok === false
            ? "error"
            : "success"
          : "skipped";
        if (outcome === "sync_error" || (insertNewsTool && insertNewsTool.ok === false)) {
          res.ms_insert_news = "error";
        } else if (outcome === "sync_empty") {
          res.ms_insert_news = "early_stop";
        } else {
          res.ms_insert_news = "success";
        }
      } else if (isPush) {
        res.ms_check_trading_day = outcome === "non_trading_day" ? "early_stop" : "success";
        if (outcome === "non_trading_day") {
          res.ms_push_subscribers = "skipped";
        } else if (outcome === "push_completed") {
          res.ms_push_subscribers = "success";
        } else if (
          outcome === "push_no_news" ||
          outcome === "push_no_new_news" ||
          outcome === "push_no_subscribers" ||
          outcome === "push_already_notified"
        ) {
          res.ms_push_subscribers = "early_stop";
        } else if (outcome === "push_partial_error") {
          res.ms_push_subscribers = "error";
        } else {
          res.ms_push_subscribers = "error";
        }
      } else if (isGen) {
        res.ms_select_news_cache =
          outcome === "cache_hit" || outcome === "no_news" ? "early_stop" : "success";

        if (outcome === "cache_hit") {
          res.ms_fetch_quotes = "skipped";
        } else if (!idxQuoteTool && !stockQuoteTool) {
          res.ms_fetch_quotes = "skipped";
        } else if (
          (idxQuoteTool && idxQuoteTool.ok === false) ||
          (stockQuoteTool && stockQuoteTool.ok === false)
        ) {
          res.ms_fetch_quotes = "error";
        } else {
          res.ms_fetch_quotes = "success";
        }

        if (outcome === "completed") {
          res.ms_groq_synthesize = "success";
        } else if (outcome === "groq_error") {
          res.ms_groq_synthesize = "error";
        } else {
          res.ms_groq_synthesize = "skipped";
        }
      }
      return res;
    }

    if (task === "agent") {
      var isInternal = chatId === "__none__";
      var isFastPath = outcome === "fast_path" || Boolean(trace.fast_path);
      var isOffTopic = outcome === "off_topic";
      var anyToolFailed = tools.some(function (t) {
        return t && t.ok === false;
      });
      var llmErrorOutcomes = {
        groq_error: true,
        tool_use_failed_exhausted: true,
        loop_exceeded: true,
      };

      var agRes = {
        ag_webhook_sqs: isInternal ? "skipped" : "success",
        ag_processor_routing: isInternal ? "skipped" : "success",
        ag_watchlist_fast_path: isFastPath ? "early_stop" : "success",
        ag_playbook_offtopic: isFastPath
          ? "skipped"
          : isOffTopic
          ? "early_stop"
          : "success",
        ag_groq_loop: "skipped",
        ag_tool_exec: "skipped",
        ag_finalize_reply: "error",
      };

      if (!isFastPath && !isOffTopic) {
        if (llmErrorOutcomes[outcome]) {
          agRes.ag_groq_loop = "error";
        } else if (Number(trace.iterations || 0) > 0) {
          agRes.ag_groq_loop = "success";
        }
      }

      if (tools.length > 0) {
        agRes.ag_tool_exec =
          outcome === "tool_error" || anyToolFailed ? "error" : "success";
      }

      if (outcome === "completed") {
        agRes.ag_finalize_reply = "success";
      } else if (isFastPath || isOffTopic) {
        agRes.ag_finalize_reply = "early_stop";
      } else {
        agRes.ag_finalize_reply = "error";
      }
      return agRes;
    }

    if (task === "earnings_reminder") {
      var isErSync =
        outcome.indexOf("sync_") === 0 || userMsg.indexOf("sync_earnings") === 0;
      var loadTool = firstTool(toolMap, "load_watchlist_symbols");
      var fetchCalTool = firstTool(toolMap, "fetch_earnings_calendar");
      var cleanupTool = firstTool(toolMap, "cleanup_stale_earnings");
      var queryTool = firstTool(toolMap, "query_watchlist_earnings");
      var dedupTool = firstTool(toolMap, "check_unnotified");
      var newsTool = firstTool(toolMap, "fetch_company_news");
      var summaryTool = firstTool(toolMap, "generate_company_summaries");
      var pushTool = firstTool(toolMap, "push_earnings_notifications");

      var erRes = {
        er_load_symbols: "skipped",
        er_fetch_calendar: "skipped",
        er_cleanup_stale: "skipped",
        er_query_earnings: "skipped",
        er_dedup_subscribers: "skipped",
        er_fetch_company_news: "skipped",
        er_company_summary: "skipped",
        er_push_notify: "skipped",
      };

      if (isErSync) {
        if (outcome === "sync_error" || (loadTool && loadTool.ok === false)) {
          erRes.er_load_symbols = "error";
        } else if (outcome === "sync_empty") {
          erRes.er_load_symbols = "early_stop";
        } else {
          erRes.er_load_symbols = "success";
        }
      }

      if (fetchCalTool) {
        erRes.er_fetch_calendar = fetchCalTool.ok === false ? "error" : "success";
      }
      if (cleanupTool) {
        if (cleanupTool.ok === false) {
          erRes.er_cleanup_stale = "error";
        } else {
          var cleanupPreview = String(cleanupTool.summary_preview || "");
          var cleanupArgsStr = formatToolArgs(cleanupTool.args, 500);
          var noCleanupAttempted =
            Number(cleanupTool.result_size || 0) === 0 &&
            (/cleaned=0\/0\b/.test(cleanupPreview) ||
              /"attempted"\s*:\s*0\b/.test(cleanupArgsStr));
          erRes.er_cleanup_stale = noCleanupAttempted ? "skipped" : "success";
        }
      }

      if (queryTool) {
        if (queryTool.ok === false) {
          erRes.er_query_earnings = "error";
        } else if (outcome === "notify_no_earnings") {
          erRes.er_query_earnings = "early_stop";
        } else {
          erRes.er_query_earnings = "success";
        }
      }

      if (dedupTool) {
        if (dedupTool.ok === false) {
          erRes.er_dedup_subscribers = "error";
        } else if (outcome === "notify_already_notified") {
          erRes.er_dedup_subscribers = "early_stop";
        } else {
          erRes.er_dedup_subscribers = "success";
        }
      }

      if (newsTool) {
        erRes.er_fetch_company_news = newsTool.ok === false ? "error" : "success";
      }

      if (summaryTool) {
        if (summaryTool.ok === false) {
          erRes.er_company_summary = "error";
        } else {
          var preview = String(summaryTool.summary_preview || "");
          var cacheMatch = /cache_hit=(\d+)/.exec(preview);
          var genMatch = /generated=(\d+)/.exec(preview);
          var fbMatch = /fallback=(\d+)/.exec(preview);
          var cacheHits = cacheMatch ? Number(cacheMatch[1]) : 0;
          var generated = genMatch ? Number(genMatch[1]) : 0;
          var fallbacks = fbMatch ? Number(fbMatch[1]) : 0;
          if (cacheHits > 0 && generated === 0 && fallbacks === 0) {
            erRes.er_company_summary = "early_stop";
          } else {
            erRes.er_company_summary = "success";
          }
        }
      }

      if (pushTool) {
        if (pushTool.ok === false || outcome === "notify_error") {
          erRes.er_push_notify = "error";
        } else {
          erRes.er_push_notify = "success";
        }
      }
      return erRes;
    }

    return {};
  }

  function classifyOutcomeTone(outcome) {
    var val = String(outcome || "");
    if (
      val === "completed" ||
      val === "sync_completed" ||
      val === "push_completed" ||
      val === "notify_completed"
    ) {
      return "success";
    }
    if (
      val === "cache_hit" ||
      val === "no_news" ||
      val === "non_trading_day" ||
      val === "fast_path" ||
      val === "off_topic" ||
      val === "sync_empty" ||
      val === "push_no_news" ||
      val === "push_no_new_news" ||
      val === "push_no_subscribers" ||
      val === "push_already_notified" ||
      val === "notify_no_earnings" ||
      val === "notify_already_notified"
    ) {
      return "early_stop";
    }
    return "error";
  }

  function formatToolArgs(args, maxChars) {
    var limit = typeof maxChars === "number" && maxChars > 3 ? maxChars : 220;
    if (args === null || args === undefined) {
      return "";
    }
    var text;
    if (typeof args === "string") {
      text = args;
    } else {
      try {
        text = JSON.stringify(args);
      } catch (_e) {
        text = String(args);
      }
    }
    if (text.length <= limit) {
      return text;
    }
    return text.slice(0, limit - 3) + "...";
  }

  function formatPlaybookHit(hit) {
    if (typeof hit === "string") {
      return hit;
    }
    if (hit && typeof hit === "object") {
      var label = hit.source || hit.file || hit.path || hit.name || "?";
      if (typeof hit.score === "number" && isFinite(hit.score)) {
        return label + " (" + hit.score.toFixed(2) + ")";
      }
      if (hit.score !== undefined && hit.score !== null && hit.score !== "") {
        return label + " (" + String(hit.score) + ")";
      }
      return String(label);
    }
    return String(hit || "?");
  }

  function normalizeUsage(rawUsage) {
    var u = rawUsage && typeof rawUsage === "object" ? rawUsage : {};
    var prompt = Number(
      u.prompt_tokens !== undefined && u.prompt_tokens !== null
        ? u.prompt_tokens
        : u.prompt !== undefined && u.prompt !== null
        ? u.prompt
        : u.input_tokens || 0
    );
    var completion = Number(
      u.completion_tokens !== undefined && u.completion_tokens !== null
        ? u.completion_tokens
        : u.completion !== undefined && u.completion !== null
        ? u.completion
        : u.output_tokens || 0
    );
    var total = Number(
      u.total_tokens !== undefined && u.total_tokens !== null
        ? u.total_tokens
        : u.total !== undefined && u.total !== null
        ? u.total
        : prompt + completion
    );
    return {
      prompt_tokens: isFinite(prompt) ? prompt : 0,
      completion_tokens: isFinite(completion) ? completion : 0,
      total_tokens: isFinite(total) ? total : 0,
    };
  }

  function shellQuote(value) {
    return "'" + String(value === null || value === undefined ? "" : value).replace(/'/g, "'\\''") + "'";
  }

  function formatCompactTaipeiTs(tsTaipei) {
    var text = String(tsTaipei || "-");
    // "2026-12-25 10:00:05" -> "12-25 10:00:05" for compact table cells
    if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}/.test(text)) {
      return text.slice(5, 19);
    }
    return text;
  }

  var exported = {
    WORKFLOWS: WORKFLOWS,
    TASK_ORDER: ["market_summary", "agent", "earnings_reminder"],
    evaluateTracePath: evaluateTracePath,
    classifyOutcomeTone: classifyOutcomeTone,
    formatToolArgs: formatToolArgs,
    formatPlaybookHit: formatPlaybookHit,
    normalizeUsage: normalizeUsage,
    shellQuote: shellQuote,
    formatCompactTaipeiTs: formatCompactTaipeiTs,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = exported;
  } else {
    root.WorkflowBlueprints = exported;
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
