"""TDD regression tests for 4-layer news freshness & temporal grounding fixes."""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent import agent as agent_module
from agent import market_summary as ms
from agent import prompts
from agent import scheduler_handler
from agent.db.backend import get_backend
from agent.db.conversations import build_messages, save_message
from agent.tools import _http as tools_http
from agent.tools import news as news_tool
from agent.trace import __main__ as trace_main


def _utc_epoch(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp())


def _text_response(text: str):
    message = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=20),
    )


def _tool_response(tool_name: str, tool_args: dict):
    tool_call = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(name=tool_name, arguments=json.dumps(tool_args)),
    )
    message = SimpleNamespace(content=None, tool_calls=[tool_call])
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


# ---------------------------------------------------------------------------
# Layer 1: Source & Ingestion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "item",
    [
        {},
        {"datetime": None},
        {"datetime": 0},
        {"datetime": -100},
        {"datetime": "not-a-timestamp"},
        {"datetime": True},
    ],
)
def test_published_at_returns_none_for_missing_or_invalid_datetime(item):
    """Missing/zero/negative/invalid datetime must NEVER fall back to now()."""
    assert ms._published_at(item) is None


def test_published_at_formats_valid_epoch_in_taipei_timezone():
    # 2026-07-27 18:30 UTC == 2026-07-28 02:30+08:00 (Asia/Taipei)
    ts = _utc_epoch(2026, 7, 27, 18, 30)
    assert ms._published_at({"datetime": ts}) == "2026-07-28T02:30:00+08:00"


def test_refresh_news_drops_missing_datetime_and_logs(local_store, monkeypatch, caplog):
    monkeypatch.setattr(ms, "taipei_today", lambda: date(2026, 7, 28), raising=False)
    fresh_ts = _utc_epoch(2026, 7, 28, 1, 0)  # 09:00+08:00

    def fake_company_news(symbol, date_from, date_to):
        if symbol != "AAPL":
            return []
        return [
            {"headline": "Apple missing datetime story", "summary": "s"},
            {"headline": "Apple zero datetime story", "summary": "s", "datetime": 0},
            {"headline": "Apple valid fresh story", "summary": "s", "datetime": fresh_ts},
        ]

    def fake_tech_news():
        return [
            {"headline": "AI story without timestamp", "summary": "OpenAI"},
            {"headline": "AI valid fresh story", "summary": "OpenAI", "datetime": fresh_ts},
        ]

    monkeypatch.setattr(ms, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(ms, "_fetch_tech_news", fake_tech_news)

    with caplog.at_level(logging.INFO):
        inserted = ms.refresh_news(days_back=1)

    assert inserted == 2
    with sqlite3.connect(local_store) as conn:
        rows = conn.execute("SELECT headline, published_at FROM news ORDER BY headline").fetchall()
    assert rows == [
        ("AI valid fresh story", "2026-07-28T09:00:00+08:00"),
        ("Apple valid fresh story", "2026-07-28T09:00:00+08:00"),
    ]
    assert any("Apple missing datetime story" in r.message for r in caplog.records)
    assert any("AI story without timestamp" in r.message for r in caplog.records)


def test_refresh_news_filters_stale_news_before_max_store_ai_cap(local_store, monkeypatch):
    """Old AI news (> MAX_STORE_AI items) must be filtered out BEFORE counting
    toward MAX_STORE_AI, and stale company news older than date_from must also
    be discarded."""
    monkeypatch.setattr(ms, "taipei_today", lambda: date(2026, 7, 28), raising=False)
    old_ts = _utc_epoch(2026, 7, 20, 12, 0)  # 2026-07-20, earlier than date_from=2026-07-27
    fresh_ts = _utc_epoch(2026, 7, 27, 18, 30)  # 2026-07-28T02:30+08:00

    def fake_company_news(symbol, date_from, date_to):
        if symbol != "NVDA":
            return []
        return [
            {"headline": "Nvidia old story from last week", "summary": "s", "datetime": old_ts},
            {"headline": "Nvidia fresh story today", "summary": "s", "datetime": fresh_ts},
        ]

    def fake_tech_news():
        stale_items = [
            {"headline": f"Old AI headline {i}", "summary": "AI", "datetime": old_ts}
            for i in range(ms.MAX_STORE_AI + 5)
        ]
        fresh_items = [
            {"headline": "Fresh AI headline 1", "summary": "AI", "datetime": fresh_ts},
            {"headline": "Fresh AI headline 2", "summary": "AI", "datetime": fresh_ts + 60},
        ]
        return stale_items + fresh_items

    monkeypatch.setattr(ms, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(ms, "_fetch_tech_news", fake_tech_news)

    inserted = ms.refresh_news(days_back=1)

    assert inserted == 3
    with sqlite3.connect(local_store) as conn:
        headlines = {r[0] for r in conn.execute("SELECT headline FROM news").fetchall()}
    assert headlines == {
        "Nvidia fresh story today",
        "Fresh AI headline 1",
        "Fresh AI headline 2",
    }


def test_get_stock_news_filters_sorts_newest_first_and_adds_taipei_published_at(monkeypatch):
    monkeypatch.setattr(news_tool, "taipei_today", lambda: date(2026, 7, 28), raising=False)

    mock_client = MagicMock()
    resp = MagicMock()
    resp.raise_for_status = MagicMock()

    # Window for days_back=3 on 2026-07-28 is [2026-07-25, 2026-07-28] (Taipei).
    ts_old = _utc_epoch(2026, 7, 20, 12, 0)  # out of window (too old)
    ts_future = _utc_epoch(2026, 7, 29, 12, 0)  # out of window (after date_to)
    # 6 valid items intentionally given in ascending (oldest-first) order:
    valid_epochs = [
        _utc_epoch(2026, 7, 25, 4, 0),   # 2026-07-25T12:00+08:00 (oldest valid -> dropped by top 5)
        _utc_epoch(2026, 7, 25, 16, 0),  # 2026-07-26T00:00+08:00
        _utc_epoch(2026, 7, 26, 12, 0),  # 2026-07-26T20:00+08:00
        _utc_epoch(2026, 7, 27, 6, 0),   # 2026-07-27T14:00+08:00
        _utc_epoch(2026, 7, 27, 15, 0),  # 2026-07-27T23:00+08:00
        _utc_epoch(2026, 7, 27, 18, 30), # 2026-07-28T02:30+08:00 (newest!)
    ]
    payload = [
        {"headline": "Missing dt", "summary": "...", "url": "u", "source": "s"},
        {"headline": "Zero dt", "summary": "...", "url": "u", "datetime": 0, "source": "s"},
        {"headline": "Too old", "summary": "...", "url": "u", "datetime": ts_old, "source": "s"},
        {"headline": "Too future", "summary": "...", "url": "u", "datetime": ts_future, "source": "s"},
    ] + [
        {"headline": f"Valid {i}", "summary": "...", "url": "u", "datetime": ep, "source": "Reuters"}
        for i, ep in enumerate(valid_epochs)
    ]
    resp.json.return_value = payload
    mock_client.get.return_value = resp
    monkeypatch.setattr(tools_http, "client", lambda: mock_client)
    monkeypatch.setattr(news_tool, "client", lambda: mock_client)

    out = news_tool.get_stock_news("AAPL", days_back=3)

    assert len(out) == 5
    assert [it["headline"] for it in out] == ["Valid 5", "Valid 4", "Valid 3", "Valid 2", "Valid 1"]
    assert out[0]["datetime"] == valid_epochs[5]
    assert out[0]["published_at"] == "2026-07-28T02:30:00+08:00"
    assert out[4]["published_at"] == "2026-07-26T00:00:00+08:00"


# ---------------------------------------------------------------------------
# Layer 2: Context Assembly
# ---------------------------------------------------------------------------


def test_format_news_block_includes_taipei_date_and_source_for_utc_and_taipei_rows():
    news = {
        "big7": [
            {
                "symbol": "NVDA",
                "headline": "Nvidia legacy UTC story",
                "summary": "Data center demand.",
                "published_at": "2026-07-27T18:30:00+00:00",  # -> 2026-07-28 in Taipei
                "source": "Reuters",
            },
            {
                "symbol": "AAPL",
                "headline": "Apple pure date story",
                "summary": "Services grow.",
                "published_at": "2026-07-26",
                "source": "",
            },
        ],
        "ai": [
            {
                "headline": "OpenAI launches model",
                "summary": "Frontier release.",
                "published_at": "2026-07-28T09:15:00+08:00",
                "source": "Bloomberg",
            },
        ],
    }

    formatted = ms._format_news_block(news)

    assert "[2026-07-28]" in formatted
    assert "Reuters" in formatted
    assert "[2026-07-26]" in formatted
    assert "Bloomberg" in formatted


def test_fetch_company_news_context_annotates_taipei_date_from_published_at_or_epoch(monkeypatch):
    epoch_taipei_27 = _utc_epoch(2026, 7, 26, 17, 0)  # 2026-07-27 01:00+08:00
    monkeypatch.setattr(
        scheduler_handler,
        "get_stock_news",
        MagicMock(
            return_value=[
                {
                    "headline": "Story with ISO",
                    "summary": "Sum A",
                    "published_at": "2026-07-27T18:30:00+00:00",
                },
                {
                    "headline": "Story with epoch only",
                    "summary": "Sum B",
                    "datetime": epoch_taipei_27,
                },
                {
                    "headline": "Story without date",
                    "summary": "Sum C",
                },
            ]
        ),
    )

    ctx = scheduler_handler._fetch_company_news_context("AAPL")
    lines = ctx.splitlines()

    assert lines[0] == "- [2026-07-28] Story with ISO: Sum A"
    assert lines[1] == "- [2026-07-27] Story with epoch only: Sum B"
    assert lines[2] == "- Story without date: Sum C"


def test_conversation_history_preserves_timestamp_and_formats_taipei_prefix(local_store):
    save_message("chat-ts", "user", "昨天問的問題")
    built = build_messages("chat-ts")

    assert len(built) == 1
    assert built[0]["role"] == "user"
    assert built[0]["content"] == "昨天問的問題"
    assert "timestamp" in built[0] and built[0]["timestamp"]

    formatted = agent_module._build_history_messages(
        [
            {"role": "user", "content": "AAPL 如何", "timestamp": "2026-07-27T06:30:00+00:00"},
            {"role": "assistant", "content": "舊回覆", "timestamp": "2026-07-27T18:45:00+00:00"},
            {"role": "user", "content": "無時間戳訊息"},
        ]
    )
    assert formatted == [
        {"role": "user", "content": "[2026-07-27 14:30] AAPL 如何"},
        {"role": "assistant", "content": "[2026-07-28 02:45] 舊回覆"},
        {"role": "user", "content": "無時間戳訊息"},
    ]


# ---------------------------------------------------------------------------
# Layer 3: Cache, Timezone & Stale-News Boundary
# ---------------------------------------------------------------------------


def test_compute_date_range_converts_legacy_utc_to_taipei_date():
    assert ms._compute_date_range([
        {"published_at": "2026-07-27T18:30:00+00:00"},  # 2026-07-28 Taipei
        {"published_at": "2026-07-27T08:00:00+00:00"},  # 2026-07-27 Taipei
    ]) == "2026-07-27 ~ 2026-07-28"


def test_generate_market_summary_warns_when_days_back_1_news_are_all_stale(
    local_store, monkeypatch
):
    """When days_back=1 and all stored news are older than summary_date
    (e.g. sync failed/delayed), user_content must NOT silently treat them as
    today's fresh news — it must state the actual date_range and forbid
    '本日／今日最新' framing."""
    monkeypatch.setattr(ms, "taipei_today", lambda: date(2026, 7, 28), raising=False)
    monkeypatch.setattr(
        ms, "get_quote", lambda symbol: {"current_price": 100.0, "change_percent": 1.0}
    )
    mock_groq = MagicMock()
    mock_groq.chat.completions.create.return_value = _text_response("摘要內容")
    monkeypatch.setattr(ms, "_client", lambda: mock_groq)

    # Seed news strictly from yesterday (2026-07-27), nothing from 2026-07-28.
    get_backend().insert_news([
        {
            "category": "big7",
            "symbol": "AAPL",
            "headline": "Apple yesterday story",
            "summary": "Yesterday summary",
            "url": "https://example.com/a",
            "published_at": "2026-07-27T10:00:00+08:00",
            "source": "Reuters",
            "high_credibility": True,
        }
    ])

    out = ms.generate_market_summary(days_back=1)

    assert out["date_range"] == "2026-07-27"
    user_content = mock_groq.chat.completions.create.call_args.kwargs["messages"][1]["content"]
    assert "今天日期是 2026-07-28" in user_content
    assert "2026-07-27" in user_content
    assert "實際涵蓋日期：2026-07-27" in user_content
    assert "不可" in user_content or "嚴禁" in user_content


def test_run_agent_injects_taipei_today_in_system_prompt(local_store, monkeypatch):
    monkeypatch.setattr(agent_module, "taipei_today", lambda: date(2026, 7, 28), raising=False)
    client = MagicMock()
    client.chat.completions.create.return_value = _text_response("ok")
    monkeypatch.setattr(agent_module, "_client", lambda: client)

    agent_module.run_agent("AAPL 最近怎樣", [])

    sys_msg = client.chat.completions.create.call_args.kwargs["messages"][0]["content"]
    assert "2026-07-28" in sys_msg
    assert "UTC+8" in sys_msg or "台灣時間" in sys_msg


def test_scheduler_uses_taipei_today(monkeypatch):
    monkeypatch.setattr(scheduler_handler, "taipei_today", lambda: date(2026, 7, 28), raising=False)
    fake_notify = MagicMock()
    monkeypatch.setattr(scheduler_handler, "_notify_local", fake_notify)

    scheduler_handler._run()

    fake_notify.assert_called_once_with("2026-07-28")


# ---------------------------------------------------------------------------
# Layer 4: Prompt Grounding & Debug Trace
# ---------------------------------------------------------------------------


def test_prompts_contain_news_freshness_and_tense_rules():
    for text in (
        prompts.SYSTEM_INSTRUCTION,
        prompts.summary_system_prompt(1),
        prompts.summary_system_prompt(7),
        prompts.COMPANY_PROMPT_TEMPLATE,
    ):
        assert "[YYYY-MM-DD]" in text
        assert "今日／剛剛／最新公布" in text
        assert "時態" in text


def test_tool_trace_captures_published_dates_date_range_and_sanitized_error_in_cli_json(
    local_store, monkeypatch, capsys
):
    client = MagicMock()
    monkeypatch.setattr(agent_module, "_client", lambda: client)

    # 1. get_stock_news -> published_dates
    def fake_news(symbol, days_back=7):
        return [
            {"headline": "A", "published_at": "2026-07-28T09:00:00+08:00"},
            {"headline": "B", "published_at": "2026-07-26T10:00:00+08:00"},
            {"headline": "C", "published_at": "2026-07-28T02:00:00+08:00"},
        ]

    monkeypatch.setitem(agent_module.TOOL_FUNCTIONS, "get_stock_news", fake_news)
    client.chat.completions.create.side_effect = [
        _tool_response("get_stock_news", {"symbol": "AAPL"}),
        _text_response("news reply"),
    ]
    agent_module.run_agent("AAPL 新聞", [], chat_id="trace-1")

    # 2. get_market_summary -> date_range
    def fake_summary(days_back=1):
        return {"summary": "sum", "date_range": "2026-07-27 ~ 2026-07-28"}

    monkeypatch.setitem(agent_module.TOOL_FUNCTIONS, "get_market_summary", fake_summary)
    client.chat.completions.create.side_effect = [
        _tool_response("get_market_summary", {"days_back": 2}),
        _text_response("summary reply"),
    ]
    agent_module.run_agent("市場摘要", [], chat_id="trace-2")

    # 3. Tool failure -> sanitized & truncated error
    long_secret_err = (
        "HTTP 500 for https://finnhub.io/api/v1/company-news?token=SUPER_SECRET_KEY&symbol=AAPL "
        + "x" * 500
    )

    def broken_quote(symbol):
        raise RuntimeError(long_secret_err)

    monkeypatch.setitem(agent_module.TOOL_FUNCTIONS, "get_quote", broken_quote)
    client.chat.completions.create.side_effect = [
        _tool_response("get_quote", {"symbol": "AAPL"}),
    ]
    agent_module.run_agent("AAPL 股價", [], chat_id="trace-3")

    # Verify via `python -m agent.trace list --json` CLI path
    parser = trace_main.build_parser()
    args = parser.parse_args(["list", "--json"])
    assert args.func(args) == 0
    records = {r["chat_id"]: r for r in json.loads(capsys.readouterr().out)}

    news_tool_entry = records["trace-1"]["tools"][0]
    assert news_tool_entry["published_dates"] == ["2026-07-26", "2026-07-28"]

    summary_tool_entry = records["trace-2"]["tools"][0]
    assert summary_tool_entry["date_range"] == "2026-07-27 ~ 2026-07-28"

    err_tool_entry = records["trace-3"]["tools"][0]
    assert err_tool_entry["ok"] is False
    assert "error" in err_tool_entry
    assert "SUPER_SECRET_KEY" not in err_tool_entry["error"]
    assert "token=***" in err_tool_entry["error"]
    assert len(err_tool_entry["error"]) <= 300
