"""run_agent() request-trace instrumentation (ADR-0013): one trace saved per
return path with `outcome` set correctly, full field coverage, save-failure
resilience, and zero behavioral change to messages/replies.
"""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from groq import APIStatusError, BadRequestError, RateLimitError

from agent import agent as agent_module
from agent import fast_path as fast_path_module
from agent.db.backend import get_backend


def _text_response(text: str, prompt: int = 10, completion: int = 20):
    message = SimpleNamespace(content=text, tool_calls=None)
    choice = SimpleNamespace(message=message)
    return SimpleNamespace(
        choices=[choice],
        usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion),
    )


def _tool_response(tool_name: str, tool_args: dict, prompt: int = 15, completion: int = 5):
    tool_call = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(name=tool_name, arguments=json.dumps(tool_args)),
    )
    message = SimpleNamespace(content=None, tool_calls=[tool_call])
    choice = SimpleNamespace(message=message)
    return SimpleNamespace(
        choices=[choice],
        usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion),
    )


def _bad_request_error(code: str, message: str = "tool call validation failed") -> BadRequestError:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(
        400,
        request=req,
        json={"error": {"message": message, "type": "invalid_request_error", "code": code}},
    )
    return BadRequestError(f"Error code: 400 - {resp.json()}", response=resp, body=resp.json())


def _rate_limit_error() -> RateLimitError:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(
        429,
        request=req,
        json={
            "error": {
                "message": "Rate limit reached for requests",
                "type": "requests",
                "code": "rate_limit_exceeded",
            }
        },
    )
    return RateLimitError(f"Error code: 429 - {resp.json()}", response=resp, body=resp.json())


@pytest.fixture
def mock_client(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(agent_module, "_client", lambda: client)
    return client


def _latest_trace(chat_id: str = "111") -> dict:
    traces = get_backend().list_traces(chat_id=chat_id)
    assert traces, "expected a saved trace"
    return traces[0]


# --- outcome coverage: one save_trace call per return path ---


def test_completed_outcome_with_tool_call_saves_full_trace(local_store, mock_client, monkeypatch):
    def fake_tool(symbol):
        return {"symbol": symbol, "buy": 10}

    monkeypatch.setitem(agent_module.TOOL_FUNCTIONS, "get_quote", fake_tool)
    mock_client.chat.completions.create.side_effect = [
        _tool_response("get_quote", {"symbol": "AAPL"}, prompt=15, completion=5),
        _text_response("AAPL 分析師評級：買入 10", prompt=30, completion=12),
    ]
    history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]

    out = agent_module.run_agent("AAPL 分析師怎麼看？", history, chat_id="111")

    assert out == "AAPL 分析師評級：買入 10"
    trace = _latest_trace()
    assert trace["outcome"] == "completed"
    assert trace["fast_path"] is False
    assert trace["chat_id"] == "111"
    assert trace["user_message"] == "AAPL 分析師怎麼看？"
    assert trace["history_msg_count"] == 2
    assert trace["history_char_count"] == len("hi") + len("hello")
    assert trace["iterations"] == 2
    assert trace["reply_char_count"] == len("AAPL 分析師評級：買入 10")
    assert trace["model"] == agent_module.MODEL
    assert trace["total_ms"] >= 0

    tools = trace["tools"]
    assert len(tools) == 1
    tool = tools[0]
    assert tool["name"] == "get_quote"
    assert tool["iteration"] == 1
    assert tool["result_type"] == "dict"
    assert tool["result_size"] == 2
    assert tool["ok"] is True
    assert tool["duration_ms"] >= 0
    assert json.loads(tool["args"]) == {"symbol": "AAPL"}

    assert len(trace["usage_by_iteration"]) == 2
    assert trace["usage_by_iteration"][0]["iteration"] == 1
    assert datetime.fromisoformat(trace["usage_by_iteration"][0]["started_at"]).tzinfo is not None
    assert trace["usage_by_iteration"][0]["duration_ms"] >= 0
    assert trace["usage_by_iteration"][0]["prompt"] == 15
    assert trace["usage_by_iteration"][0]["completion"] == 5
    assert trace["usage_by_iteration"][0]["action"] == "tool_calls"
    assert trace["usage_by_iteration"][1]["iteration"] == 2
    assert datetime.fromisoformat(trace["usage_by_iteration"][1]["started_at"]).tzinfo is not None
    assert trace["usage_by_iteration"][1]["duration_ms"] >= 0
    assert trace["usage_by_iteration"][1]["prompt"] == 30
    assert trace["usage_by_iteration"][1]["completion"] == 12
    assert trace["usage_by_iteration"][1]["action"] == "final_reply"
    assert trace["reply"] == "AAPL 分析師評級：買入 10"
    assert trace["usage"] == {
        "prompt_tokens": 45,
        "completion_tokens": 17,
        "total_tokens": 62,
    }


def test_completed_outcome_with_tool_call_and_playbook_hit_saves_trace(
    local_store, mock_client, monkeypatch
):
    """completed + 至少一次工具呼叫 + 命中 playbook 的組合：trace["playbook_hits"]
    須含正確的 source/score（contract Tests required › Trace 第二項字面要求）。"""

    def fake_tool(date_from, date_to, symbol=None):
        return [{"symbol": symbol or "AAPL", "date": "2026-08-01", "hour": "amc"}]

    monkeypatch.setitem(agent_module.TOOL_FUNCTIONS, "get_earnings_calendar", fake_tool)
    mock_client.chat.completions.create.side_effect = [
        _tool_response("get_earnings_calendar", {"date_from": "2026-07-27", "date_to": "2026-08-02"}),
        _text_response("本週財報：AAPL 8/1 盤後"),
    ]

    out = agent_module.run_agent("本週有什麼公司發布財報", [], chat_id="777")

    assert out == "本週財報：AAPL 8/1 盤後"
    trace = _latest_trace("777")
    assert trace["outcome"] == "completed"
    assert len(trace["tools"]) == 1
    assert trace["tools"][0]["name"] == "get_earnings_calendar"

    hits = trace["playbook_hits"]
    assert hits, "expected playbook_hits to be non-empty for a calibrated hit query"
    assert hits[0]["source"] == "earnings#財報行事曆時間查詢"
    assert hits[0]["score"] >= agent_module.MIN_SCORE


def test_loop_exceeded_outcome_saves_trace(local_store, mock_client):
    mock_client.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="call_1",
                            function=SimpleNamespace(
                                name="nonexistent_tool", arguments=json.dumps({"symbol": "AAPL"})
                            ),
                        )
                    ],
                )
            )
        ],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )

    out = agent_module.run_agent("test", [], chat_id="222")

    assert out == "（推理超過最大迴圈次數，請換個問法重試）"
    trace = _latest_trace("222")
    assert trace["outcome"] == "loop_exceeded"
    assert trace["iterations"] == agent_module.MAX_TOOL_LOOPS


def test_tool_error_short_circuits_and_saves_trace(local_store, mock_client, monkeypatch):
    """A known tool raising an internal exception (Finnhub/IAM/SSM failure)
    must short-circuit with a fixed reply instead of feeding the error back
    to the model, which has fabricated answers from {"error"} tool results
    in production."""

    def raising_tool(symbol):
        raise RuntimeError("finnhub http 500")

    monkeypatch.setitem(agent_module.TOOL_FUNCTIONS, "get_quote", raising_tool)
    mock_client.chat.completions.create.side_effect = [
        _tool_response("get_quote", {"symbol": "AAPL"}),
    ]

    out = agent_module.run_agent("AAPL 現在股價？", [], chat_id="555")

    assert out == "⚠️ 目前無法取得資料，請稍後再試。"
    assert mock_client.chat.completions.create.call_count == 1

    trace = _latest_trace("555")
    assert trace["outcome"] == "tool_error"
    assert len(trace["tools"]) == 1
    tool = trace["tools"][0]
    assert tool["name"] == "get_quote"
    assert tool["ok"] is False


def test_unknown_tool_error_feeds_back_to_model_and_continues(local_store, mock_client):
    """Unknown-tool errors (hallucinated tool name) are model-correctable
    and must keep flowing back into `messages` so the model can retry with
    a valid tool name — unlike a known tool's internal exception."""
    mock_client.chat.completions.create.side_effect = [
        _tool_response("nonexistent_tool", {"symbol": "AAPL"}),
        _text_response("已改用正確工具回覆"),
    ]

    out = agent_module.run_agent("test", [], chat_id="556")

    assert out == "已改用正確工具回覆"
    assert mock_client.chat.completions.create.call_count == 2

    trace = _latest_trace("556")
    assert trace["outcome"] == "completed"
    assert trace["tools"][0]["name"] == "nonexistent_tool"
    assert trace["tools"][0]["ok"] is False


def test_groq_error_429_outcome_saves_trace(local_store, mock_client):
    mock_client.chat.completions.create.side_effect = _rate_limit_error()

    out = agent_module.run_agent("test", [], chat_id="333")

    assert out == "⏳ 今日 AI 額度已用完或請求過於頻繁，請稍後再試。"
    trace = _latest_trace("333")
    assert trace["outcome"] == "groq_error"


def test_tool_use_failed_exhausted_outcome_saves_trace(local_store, mock_client):
    mock_client.chat.completions.create.side_effect = [
        _bad_request_error("tool_use_failed") for _ in range(agent_module.MAX_TOOL_LOOPS)
    ]

    out = agent_module.run_agent("本月市場走勢如何?", [], chat_id="444")

    assert out == "⚠️ 工具呼叫連續失敗，請換個問法再試。"
    trace = _latest_trace("444")
    assert trace["outcome"] == "tool_use_failed_exhausted"


def test_fast_path_outcome_saves_trace(local_store, mock_client, monkeypatch):
    monkeypatch.setattr(
        fast_path_module,
        "get_earnings_calendar",
        lambda date_from, date_to, symbol=None: [
            {"symbol": symbol, "date": "2026-10-29", "hour": "amc"}
        ],
    )

    out = agent_module.run_agent("META的財報是什麼時候", [])

    mock_client.chat.completions.create.assert_not_called()
    trace = _latest_trace("__none__")
    assert trace["outcome"] == "fast_path"
    assert trace["fast_path"] is True
    assert trace["iterations"] == 0
    assert trace["tools"] == []
    assert trace["reply_char_count"] == len(out)


def test_run_agent_without_chat_id_uses_none_sentinel(local_store, mock_client):
    mock_client.chat.completions.create.return_value = _text_response("回覆")

    agent_module.run_agent("test", [])

    trace = _latest_trace("__none__")
    assert trace["chat_id"] == "__none__"


# --- save_trace failure must not affect the reply ---


def test_save_trace_failure_does_not_break_reply(local_store, mock_client, monkeypatch):
    mock_client.chat.completions.create.return_value = _text_response("回覆內容")

    def boom(_trace):
        raise RuntimeError("db down")

    monkeypatch.setattr(get_backend(), "save_trace", boom)

    out = agent_module.run_agent("test", [], chat_id="666")

    assert out == "回覆內容"


# --- zero-invasion: messages sent to Groq / reply text unaffected by trace ---


def test_zero_invasion_messages_and_reply_unaffected_by_trace(local_store, mock_client):
    mock_client.chat.completions.create.return_value = _text_response("這是回覆")

    out = agent_module.run_agent("本週有什麼公司發布財報", [])

    assert out == "這是回覆"
    messages = mock_client.chat.completions.create.call_args.kwargs["messages"]
    system_messages = [m["content"] for m in messages if m["role"] == "system"]
    assert len(system_messages) == 2, "base system message + injected playbook context unchanged"
    assert "來源：earnings#財報行事曆時間查詢" in system_messages[1]
    assert messages[-1] == {"role": "user", "content": "本週有什麼公司發布財報"}


# --- Harbor Receipt trace enrichment (reply, timing, events, previews) ---


def test_reply_truncates_at_trace_max_reply_chars_but_keeps_original_count(local_store, mock_client):
    long_reply = "A" * 4500
    mock_client.chat.completions.create.return_value = _text_response(long_reply)

    out = agent_module.run_agent("長回覆測試", [], chat_id="trunc-1")

    assert out == long_reply
    trace = _latest_trace("trunc-1")
    assert trace["reply_char_count"] == 4500
    assert len(trace["reply"]) == agent_module.TRACE_MAX_REPLY_CHARS
    assert trace["reply"].endswith("...")
    assert trace["reply"] == "A" * (agent_module.TRACE_MAX_REPLY_CHARS - 3) + "..."


def test_usage_by_iteration_records_entry_when_usage_is_missing(local_store, mock_client):
    resp_no_usage = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="無 usage 回覆", tool_calls=None))],
        usage=None,
    )
    mock_client.chat.completions.create.return_value = resp_no_usage

    out = agent_module.run_agent("test", [], chat_id="no-usage-1")

    assert out == "無 usage 回覆"
    trace = _latest_trace("no-usage-1")
    assert len(trace["usage_by_iteration"]) == 1
    entry = trace["usage_by_iteration"][0]
    assert entry["iteration"] == 1
    assert entry["duration_ms"] >= 0
    assert entry["prompt"] == 0
    assert entry["completion"] == 0
    assert entry["action"] == "final_reply"
    assert trace["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def test_tool_use_failed_retry_and_recovery_records_error_iteration(local_store, mock_client):
    mock_client.chat.completions.create.side_effect = [
        _bad_request_error("tool_use_failed", "bad args token=SECRET_VAL " + "z" * 400),
        _text_response("重試後成功", prompt=25, completion=15),
    ]

    out = agent_module.run_agent("test retry", [], chat_id="retry-1")

    assert out == "重試後成功"
    trace = _latest_trace("retry-1")
    assert trace["outcome"] == "completed"
    assert trace["iterations"] == 2
    assert len(trace["usage_by_iteration"]) == 2
    err_entry, ok_entry = trace["usage_by_iteration"]
    assert err_entry["iteration"] == 1
    assert datetime.fromisoformat(err_entry["started_at"]).tzinfo is not None
    assert err_entry["duration_ms"] >= 0
    assert err_entry["prompt"] == 0
    assert err_entry["completion"] == 0
    assert err_entry["action"] == "error"
    assert err_entry["event"] == "tool_use_failed"
    assert err_entry["status_code"] == 400
    assert "SECRET_VAL" not in err_entry["error"]
    assert "token=***" in err_entry["error"]
    assert len(err_entry["error"]) <= agent_module.TRACE_MAX_ERROR_CHARS

    assert ok_entry["iteration"] == 2
    assert datetime.fromisoformat(ok_entry["started_at"]).tzinfo is not None
    assert ok_entry["action"] == "final_reply"
    assert ok_entry["prompt"] == 25
    assert ok_entry["completion"] == 15
    assert trace["usage"] == {"prompt_tokens": 25, "completion_tokens": 15, "total_tokens": 40}


def test_api_status_error_records_groq_error_in_usage_by_iteration(local_store, mock_client):
    mock_client.chat.completions.create.side_effect = _rate_limit_error()

    out = agent_module.run_agent("test groq err", [], chat_id="groq-err-1")

    assert out == agent_module.GROQ_RATE_LIMIT_MESSAGE
    trace = _latest_trace("groq-err-1")
    assert trace["outcome"] == "groq_error"
    assert trace["reply"] == agent_module.GROQ_RATE_LIMIT_MESSAGE
    assert len(trace["usage_by_iteration"]) == 1
    err_entry = trace["usage_by_iteration"][0]
    assert err_entry["iteration"] == 1
    assert datetime.fromisoformat(err_entry["started_at"]).tzinfo is not None
    assert err_entry["duration_ms"] >= 0
    assert err_entry["prompt"] == 0
    assert err_entry["completion"] == 0
    assert err_entry["action"] == "error"
    assert err_entry["event"] == "groq_error"
    assert err_entry["status_code"] == 429
    assert len(err_entry["error"]) <= agent_module.TRACE_MAX_ERROR_CHARS


def test_stock_news_tool_records_evidence_preview_capped_and_truncated(
    local_store, mock_client, monkeypatch
):
    long_headline = "Apple unveils breakthrough chip " + "X" * 150
    news_rows = [
        {
            "headline": long_headline if i == 0 else f"Apple story {i}",
            "summary": "s",
            "url": f"https://example.com/{i}",
            "published_at": f"2026-07-2{8 - i}T09:00:00+08:00",
            "source": "Reuters",
        }
        for i in range(6)
    ]

    monkeypatch.setitem(agent_module.TOOL_FUNCTIONS, "get_stock_news", lambda symbol, days_back=7: news_rows)
    mock_client.chat.completions.create.side_effect = [
        _tool_response("get_stock_news", {"symbol": "AAPL"}),
        _text_response("蘋果新聞整理"),
    ]

    agent_module.run_agent("AAPL 最近有什麼新聞", [], chat_id="news-ev-1")

    trace = _latest_trace("news-ev-1")
    tool = trace["tools"][0]
    assert "evidence_preview" in tool
    assert len(tool["evidence_preview"]) == 5
    first = tool["evidence_preview"][0]
    assert first["published_at"] == "2026-07-28"
    assert first["source"] == "Reuters"
    assert len(first["headline"]) == 120
    assert first["headline"].endswith("...")
    assert "published_dates" in tool


def test_non_news_tools_record_compact_summary_preview(local_store, mock_client, monkeypatch):
    monkeypatch.setitem(
        agent_module.TOOL_FUNCTIONS,
        "get_quote",
        lambda symbol: {
            "symbol": symbol,
            "current_price": 213.25,
            "change": 2.75,
            "change_percent": 1.31,
        },
    )
    monkeypatch.setitem(
        agent_module.TOOL_FUNCTIONS,
        "get_earnings_calendar",
        lambda date_from, date_to, symbol=None: [
            {"symbol": "AAPL", "date": "2026-08-01", "hour": "amc"},
            {"symbol": "MSFT", "date": "2026-08-02", "hour": "bmo"},
        ],
    )
    monkeypatch.setitem(
        agent_module.TOOL_FUNCTIONS,
        "search_knowledge_base",
        lambda query: {
            "results": [
                {"source": "terminology#EPS", "heading": "EPS", "content": "long text"},
            ]
        },
    )
    monkeypatch.setitem(
        agent_module.TOOL_FUNCTIONS,
        "get_market_summary",
        lambda days_back=1: {
            "summary": "大盤收紅 token=LEAKED_SECRET " + "字" * 300,
            "date_range": "2026-07-28",
        },
    )
    monkeypatch.setitem(
        agent_module.TOOL_FUNCTIONS,
        "get_stock_news",
        lambda symbol, days_back=7: [],
    )

    mock_client.chat.completions.create.side_effect = [
        _tool_response("get_quote", {"symbol": "AAPL"}),
        _tool_response("get_earnings_calendar", {"date_from": "2026-08-01", "date_to": "2026-08-07"}),
        _tool_response("search_knowledge_base", {"query": "EPS"}),
        _tool_response("get_market_summary", {"days_back": 1}),
        _tool_response("get_stock_news", {"symbol": "ZZZZ"}),
        _text_response("全部完成"),
    ]

    agent_module.run_agent("綜合查詢", [], chat_id="non-news-1")

    trace = _latest_trace("non-news-1")
    tools_by_name = {t["name"]: t for t in trace["tools"]}

    assert "AAPL" in tools_by_name["get_quote"]["summary_preview"]
    assert "213.25" in tools_by_name["get_quote"]["summary_preview"]

    assert "AAPL 2026-08-01" in tools_by_name["get_earnings_calendar"]["summary_preview"]

    assert "terminology#EPS" in tools_by_name["search_knowledge_base"]["summary_preview"]

    ms_preview = tools_by_name["get_market_summary"]["summary_preview"]
    assert len(ms_preview) <= 200
    assert ms_preview.endswith("...")
    assert "LEAKED_SECRET" not in ms_preview
    assert "token=***" in ms_preview
    assert tools_by_name["get_market_summary"]["date_range"] == "2026-07-28"

    empty_news_tool = tools_by_name["get_stock_news"]
    assert "evidence_preview" not in empty_news_tool
    assert "summary_preview" in empty_news_tool

    # Confirm Groq messages never receive any trace fields
    for call in mock_client.chat.completions.create.call_args_list:
        serialized = json.dumps(call.kwargs["messages"], ensure_ascii=False)
        assert "evidence_preview" not in serialized
        assert "summary_preview" not in serialized
        assert "usage_by_iteration" not in serialized
        assert "started_at" not in serialized
        assert trace["trace_id"] not in serialized
