"""Pure-Python query and normalization service for the Workflow & Trace Dashboard.

Intentionally has zero FastAPI dependency so it can be unit-tested directly
and never pulls web framework dependencies into Lambda handlers.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime, timezone
from typing import Any

from agent.config import aws_region, traces_table
from agent.db.backend import get_backend, local_store_path, selected_backend_name
from agent.time_utils import TAIPEI_TZ
from agent.trace.__main__ import (
    _first_llm_started_at,
    _format_taipei_list_ts,
    _format_taipei_ts,
    _total_llm_ms,
    _truncate_preview,
)

MARKET_SUMMARY_CHAT_ID = "__market_summary__"
EARNINGS_REMINDER_CHAT_ID = "__earnings_reminder__"
SENTINEL_CHAT_IDS = frozenset({MARKET_SUMMARY_CHAT_ID, EARNINGS_REMINDER_CHAT_ID})

DEFAULT_LIMIT = 30
MAX_LIMIT = 100
MAX_SCAN_FETCH = 200
VALID_TASKS = frozenset({"all", "agent", "market_summary", "earnings_reminder"})

_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

TASK_DEFINITIONS: list[dict[str, Any]] = [
    {
        "id": "market_summary",
        "label": "每日新聞摘要",
        "chat_id": MARKET_SUMMARY_CHAT_ID,
        "outcomes": [
            "sync_completed",
            "sync_empty",
            "sync_partial_error",
            "sync_error",
            "completed",
            "cache_hit",
            "no_news",
            "groq_error",
            "non_trading_day",
            "push_no_news",
            "push_no_new_news",
            "push_no_subscribers",
            "push_already_notified",
            "push_completed",
            "push_partial_error",
        ],
    },
    {
        "id": "agent",
        "label": "Agent 問答",
        "chat_id": None,
        "outcomes": [
            "completed",
            "fast_path",
            "off_topic",
            "tool_error",
            "groq_error",
            "tool_use_failed_exhausted",
            "loop_exceeded",
        ],
    },
    {
        "id": "earnings_reminder",
        "label": "財報提醒",
        "chat_id": EARNINGS_REMINDER_CHAT_ID,
        "outcomes": [
            "sync_completed",
            "sync_empty",
            "sync_partial_error",
            "sync_error",
            "notify_no_earnings",
            "notify_already_notified",
            "notify_completed",
            "notify_partial_error",
            "notify_error",
        ],
    },
]


def is_read_only_enforced() -> bool:
    """Return True when DASHBOARD_READ_ONLY guard is active."""
    return os.getenv("DASHBOARD_READ_ONLY", "").strip().lower() in {"1", "true", "yes"}


def classify_trace_task(trace: dict[str, Any]) -> str:
    """Map a trace row's chat_id to one of the three core workflow tasks."""
    chat_id = str(trace.get("chat_id") or "")
    if chat_id == MARKET_SUMMARY_CHAT_ID:
        return "market_summary"
    if chat_id == EARNINGS_REMINDER_CHAT_ID:
        return "earnings_reminder"
    return "agent"


def parse_since_to_utc_iso(since: str | None) -> str | None:
    """Normalize a user-supplied `since` filter into a UTC ISO8601 string.

    - Date-only `YYYY-MM-DD` is interpreted as Asia/Taipei midnight
      (`YYYY-MM-DDT00:00:00+08:00`) and converted to UTC so early-morning
      Taipei traces (00:00–07:59 UTC+8) are never missed.
    - Full ISO8601 strings with timezone offset (or `Z`) are converted to UTC;
      naive ISO8601 datetimes are treated as UTC.
    """
    if since is None:
        return None
    cleaned = since.strip()
    if not cleaned:
        return None

    if _DATE_ONLY_RE.fullmatch(cleaned):
        try:
            d = date.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValueError(f"Invalid since date: {cleaned!r}") from exc
        dt = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=TAIPEI_TZ)
        return dt.astimezone(timezone.utc).isoformat()

    iso_candidate = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
    try:
        dt = datetime.fromisoformat(iso_candidate)
    except ValueError as exc:
        raise ValueError(f"Invalid since timestamp: {cleaned!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat()


def get_meta() -> dict[str, Any]:
    """Return environment, storage label, query limits, and task metadata."""
    backend_name = selected_backend_name()
    if backend_name == "dynamodb":
        storage_label = f"AWS DynamoDB ({traces_table()} @ {aws_region()})"
    else:
        storage_label = f"Local SQLite ({local_store_path()})"

    return {
        "backend": backend_name,
        "read_only": True,
        "read_only_enforced": is_read_only_enforced(),
        "timezone": "Asia/Taipei",
        "utc_offset": "+08:00",
        "storage_label": storage_label,
        "limits": {
            "default_limit": DEFAULT_LIMIT,
            "max_limit": MAX_LIMIT,
            "max_scan_fetch": MAX_SCAN_FETCH,
        },
        "tasks": TASK_DEFINITIONS,
    }


def _normalize_usage(raw_usage: Any) -> dict[str, int]:
    usage = raw_usage if isinstance(raw_usage, dict) else {}
    prompt_raw = (
        usage.get("prompt_tokens")
        if usage.get("prompt_tokens") is not None
        else usage.get("prompt")
        if usage.get("prompt") is not None
        else usage.get("input_tokens")
    )
    completion_raw = (
        usage.get("completion_tokens")
        if usage.get("completion_tokens") is not None
        else usage.get("completion")
        if usage.get("completion") is not None
        else usage.get("output_tokens")
    )
    prompt_tokens = int(prompt_raw or 0)
    completion_tokens = int(completion_raw or 0)
    total_raw = (
        usage.get("total_tokens")
        if usage.get("total_tokens") is not None
        else usage.get("total")
    )
    total_tokens = int(
        total_raw if total_raw is not None else (prompt_tokens + completion_tokens)
    )
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def _summarize_trace(trace: dict[str, Any]) -> dict[str, Any]:
    tools = trace.get("tools") or []
    llm_start = _first_llm_started_at(trace)
    user_message = str(trace.get("user_message") or "")
    return {
        "trace_id": str(trace.get("trace_id") or ""),
        "chat_id": str(trace.get("chat_id") or ""),
        "task": classify_trace_task(trace),
        "ts": str(trace.get("ts") or ""),
        "ts_taipei": _format_taipei_list_ts(trace.get("ts")),
        "llm_start_taipei": _format_taipei_list_ts(llm_start) if llm_start else "-",
        "outcome": str(trace.get("outcome") or ""),
        "user_message": user_message,
        "user_message_preview": _truncate_preview(user_message, max_chars=80),
        "fast_path": bool(trace.get("fast_path")),
        "iterations": int(trace.get("iterations") or 0),
        "tool_count": len(tools),
        "tool_names": [str(t.get("name") or "") for t in tools if isinstance(t, dict)],
        "llm_ms": _total_llm_ms(trace),
        "total_ms": int(trace.get("total_ms") or 0),
        "usage": _normalize_usage(trace.get("usage")),
        "reply_char_count": int(trace.get("reply_char_count") or 0),
        "model": trace.get("model"),
    }


def query_traces(
    *,
    task: str = "all",
    chat_id: str | None = None,
    outcome: str | None = None,
    since: str | None = None,
    limit: int = DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Run a strictly bounded, scan-free trace query with optional filtering."""
    if task not in VALID_TASKS:
        raise ValueError(f"Invalid task: {task!r}")
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= MAX_LIMIT):
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")

    clean_chat_id = (chat_id or "").strip() or None
    clean_outcome = (outcome or "").strip() or None
    clean_since = (since or "").strip() or None
    since_utc = parse_since_to_utc_iso(clean_since)

    backend_name = selected_backend_name()
    filters = {
        "task": task,
        "chat_id": clean_chat_id,
        "outcome": clean_outcome,
        "since": clean_since,
    }

    # Resolve query strategy & detect contradictory (task, chat_id) combinations
    # before touching the storage backend (0 DB queries on conflict).
    if task == "market_summary":
        if clean_chat_id is not None and clean_chat_id != MARKET_SUMMARY_CHAT_ID:
            return {
                "backend": backend_name,
                "count": 0,
                "limit": limit,
                "fetched": 0,
                "truncated": False,
                "filters": filters,
                "traces": [],
            }
        query_chat_id: str | None = MARKET_SUMMARY_CHAT_ID
        needs_mem_filter = clean_outcome is not None
    elif task == "earnings_reminder":
        if clean_chat_id is not None and clean_chat_id != EARNINGS_REMINDER_CHAT_ID:
            return {
                "backend": backend_name,
                "count": 0,
                "limit": limit,
                "fetched": 0,
                "truncated": False,
                "filters": filters,
                "traces": [],
            }
        query_chat_id = EARNINGS_REMINDER_CHAT_ID
        needs_mem_filter = clean_outcome is not None
    elif task == "agent":
        if clean_chat_id in SENTINEL_CHAT_IDS:
            return {
                "backend": backend_name,
                "count": 0,
                "limit": limit,
                "fetched": 0,
                "truncated": False,
                "filters": filters,
                "traces": [],
            }
        query_chat_id = clean_chat_id
        needs_mem_filter = (clean_outcome is not None) or (clean_chat_id is None)
    else:
        query_chat_id = clean_chat_id
        needs_mem_filter = clean_outcome is not None

    fetch_limit = min(limit * 4, MAX_SCAN_FETCH) if needs_mem_filter else limit
    raw_rows = get_backend().list_traces(
        chat_id=query_chat_id,
        since=since_utc,
        limit=fetch_limit,
    )

    filtered: list[dict[str, Any]] = []
    for row in raw_rows:
        if task != "all" and classify_trace_task(row) != task:
            continue
        if clean_outcome is not None and row.get("outcome") != clean_outcome:
            continue
        filtered.append(row)

    truncated = len(filtered) > limit or (
        needs_mem_filter and len(raw_rows) >= fetch_limit and len(filtered) < limit
    )
    page = filtered[:limit]
    summaries = [_summarize_trace(row) for row in page]

    return {
        "backend": backend_name,
        "count": len(summaries),
        "limit": limit,
        "fetched": len(raw_rows),
        "truncated": truncated,
        "filters": filters,
        "traces": summaries,
    }


def _build_timeline(trace: dict[str, Any]) -> list[dict[str, Any]]:
    """Group LLM calls and tool steps by iteration, matching CLI Harbor Receipt."""
    llm_by_iter: dict[int, list[dict[str, Any]]] = {}
    for idx, entry in enumerate(trace.get("usage_by_iteration") or [], start=1):
        if not isinstance(entry, dict):
            continue
        it = int(entry.get("iteration") or idx)
        enriched = dict(entry)
        started_raw = entry.get("started_at")
        enriched["started_at_taipei"] = (
            _format_taipei_list_ts(started_raw)
            if isinstance(started_raw, str) and started_raw.strip()
            else None
        )
        llm_by_iter.setdefault(it, []).append(enriched)

    tools_by_iter: dict[int, list[dict[str, Any]]] = {}
    for tool in trace.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        it = int(tool.get("iteration") or 1)
        tools_by_iter.setdefault(it, []).append(dict(tool))

    timeline: list[dict[str, Any]] = []
    for it in sorted(set(llm_by_iter) | set(tools_by_iter)):
        timeline.append(
            {
                "iteration": it,
                "llm_calls": llm_by_iter.get(it, []),
                "tools": tools_by_iter.get(it, []),
            }
        )
    return timeline


def get_trace_detail(trace_id: str, chat_id: str | None = None) -> dict[str, Any] | None:
    """Fetch a single full trace receipt with normalized timeline."""
    clean_chat_id = (chat_id or "").strip() or None
    trace = get_backend().get_trace(trace_id, chat_id=clean_chat_id)
    if trace is None:
        return None

    backend_name = selected_backend_name()
    llm_start = _first_llm_started_at(trace)
    reply = trace.get("reply")
    return {
        "backend": backend_name,
        "task": classify_trace_task(trace),
        "trace_id": str(trace.get("trace_id") or trace_id),
        "chat_id": str(trace.get("chat_id") or ""),
        "ts": str(trace.get("ts") or ""),
        "ts_taipei": _format_taipei_ts(trace.get("ts")),
        "llm_start_taipei": _format_taipei_list_ts(llm_start) if llm_start else "-",
        "outcome": str(trace.get("outcome") or ""),
        "model": trace.get("model"),
        "user_message": str(trace.get("user_message") or ""),
        "fast_path": bool(trace.get("fast_path")),
        "playbook_hits": list(trace.get("playbook_hits") or []),
        "history_msg_count": int(trace.get("history_msg_count") or 0),
        "history_char_count": int(trace.get("history_char_count") or 0),
        "iterations": int(trace.get("iterations") or 0),
        "total_ms": int(trace.get("total_ms") or 0),
        "llm_ms": _total_llm_ms(trace),
        "usage": _normalize_usage(trace.get("usage")),
        "usage_by_iteration": list(trace.get("usage_by_iteration") or []),
        "tools": list(trace.get("tools") or []),
        "timeline": _build_timeline(trace),
        "reply": reply,
        "reply_char_count": int(trace.get("reply_char_count") or 0),
        "legacy_no_reply": reply is None,
    }
