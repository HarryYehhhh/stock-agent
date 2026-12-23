"""Daily market summary: tech stocks + AI industry news, digested by Groq.

Flow: fetch raw English news from Finnhub and store it in the local SQLite
store (`news` table), then read the stored news back and ask the model to
synthesize a Traditional Chinese daily briefing (thematic summary, not
translation). Each generated summary is persisted in `market_summaries`
together with the source news ids so model output can be audited against
its inputs, and also serves as a cache keyed by (summary_date, days_back,
news_ids_hash): a repeat call with the same day's date, days_back and
selected news set returns the stored summary instead of calling Groq again
(ADR-0006 §3 revision, 2026-07-26).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from aws_lambda_powertools import Logger

from agent.agent import MODEL, TRACE_MAX_REPLY_CHARS, TRACE_TTL_SECONDS, _client, _truncate_text
from agent.config import finnhub_api_key
from agent.db.backend import get_backend
from agent.db.subscribers import get_all_active
from agent.prompts import summary_system_prompt
from agent.telegram_client import send_message
from agent.time_utils import NY_TZ, format_taipei_iso, taipei_today, to_taipei_date
from agent.tools._http import client
from agent.tools.news import is_headline_relevant, is_high_credibility_source, is_junk_headline
from agent.tools.quote import get_quote

log = Logger()

TECH_SYMBOLS = [
    "AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "META", "TSLA",
    "AVGO", "AMD", "TSM", "ORCL", "NFLX",
]

# Finnhub free tier has no index quotes (^GSPC etc. need a paid plan),
# so we track the standard ETF proxies instead.
INDEXES = [
    ("S&P 500", "SPY"),
    ("Nasdaq 100", "QQQ"),
    ("Dow Jones", "DIA"),
    ("Russell 2000", "IWM"),
]

MAX_STORE_PER_SYMBOL = 10
MAX_STORE_AI = 15
MAX_NEWS_PER_SYMBOL = 2
MAX_AI_NEWS = 8
MAX_SUMMARY_CHARS = 300

_AI_PATTERN = re.compile(
    r"\bAI\b|artificial intelligence|machine learning|large language model"
    r"|\bLLM\b|OpenAI|ChatGPT|Anthropic|Claude|\bGPT\b|Gemini|generative|copilot",
    re.IGNORECASE,
)


def _fetch_company_news(symbol: str, date_from: str, date_to: str) -> list[dict]:
    r = client().get(
        "/company-news",
        params={"symbol": symbol, "from": date_from, "to": date_to, "token": finnhub_api_key()},
    )
    r.raise_for_status()
    return r.json()


def _fetch_tech_news() -> list[dict]:
    r = client().get(
        "/news",
        params={"category": "technology", "token": finnhub_api_key()},
    )
    r.raise_for_status()
    return r.json()


def _published_at(item: dict) -> str | None:
    return format_taipei_iso(item.get("datetime"))


def _date_from(days_back: int) -> str:
    days_back = max(1, min(7, days_back))
    return (taipei_today() - timedelta(days=days_back)).isoformat()


def _fetch_market_holidays() -> list[dict]:
    r = client().get(
        "/stock/market-holiday",
        params={"exchange": "US", "token": finnhub_api_key()},
    )
    r.raise_for_status()
    return r.json().get("data", [])


def _ny_today() -> date:
    """Current New York calendar date. Notify time is 10:00 Asia/Taipei,
    i.e. 22:00 the prior US Eastern day — right after that session's close —
    so this identifies the session `_is_trading_day()` should check."""
    return datetime.now(NY_TZ).date()


def _is_trading_day(ny_date: date) -> bool:
    """Whether the US market session on `ny_date` (see `_ny_today()`) was a
    trading day. Weekends are always closed; a full-day Finnhub holiday
    (empty `tradingHour`) is closed too, but a half-day holiday (non-empty
    `tradingHour`) still trades. Finnhub failures fail open (treated as a
    trading day) so a flaky holiday check never silently drops the daily
    push."""
    if ny_date.weekday() >= 5:
        return False
    try:
        holidays = _fetch_market_holidays()
    except Exception as e:
        log.warning("market holiday check failed, treating as trading day: %s", e)
        return True
    iso = ny_date.isoformat()
    return not any(h.get("atDate") == iso and not h.get("tradingHour") for h in holidays)


def refresh_news(days_back: int = 1) -> int:
    """Fetch tech stock company news and AI-related tech news from Finnhub
    into the local store. Returns the number of newly inserted rows
    (duplicates by headline are ignored)."""
    date_from = _date_from(days_back)
    date_to = taipei_today().isoformat()

    items: list[dict] = []
    for symbol in TECH_SYMBOLS:
        try:
            fetched = _fetch_company_news(symbol, date_from, date_to)
        except Exception as e:
            log.warning("company news fetch failed for %s: %s", symbol, e)
            continue
        for it in fetched[:MAX_STORE_PER_SYMBOL]:
            headline = (it.get("headline") or "").strip()
            if not headline or is_junk_headline(headline):
                continue
            if not is_headline_relevant(symbol, headline):
                log.info("headline filtered as not about %s: %s", symbol, headline)
                continue
            published_at = _published_at(it)
            if published_at is None:
                log.info(
                    "company news dropped due to missing/invalid datetime (%s): %s",
                    symbol, headline,
                )
                continue
            pub_date = to_taipei_date(published_at)
            if pub_date is None or pub_date < date_from:
                log.info(
                    "company news dropped as older than %s (%s, published_at=%s): %s",
                    date_from, symbol, published_at, headline,
                )
                continue
            source = it.get("source")
            items.append({
                "category": "big7",
                "symbol": symbol,
                "headline": headline,
                "summary": (it.get("summary") or "")[:MAX_SUMMARY_CHARS],
                "url": it.get("url"),
                "published_at": published_at,
                "source": source,
                "high_credibility": is_high_credibility_source(source),
            })

    try:
        tech_items = _fetch_tech_news()
    except Exception as e:
        log.warning("tech news fetch failed: %s", e)
        tech_items = []
    picked = 0
    for it in tech_items:
        headline = (it.get("headline") or "").strip()
        summary = it.get("summary") or ""
        if not headline or is_junk_headline(headline):
            continue
        if not _AI_PATTERN.search(f"{headline} {summary}"):
            continue
        published_at = _published_at(it)
        if published_at is None:
            log.info("ai news dropped due to missing/invalid datetime: %s", headline)
            continue
        pub_date = to_taipei_date(published_at)
        if pub_date is None or pub_date < date_from:
            log.info(
                "ai news dropped as older than %s (published_at=%s): %s",
                date_from, published_at, headline,
            )
            continue
        source = it.get("source")
        items.append({
            "category": "ai",
            "symbol": None,
            "headline": headline,
            "summary": summary[:MAX_SUMMARY_CHARS],
            "url": it.get("url"),
            "published_at": published_at,
            "source": source,
            "high_credibility": is_high_credibility_source(source),
        })
        picked += 1
        if picked >= MAX_STORE_AI:
            break

    inserted = get_backend().insert_news(items)
    log.info("refresh_news: inserted %d new rows (days_back=%d)", inserted, days_back)
    return inserted


def list_stored_news(days_back: int = 1) -> list[dict]:
    """Stored news in the requested window, newest first (for inspection)."""
    return get_backend().list_news_since(_date_from(days_back))


def select_news(days_back: int = 1) -> dict:
    """Pick the news rows to feed the model: newest MAX_NEWS_PER_SYMBOL per
    tech symbol plus newest MAX_AI_NEWS AI items."""
    rows = list_stored_news(days_back)
    per_symbol: dict[str, int] = {}
    big7: list[dict] = []
    ai: list[dict] = []
    for row in rows:
        if row["category"] == "big7":
            count = per_symbol.get(row["symbol"], 0)
            if count < MAX_NEWS_PER_SYMBOL:
                per_symbol[row["symbol"]] = count + 1
                big7.append(row)
        elif row["category"] == "ai" and len(ai) < MAX_AI_NEWS:
            ai.append(row)
    return {"big7": big7, "ai": ai}


def _compute_date_range(news_items: list[dict]) -> str | None:
    """Actual coverage of the selected news' `published_at` dates (Asia/Taipei),
    as a single date (e.g. "2026-07-25") or a "from ~ to" range. None if there
    is no news."""
    dates = sorted({
        d
        for item in news_items
        if (d := to_taipei_date(item.get("published_at")))
    })
    if not dates:
        return None
    if dates[0] == dates[-1]:
        return dates[0]
    return f"{dates[0]} ~ {dates[-1]}"


def fetch_index_quotes() -> list[dict]:
    """Latest close and percent change for the major index ETF proxies.
    Symbols that fail to fetch are skipped."""
    quotes = []
    for name, symbol in INDEXES:
        try:
            q = get_quote(symbol)
        except Exception as e:
            log.warning("index quote fetch failed for %s: %s", symbol, e)
            continue
        if not q.get("current_price"):
            continue
        quotes.append({
            "name": name,
            "symbol": symbol,
            "close": q["current_price"],
            "change_percent": q["change_percent"],
        })
    return quotes


def fetch_stock_quotes(symbols: list[str]) -> list[dict]:
    """Latest close and percent change for each of `symbols`. Symbols that
    fail to fetch, or have no current_price, are skipped."""
    quotes = []
    for symbol in symbols:
        try:
            q = get_quote(symbol)
        except Exception as e:
            log.warning("stock quote fetch failed for %s: %s", symbol, e)
            continue
        if not q.get("current_price"):
            continue
        quotes.append({
            "symbol": symbol,
            "close": q["current_price"],
            "change_percent": q["change_percent"],
        })
    return quotes


def _format_index_block(quotes: list[dict]) -> str:
    lines = ["*📈 大盤收盤指標*（ETF 代理）"]
    for q in quotes:
        emoji = "🔴" if q["change_percent"] < 0 else "🟢"
        lines.append(
            f"{emoji} {q['name']} ({q['symbol']})："
            f"{q['close']:,.2f}（{q['change_percent']:+.2f}%）"
        )
    return "\n".join(lines)


def _format_news_item(it: dict) -> list[str]:
    headline = (it.get("headline") or "").strip()
    summary = (it.get("summary") or "").strip()
    pub_date = to_taipei_date(it.get("published_at"))
    source = (it.get("source") or "").strip()
    meta_parts = []
    if pub_date:
        meta_parts.append(f"[{pub_date}]")
    if source:
        meta_parts.append(f"({source})")
    prefix = f"{' '.join(meta_parts)} " if meta_parts else ""
    item_lines = [f"- {prefix}標題: {headline}"]
    if summary:
        item_lines.append(f"  摘要: {summary}")
    return item_lines


def _format_news_block(news: dict) -> str:
    lines = ["[科技股個股新聞]"]
    by_symbol: dict[str, list[dict]] = {}
    for it in news.get("big7", []):
        sym = it.get("symbol") or "其他"
        by_symbol.setdefault(sym, []).append(it)

    if not by_symbol:
        lines.append("（無個股新聞）")
    else:
        for sym, items in by_symbol.items():
            lines.append(f"\n### 【{sym} 新聞】")
            for it in items:
                lines.extend(_format_news_item(it))

    lines.append("\n[AI 產業新聞]")
    ai_items = news.get("ai", [])
    if not ai_items:
        lines.append("（無 AI 產業新聞）")
    else:
        for it in ai_items:
            lines.extend(_format_news_item(it))

    return "\n".join(lines)


def _news_ids_hash(news_ids: list) -> str:
    """Stable hash of a news id set, tolerant of both sqlite's int ids and
    DynamoDB's headline-string ids."""
    ids_str = sorted(str(news_id) for news_id in news_ids)
    return hashlib.sha256(json.dumps(ids_str).encode()).hexdigest()[:16]


def generate_market_summary(days_back: int = 1) -> dict:
    """Read stored news and return the Groq-synthesized daily summary.

    Call refresh_news() first to pull the latest news into the store. The
    generated summary is persisted with its source news ids for auditing and
    cached by (summary_date, days_back, news_ids_hash): a repeat call with
    the same day's date, days_back and selected news set returns the cached
    summary without calling Groq again (ADR-0006 §3 revision).
    """
    trace_start = time.perf_counter()
    trace_id = uuid.uuid4().hex[:12]
    trace_ts = datetime.now(timezone.utc).isoformat()

    select_started = time.perf_counter()
    news = select_news(days_back)
    select_ms = int((time.perf_counter() - select_started) * 1000)
    selected_news = news["big7"] + news["ai"]
    date_range = _compute_date_range(selected_news)

    evidence_preview = [
        {
            "symbol": str(it.get("symbol") or ""),
            "published_at": to_taipei_date(it.get("published_at"))
            or str(it.get("published_at") or ""),
            "source": str(it.get("source") or ""),
            "headline": _truncate_text(str(it.get("headline") or ""), 100),
        }
        for it in selected_news[:20]
    ]
    select_tool_entry: dict = {
        "iteration": 1,
        "name": "select_news",
        "args": json.dumps({"days_back": days_back}),
        "duration_ms": select_ms,
        "result_type": "dict",
        "result_size": len(selected_news),
        "ok": True,
        "evidence_preview": evidence_preview,
    }
    if date_range:
        select_tool_entry["date_range"] = date_range

    def _save_summary_trace(
        outcome: str,
        summary_text: str,
        iterations: int,
        usage_by_iteration: list[dict],
    ) -> None:
        total_ms = int((time.perf_counter() - trace_start) * 1000)
        prompt_tokens = sum(u.get("prompt", 0) for u in usage_by_iteration)
        completion_tokens = sum(u.get("completion", 0) for u in usage_by_iteration)
        trace = {
            "chat_id": "__market_summary__",
            "ts": trace_ts,
            "trace_id": trace_id,
            "user_message": f"market_summary(days_back={days_back})",
            "fast_path": False,
            "playbook_hits": [],
            "history_msg_count": 0,
            "history_char_count": 0,
            "tools": [select_tool_entry],
            "iterations": iterations,
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
            "usage_by_iteration": usage_by_iteration,
            "total_ms": total_ms,
            "outcome": outcome,
            "reply": _truncate_text(summary_text, TRACE_MAX_REPLY_CHARS),
            "reply_char_count": len(summary_text),
            "model": MODEL,
            "ttl": int(time.time()) + TRACE_TTL_SECONDS,
            "bucket": "trace",
        }
        try:
            get_backend().save_trace(trace)
        except Exception:
            log.warning(
                "save_trace failed for market_summary trace_id=%s", trace_id, exc_info=True
            )

    if not news["big7"] and not news["ai"]:
        indexes = fetch_index_quotes()
        index_block = _format_index_block(indexes) if indexes else ""
        summary = "本地儲存中沒有這個區間的科技股或 AI 新聞，請先執行新聞抓取。"
        if index_block:
            summary = f"{index_block}\n\n{summary}"
        _save_summary_trace("no_news", summary, iterations=0, usage_by_iteration=[])
        return {"summary": summary, "news": news, "indexes": indexes, "date_range": date_range}

    summary_date = taipei_today().isoformat()
    news_ids = [it["id"] for it in selected_news]
    news_ids_hash = _news_ids_hash(news_ids)
    backend = get_backend()
    cached = backend.get_cached_market_summary(summary_date, days_back, news_ids_hash)
    if cached is not None:
        log.info(
            "market summary cache hit (date=%s days_back=%d hash=%s), skipping Groq call",
            summary_date, days_back, news_ids_hash,
        )
        _save_summary_trace("cache_hit", cached["summary"], iterations=0, usage_by_iteration=[])
        return {
            "summary": cached["summary"],
            "summary_id": cached.get("id"),
            "news": news,
            "indexes": [],
            "date_range": date_range,
        }

    indexes = fetch_index_quotes()
    index_block = _format_index_block(indexes) if indexes else ""
    index_lines = "\n".join(
        f"- {q['name']} ({q['symbol']}): 收盤 {q['close']}, 漲跌 {q['change_percent']:+.2f}%"
        for q in indexes
    ) or "（大盤數據暫時無法取得）"
    stock_quotes = fetch_stock_quotes(TECH_SYMBOLS)
    stock_lines = "\n".join(
        f"- {q['symbol']}: 收盤 {q['close']}, 漲跌 {q['change_percent']:+.2f}%"
        for q in stock_quotes
    ) or "（個股報價暫時無法取得）"
    # days_back<=1 keeps the original user_content verbatim when news are fresh
    # (production's daily cron always calls this with days_back=1 via
    # push_daily_summary and pushes the result unmodified to subscribers).
    # When all selected news are older than summary_date (e.g. sync failure or
    # delay), explicitly annotate the actual date_range so the model does not
    # package stale items as today's latest news.
    latest_news_date = date_range.split(" ~ ")[-1] if date_range else None
    if days_back <= 1:
        period_desc = "每日"
        if latest_news_date and latest_news_date < summary_date:
            coverage_clause = (
                f"（注意：目前資料庫最新新聞日期僅至 {latest_news_date}，"
                f"實際涵蓋日期：{date_range}，皆早於今日 {summary_date}；"
                "請在摘要中明確註明實際資料日期，嚴禁將舊聞表述為「本日／今日最新」）"
            )
        else:
            coverage_clause = ""
        index_label = "[大盤收盤]"
    else:
        period_desc = f"過去 {days_back} 天"
        coverage_clause = (
            f"（實際涵蓋日期：{date_range}），並在摘要中註明這份資料涵蓋的日期區間"
            "；大盤收盤數據是當日漲跌幅，不是這段期間的漲跌幅，摘要中提到指數數字時"
            "須標註為「當日」，不得表述成整段期間的變化"
        )
        index_label = "[大盤收盤（當日漲跌）]"
    user_content = (
        f"今天日期是 {summary_date}。"
        f"以下是大盤收盤數據、科技股個股報價與過去 {days_back} 天的新聞資料{coverage_clause}，"
        f"請產出{period_desc}市場摘要：\n\n"
        f"{index_label}\n{index_lines}\n\n"
        f"[科技股個股報價]\n{stock_lines}\n\n"
        f"{_format_news_block(news)}"
    )
    llm_started = time.perf_counter()
    llm_started_at = datetime.now(timezone.utc).isoformat()
    response = _client().chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": summary_system_prompt(days_back)},
            {"role": "user", "content": user_content},
        ],
        temperature=0.5,
    )
    llm_ms = int((time.perf_counter() - llm_started) * 1000)
    usage = getattr(response, "usage", None)
    prompt_tokens = (getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
    completion_tokens = (getattr(usage, "completion_tokens", 0) or 0) if usage else 0
    if usage:
        log.info(
            "groq usage (market summary): input=%s output=%s",
            prompt_tokens,
            completion_tokens,
        )
    summary = (response.choices[0].message.content or "").strip()
    if index_block:
        summary = f"{index_block}\n\n{summary}"
    summary_id = backend.insert_market_summary(
        summary, news_ids, summary_date, days_back, news_ids_hash
    )
    _save_summary_trace(
        "completed",
        summary,
        iterations=1,
        usage_by_iteration=[
            {
                "iteration": 1,
                "started_at": llm_started_at,
                "duration_ms": llm_ms,
                "prompt": prompt_tokens,
                "completion": completion_tokens,
                "action": "final_reply",
            }
        ],
    )
    return {
        "summary": summary,
        "summary_id": summary_id,
        "news": news,
        "indexes": indexes,
        "date_range": date_range,
    }


def push_daily_summary(refresh: bool = True) -> None:
    """CLI/cron entry: optionally refresh tech stock / AI news, generate the daily
    summary, then push it to every active subscriber not already notified for
    today. Skips the push (but still generates) when there is no news to
    summarize. A single subscriber's send failure does not stop the others
    and does not mark that subscriber notified, so a retry can resend to
    them without re-sending to already-notified subscribers (ADR-0007 §4).

    `refresh=False` skips `refresh_news` (used by the cloud notify-mode
    stage, which runs after a separate sync-mode stage already refreshed the
    news); the default `refresh=True` keeps local `make daily-summary`
    behavior unchanged.

    Skips entirely (no refresh, no generation, no push) on days the US
    market didn't trade — see `_is_trading_day()`."""
    ny_date = _ny_today()
    if not _is_trading_day(ny_date):
        log.info("not a US trading day, skip market summary (ny_date=%s)", ny_date.isoformat())
        return
    if refresh:
        refresh_news(days_back=1)
    result = generate_market_summary(days_back=1)

    summary_date = taipei_today().isoformat()
    if not result["news"]["big7"] and not result["news"]["ai"]:
        log.info("no news to summarize, skip push (date=%s)", summary_date)
        return

    subscribers = get_all_active()
    if not subscribers:
        log.info("no active subscribers, skip push (date=%s)", summary_date)
        return

    backend = get_backend()
    sent = 0
    for chat_id in subscribers:
        if backend.summary_notified(chat_id, summary_date):
            continue
        try:
            send_message(chat_id, result["summary"])
        except Exception:
            log.exception("failed to push market summary to %s", chat_id)
            continue
        backend.mark_summary_notified(chat_id, summary_date)
        sent += 1
    log.info("push_daily_summary: pushed to %d/%d active subscribers", sent, len(subscribers))


if __name__ == "__main__":
    push_daily_summary()
