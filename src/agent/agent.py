"""Groq tool-use agent loop."""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from functools import lru_cache

from groq import APIStatusError, BadRequestError, Groq

from agent.config import groq_api_key
from agent.db.backend import get_backend
from agent.db.watchlist import get_watchlist
from agent.fast_path import extract_ticker, try_fast_answer
from agent.knowledge.retrieval import EXCEPTIONS_DIR, PLAYBOOKS_DIR, Section, retrieve_scored
from agent.prompts import SYSTEM_INSTRUCTION, watchlist_context
from agent.time_utils import format_taipei_datetime, taipei_today, to_taipei_date
from agent.tools import ALL_TOOL_SCHEMAS, TOOL_FUNCTIONS

log = logging.getLogger(__name__)

MODEL = "openai/gpt-oss-120b"
MAX_TOOL_LOOPS = 10
MAX_TOOL_USE_FAILED_RETRIES = 3

# Request trace TTL (ADR-0013): aligned with CONVERSATION_TTL_SECONDS (30 days).
TRACE_TTL_SECONDS = 30 * 24 * 3600
TRACE_MAX_PUBLISHED_DATES = 20
TRACE_MAX_ERROR_CHARS = 300
TRACE_MAX_REPLY_CHARS = 4000
TRACE_MAX_EVIDENCE_ITEMS = 5
TRACE_MAX_HEADLINE_CHARS = 120
TRACE_MAX_SUMMARY_PREVIEW_CHARS = 200

_TOKEN_RE = re.compile(r"token=[^&\s]+")
_BOT_TOKEN_RE = re.compile(r"(?<=api\.telegram\.org/bot)[^/\s'\"]+|(?<=/bot)\d+:[^/\s'\"]+")

# --- Playbook pre-injection (ADR-0009) ---
# top_k=2 per spec/contract: at most the two best-matching playbook sections
# are candidates for injection.
PLAYBOOK_TOP_K = 2

# MIN_SCORE: unnormalized BM25 threshold (see agent.knowledge.retrieval) a
# playbook section's score must clear to be injected. Calibrated against
# knowledge/playbooks/ real content (2026-07-27, `python -m agent.knowledge.debug
# --source playbook`):
#   - genuine positive-class hits score >= ~6.9 (e.g. "本週有什麼公司發布財報" ->
#     earnings#財報行事曆時間查詢 = 10.3; "今天大盤怎樣" -> market-trends = 6.9;
#     "AAPL 有什麼新聞" -> stock-news = 7.3)
#   - cross-playbook noise from generic phrasing overlap (e.g. "有什麼") tops
#     out around 2.7; fully irrelevant queries (e.g. "今天天氣如何") top out
#     around 0.9 (coincidental single-token overlap)
# 3.5 sits above both noise bands and below every genuine hit observed.
MIN_SCORE = 3.5

# --- Off-topic pre-LLM intercept ---
# EXCEPTION_MIN_SCORE: unnormalized BM25 threshold (see agent.knowledge.retrieval)
# a knowledge/exceptions/off-topic.md section's score must clear before a
# query is treated as non-美股 off-topic. Calibrated against real content
# (2026-07-30, `python -m agent.knowledge.debug --source exceptions`):
#   - genuine off-topic hits score >= ~3.6 (e.g. "你好嗎"/"你是誰" = 3.591,
#     the lowest observed positive; typical hits run 5.4-11.2, e.g. "今天
#     天氣如何" = 7.7, "最近有什麼好看的電影" = 11.2)
#   - knowledge-base terminology questions (no playbook hit, so they rely on
#     this threshold alone) top out around 0.4 (e.g. "什麼是 EPS" / "本益比是
#     什麼" / "guidance 是什麼意思" all = 0.384, from generic "是什麼" overlap)
#   - playbook-routable queries (e.g. "AAPL 有什麼新聞" = 3.380) can score
#     close to this threshold too, but those are separately protected by the
#     `_retrieve_playbook_hits` non-empty guard in the intercept below, so
#     this constant only needs to clear the KB-question noise floor
# 3.5 sits just above the KB-question noise band (~0.4) and just below the
# lowest genuine off-topic hit observed (3.591).
EXCEPTION_MIN_SCORE = 3.5

OFF_TOPIC_REPLY = "非美股相關問題無法回答"

# --- Groq/tool-loop failure fallback replies ---
# finalize() returns these when the Groq call or tool loop fails outright
# rather than producing a genuine LLM answer. Callers that cache run_agent()'s
# return value (e.g. scheduler_handler._company_summary) must check the
# result against NON_CACHEABLE_FALLBACK_MESSAGES before caching it, so a
# transient failure isn't persisted as if it were real content (see bug fix:
# CRCL 2026-08-18 GROQ_ERROR_MESSAGE cached as a company summary for 30 days).
GROQ_ERROR_MESSAGE = "⚠️ AI 服務暫時無法回應，請稍後再試。"
GROQ_REQUEST_TOO_LARGE_MESSAGE = "⚠️ 這個問題需要的資料量超過目前額度限制，請把問題拆小或稍後再試。"
GROQ_RATE_LIMIT_MESSAGE = "⏳ 今日 AI 額度已用完或請求過於頻繁，請稍後再試。"
TOOL_USE_FAILED_MESSAGE = "⚠️ 工具呼叫連續失敗，請換個問法再試。"
TOOL_ERROR_MESSAGE = "⚠️ 目前無法取得資料，請稍後再試。"
LOOP_EXCEEDED_MESSAGE = "（推理超過最大迴圈次數，請換個問法重試）"

NON_CACHEABLE_FALLBACK_MESSAGES = frozenset(
    {
        GROQ_ERROR_MESSAGE,
        GROQ_REQUEST_TOO_LARGE_MESSAGE,
        GROQ_RATE_LIMIT_MESSAGE,
        TOOL_USE_FAILED_MESSAGE,
        TOOL_ERROR_MESSAGE,
        LOOP_EXCEEDED_MESSAGE,
    }
)


def _retrieve_playbook_hits(query: str) -> list[tuple[Section, float]]:
    """Score the query against the playbook index and keep only sections
    at or above MIN_SCORE (top_k=2 candidates per PLAYBOOK_TOP_K)."""
    hits = retrieve_scored(query, top_k=PLAYBOOK_TOP_K, source_dir=PLAYBOOKS_DIR)
    return [(section, score) for section, score in hits if score >= MIN_SCORE]


def _is_off_topic(query: str) -> bool:
    """True when the query matches the non-美股 exception corpus at or above
    EXCEPTION_MIN_SCORE. Only meaningful when combined with an empty
    `_retrieve_playbook_hits` result (see run_agent) — playbook-routable
    queries are never treated as off-topic even if they also happen to
    clear this threshold."""
    hits = retrieve_scored(query, top_k=1, source_dir=EXCEPTIONS_DIR)
    return bool(hits) and hits[0][1] >= EXCEPTION_MIN_SCORE


def _build_playbook_context(hits: list[tuple[Section, float]]) -> str:
    """Build a system-message string injecting the matched playbook sections,
    each tagged with its 檔名#標題 source citation (D3)."""
    parts = [
        "以下是根據使用者當前問題比對到的操作指引（playbook），"
        "請依此指引選擇工具與組織回覆，不需要在回覆中提到你參考了指引：",
    ]
    for section, _score in hits:
        parts.append(f"\n[來源：{section.source}]\n{section.content}")
    return "\n".join(parts)


def _sanitize_error(msg: str) -> str:
    return _BOT_TOKEN_RE.sub("***", _TOKEN_RE.sub("token=***", msg))


def _truncate_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3] + "..."


def _truncate_error(msg: str) -> str:
    return _truncate_text(_sanitize_error(msg), TRACE_MAX_ERROR_CHARS)


def _build_tools() -> list[dict]:
    """Convert tool schemas to OpenAI/Groq function definitions."""
    return [
        {
            "type": "function",
            "function": {
                "name": schema["name"],
                "description": schema["description"],
                "parameters": schema["input_schema"],
            },
        }
        for schema in ALL_TOOL_SCHEMAS
    ]


@lru_cache(maxsize=1)
def _client() -> Groq:
    return Groq(api_key=groq_api_key())


def _run_tool(name: str, tool_input: dict) -> dict:
    fn = TOOL_FUNCTIONS.get(name)
    if fn is None:
        return {"error": f"unknown tool '{name}'"}
    try:
        result = fn(**tool_input)
        size = len(result) if isinstance(result, (list, dict, str)) else None
        log.info(
            "tool %s succeeded: args=%s result_type=%s result_size=%s",
            name,
            _sanitize_error(json.dumps(tool_input, ensure_ascii=False, default=str)),
            type(result).__name__,
            size,
        )
        if isinstance(result, dict):
            return result
        return {"result": result}
    except Exception as e:
        log.warning("tool %s failed: %s", name, _sanitize_error(str(e)))
        return {"error": _sanitize_error(str(e)), "tool": name}


def _build_summary_preview(tool_result: dict) -> str:
    result_list = tool_result.get("result")
    if isinstance(result_list, list):
        if not result_list:
            return "[] (0 items)"
        if (
            isinstance(result_list[0], dict)
            and "symbol" in result_list[0]
            and "date" in result_list[0]
        ):
            parts = []
            for it in result_list[:5]:
                hour = f" ({it['hour']})" if it.get("hour") else ""
                parts.append(f"{it.get('symbol', '?')} {it.get('date', '?')}{hour}")
            suffix = f" (total {len(result_list)})" if len(result_list) > 5 else ""
            return ", ".join(parts) + suffix
        return " ".join(json.dumps(result_list[:3], ensure_ascii=False, default=str).split())

    if "symbol" in tool_result and "current_price" in tool_result:
        pct = tool_result.get("change_percent")
        pct_str = f" ({pct:+.2f}%)" if isinstance(pct, (int, float)) else ""
        return f"{tool_result.get('symbol')} price={tool_result.get('current_price')}{pct_str}"

    kb_results = tool_result.get("results")
    if isinstance(kb_results, list):
        sources = [
            str(r["source"])
            for r in kb_results[:5]
            if isinstance(r, dict) and r.get("source")
        ]
        if sources:
            return f"hits({len(kb_results)}): {', '.join(sources)}"
        return f"hits({len(kb_results)})"

    summary = tool_result.get("summary")
    if isinstance(summary, str):
        return " ".join(summary.split())

    return " ".join(json.dumps(tool_result, ensure_ascii=False, default=str).split())


def _summarize_tool_trace_extras(tool_result: dict, tool_ok: bool) -> dict:
    """Extract compact observability fields for `tool_trace` without risking
    DynamoDB item-size bloat."""
    extras: dict = {}
    if not tool_ok:
        extras["error"] = _truncate_error(str(tool_result.get("error") or ""))
        return extras

    date_range = tool_result.get("date_range")
    if isinstance(date_range, str) and date_range:
        extras["date_range"] = date_range

    result_list = tool_result.get("result")
    if isinstance(result_list, list):
        dates = sorted({
            d
            for item in result_list
            if isinstance(item, dict)
            and (d := to_taipei_date(item.get("published_at")))
        })
        if dates:
            extras["published_dates"] = dates[:TRACE_MAX_PUBLISHED_DATES]

        news_items = [
            item for item in result_list if isinstance(item, dict) and "headline" in item
        ]
        if news_items:
            extras["evidence_preview"] = [
                {
                    "published_at": to_taipei_date(item.get("published_at"))
                    or str(item.get("published_at") or ""),
                    "source": str(item.get("source") or ""),
                    "headline": _truncate_text(
                        _sanitize_error(str(item.get("headline") or "")),
                        TRACE_MAX_HEADLINE_CHARS,
                    ),
                }
                for item in news_items[:TRACE_MAX_EVIDENCE_ITEMS]
            ]
            return extras

    preview = _build_summary_preview(tool_result)
    if preview:
        extras["summary_preview"] = _truncate_text(
            _sanitize_error(preview), TRACE_MAX_SUMMARY_PREVIEW_CHARS
        )
    return extras


def _build_history_messages(history: list[dict]) -> list[dict]:
    """Map stored chat history to Groq chat messages (user/assistant roles).

    When a stored message includes a `timestamp`, prepend its Asia/Taipei
    `[YYYY-MM-DD HH:MM]` context so the model can tell when prior turns took
    place. Messages without `timestamp` are passed through unchanged.
    """
    messages = []
    for msg in history:
        role = "user" if msg["role"] == "user" else "assistant"
        content = msg["content"]
        ts_label = format_taipei_datetime(msg.get("timestamp"))
        if ts_label:
            content = f"[{ts_label}] {content}"
        messages.append({"role": role, "content": content})
    return messages


def run_agent(user_message: str, history: list[dict], chat_id: str | None = None) -> str:
    """Run the Groq tool-use loop until completion. Returns the final assistant text.

    chat_id: when provided, the caller's watchlist is injected as a system
    message that scopes earnings queries to it (empty watchlist blocks
    earnings queries entirely). Omitted for internal/non-chat callers
    (e.g. scheduler's per-company summary generation) where watchlist
    scoping doesn't apply.
    """
    # --- Request trace (ADR-0013): pure observation, accumulated alongside
    # the existing logic below and never fed back into `messages`. ---
    trace_start = time.perf_counter()
    trace_id = uuid.uuid4().hex[:12]
    trace_ts = datetime.now(timezone.utc).isoformat()
    trace_chat_id = chat_id if chat_id is not None else "__none__"
    history_msg_count = len(history)
    history_char_count = sum(len(item.get("content", "")) for item in history)
    playbook_hits: list[tuple[Section, float]] = []
    tool_trace: list[dict] = []
    usage_by_iteration: list[dict] = []
    iterations = 0

    def finalize(outcome: str, reply: str) -> str:
        total_ms = int((time.perf_counter() - trace_start) * 1000)
        prompt_tokens = sum(u.get("prompt", 0) for u in usage_by_iteration)
        completion_tokens = sum(u.get("completion", 0) for u in usage_by_iteration)
        trace = {
            "chat_id": trace_chat_id,
            "ts": trace_ts,
            "trace_id": trace_id,
            "user_message": user_message,
            "fast_path": outcome == "fast_path",
            "playbook_hits": [
                {"source": section.source, "score": score} for section, score in playbook_hits
            ],
            "history_msg_count": history_msg_count,
            "history_char_count": history_char_count,
            "tools": tool_trace,
            "iterations": iterations,
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
            "usage_by_iteration": usage_by_iteration,
            "total_ms": total_ms,
            "outcome": outcome,
            "reply": _truncate_text(reply, TRACE_MAX_REPLY_CHARS),
            "reply_char_count": len(reply),
            "model": MODEL,
            "ttl": int(time.time()) + TRACE_TTL_SECONDS,
            "bucket": "trace",
        }
        try:
            get_backend().save_trace(trace)
        except Exception:
            log.warning("save_trace failed for trace_id=%s", trace_id, exc_info=True)
        return reply

    # Empty watchlist blocks earnings queries entirely (including explicit-
    # ticker ones), so the fast path — which answers a ticker's earnings
    # date directly without going through the LLM/system prompt — must be
    # skipped in that case; skip it entirely for a scoped chat_id whose
    # watchlist is empty.
    symbols: list[str] | None = None
    if chat_id is not None:
        symbols = [item["symbol"] for item in get_watchlist(chat_id)]

    if symbols is None or symbols:
        fast_answer = try_fast_answer(user_message)
        log.info(
            "fast_path query=%r ticker=%s hit=%s",
            user_message,
            extract_ticker(user_message),
            fast_answer is not None,
        )
        if fast_answer is not None:
            return finalize("fast_path", fast_answer)

    # Pre-injection (ADR-0009): retrieve against the *current* user message
    # only (never history, to structurally resist history-pollution) before
    # entering the tool loop.
    playbook_hits = _retrieve_playbook_hits(user_message)

    # Off-topic pre-LLM intercept: a query is treated as non-美股 off-topic
    # only when it clears the exception corpus threshold *and* matched no
    # playbook — a playbook match means the query is routable to a known
    # tool, so it's always answered even if it also happens to score against
    # the exception corpus.
    if not playbook_hits and _is_off_topic(user_message):
        log.info("off_topic query=%r", user_message)
        return finalize("off_topic", OFF_TOPIC_REPLY)

    messages: list[dict] = [
        {
            "role": "system",
            "content": f"今天日期是 {taipei_today().isoformat()}（台灣時間 UTC+8）。\n{SYSTEM_INSTRUCTION}",
        }
    ]

    if symbols is not None:
        messages.append({"role": "system", "content": watchlist_context(symbols)})

    injected = bool(playbook_hits)
    log.info(
        "playbook_injection query=%r hits=%s injected=%s",
        user_message,
        [{"source": section.source, "score": round(score, 3)} for section, score in playbook_hits],
        injected,
    )
    if injected:
        messages.append({"role": "system", "content": _build_playbook_context(playbook_hits)})

    messages.extend(_build_history_messages(history))
    messages.append({"role": "user", "content": user_message})

    tools = _build_tools()
    tool_use_failed_count = 0

    for _ in range(MAX_TOOL_LOOPS):
        iterations += 1
        llm_started = time.perf_counter()
        llm_started_at = datetime.now(timezone.utc).isoformat()
        try:
            response = _client().chat.completions.create(
                model=MODEL,
                messages=messages,
                tools=tools,
                temperature=0.7,
            )
        except BadRequestError as e:
            llm_ms = int((time.perf_counter() - llm_started) * 1000)
            error_code = e.body.get("error", {}).get("code") if isinstance(e.body, dict) else None
            if error_code != "tool_use_failed":
                raise
            usage_by_iteration.append({
                "iteration": iterations,
                "started_at": llm_started_at,
                "duration_ms": llm_ms,
                "prompt": 0,
                "completion": 0,
                "action": "error",
                "event": "tool_use_failed",
                "status_code": getattr(e, "status_code", 400),
                "error": _truncate_error(str(e)),
            })
            tool_use_failed_count += 1
            if tool_use_failed_count > MAX_TOOL_USE_FAILED_RETRIES:
                log.warning(
                    "tool_use_failed exceeded retry limit (%s): %s",
                    tool_use_failed_count,
                    _sanitize_error(str(e)),
                )
                return finalize("tool_use_failed_exhausted", TOOL_USE_FAILED_MESSAGE)
            log.warning("tool_use_failed, asking model to retry: %s", _sanitize_error(str(e)))
            messages.append({
                "role": "user",
                "content": (
                    "工具呼叫參數不符合規範，請依照以下錯誤訊息修正參數後重新呼叫工具：\n"
                    f"{_sanitize_error(str(e))}"
                ),
            })
            continue
        except APIStatusError as e:
            llm_ms = int((time.perf_counter() - llm_started) * 1000)
            usage_by_iteration.append({
                "iteration": iterations,
                "started_at": llm_started_at,
                "duration_ms": llm_ms,
                "prompt": 0,
                "completion": 0,
                "action": "error",
                "event": "groq_error",
                "status_code": e.status_code,
                "error": _truncate_error(str(e)),
            })
            log.warning(
                "groq API error status=%s: %s", e.status_code, _sanitize_error(str(e))
            )
            if e.status_code == 413:
                return finalize("groq_error", GROQ_REQUEST_TOO_LARGE_MESSAGE)
            if e.status_code == 429:
                return finalize("groq_error", GROQ_RATE_LIMIT_MESSAGE)
            return finalize("groq_error", GROQ_ERROR_MESSAGE)

        llm_ms = int((time.perf_counter() - llm_started) * 1000)
        message = response.choices[0].message
        tool_calls = message.tool_calls
        usage = getattr(response, "usage", None)
        prompt_tokens = (getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
        completion_tokens = (getattr(usage, "completion_tokens", 0) or 0) if usage else 0
        usage_by_iteration.append({
            "iteration": iterations,
            "started_at": llm_started_at,
            "duration_ms": llm_ms,
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "action": "tool_calls" if tool_calls else "final_reply",
        })
        if usage:
            log.info(
                "groq usage: input=%s output=%s",
                prompt_tokens,
                completion_tokens,
            )
        if tool_calls:
            messages.append({
                "role": "assistant",
                "content": message.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in tool_calls
                ],
            })

            for tc in tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                tool_started = time.perf_counter()
                tool_result = _run_tool(tc.function.name, args)
                tool_ok = "error" not in tool_result
                tool_entry = {
                    "iteration": iterations,
                    "name": tc.function.name,
                    "args": _sanitize_error(json.dumps(args, ensure_ascii=False, default=str)),
                    "duration_ms": int((time.perf_counter() - tool_started) * 1000),
                    "result_type": type(tool_result).__name__,
                    "result_size": len(tool_result) if isinstance(tool_result, (list, dict, str)) else None,
                    "ok": tool_ok,
                }
                tool_entry.update(_summarize_tool_trace_extras(tool_result, tool_ok))
                tool_trace.append(tool_entry)
                # A known tool raising an internal exception (Finnhub HTTP
                # failure, IAM/SSM permission error, ...) must not be fed
                # back into `messages`: llama-3.3-70b has been observed to
                # fabricate answers (e.g. earnings dates) from an {"error"}
                # tool result instead of surfacing the failure. Short-circuit
                # decisively instead of looping the model further.
                # Unknown-tool errors (hallucinated tool name) are excluded
                # here because they're model-correctable — falling through
                # feeds the error back so the model can retry with a valid
                # tool name, same as before this change.
                if not tool_ok and tc.function.name in TOOL_FUNCTIONS:
                    log.warning(
                        "tool error short-circuit: tool=%s error=%s",
                        tc.function.name,
                        tool_result.get("error"),
                    )
                    return finalize("tool_error", TOOL_ERROR_MESSAGE)
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(tool_result, ensure_ascii=False),
                })
            continue

        return finalize("completed", (message.content or "").strip())

    return finalize("loop_exceeded", LOOP_EXCEEDED_MESSAGE)
