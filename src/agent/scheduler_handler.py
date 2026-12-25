"""EventBridge Scheduler Lambda: daily earnings sync + notify + market summary.

Cloud (`STORAGE_BACKEND=dynamodb`) splits the daily pipeline across two
EventBridge Scheduler events, each invoking `handler()` with a distinct
`mode` payload (ADR-0007):
- `{"mode": "sync"}` (08:00 Asia/Taipei): fetch/write stages only — sync
  earnings calendar and refresh Big7/AI news into DynamoDB.
- `{"mode": "notify"}` (10:00 Asia/Taipei): read/notify stages only — push
  watchlist earnings notifications for earnings releasing within the next 24
  hours, then the daily market summary (without re-fetching news; the 08:00
  sync already did that).

A missing or unknown `mode` is a fail-fast: `handler()` raises before running
any stage, so a scheduler misconfiguration (e.g. a dropped `Input` payload)
surfaces as a Lambda `Errors` metric instead of silently running the wrong
stage at the wrong time.

Local (launchd) splits the same pipeline across separate cron jobs/make
targets instead of a single invocation:
- sync (`python -m agent.scheduler_handler sync` / `make sync-earnings`):
  refresh upcoming earnings for all active subscribers' watchlist symbols into
  the sqlite earnings_calendar cache.
- notify (`python -m agent.scheduler_handler` / `make notify-earnings`): read
  from sqlite only the earnings releasing within the next 24 hours (warns
  when the cache looks stale),
  generate one Groq summary per reporting company cached in company_summaries,
  then compose each subscriber's push from those cached blocks — Groq is
  called at most once per company, not once per subscriber.
- daily summary (`make daily-summary`): see `agent.market_summary`.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timedelta, timezone

from aws_lambda_powertools import Logger

from agent.agent import (
    MODEL,
    NON_CACHEABLE_FALLBACK_MESSAGES,
    TRACE_MAX_REPLY_CHARS,
    TRACE_MAX_SUMMARY_PREVIEW_CHARS,
    TRACE_TTL_SECONDS,
    _sanitize_error,
    _truncate_error,
    _truncate_text,
    run_agent,
)
from agent.db.backend import get_backend
from agent.market_summary import push_daily_summary, refresh_news
from agent.prompts import COMPANY_PROMPT_TEMPLATE
from agent.telegram_client import send_message
from agent.time_utils import taipei_today, to_taipei_date
from agent.tools.earnings import get_earnings_calendar
from agent.tools.news import get_stock_news

logger = Logger()

SYNC_DAYS = 30
MAX_DATA_AGE_HOURS = 24
EARNINGS_REMINDER_TRACE_CHAT_ID = "__earnings_reminder__"


def _save_earnings_trace(
    *,
    trace_id: str,
    trace_ts: str,
    trace_start: float,
    user_message: str,
    outcome: str,
    reply: str,
    tools: list[dict],
) -> None:
    """Persist a pure-observability trace under chat_id='__earnings_reminder__'.

    Failures are logged and swallowed so tracing never alters pipeline output
    or error propagation semantics.
    """
    total_ms = int((time.perf_counter() - trace_start) * 1000)
    sanitized_reply = _sanitize_error(reply)
    trace = {
        "chat_id": EARNINGS_REMINDER_TRACE_CHAT_ID,
        "ts": trace_ts,
        "trace_id": trace_id,
        "user_message": user_message,
        "fast_path": False,
        "playbook_hits": [],
        "history_msg_count": 0,
        "history_char_count": 0,
        "tools": tools,
        "iterations": 0,
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
        "usage_by_iteration": [],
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
        logger.warning(
            "save_trace failed for %s trace_id=%s", user_message, trace_id, exc_info=True
        )


def sync_earnings() -> list[str]:
    """Cron entry: refresh upcoming earnings for all active subscribers'
    watchlist symbols into the sqlite cache. Returns symbols that failed."""
    trace_start = time.perf_counter()
    trace_id = uuid.uuid4().hex[:12]
    trace_ts = datetime.now(timezone.utc).isoformat()
    user_message = f"sync_earnings(days={SYNC_DAYS})"

    today = taipei_today()
    today_iso = today.isoformat()
    date_to = (today + timedelta(days=SYNC_DAYS)).isoformat()
    failed: list[str] = []
    backend = get_backend()

    load_started = time.perf_counter()
    try:
        symbols = backend.get_active_watchlist_symbols()
    except Exception as e:
        load_ms = int((time.perf_counter() - load_started) * 1000)
        err_text = _truncate_error(str(e))
        load_tool = {
            "iteration": 1,
            "name": "load_watchlist_symbols",
            "args": json.dumps({"days": SYNC_DAYS, "date_from": today_iso, "date_to": date_to}),
            "duration_ms": load_ms,
            "result_type": "list",
            "result_size": 0,
            "ok": False,
            "error": err_text,
        }
        _save_earnings_trace(
            trace_id=trace_id,
            trace_ts=trace_ts,
            trace_start=trace_start,
            user_message=user_message,
            outcome="sync_error",
            reply=f"讀取活躍追蹤標的失敗：{err_text}",
            tools=[load_tool],
        )
        raise

    load_ms = int((time.perf_counter() - load_started) * 1000)
    symbol_names = [item["symbol"] for item in symbols]
    if symbol_names:
        sample = ", ".join(symbol_names[:10])
        suffix = "..." if len(symbol_names) > 10 else ""
        load_preview = f"symbols={len(symbol_names)} ({sample}{suffix})"
    else:
        load_preview = "symbols=0"
    load_tool = {
        "iteration": 1,
        "name": "load_watchlist_symbols",
        "args": json.dumps({"days": SYNC_DAYS, "date_from": today_iso, "date_to": date_to}),
        "duration_ms": load_ms,
        "result_type": "list",
        "result_size": len(symbols),
        "ok": True,
        "summary_preview": _truncate_text(
            _sanitize_error(load_preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        ),
    }

    if not symbols:
        logger.info("sync_earnings: synced 0/0 symbols (failed=[])")
        _save_earnings_trace(
            trace_id=trace_id,
            trace_ts=trace_ts,
            trace_start=trace_start,
            user_message=user_message,
            outcome="sync_empty",
            reply="無活躍訂閱者追蹤標的，跳過財報同步。",
            tools=[load_tool],
        )
        return []

    fetch_duration_s = 0.0
    total_rows = 0
    first_fetch_err: str | None = None
    cleanup_duration_s = 0.0
    cleanup_ok = 0
    cleanup_failed: list[str] = []
    first_cleanup_err: str | None = None

    for item in symbols:
        symbol = item["symbol"]
        t0 = time.perf_counter()
        try:
            rows = get_earnings_calendar(today_iso, date_to, symbol=symbol)
        except Exception as e:
            fetch_duration_s += time.perf_counter() - t0
            logger.exception("earnings sync failed for %s", symbol)
            failed.append(symbol)
            if first_fetch_err is None:
                first_fetch_err = f"{symbol}: {e}"
            continue
        fetch_duration_s += time.perf_counter() - t0
        total_rows += len(rows)

        t1 = time.perf_counter()
        try:
            keep_dates = [row["date"] for row in rows if row.get("date")]
            backend.delete_earnings_calendar_except(symbol, keep_dates, today_iso)
        except Exception as e:
            cleanup_duration_s += time.perf_counter() - t1
            logger.exception("earnings calendar cleanup failed for %s", symbol)
            cleanup_failed.append(symbol)
            if first_cleanup_err is None:
                first_cleanup_err = f"{symbol}: {e}"
        else:
            cleanup_duration_s += time.perf_counter() - t1
            cleanup_ok += 1

    synced = len(symbols) - len(failed)
    fetch_preview = f"ok={synced}/{len(symbols)}, rows={total_rows}"
    if failed:
        fetch_preview += f", failed=[{', '.join(failed)}]"
    fetch_tool: dict = {
        "iteration": 1,
        "name": "fetch_earnings_calendar",
        "args": json.dumps(
            {"symbols": len(symbols), "date_from": today_iso, "date_to": date_to}
        ),
        "duration_ms": int(fetch_duration_s * 1000),
        "result_type": "list",
        "result_size": total_rows,
        "ok": len(failed) == 0,
        "summary_preview": _truncate_text(
            _sanitize_error(fetch_preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        ),
    }
    if failed:
        err_detail = (
            f"failed={','.join(failed)}; {first_fetch_err}"
            if first_fetch_err
            else f"failed={','.join(failed)}"
        )
        fetch_tool["error"] = _truncate_error(err_detail)

    cleanup_preview = f"cleaned={cleanup_ok}/{synced}"
    if cleanup_failed:
        cleanup_preview += f", failed=[{', '.join(cleanup_failed)}]"
    cleanup_tool: dict = {
        "iteration": 1,
        "name": "cleanup_stale_earnings",
        "args": json.dumps({"attempted": synced, "date_from": today_iso}),
        "duration_ms": int(cleanup_duration_s * 1000),
        "result_type": "dict",
        "result_size": cleanup_ok,
        "ok": len(cleanup_failed) == 0,
        "summary_preview": _truncate_text(
            _sanitize_error(cleanup_preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        ),
    }
    if cleanup_failed:
        err_detail = (
            f"failed={','.join(cleanup_failed)}; {first_cleanup_err}"
            if first_cleanup_err
            else f"failed={','.join(cleanup_failed)}"
        )
        cleanup_tool["error"] = _truncate_error(err_detail)

    outcome = "sync_partial_error" if (failed or cleanup_failed) else "sync_completed"
    failed_part = ", ".join(failed) if failed else "無"
    cleanup_part = ", ".join(cleanup_failed) if cleanup_failed else "無"
    reply = (
        f"財報同步完成：成功 {synced}/{len(symbols)} 檔、共 {total_rows} 筆財報列；"
        f"清理 {cleanup_ok}/{synced} 檔（抓取失敗：{failed_part}；清理失敗：{cleanup_part}）"
    )
    _save_earnings_trace(
        trace_id=trace_id,
        trace_ts=trace_ts,
        trace_start=trace_start,
        user_message=user_message,
        outcome=outcome,
        reply=reply,
        tools=[load_tool, fetch_tool, cleanup_tool],
    )

    logger.info(
        "sync_earnings: synced %d/%d symbols (failed=%s)",
        synced, len(symbols), failed,
    )
    return failed


def _is_stale(earnings: list[dict]) -> bool:
    latest = max(
        (row["updated_at"] for row in earnings if row.get("updated_at")),
        default=None,
    )
    if latest is None:
        return True
    age = datetime.now(timezone.utc) - datetime.fromisoformat(latest)
    return age > timedelta(hours=MAX_DATA_AGE_HOURS)


def _stale_banner(earnings: list[dict]) -> str:
    updated_at = max(
        (row["updated_at"] for row in earnings if row.get("updated_at")),
        default="未知",
    )
    return (
        f"⚠️ 財報快取資料已超過 {MAX_DATA_AGE_HOURS} 小時未更新"
        f"（最後同步：{updated_at}），財報時間可能有變動，請確認 sync cron 是否正常。\n\n"
    )


def _fetch_company_news_context(
    symbol: str, max_items: int = 3, *, _stats: dict | None = None
) -> str:
    """Fetch up to max_items recent news headlines/summaries for symbol within 7 days
    to ground company summary generation and prevent hallucination."""
    t0 = time.perf_counter()
    if _stats is not None:
        _stats["news_attempted"] += 1
    try:
        items = get_stock_news(symbol, days_back=7)
    except Exception as e:
        if _stats is not None:
            _stats["news_duration_s"] += time.perf_counter() - t0
            _stats["news_failed"] += 1
            _stats["news_failed_symbols"].append(symbol)
            if _stats["first_news_error"] is None:
                _stats["first_news_error"] = f"{symbol}: {e}"
        logger.warning("news fetch failed for company summary %s", symbol, exc_info=True)
        items = []
    else:
        if _stats is not None:
            _stats["news_duration_s"] += time.perf_counter() - t0
            _stats["news_items_total"] += len(items)

    if not items:
        return "（近期無相關新聞）"

    lines = []
    for it in items[:max_items]:
        headline = (it.get("headline") or "").strip()
        summary = (it.get("summary") or "").strip()
        if not headline:
            continue
        pub_date = to_taipei_date(it.get("published_at"))
        if pub_date is None:
            pub_date = to_taipei_date(it.get("datetime"))
        date_prefix = f"[{pub_date}] " if pub_date else ""
        if len(summary) > 150:
            summary = summary[:147] + "..."
        if summary:
            lines.append(f"- {date_prefix}{headline}: {summary}")
        else:
            lines.append(f"- {date_prefix}{headline}")

    return "\n".join(lines) if lines else "（近期無相關新聞）"


def _company_summary(
    backend, row: dict, target_date: str, *, _stats: dict | None = None
) -> str:
    """Return the cached Groq summary for this company's earnings, generating
    and caching it on first use. Falls back to raw data (uncached, so the next
    run retries) if generation fails or run_agent() itself returns a
    Groq/tool-loop failure fallback message (NON_CACHEABLE_FALLBACK_MESSAGES) —
    otherwise that error text would get cached as if it were a real summary."""
    symbol = row["symbol"]
    if _stats is not None:
        _stats["summary_lookups"] += 1
    t_lookup = time.perf_counter()
    cached = backend.get_company_summary(symbol, target_date)
    if _stats is not None:
        _stats["summary_duration_s"] += time.perf_counter() - t_lookup
    if cached:
        if _stats is not None:
            _stats["cache_hits"] += 1
        return cached

    def raw_data_fallback() -> str:
        return (
            f"*{symbol}*："
            f"時段 {row.get('extended_hour') or '未知'}、"
            f"EPS 預期 {row.get('eps_estimate') or '未知'}、"
            f"營收預期 {row.get('revenue_estimate') or '未知'}"
            "（摘要生成失敗，顯示原始資料）"
        )

    data = {k: v for k, v in row.items() if k != "chat_id"}
    news_context = _fetch_company_news_context(symbol, _stats=_stats)
    t_gen = time.perf_counter()
    try:
        summary = run_agent(
            COMPANY_PROMPT_TEMPLATE.format(
                target_date=target_date,
                symbol=symbol,
                row=data,
                news=news_context,
            ),
            [],
        )
    except Exception as e:
        if _stats is not None:
            _stats["summary_duration_s"] += time.perf_counter() - t_gen
            _stats["fallback_count"] += 1
            _stats["fallback_symbols"].append(symbol)
            if _stats["first_summary_error"] is None:
                _stats["first_summary_error"] = f"{symbol}: {e}"
        logger.exception("summary generation failed for %s", symbol)
        return raw_data_fallback()

    if summary in NON_CACHEABLE_FALLBACK_MESSAGES:
        if _stats is not None:
            _stats["summary_duration_s"] += time.perf_counter() - t_gen
            _stats["fallback_count"] += 1
            _stats["fallback_symbols"].append(symbol)
            if _stats["first_summary_error"] is None:
                _stats["first_summary_error"] = f"{symbol}: non_cacheable_fallback"
        logger.warning(
            "summary generation returned a Groq/tool-loop failure fallback for %s: %r",
            symbol,
            summary,
        )
        return raw_data_fallback()

    backend.upsert_company_summary(symbol, target_date, summary)
    if _stats is not None:
        _stats["summary_duration_s"] += time.perf_counter() - t_gen
        _stats["generated"] += 1
    return summary


def _build_news_and_summary_tools(target_date: str, stats: dict) -> list[dict]:
    """Construct fetch_company_news (if attempted) and generate_company_summaries tool entries."""
    entries: list[dict] = []
    if stats["news_attempted"] > 0:
        news_ok_count = stats["news_attempted"] - stats["news_failed"]
        news_preview = f"ok={news_ok_count}/{stats['news_attempted']}, items={stats['news_items_total']}"
        if stats["news_failed_symbols"]:
            news_preview += f", failed=[{', '.join(stats['news_failed_symbols'])}]"
        news_tool: dict = {
            "iteration": 1,
            "name": "fetch_company_news",
            "args": json.dumps({"symbols": stats["news_attempted"], "days_back": 7}),
            "duration_ms": int(stats["news_duration_s"] * 1000),
            "result_type": "list",
            "result_size": stats["news_items_total"],
            "ok": stats["news_failed"] == 0,
            "summary_preview": _truncate_text(
                _sanitize_error(news_preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
            ),
        }
        if stats["news_failed"] > 0 and stats["first_news_error"]:
            news_tool["error"] = _truncate_error(stats["first_news_error"])
        entries.append(news_tool)

    summary_preview = (
        f"cache_hit={stats['cache_hits']}, generated={stats['generated']}, "
        f"fallback={stats['fallback_count']}"
    )
    if stats["fallback_symbols"]:
        summary_preview += f", fallback_symbols=[{', '.join(stats['fallback_symbols'])}]"
    summary_tool: dict = {
        "iteration": 1,
        "name": "generate_company_summaries",
        "args": json.dumps({"target_date": target_date, "lookups": stats["summary_lookups"]}),
        "duration_ms": int(stats["summary_duration_s"] * 1000),
        "result_type": "dict",
        "result_size": stats["cache_hits"] + stats["generated"],
        "ok": stats["fallback_count"] == 0,
        "summary_preview": _truncate_text(
            _sanitize_error(summary_preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        ),
    }
    if stats["fallback_count"] > 0:
        summary_tool["error"] = _truncate_error(
            stats["first_summary_error"] or "non_cacheable_fallback"
        )
    entries.append(summary_tool)
    return entries


def _notify_local(target_date: str) -> None:
    trace_start = time.perf_counter()
    trace_id = uuid.uuid4().hex[:12]
    user_message = f"notify_earnings(date={target_date})"
    backend = get_backend()

    query_started = time.perf_counter()
    try:
        earnings = backend.get_watchlist_earnings_for_date(target_date)
    except Exception as e:
        query_ms = int((time.perf_counter() - query_started) * 1000)
        err_text = _truncate_error(str(e))
        query_tool = {
            "iteration": 1,
            "name": "query_watchlist_earnings",
            "args": json.dumps({"target_date": target_date}),
            "duration_ms": query_ms,
            "result_type": "list",
            "result_size": 0,
            "ok": False,
            "error": err_text,
        }
        _save_earnings_trace(
            trace_id=trace_id,
            trace_ts=datetime.now(timezone.utc).isoformat(),
            trace_start=trace_start,
            user_message=user_message,
            outcome="notify_error",
            reply=f"查詢當日財報失敗（{target_date}）：{err_text}",
            tools=[query_tool],
        )
        raise

    query_ms = int((time.perf_counter() - query_started) * 1000)
    if not earnings:
        query_tool = {
            "iteration": 1,
            "name": "query_watchlist_earnings",
            "args": json.dumps({"target_date": target_date}),
            "duration_ms": query_ms,
            "result_type": "list",
            "result_size": 0,
            "ok": True,
            "summary_preview": "rows=0, subscribers=0, symbols=0, stale=False",
        }
        logger.info("no watchlist earnings within 24 hours, skip push")
        _save_earnings_trace(
            trace_id=trace_id,
            trace_ts=datetime.now(timezone.utc).isoformat(),
            trace_start=trace_start,
            user_message=user_message,
            outcome="notify_no_earnings",
            reply=f"當日（{target_date}）無追蹤清單財報，跳過推播。",
            tools=[query_tool],
        )
        return

    stale = _is_stale(earnings)
    banner = _stale_banner(earnings) if stale else ""

    by_chat: dict[str, list[dict]] = {}
    unique_symbols: set[str] = set()
    for row in earnings:
        by_chat.setdefault(str(row["chat_id"]), []).append(row)
        unique_symbols.add(row["symbol"])

    query_preview = (
        f"rows={len(earnings)}, subscribers={len(by_chat)}, "
        f"symbols={len(unique_symbols)}, stale={stale}"
    )
    query_tool = {
        "iteration": 1,
        "name": "query_watchlist_earnings",
        "args": json.dumps({"target_date": target_date}),
        "duration_ms": query_ms,
        "result_type": "list",
        "result_size": len(earnings),
        "ok": True,
        "summary_preview": _truncate_text(
            _sanitize_error(query_preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        ),
    }

    check_started = time.perf_counter()
    pending_plan: list[tuple[str, list[dict], list[str]]] = []
    already_notified_subscribers = 0
    pending_unique_symbols: set[str] = set()
    try:
        for chat_id, rows in by_chat.items():
            symbols = [row["symbol"] for row in rows]
            pending_symbols = backend.unnotified_symbols(chat_id, symbols, target_date)
            if not pending_symbols:
                already_notified_subscribers += 1
                continue
            pending_plan.append((chat_id, rows, pending_symbols))
            pending_unique_symbols.update(pending_symbols)
    except Exception as e:
        check_ms = int((time.perf_counter() - check_started) * 1000)
        err_text = _truncate_error(str(e))
        check_tool = {
            "iteration": 1,
            "name": "check_unnotified",
            "args": json.dumps({"target_date": target_date, "subscribers": len(by_chat)}),
            "duration_ms": check_ms,
            "result_type": "dict",
            "result_size": len(pending_plan),
            "ok": False,
            "error": err_text,
        }
        _save_earnings_trace(
            trace_id=trace_id,
            trace_ts=datetime.now(timezone.utc).isoformat(),
            trace_start=trace_start,
            user_message=user_message,
            outcome="notify_error",
            reply=f"檢查已通知狀態失敗（{target_date}）：{err_text}",
            tools=[query_tool, check_tool],
        )
        raise

    check_ms = int((time.perf_counter() - check_started) * 1000)
    pending_subscribers = len(pending_plan)
    check_preview = (
        f"pending_subscribers={pending_subscribers}/{len(by_chat)}, "
        f"already_notified={already_notified_subscribers}, "
        f"pending_symbols={len(pending_unique_symbols)}"
    )
    check_tool = {
        "iteration": 1,
        "name": "check_unnotified",
        "args": json.dumps({"target_date": target_date, "subscribers": len(by_chat)}),
        "duration_ms": check_ms,
        "result_type": "dict",
        "result_size": pending_subscribers,
        "ok": True,
        "summary_preview": _truncate_text(
            _sanitize_error(check_preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        ),
    }

    if pending_subscribers == 0:
        _save_earnings_trace(
            trace_id=trace_id,
            trace_ts=datetime.now(timezone.utc).isoformat(),
            trace_start=trace_start,
            user_message=user_message,
            outcome="notify_already_notified",
            reply=f"當日（{target_date}）所有 {len(by_chat)} 位訂閱者皆已通知，跳過推播。",
            tools=[query_tool, check_tool],
        )
        return

    stats: dict = {
        "news_attempted": 0,
        "news_failed": 0,
        "news_failed_symbols": [],
        "news_items_total": 0,
        "news_duration_s": 0.0,
        "first_news_error": None,
        "summary_lookups": 0,
        "cache_hits": 0,
        "generated": 0,
        "fallback_count": 0,
        "fallback_symbols": [],
        "summary_duration_s": 0.0,
        "first_summary_error": None,
    }
    push_duration_s = 0.0
    push_sent = 0
    push_failed = 0
    first_push_error: str | None = None

    for chat_id, rows, pending_symbols in pending_plan:
        try:
            blocks = [
                _company_summary(backend, row, target_date, _stats=stats)
                for row in rows
                if row["symbol"] in pending_symbols
            ]
        except Exception as e:
            err_text = _truncate_error(str(e))
            tools_so_far = [query_tool, check_tool, *_build_news_and_summary_tools(target_date, stats)]
            tools_so_far[-1]["ok"] = False
            tools_so_far[-1]["error"] = err_text
            _save_earnings_trace(
                trace_id=trace_id,
                trace_ts=datetime.now(timezone.utc).isoformat(),
                trace_start=trace_start,
                user_message=user_message,
                outcome="notify_error",
                reply=f"讀取或寫入個股摘要失敗（{target_date}）：{err_text}",
                tools=tools_so_far,
            )
            raise

        body = (
            f"{banner}📊 *即將發布財報提醒（{target_date}）*\n\n"
            + "\n\n".join(blocks)
        )

        t_push = time.perf_counter()
        try:
            send_message(chat_id, body)
        except Exception as e:
            push_duration_s += time.perf_counter() - t_push
            logger.exception("failed to push to %s", chat_id)
            push_failed += 1
            if first_push_error is None:
                first_push_error = f"{chat_id}: {e}"
            continue

        try:
            backend.mark_notified(chat_id, pending_symbols, target_date)
        except Exception as e:
            push_duration_s += time.perf_counter() - t_push
            err_text = _truncate_error(str(e))
            push_tool = {
                "iteration": 1,
                "name": "push_earnings_notifications",
                "args": json.dumps(
                    {"target_date": target_date, "subscribers": pending_subscribers}
                ),
                "duration_ms": int(push_duration_s * 1000),
                "result_type": "dict",
                "result_size": push_sent,
                "ok": False,
                "summary_preview": _truncate_text(
                    _sanitize_error(f"sent={push_sent}/{pending_subscribers}, failed={push_failed}"),
                    TRACE_MAX_SUMMARY_PREVIEW_CHARS,
                ),
                "error": err_text,
            }
            _save_earnings_trace(
                trace_id=trace_id,
                trace_ts=datetime.now(timezone.utc).isoformat(),
                trace_start=trace_start,
                user_message=user_message,
                outcome="notify_error",
                reply=f"標記已通知失敗（{target_date}）：{err_text}",
                tools=[
                    query_tool,
                    check_tool,
                    *_build_news_and_summary_tools(target_date, stats),
                    push_tool,
                ],
            )
            raise
        push_duration_s += time.perf_counter() - t_push
        push_sent += 1

    push_tool: dict = {
        "iteration": 1,
        "name": "push_earnings_notifications",
        "args": json.dumps({"target_date": target_date, "subscribers": pending_subscribers}),
        "duration_ms": int(push_duration_s * 1000),
        "result_type": "dict",
        "result_size": push_sent,
        "ok": push_failed == 0,
        "summary_preview": _truncate_text(
            _sanitize_error(f"sent={push_sent}/{pending_subscribers}, failed={push_failed}"),
            TRACE_MAX_SUMMARY_PREVIEW_CHARS,
        ),
    }
    if push_failed > 0 and first_push_error:
        push_tool["error"] = _truncate_error(first_push_error)

    outcome = (
        "notify_partial_error"
        if (push_failed > 0 or stats["fallback_count"] > 0)
        else "notify_completed"
    )
    stale_part = "（資料過期警語）" if stale else ""
    reply = (
        f"財報提醒推播結果（{target_date}{stale_part}）："
        f"成功 {push_sent}/{pending_subscribers}、已通知跳過 {already_notified_subscribers}、"
        f"推播失敗 {push_failed}；摘要快取命中 {stats['cache_hits']}、"
        f"新生成 {stats['generated']}、降級 {stats['fallback_count']}"
    )
    _save_earnings_trace(
        trace_id=trace_id,
        trace_ts=datetime.now(timezone.utc).isoformat(),
        trace_start=trace_start,
        user_message=user_message,
        outcome=outcome,
        reply=reply,
        tools=[
            query_tool,
            check_tool,
            *_build_news_and_summary_tools(target_date, stats),
            push_tool,
        ],
    )


def _run() -> None:
    target_date = taipei_today().isoformat()
    _notify_local(target_date)


def _run_sync() -> None:
    """Cloud sync-mode stage (08:00 Asia/Taipei): fetch/write only.

    Each stage is independently try/except'd so one stage's failure doesn't
    block the other. If either failed, re-raise after both have run so the
    invocation counts toward Lambda's `Errors` metric.
    """
    failed = False

    try:
        sync_earnings()
    except Exception:
        logger.exception("sync_earnings stage failed")
        failed = True

    try:
        refresh_news(days_back=1)
    except Exception:
        logger.exception("refresh_news stage failed")
        failed = True

    if failed:
        raise RuntimeError("sync pipeline had at least one failed stage")


def _run_notify() -> None:
    """Cloud notify-mode stage (10:00 Asia/Taipei): read DynamoDB → Groq →
    Telegram push. Does not re-fetch news; the 08:00 sync already did that.

    Same fail-fast-after-completion semantics as `_run_sync()`.
    """
    failed = False

    try:
        _run()
    except Exception:
        logger.exception("notify stage failed")
        failed = True

    try:
        push_daily_summary(refresh=False)
    except Exception:
        logger.exception("push_daily_summary stage failed")
        failed = True

    if failed:
        raise RuntimeError("notify pipeline had at least one failed stage")


@logger.inject_lambda_context
def handler(event: dict, context) -> dict:
    """Cloud entry point: dispatch to the sync or notify stage by
    `event["mode"]`.

    A missing or unknown mode is a fail-fast: this raises before running any
    stage (ADR-0007 §2), so a scheduler misconfiguration is visible as a
    Lambda `Errors` metric rather than silently running the wrong stage at
    the wrong time.
    """
    mode = event.get("mode") if isinstance(event, dict) else None

    if mode == "sync":
        _run_sync()
    elif mode == "notify":
        _run_notify()
    else:
        raise ValueError(f"unknown scheduler mode: {mode!r}; expected 'sync' or 'notify'")

    return {"statusCode": 200}


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "sync":
        failed = sync_earnings()
        print(f"sync done, failed symbols: {failed or '無'}")
    else:
        _run()
