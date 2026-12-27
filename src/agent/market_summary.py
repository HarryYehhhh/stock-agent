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

from agent.agent import (
    MODEL,
    TRACE_MAX_REPLY_CHARS,
    TRACE_MAX_SUMMARY_PREVIEW_CHARS,
    TRACE_TTL_SECONDS,
    _client,
    _sanitize_error,
    _truncate_error,
    _truncate_text,
)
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


def _save_pipeline_trace(
    *,
    trace_id: str,
    trace_ts: str,
    trace_start: float,
    user_message: str,
    outcome: str,
    reply: str,
    tools: list[dict],
    iterations: int = 0,
    usage_by_iteration: list[dict] | None = None,
) -> None:
    """Persist a pure-observability trace under chat_id='__market_summary__'.

    Failures are logged and swallowed so tracing never affects pipeline output.
    """
    usage_entries = usage_by_iteration or []
    total_ms = int((time.perf_counter() - trace_start) * 1000)
    prompt_tokens = sum(u.get("prompt", 0) for u in usage_entries)
    completion_tokens = sum(u.get("completion", 0) for u in usage_entries)
    sanitized_reply = _sanitize_error(reply)
    trace = {
        "chat_id": "__market_summary__",
        "ts": trace_ts,
        "trace_id": trace_id,
        "user_message": user_message,
        "fast_path": False,
        "playbook_hits": [],
        "history_msg_count": 0,
        "history_char_count": 0,
        "tools": tools,
        "iterations": iterations,
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
        "usage_by_iteration": usage_entries,
        "total_ms": total_ms,
        "outcome": outcome,
        "reply": _truncate_text(sanitized_reply, TRACE_MAX_REPLY_CHARS),
        "reply_char_count": len(sanitized_reply),
        "model": MODEL,
        "ttl": int(time.time()) + TRACE_TTL_SECONDS,
        "bucket": "trace",
    }
    try:
        get_backend().save_trace(trace)
    except Exception:
        log.warning(
            "save_trace failed for %s trace_id=%s", user_message, trace_id, exc_info=True
        )


def _index_quotes_tool_entry(indexes: list[dict], duration_ms: int) -> dict:
    if indexes:
        preview = ", ".join(
            f"{q['symbol']} {q['close']:.2f} ({q['change_percent']:+.2f}%)"
            for q in indexes
        )
    else:
        preview = "無法取得大盤報價"
    return {
        "iteration": 1,
        "name": "fetch_index_quotes",
        "args": "{}",
        "duration_ms": duration_ms,
        "result_type": "list",
        "result_size": len(indexes),
        "ok": bool(indexes),
        "summary_preview": _truncate_text(
            _sanitize_error(preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        ),
    }


def _stock_quotes_tool_entry(stock_quotes: list[dict], duration_ms: int) -> dict:
    fetched_syms = {q["symbol"] for q in stock_quotes}
    missing = [s for s in TECH_SYMBOLS if s not in fetched_syms]
    preview = f"{len(stock_quotes)}/{len(TECH_SYMBOLS)}"
    if missing:
        preview += f" (missing: {', '.join(missing)})"
    return {
        "iteration": 1,
        "name": "fetch_stock_quotes",
        "args": json.dumps({"symbols": len(TECH_SYMBOLS)}),
        "duration_ms": duration_ms,
        "result_type": "list",
        "result_size": len(stock_quotes),
        "ok": bool(stock_quotes),
        "summary_preview": _truncate_text(
            _sanitize_error(preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        ),
    }


def refresh_news(days_back: int = 1) -> int:
    """Fetch tech stock company news and AI-related tech news from Finnhub
    into the local store. Returns the number of newly inserted rows
    (duplicates by headline are ignored)."""
    trace_start = time.perf_counter()
    trace_id = uuid.uuid4().hex[:12]
    trace_ts = datetime.now(timezone.utc).isoformat()
    user_message = f"refresh_news(days_back={days_back})"

    date_from = _date_from(days_back)
    date_to = taipei_today().isoformat()

    items: list[dict] = []

    company_started = time.perf_counter()
    failed_symbols: list[str] = []
    first_company_err: str | None = None
    company_raw = 0
    company_drop_junk = 0
    company_drop_irrel = 0
    company_drop_nodate = 0
    company_drop_stale = 0
    company_kept = 0
    for symbol in TECH_SYMBOLS:
        try:
            fetched = _fetch_company_news(symbol, date_from, date_to)
        except Exception as e:
            log.warning("company news fetch failed for %s: %s", symbol, e)
            failed_symbols.append(symbol)
            if first_company_err is None:
                first_company_err = f"{symbol}: {e}"
            continue
        for it in fetched[:MAX_STORE_PER_SYMBOL]:
            company_raw += 1
            headline = (it.get("headline") or "").strip()
            if not headline or is_junk_headline(headline):
                company_drop_junk += 1
                continue
            if not is_headline_relevant(symbol, headline):
                company_drop_irrel += 1
                log.info("headline filtered as not about %s: %s", symbol, headline)
                continue
            published_at = _published_at(it)
            if published_at is None:
                company_drop_nodate += 1
                log.info(
                    "company news dropped due to missing/invalid datetime (%s): %s",
                    symbol, headline,
                )
                continue
            pub_date = to_taipei_date(published_at)
            if pub_date is None or pub_date < date_from:
                company_drop_stale += 1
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
            company_kept += 1
    company_ms = int((time.perf_counter() - company_started) * 1000)
    company_preview = (
        f"ok={len(TECH_SYMBOLS) - len(failed_symbols)}/{len(TECH_SYMBOLS)}, "
        f"kept={company_kept}/{company_raw} "
        f"(drop: junk={company_drop_junk}, irrel={company_drop_irrel}, "
        f"nodate={company_drop_nodate}, stale={company_drop_stale})"
    )
    if failed_symbols:
        company_preview += f", failed=[{', '.join(failed_symbols)}]"
    company_tool_entry: dict = {
        "iteration": 1,
        "name": "fetch_company_news",
        "args": json.dumps({"symbols": len(TECH_SYMBOLS), "date_from": date_from, "date_to": date_to}),
        "duration_ms": company_ms,
        "result_type": "list",
        "result_size": company_kept,
        "ok": len(failed_symbols) == 0,
        "summary_preview": _truncate_text(
            _sanitize_error(company_preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        ),
    }
    if failed_symbols:
        err_detail = (
            f"failed={','.join(failed_symbols)}; {first_company_err}"
            if first_company_err
            else f"failed={','.join(failed_symbols)}"
        )
        company_tool_entry["error"] = _truncate_error(err_detail)

    tech_started = time.perf_counter()
    tech_error: str | None = None
    try:
        tech_items = _fetch_tech_news()
    except Exception as e:
        log.warning("tech news fetch failed: %s", e)
        tech_error = _truncate_error(str(e))
        tech_items = []
    tech_raw = 0
    tech_drop_junk = 0
    tech_drop_non_ai = 0
    tech_drop_nodate = 0
    tech_drop_stale = 0
    picked = 0
    for it in tech_items:
        tech_raw += 1
        headline = (it.get("headline") or "").strip()
        summary = it.get("summary") or ""
        if not headline or is_junk_headline(headline):
            tech_drop_junk += 1
            continue
        if not _AI_PATTERN.search(f"{headline} {summary}"):
            tech_drop_non_ai += 1
            continue
        published_at = _published_at(it)
        if published_at is None:
            tech_drop_nodate += 1
            log.info("ai news dropped due to missing/invalid datetime: %s", headline)
            continue
        pub_date = to_taipei_date(published_at)
        if pub_date is None or pub_date < date_from:
            tech_drop_stale += 1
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
    tech_ms = int((time.perf_counter() - tech_started) * 1000)
    tech_tool_entry: dict = {
        "iteration": 1,
        "name": "fetch_tech_news",
        "args": json.dumps({"date_from": date_from}),
        "duration_ms": tech_ms,
        "result_type": "list",
        "result_size": picked,
        "ok": tech_error is None,
    }
    if tech_error is not None:
        tech_tool_entry["error"] = tech_error
    else:
        tech_preview = (
            f"kept={picked}/{tech_raw} "
            f"(drop: junk={tech_drop_junk}, non_ai={tech_drop_non_ai}, "
            f"nodate={tech_drop_nodate}, stale={tech_drop_stale})"
        )
        tech_tool_entry["summary_preview"] = _truncate_text(
            _sanitize_error(tech_preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        )

    insert_started = time.perf_counter()
    try:
        inserted = get_backend().insert_news(items)
    except Exception as e:
        insert_ms = int((time.perf_counter() - insert_started) * 1000)
        err_text = _truncate_error(str(e))
        insert_tool_entry = {
            "iteration": 1,
            "name": "insert_news",
            "args": json.dumps({"candidates": len(items)}),
            "duration_ms": insert_ms,
            "result_type": "int",
            "result_size": 0,
            "ok": False,
            "error": err_text,
        }
        _save_pipeline_trace(
            trace_id=trace_id,
            trace_ts=trace_ts,
            trace_start=trace_start,
            user_message=user_message,
            outcome="sync_error",
            reply=f"新聞寫入失敗：{err_text}",
            tools=[company_tool_entry, tech_tool_entry, insert_tool_entry],
        )
        raise

    insert_ms = int((time.perf_counter() - insert_started) * 1000)
    date_range = _compute_date_range(items)
    insert_preview = f"candidates={len(items)}, inserted={inserted}, duplicates={len(items) - inserted}"
    insert_tool_entry = {
        "iteration": 1,
        "name": "insert_news",
        "args": json.dumps({"candidates": len(items)}),
        "duration_ms": insert_ms,
        "result_type": "int",
        "result_size": inserted,
        "ok": True,
        "summary_preview": _truncate_text(
            _sanitize_error(insert_preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        ),
    }
    if date_range:
        insert_tool_entry["date_range"] = date_range

    if failed_symbols or tech_error is not None:
        outcome = "sync_partial_error"
    elif len(items) == 0:
        outcome = "sync_empty"
    else:
        outcome = "sync_completed"
    failed_part = ", ".join(failed_symbols) if failed_symbols else "無"
    tech_part = "；AI 科技新聞抓取失敗" if tech_error is not None else ""
    reply = (
        f"同步完成：候選 {len(items)} 則、新寫入 {inserted} 則"
        f"（日期區間 {date_range or '無'}），失敗標的：{failed_part}{tech_part}"
    )
    _save_pipeline_trace(
        trace_id=trace_id,
        trace_ts=trace_ts,
        trace_start=trace_start,
        user_message=user_message,
        outcome=outcome,
        reply=reply,
        tools=[company_tool_entry, tech_tool_entry, insert_tool_entry],
    )
    log.info("refresh_news: inserted %d new rows (days_back=%d)", inserted, days_back)
    return inserted


def list_stored_news(days_back: int = 1) -> list[dict]:
    """Stored news in the requested window, newest first (for inspection)."""
    return get_backend().list_news_since(_date_from(days_back))


def select_news(
    days_back: int = 1, *, exclude_pushed_before: str | None = None
) -> dict:
    """Pick the news rows to feed the model: newest MAX_NEWS_PER_SYMBOL per
    tech symbol plus newest MAX_AI_NEWS AI items.

    When `exclude_pushed_before` (YYYY-MM-DD) is set, rows that were already
    pushed on an earlier date (`pushed_date` is set and != `exclude_pushed_before`)
    are excluded. Rows pushed on `exclude_pushed_before` itself remain eligible
    so same-day retries for failed subscribers still see the same news set."""
    rows = list_stored_news(days_back)
    if exclude_pushed_before is not None:
        rows = [
            row
            for row in rows
            if not row.get("pushed_date") or row["pushed_date"] == exclude_pushed_before
        ]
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


def _news_ids_hash(news_ids: list, *, include_quotes: bool = True) -> str:
    """Stable hash of a news id set, tolerant of both sqlite's int ids and
    DynamoDB's headline-string ids. When `include_quotes=False` (non-trading-day
    news-only summary), prefixes the hash with `nq:` so it never collides with
    an on-demand full summary cached for the same day and news set."""
    ids_str = sorted(str(news_id) for news_id in news_ids)
    digest = hashlib.sha256(json.dumps(ids_str).encode()).hexdigest()[:16]
    return digest if include_quotes else f"nq:{digest}"


def generate_market_summary(
    days_back: int = 1,
    *,
    include_quotes: bool = True,
    exclude_pushed_before: str | None = None,
) -> dict:
    """Read stored news and return the Groq-synthesized daily summary.

    Call refresh_news() first to pull the latest news into the store. The
    generated summary is persisted with its source news ids for auditing and
    cached by (summary_date, days_back, news_ids_hash): a repeat call with
    the same day's date, days_back and selected news set returns the cached
    summary without calling Groq again (ADR-0006 §3 revision).

    When `include_quotes=False` (non-trading days: weekends / US market
    holidays), skips index and stock quote fetches and synthesizes a pure
    news-only summary.
    """
    trace_start = time.perf_counter()
    trace_id = uuid.uuid4().hex[:12]
    trace_ts = datetime.now(timezone.utc).isoformat()

    select_started = time.perf_counter()
    news = select_news(days_back, exclude_pushed_before=exclude_pushed_before)
    select_ms = int((time.perf_counter() - select_started) * 1000)
    selected_news = news["big7"] + news["ai"]
    date_range = _compute_date_range(selected_news)

    evidence_preview = [
        {
            "symbol": str(it.get("symbol") or ""),
            "published_at": to_taipei_date(it.get("published_at"))
            or str(it.get("published_at") or ""),
            "source": str(it.get("source") or ""),
            "headline": _truncate_text(_sanitize_error(str(it.get("headline") or "")), 100),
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

    user_message = f"market_summary(days_back={days_back})"

    if not news["big7"] and not news["ai"]:
        summary = "本地儲存中沒有這個區間的科技股或 AI 新聞，請先執行新聞抓取。"
        if include_quotes:
            idx_started = time.perf_counter()
            indexes = fetch_index_quotes()
            idx_ms = int((time.perf_counter() - idx_started) * 1000)
            index_tool_entry = _index_quotes_tool_entry(indexes, idx_ms)
            index_block = _format_index_block(indexes) if indexes else ""
            if index_block:
                summary = f"{index_block}\n\n{summary}"
            no_news_tools = [select_tool_entry, index_tool_entry]
        else:
            indexes = []
            no_news_tools = [select_tool_entry]
        _save_pipeline_trace(
            trace_id=trace_id,
            trace_ts=trace_ts,
            trace_start=trace_start,
            user_message=user_message,
            outcome="no_news",
            reply=summary,
            tools=no_news_tools,
        )
        return {"summary": summary, "news": news, "indexes": indexes, "date_range": date_range}

    summary_date = taipei_today().isoformat()
    news_ids = [it["id"] for it in selected_news]
    news_ids_hash = _news_ids_hash(news_ids, include_quotes=include_quotes)
    backend = get_backend()
    cached = backend.get_cached_market_summary(summary_date, days_back, news_ids_hash)
    if cached is not None:
        log.info(
            "market summary cache hit (date=%s days_back=%d hash=%s), skipping Groq call",
            summary_date, days_back, news_ids_hash,
        )
        _save_pipeline_trace(
            trace_id=trace_id,
            trace_ts=trace_ts,
            trace_start=trace_start,
            user_message=user_message,
            outcome="cache_hit",
            reply=cached["summary"],
            tools=[select_tool_entry],
        )
        return {
            "summary": cached["summary"],
            "summary_id": cached.get("id"),
            "news": news,
            "indexes": [],
            "date_range": date_range,
        }

    if include_quotes:
        idx_started = time.perf_counter()
        indexes = fetch_index_quotes()
        idx_ms = int((time.perf_counter() - idx_started) * 1000)
        index_tool_entry = _index_quotes_tool_entry(indexes, idx_ms)
        index_block = _format_index_block(indexes) if indexes else ""
        index_lines = "\n".join(
            f"- {q['name']} ({q['symbol']}): 收盤 {q['close']}, 漲跌 {q['change_percent']:+.2f}%"
            for q in indexes
        ) or "（大盤數據暫時無法取得）"

        stock_started = time.perf_counter()
        stock_quotes = fetch_stock_quotes(TECH_SYMBOLS)
        stock_ms = int((time.perf_counter() - stock_started) * 1000)
        stock_tool_entry = _stock_quotes_tool_entry(stock_quotes, stock_ms)
        stock_lines = "\n".join(
            f"- {q['symbol']}: 收盤 {q['close']}, 漲跌 {q['change_percent']:+.2f}%"
            for q in stock_quotes
        ) or "（個股報價暫時無法取得）"
        all_tools = [select_tool_entry, index_tool_entry, stock_tool_entry]
    else:
        indexes = []
        index_block = ""
        all_tools = [select_tool_entry]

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
        if include_quotes:
            coverage_clause = (
                f"（實際涵蓋日期：{date_range}），並在摘要中註明這份資料涵蓋的日期區間"
                "；大盤收盤數據是當日漲跌幅，不是這段期間的漲跌幅，摘要中提到指數數字時"
                "須標註為「當日」，不得表述成整段期間的變化"
            )
        else:
            coverage_clause = (
                f"（實際涵蓋日期：{date_range}），並在摘要中註明這份資料涵蓋的日期區間"
            )
        index_label = "[大盤收盤（當日漲跌）]"

    if include_quotes:
        user_content = (
            f"今天日期是 {summary_date}。"
            f"以下是大盤收盤數據、科技股個股報價與過去 {days_back} 天的新聞資料{coverage_clause}，"
            f"請產出{period_desc}市場摘要：\n\n"
            f"{index_label}\n{index_lines}\n\n"
            f"[科技股個股報價]\n{stock_lines}\n\n"
            f"{_format_news_block(news)}"
        )
    else:
        user_content = (
            f"今天日期是 {summary_date}（非美股交易日，無大盤與個股收盤報價）。"
            f"以下是過去 {days_back} 天的新聞資料{coverage_clause}，"
            f"請產出{period_desc}科技股與 AI 新聞摘要：\n\n"
            f"{_format_news_block(news)}"
        )
    llm_started = time.perf_counter()
    llm_started_at = datetime.now(timezone.utc).isoformat()
    try:
        response = _client().chat.completions.create(
            model=MODEL,
            messages=[
                {
                    "role": "system",
                    "content": summary_system_prompt(days_back, include_quotes=include_quotes),
                },
                {"role": "user", "content": user_content},
            ],
            temperature=0.5,
        )
    except Exception as e:
        llm_ms = int((time.perf_counter() - llm_started) * 1000)
        err_text = _truncate_error(str(e))
        _save_pipeline_trace(
            trace_id=trace_id,
            trace_ts=trace_ts,
            trace_start=trace_start,
            user_message=user_message,
            outcome="groq_error",
            reply=f"Groq 呼叫失敗：{err_text}",
            tools=all_tools,
            iterations=1,
            usage_by_iteration=[
                {
                    "iteration": 1,
                    "started_at": llm_started_at,
                    "duration_ms": llm_ms,
                    "prompt": 0,
                    "completion": 0,
                    "action": "error",
                    "event": "groq_error",
                    "status_code": getattr(e, "status_code", None),
                    "error": err_text,
                }
            ],
        )
        raise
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
    _save_pipeline_trace(
        trace_id=trace_id,
        trace_ts=trace_ts,
        trace_start=trace_start,
        user_message=user_message,
        outcome="completed",
        reply=summary,
        tools=all_tools,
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
    summary from unpushed news, then push it to every active subscriber not
    already notified for today.

    Runs every day (including weekends and US market holidays):
    - On US trading days (`_is_trading_day(_ny_today()) == True`): includes
      index ETF proxies + 12 tech stock closing quotes + news.
    - On non-trading days: skips market/stock quotes and produces a pure
      news-only summary.
    - Deduplicates news across days via `pushed_date`: skips Groq and push
      when there is no news (`push_no_news`) or all candidate news were
      already pushed on an earlier date (`push_no_new_news`).
    - Marks candidate news with `pushed_date = summary_date` only after at
      least one subscriber push succeeds (`sent > 0`), and keeps same-day
      `pushed_date == summary_date` items eligible so a same-day retry for
      a failed subscriber still receives today's cached summary (ADR-0007 §4).

    `refresh=False` skips `refresh_news` (used by the cloud notify-mode
    stage, which runs after a separate sync-mode stage already refreshed the
    news); the default `refresh=True` keeps local `make daily-summary`
    behavior unchanged."""
    trace_start = time.perf_counter()
    trace_id = uuid.uuid4().hex[:12]
    user_message = "push_daily_summary"

    ny_date = _ny_today()
    check_started = time.perf_counter()
    trading_day = _is_trading_day(ny_date)
    check_ms = int((time.perf_counter() - check_started) * 1000)
    check_tool_entry = {
        "iteration": 1,
        "name": "check_trading_day",
        "args": json.dumps({"ny_date": ny_date.isoformat()}),
        "duration_ms": check_ms,
        "result_type": "bool",
        "result_size": 1 if trading_day else 0,
        "ok": True,
        "summary_preview": f"ny_date={ny_date.isoformat()}, trading_day={trading_day}",
    }
    if not trading_day:
        log.info(
            "not a US trading day, generating news-only summary without quotes (ny_date=%s)",
            ny_date.isoformat(),
        )
    if refresh:
        refresh_news(days_back=1)

    summary_date = taipei_today().isoformat()
    stored_rows = list_stored_news(days_back=1)
    if not stored_rows:
        log.info("no news to summarize, skip push (date=%s)", summary_date)
        _save_pipeline_trace(
            trace_id=trace_id,
            trace_ts=datetime.now(timezone.utc).isoformat(),
            trace_start=trace_start,
            user_message=user_message,
            outcome="push_no_news",
            reply=f"當日無科技股或 AI 新聞（{summary_date}），跳過推播。",
            tools=[check_tool_entry],
        )
        return

    candidate_rows = [
        row
        for row in stored_rows
        if not row.get("pushed_date") or row["pushed_date"] == summary_date
    ]
    if not candidate_rows:
        log.info(
            "all stored news already pushed on earlier date, skip push (date=%s, stored=%d)",
            summary_date,
            len(stored_rows),
        )
        _save_pipeline_trace(
            trace_id=trace_id,
            trace_ts=datetime.now(timezone.utc).isoformat(),
            trace_start=trace_start,
            user_message=user_message,
            outcome="push_no_new_news",
            reply=(
                f"當日無尚未推送的科技股或 AI 新聞（{summary_date}，"
                f"候選 {len(stored_rows)} 則皆已推送過），跳過推播。"
            ),
            tools=[check_tool_entry],
        )
        return

    result = generate_market_summary(
        days_back=1,
        include_quotes=trading_day,
        exclude_pushed_before=summary_date,
    )

    if not result["news"]["big7"] and not result["news"]["ai"]:
        log.info("no news to summarize, skip push (date=%s)", summary_date)
        _save_pipeline_trace(
            trace_id=trace_id,
            trace_ts=datetime.now(timezone.utc).isoformat(),
            trace_start=trace_start,
            user_message=user_message,
            outcome="push_no_news",
            reply=f"當日無科技股或 AI 新聞（{summary_date}），跳過推播。",
            tools=[check_tool_entry],
        )
        return

    subscribers = get_all_active()
    if not subscribers:
        log.info("no active subscribers, skip push (date=%s)", summary_date)
        push_tool_entry = {
            "iteration": 1,
            "name": "push_subscribers",
            "args": json.dumps({"summary_date": summary_date, "total": 0}),
            "duration_ms": 0,
            "result_type": "dict",
            "result_size": 0,
            "ok": True,
            "summary_preview": "total=0, sent=0, already_notified=0, failed=0",
        }
        _save_pipeline_trace(
            trace_id=trace_id,
            trace_ts=datetime.now(timezone.utc).isoformat(),
            trace_start=trace_start,
            user_message=user_message,
            outcome="push_no_subscribers",
            reply=f"目前無活躍訂閱者（{summary_date}），跳過推播。",
            tools=[check_tool_entry, push_tool_entry],
        )
        return

    backend = get_backend()
    push_started = time.perf_counter()
    total = len(subscribers)
    sent = 0
    already_notified = 0
    failed = 0
    first_error: str | None = None
    for chat_id in subscribers:
        if backend.summary_notified(chat_id, summary_date):
            already_notified += 1
            continue
        try:
            send_message(chat_id, result["summary"])
        except Exception as e:
            log.exception("failed to push market summary to %s", chat_id)
            failed += 1
            if first_error is None:
                first_error = _truncate_error(str(e))
            continue
        backend.mark_summary_notified(chat_id, summary_date)
        sent += 1
    if sent > 0:
        headlines_to_mark = [
            row["headline"]
            for row in candidate_rows
            if row.get("pushed_date") != summary_date
        ]
        if headlines_to_mark:
            backend.mark_news_pushed(headlines_to_mark, summary_date)
    push_ms = int((time.perf_counter() - push_started) * 1000)

    push_tool_entry = {
        "iteration": 1,
        "name": "push_subscribers",
        "args": json.dumps({"summary_date": summary_date, "total": total}),
        "duration_ms": push_ms,
        "result_type": "dict",
        "result_size": sent,
        "ok": failed == 0,
        "summary_preview": (
            f"total={total}, sent={sent}, "
            f"already_notified={already_notified}, failed={failed}"
        ),
    }
    if first_error is not None:
        push_tool_entry["error"] = first_error
    if result.get("date_range"):
        push_tool_entry["date_range"] = result["date_range"]

    if failed > 0:
        outcome = "push_partial_error"
    elif sent == 0 and already_notified == total:
        outcome = "push_already_notified"
    else:
        outcome = "push_completed"
    reply = (
        f"推播結果（{summary_date}，新聞區間 {result.get('date_range') or '無'}）："
        f"成功 {sent} / 已通知跳過 {already_notified} / 失敗 {failed}"
        f"（共 {total} 位活躍訂閱者）"
    )
    _save_pipeline_trace(
        trace_id=trace_id,
        trace_ts=datetime.now(timezone.utc).isoformat(),
        trace_start=trace_start,
        user_message=user_message,
        outcome=outcome,
        reply=reply,
        tools=[check_tool_entry, push_tool_entry],
    )
    log.info("push_daily_summary: pushed to %d/%d active subscribers", sent, len(subscribers))


if __name__ == "__main__":
    push_daily_summary()
