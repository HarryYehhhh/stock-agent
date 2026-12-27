"""Verify market summary fetch→store→summarize flow without real APIs."""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent import market_summary as ms


def _text_response(text: str):
    message = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=20),
    )


@pytest.fixture
def mock_groq(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(ms, "_client", lambda: client)
    return client


@pytest.fixture
def mock_finnhub(monkeypatch):
    def fake_company_news(symbol, date_from, date_to):
        return [
            {
                "headline": "Shared cross-listed story mentions Apple Microsoft Alphabet "
                "Amazon Nvidia Meta and Tesla",
                "summary": "s",
                "datetime": 1_800_000_000,
            },
        ] + [
            {"headline": f"{symbol} story {i}", "summary": "s", "datetime": 1_800_000_000 - i}
            for i in range(5)
        ]

    def fake_tech_news():
        return [
            {"headline": "New AI model launched", "summary": "", "datetime": 1_800_000_000},
            {
                "headline": "Shared cross-listed story mentions Apple Microsoft Alphabet "
                "Amazon Nvidia Meta and Tesla",
                "summary": "AI",
                "datetime": 1_800_000_000,
            },
            {"headline": "Retail sales climb", "summary": "no keyword here", "datetime": 1_800_000_000},
        ]

    monkeypatch.setattr(ms, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(ms, "_fetch_tech_news", fake_tech_news)


QUOTES = {
    "SPY": {"current_price": 742.09, "change_percent": -0.16},
    "QQQ": {"current_price": 696.06, "change_percent": 0.105},
    "DIA": {"current_price": 517.94, "change_percent": -0.5511},
    "IWM": {"current_price": 292.31, "change_percent": -0.5884},
}

STOCK_QUOTES = {
    symbol: {"current_price": 100.0 + i, "change_percent": 1.0 + i * 0.1}
    for i, symbol in enumerate(ms.TECH_SYMBOLS)
}


@pytest.fixture
def mock_quotes(monkeypatch):
    all_quotes = {**QUOTES, **STOCK_QUOTES}
    monkeypatch.setattr(ms, "get_quote", lambda symbol: dict(all_quotes[symbol]))


# ---------------------------------------------------------------------------
# _ny_today() / _is_trading_day(): US trading-day gate for the daily summary
# ---------------------------------------------------------------------------


def _freeze_ny_now(monkeypatch, wall_clock: datetime) -> None:
    """Pin `datetime.now(tz)` inside market_summary to a fixed wall-clock
    time, regardless of the tz passed in (avoids depending on real
    zoneinfo conversion math for the test's chosen instant)."""

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return wall_clock.replace(tzinfo=tz) if tz else wall_clock

    monkeypatch.setattr(ms, "datetime", _Frozen)


def test_ny_today_returns_the_frozen_wall_clock_date(monkeypatch):
    _freeze_ny_now(monkeypatch, datetime(2026, 7, 27, 22, 0))

    assert ms._ny_today() == date(2026, 7, 27)


def test_is_trading_day_weekend_is_not_trading(monkeypatch):
    fetch = MagicMock()
    monkeypatch.setattr(ms, "_fetch_market_holidays", fetch)

    assert ms._is_trading_day(date(2026, 7, 25)) is False  # Saturday
    fetch.assert_not_called()


def test_is_trading_day_full_day_holiday_is_not_trading(monkeypatch):
    monkeypatch.setattr(
        ms, "_fetch_market_holidays",
        lambda: [{"eventName": "Christmas", "atDate": "2026-12-24", "tradingHour": "", "postMarket": ""}],
    )

    assert ms._is_trading_day(date(2026, 12, 24)) is False  # Thursday


def test_is_trading_day_half_day_holiday_is_still_trading(monkeypatch):
    monkeypatch.setattr(
        ms, "_fetch_market_holidays",
        lambda: [{"eventName": "Christmas Eve", "atDate": "2026-12-24", "tradingHour": "09:30-13:00", "postMarket": ""}],
    )

    assert ms._is_trading_day(date(2026, 12, 24)) is True  # Thursday


def test_is_trading_day_weekday_no_holiday_is_trading(monkeypatch):
    monkeypatch.setattr(ms, "_fetch_market_holidays", lambda: [])

    assert ms._is_trading_day(date(2026, 7, 27)) is True  # Monday


def test_is_trading_day_fails_open_when_holiday_check_errors(monkeypatch, caplog):
    def boom():
        raise RuntimeError("finnhub down")

    monkeypatch.setattr(ms, "_fetch_market_holidays", boom)

    with caplog.at_level(logging.WARNING):
        assert ms._is_trading_day(date(2026, 7, 27)) is True  # Monday
    assert any("market holiday check failed" in r.message for r in caplog.records)


def test_fetch_market_holidays_calls_finnhub_with_exchange_and_token(monkeypatch):
    resp = MagicMock()
    resp.json.return_value = {
        "data": [{"eventName": "Christmas", "atDate": "2026-12-25", "tradingHour": "", "postMarket": ""}],
    }
    resp.raise_for_status = MagicMock()
    mock_client = MagicMock()
    mock_client.get.return_value = resp
    monkeypatch.setattr(ms, "client", lambda: mock_client)
    monkeypatch.setattr(ms, "finnhub_api_key", lambda: "test-key")

    holidays = ms._fetch_market_holidays()

    assert holidays == [{"eventName": "Christmas", "atDate": "2026-12-25", "tradingHour": "", "postMarket": ""}]
    args, kwargs = mock_client.get.call_args
    assert args[0] == "/stock/market-holiday"
    assert kwargs["params"] == {"exchange": "US", "token": "test-key"}


def test_ai_pattern_word_boundary():
    assert ms._AI_PATTERN.search("Nvidia bets big on AI chips")
    assert ms._AI_PATTERN.search("OpenAI releases new model")
    assert not ms._AI_PATTERN.search("The CEO said sales were fair")


def test_refresh_news_stores_and_dedupes(local_store, mock_finnhub):
    inserted = ms.refresh_news(days_back=1)

    # N symbols × (1 shared + 5 unique) minus (N-1) shared dups, plus 1 AI item
    # (shared tech headline deduped, non-AI headline filtered out)
    n = len(ms.TECH_SYMBOLS)
    assert inserted == n * 5 + 1 + 1

    with sqlite3.connect(local_store) as conn:
        headlines = [r[0] for r in conn.execute("SELECT headline FROM news").fetchall()]
    assert headlines.count(
        "Shared cross-listed story mentions Apple Microsoft Alphabet Amazon Nvidia Meta and Tesla"
    ) == 1
    assert "Retail sales climb" not in headlines

    # re-running inserts nothing new
    assert ms.refresh_news(days_back=1) == 0


def test_refresh_news_stores_source_and_high_credibility_flag(local_store, monkeypatch):
    """Both ingestion lines (Big 7 company news and AI tech news) must
    preserve Finnhub's `source` field and flag whitelisted outlets."""

    def fake_company_news(symbol, date_from, date_to):
        if symbol != "AAPL":
            return []
        return [
            {
                "headline": "Apple unveils new iPhone lineup",
                "summary": "s",
                "datetime": 1_800_000_000,
                "source": "Reuters",
            },
            {
                "headline": "Apple stock climbs after earnings beat",
                "summary": "s",
                "datetime": 1_800_000_000,
                "source": "Yahoo",
            },
        ]

    def fake_tech_news():
        return [
            {
                "headline": "New AI model launched by big lab",
                "summary": "",
                "datetime": 1_800_000_000,
                "source": "Bloomberg",
            },
            {
                "headline": "AI startup raises funding round",
                "summary": "",
                "datetime": 1_800_000_000,
                "source": "Bloomberg Law",
            },
            {
                "headline": "AI chips in high demand, no source field",
                "summary": "",
                "datetime": 1_800_000_000,
            },
        ]

    monkeypatch.setattr(ms, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(ms, "_fetch_tech_news", fake_tech_news)

    ms.refresh_news(days_back=1)

    with sqlite3.connect(local_store) as conn:
        conn.row_factory = sqlite3.Row
        rows = {
            r["headline"]: (r["source"], r["high_credibility"])
            for r in conn.execute("SELECT headline, source, high_credibility FROM news")
        }

    assert rows["Apple unveils new iPhone lineup"] == ("Reuters", 1)
    assert rows["Apple stock climbs after earnings beat"] == ("Yahoo", 0)
    assert rows["New AI model launched by big lab"] == ("Bloomberg", 1)
    assert rows["AI startup raises funding round"] == ("Bloomberg Law", 0)
    assert rows["AI chips in high demand, no source field"] == (None, 0)


def test_refresh_news_filters_headlines_not_about_the_symbol(local_store, monkeypatch, caplog):
    """Regression: Finnhub's /company-news is mention-based tagging, so an
    Intel-earnings story that merely mentions Apple as a customer can get
    tagged AAPL. Such headlines must be filtered out before storing, and the
    filtering must be logged for later observation of the miss rate."""

    def fake_company_news(symbol, date_from, date_to):
        if symbol == "AAPL":
            return [
                {"headline": "How AI-Powered Earnings Powered Intel Stock Higher", "summary": "s", "datetime": 1_800_000_000},
                {"headline": "Apple unveils new iPhone lineup", "summary": "s", "datetime": 1_800_000_000},
            ]
        return []

    monkeypatch.setattr(ms, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(ms, "_fetch_tech_news", lambda: [])

    with caplog.at_level(logging.INFO):
        inserted = ms.refresh_news(days_back=1)

    assert inserted == 1
    with sqlite3.connect(local_store) as conn:
        headlines = [r[0] for r in conn.execute("SELECT headline FROM news").fetchall()]
    assert headlines == ["Apple unveils new iPhone lineup"]
    assert any(
        "filtered as not about AAPL" in r.message and "Intel Stock Higher" in r.message
        for r in caplog.records
    )


def test_refresh_news_survives_fetch_errors(local_store, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("finnhub down")

    monkeypatch.setattr(ms, "_fetch_company_news", boom)
    monkeypatch.setattr(ms, "_fetch_tech_news", boom)

    assert ms.refresh_news() == 0


def test_select_news_caps(local_store, mock_finnhub):
    ms.refresh_news(days_back=1)
    news = ms.select_news(days_back=1)

    assert len(news["ai"]) == 1
    symbols = [n["symbol"] for n in news["big7"]]
    for symbol in ms.TECH_SYMBOLS:
        assert symbols.count(symbol) <= ms.MAX_NEWS_PER_SYMBOL


def test_select_news_covers_the_new_tech_symbols_beyond_the_original_big7(local_store, monkeypatch):
    """Regression: the tracked list expanded from Big 7 to 12 tech symbols
    (AVGO, AMD, TSM, ORCL, NFLX added) — their news must flow through
    refresh_news/select_news the same as the original 7.

    Headlines here deliberately use realistic company-name-only wording (no
    bare ticker), matching how Finnhub headlines actually read for these
    companies (e.g. "Broadcom", "TSMC" — not "AVGO"/"TSM"). A bare-ticker
    mock headline would pass even if TECH_SYMBOL_ALIASES were missing the
    company alias, silently hiding a regression where is_headline_relevant()
    filters out real-world headlines for the new symbols."""
    REAL_HEADLINES = {
        "AVGO": "Broadcom unveils new AI chip",
        "AMD": "Advanced Micro Devices unveils next-gen data center chip",
        "TSM": "TSMC posts record quarterly profit",
        "ORCL": "Oracle wins major cloud contract",
        "NFLX": "Netflix beats subscriber estimates",
    }

    def fake_company_news(symbol, date_from, date_to):
        headline = REAL_HEADLINES.get(symbol, f"{symbol} reports quarterly results")
        return [{"headline": headline, "summary": "s", "datetime": 1_800_000_000}]

    monkeypatch.setattr(ms, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(ms, "_fetch_tech_news", lambda: [])

    ms.refresh_news(days_back=1)
    news = ms.select_news(days_back=1)

    symbols = {n["symbol"] for n in news["big7"]}
    for new_symbol in REAL_HEADLINES:
        assert new_symbol in symbols


def test_fetch_index_quotes_skips_failures(monkeypatch):
    def flaky_quote(symbol):
        if symbol == "QQQ":
            raise RuntimeError("finnhub down")
        if symbol == "DIA":
            return {"current_price": 0, "change_percent": None}
        return dict(QUOTES[symbol])

    monkeypatch.setattr(ms, "get_quote", flaky_quote)
    quotes = ms.fetch_index_quotes()

    assert [q["symbol"] for q in quotes] == ["SPY", "IWM"]
    assert quotes[0] == {
        "name": "S&P 500", "symbol": "SPY", "close": 742.09, "change_percent": -0.16,
    }


def test_fetch_stock_quotes_skips_failures(monkeypatch, caplog):
    """A single symbol's quote fetch failing (or returning no current_price)
    must not abort the rest — it's skipped and the others still come back."""

    def flaky_quote(symbol):
        if symbol == "AMD":
            raise RuntimeError("finnhub down")
        if symbol == "TSM":
            return {"current_price": 0, "change_percent": None}
        return {"current_price": 213.25, "change_percent": 1.32}

    monkeypatch.setattr(ms, "get_quote", flaky_quote)

    with caplog.at_level(logging.WARNING):
        quotes = ms.fetch_stock_quotes(["AAPL", "AMD", "TSM", "MSFT"])

    assert [q["symbol"] for q in quotes] == ["AAPL", "MSFT"]
    assert quotes[0] == {"symbol": "AAPL", "close": 213.25, "change_percent": 1.32}
    assert any("stock quote fetch failed for AMD" in r.message for r in caplog.records)


def test_fetch_stock_quotes_covers_all_12_tech_symbols(monkeypatch):
    monkeypatch.setattr(
        ms, "get_quote", lambda symbol: {"current_price": 100.0, "change_percent": 1.0}
    )

    quotes = ms.fetch_stock_quotes(ms.TECH_SYMBOLS)

    assert len(ms.TECH_SYMBOLS) == 12
    assert [q["symbol"] for q in quotes] == ms.TECH_SYMBOLS


def test_format_index_block():
    block = ms._format_index_block([
        {"name": "S&P 500", "symbol": "SPY", "close": 742.09, "change_percent": -0.16},
        {"name": "Nasdaq 100", "symbol": "QQQ", "close": 696.06, "change_percent": 0.105},
    ])

    assert block.splitlines() == [
        "*📈 大盤收盤指標*（ETF 代理）",
        "🔴 S&P 500 (SPY)：742.09（-0.16%）",
        "🟢 Nasdaq 100 (QQQ)：696.06（+0.10%）",
    ]


def test_format_news_block_groups_by_symbol_and_separates_headline_summary():
    news = {
        "big7": [
            {"symbol": "NVDA", "headline": "Nvidia options volatile", "summary": "Implied move is high."},
            {"symbol": "NVDA", "headline": "Nvidia chip demand strong", "summary": "Data center growth."},
            {"symbol": "AVGO", "headline": "Broadcom SPV financing", "summary": "Vendor debt structure."},
        ],
        "ai": [
            {"headline": "OpenAI announces model", "summary": "Frontier intelligence."},
        ],
    }
    formatted = ms._format_news_block(news)

    assert "[科技股個股新聞]" in formatted
    assert "### 【NVDA 新聞】" in formatted
    assert "- 標題: Nvidia options volatile\n  摘要: Implied move is high." in formatted
    assert "- 標題: Nvidia chip demand strong\n  摘要: Data center growth." in formatted
    assert "### 【AVGO 新聞】" in formatted
    assert "- 標題: Broadcom SPV financing\n  摘要: Vendor debt structure." in formatted
    assert "[AI 產業新聞]" in formatted
    assert "- 標題: OpenAI announces model\n  摘要: Frontier intelligence." in formatted


def test_format_news_block_empty():
    formatted = ms._format_news_block({"big7": [], "ai": []})
    assert "（無個股新聞）" in formatted
    assert "（無 AI 產業新聞）" in formatted


def test_compute_date_range_single_day():
    assert ms._compute_date_range([
        {"published_at": "2026-07-25T12:00:00+00:00"},
        {"published_at": "2026-07-25T08:00:00+00:00"},
    ]) == "2026-07-25"


def test_compute_date_range_multi_day():
    assert ms._compute_date_range([
        {"published_at": "2026-07-25T12:00:00+00:00"},
        {"published_at": "2026-07-19T08:00:00+00:00"},
    ]) == "2026-07-19 ~ 2026-07-25"


def test_compute_date_range_no_news():
    assert ms._compute_date_range([]) is None


def test_generate_summary_reads_store_and_persists(
    local_store, mock_finnhub, mock_groq, mock_quotes
):
    ms.refresh_news(days_back=1)
    mock_groq.chat.completions.create.return_value = _text_response("*📊 Big 7 動態* 摘要內容")

    out = ms.generate_market_summary(days_back=1)

    assert out["summary"].startswith("*📈 大盤收盤指標*")
    assert "🔴 S&P 500 (SPY)：742.09（-0.16%）" in out["summary"]
    assert out["summary"].endswith("*📊 Big 7 動態* 摘要內容")
    assert [q["symbol"] for q in out["indexes"]] == ["SPY", "QQQ", "DIA", "IWM"]
    assert out["date_range"] == "2027-01-15"
    messages = mock_groq.chat.completions.create.call_args.kwargs["messages"]
    assert messages[0]["role"] == "system"
    assert "繁體中文" in messages[0]["content"]
    assert "每日市場摘要" in messages[0]["content"]
    assert "[大盤收盤]" in messages[1]["content"]
    assert "S&P 500 (SPY): 收盤 742.09, 漲跌 -0.16%" in messages[1]["content"]
    assert "[科技股個股報價]" in messages[1]["content"]
    assert "- AAPL: 收盤 100.0, 漲跌 +1.00%" in messages[1]["content"]
    assert "AAPL story 0" in messages[1]["content"]
    assert "New AI model launched" in messages[1]["content"]
    # days_back=1 must not carry the multi-day coverage note (production's
    # daily cron pushes this text unmodified — see push_daily_summary).
    assert "實際涵蓋日期" not in messages[1]["content"]
    assert "註明這份資料涵蓋的日期區間" not in messages[1]["content"]

    # summary persisted with source news ids
    with sqlite3.connect(local_store) as conn:
        row = conn.execute(
            "SELECT id, summary, news_ids FROM market_summaries"
        ).fetchone()
    assert row[0] == out["summary_id"]
    assert row[1] == out["summary"]
    stored_ids = json.loads(row[2])
    expected_ids = [n["id"] for n in out["news"]["big7"] + out["news"]["ai"]]
    assert stored_ids == expected_ids


def test_generate_summary_user_content_includes_all_12_stock_quotes(
    local_store, mock_finnhub, mock_groq, mock_quotes
):
    ms.refresh_news(days_back=1)
    mock_groq.chat.completions.create.return_value = _text_response("摘要內容")

    ms.generate_market_summary(days_back=1)

    content = mock_groq.chat.completions.create.call_args.kwargs["messages"][1]["content"]
    assert "[科技股個股報價]" in content
    for i, symbol in enumerate(ms.TECH_SYMBOLS):
        close = 100.0 + i
        change = 1.0 + i * 0.1
        assert f"- {symbol}: 收盤 {close}, 漲跌 {change:+.2f}%" in content


def test_generate_summary_skips_a_single_failed_stock_quote_without_aborting(
    local_store, mock_finnhub, mock_groq, monkeypatch
):
    """A single symbol's quote fetch failing must not prevent the summary
    from being generated — that symbol is simply omitted from the block."""

    def flaky_quote(symbol):
        if symbol == "AMD":
            raise RuntimeError("finnhub down")
        return {"current_price": 100.0, "change_percent": 1.0}

    monkeypatch.setattr(ms, "get_quote", flaky_quote)
    ms.refresh_news(days_back=1)
    mock_groq.chat.completions.create.return_value = _text_response("摘要內容")

    out = ms.generate_market_summary(days_back=1)

    content = mock_groq.chat.completions.create.call_args.kwargs["messages"][1]["content"]
    assert out["summary"].endswith("摘要內容")
    assert "- AMD:" not in content
    assert "- AAPL: 收盤 100.0, 漲跌 +1.00%" in content


def test_generate_summary_days_back_1_user_content_is_byte_for_byte_identical_to_baseline(
    local_store, mock_finnhub, mock_groq, mock_quotes
):
    """Production's daily cron (push_daily_summary) always calls this with
    days_back=1 and pushes the result unmodified to subscribers, so the
    days_back=1 user_content sent to Groq must stay byte-for-byte identical
    to this baseline (index block + per-stock quote block + news, no
    date-range note)."""
    from agent.time_utils import taipei_today

    ms.refresh_news(days_back=1)
    mock_groq.chat.completions.create.return_value = _text_response("摘要內容")

    ms.generate_market_summary(days_back=1)

    messages = mock_groq.chat.completions.create.call_args.kwargs["messages"]
    index_lines = "\n".join(
        f"- {q['name']} ({q['symbol']}): 收盤 {q['close']}, 漲跌 {q['change_percent']:+.2f}%"
        for q in ms.fetch_index_quotes()
    )
    stock_lines = "\n".join(
        f"- {q['symbol']}: 收盤 {q['close']}, 漲跌 {q['change_percent']:+.2f}%"
        for q in ms.fetch_stock_quotes(ms.TECH_SYMBOLS)
    )
    news = ms.select_news(days_back=1)
    expected_user_content = (
        f"今天日期是 {taipei_today().isoformat()}。"
        f"以下是大盤收盤數據、科技股個股報價與過去 1 天的新聞資料，請產出每日市場摘要：\n\n"
        f"[大盤收盤]\n{index_lines}\n\n"
        f"[科技股個股報價]\n{stock_lines}\n\n"
        f"{ms._format_news_block(news)}"
    )
    assert messages[1]["content"] == expected_user_content


def test_generate_summary_cache_hit_skips_groq_and_reuses_summary(
    local_store, mock_finnhub, mock_groq, mock_quotes
):
    """Second call same day, same days_back, same selected news: no Groq
    call, same summary text returned (ADR-0006 §3 revision)."""
    ms.refresh_news(days_back=1)
    mock_groq.chat.completions.create.return_value = _text_response("*📊 Big 7 動態* 摘要內容")

    out1 = ms.generate_market_summary(days_back=1)
    out2 = ms.generate_market_summary(days_back=1)

    assert out1["summary"] == out2["summary"]
    mock_groq.chat.completions.create.assert_called_once()


def test_generate_summary_cache_hit_skips_groq_on_dynamodb_backend(
    aws, mock_finnhub, mock_groq, mock_quotes
):
    """Same cache behavior, but on DynamoDBBackend (ADR-0006 §3 revision)."""
    ms.refresh_news(days_back=1)
    mock_groq.chat.completions.create.return_value = _text_response("*📊 Big 7 動態* 摘要內容")

    out1 = ms.generate_market_summary(days_back=1)
    out2 = ms.generate_market_summary(days_back=1)

    assert out1["summary"] == out2["summary"]
    mock_groq.chat.completions.create.assert_called_once()


def test_generate_summary_cache_miss_when_news_set_changes(
    local_store, mock_groq, mock_quotes, monkeypatch
):
    """A different selected-news set (different news_ids_hash) must call
    Groq again even on the same day with the same days_back."""
    extra = {"enabled": False}

    def fake_company_news(symbol, date_from, date_to):
        return [{"headline": f"{symbol} story", "summary": "s", "datetime": 1_800_000_000}]

    def fake_tech_news():
        items = [{"headline": "AI story one", "summary": "AI", "datetime": 1_800_000_000}]
        if extra["enabled"]:
            items.append({"headline": "AI story two", "summary": "AI", "datetime": 1_800_000_000})
        return items

    monkeypatch.setattr(ms, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(ms, "_fetch_tech_news", fake_tech_news)
    mock_groq.chat.completions.create.side_effect = [
        _text_response("first"),
        _text_response("second"),
    ]

    ms.refresh_news(days_back=1)
    out1 = ms.generate_market_summary(days_back=1)
    assert out1["summary"].endswith("first")

    extra["enabled"] = True
    ms.refresh_news(days_back=1)
    out2 = ms.generate_market_summary(days_back=1)

    assert out2["summary"].endswith("second")
    assert mock_groq.chat.completions.create.call_count == 2


def test_generate_summary_cache_not_shared_across_days_back(
    local_store, mock_finnhub, mock_groq, mock_quotes
):
    """Same news set, different days_back: each days_back gets its own Groq
    call (cache key includes days_back)."""
    mock_groq.chat.completions.create.side_effect = [
        _text_response("summary-1"),
        _text_response("summary-7"),
    ]
    ms.refresh_news(days_back=7)

    out1 = ms.generate_market_summary(days_back=1)
    out7 = ms.generate_market_summary(days_back=7)

    assert out1["summary"].endswith("summary-1")
    assert out7["summary"].endswith("summary-7")
    assert mock_groq.chat.completions.create.call_count == 2


def test_generate_summary_skips_groq_when_store_empty(local_store, mock_groq, mock_quotes):
    out = ms.generate_market_summary()

    assert out["summary"].startswith("*📈 大盤收盤指標*")
    assert "請先執行新聞抓取" in out["summary"]
    assert out["date_range"] is None
    mock_groq.chat.completions.create.assert_not_called()


def test_generate_summary_uses_period_wording_for_multi_day_window(
    local_store, mock_finnhub, mock_groq, mock_quotes
):
    ms.refresh_news(days_back=7)
    mock_groq.chat.completions.create.return_value = _text_response("*📊 Big 7 動態* 摘要內容")

    out = ms.generate_market_summary(days_back=7)

    assert out["date_range"] == "2027-01-15"  # fixture news all share one fake timestamp
    messages = mock_groq.chat.completions.create.call_args.kwargs["messages"]
    assert "過去 7 天市場摘要" in messages[0]["content"]
    assert "每日市場摘要" not in messages[0]["content"]
    assert "過去 7 天市場摘要" in messages[1]["content"]


def test_generate_summary_multi_day_window_annotates_index_as_daily_change(
    local_store, mock_finnhub, mock_groq, mock_quotes
):
    """days_back>1：大盤指數收盤數據其實是當日漲跌（Finnhub 免費版無歷史 K
    線），system prompt 與 user_content 都須要求標註為「當日」，不得表述成
    整段期間的變化。"""
    ms.refresh_news(days_back=7)
    mock_groq.chat.completions.create.return_value = _text_response("*📊 Big 7 動態* 摘要內容")

    ms.generate_market_summary(days_back=7)

    messages = mock_groq.chat.completions.create.call_args.kwargs["messages"]
    assert "當日" in messages[0]["content"]
    assert "不得表述成整段期間的變化" in messages[1]["content"]
    assert "[大盤收盤（當日漲跌）]" in messages[1]["content"]


# ---------------------------------------------------------------------------
# push_daily_summary: CLI/cron entry
# ---------------------------------------------------------------------------


@pytest.fixture
def push_mocks(local_store, mock_finnhub, mock_groq, mock_quotes, monkeypatch):
    from agent.db.subscribers import subscribe

    mock_groq.chat.completions.create.return_value = _text_response("*📊 Big 7 動態* 摘要內容")
    fake_send = MagicMock()
    monkeypatch.setattr(ms, "send_message", fake_send)
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: True)
    subscribe("111")
    subscribe("222")
    return {"send": fake_send}


def test_push_daily_summary_sends_to_all_active_subscribers(push_mocks):
    ms.push_daily_summary()

    assert push_mocks["send"].call_count == 2
    chat_ids = {call.args[0] for call in push_mocks["send"].call_args_list}
    assert chat_ids == {"111", "222"}
    for call in push_mocks["send"].call_args_list:
        assert "*📊 Big 7 動態* 摘要內容" in call.args[1]


def test_push_daily_summary_logs_pushed_count(push_mocks, caplog):
    """The module-level `log` is an aws_lambda_powertools Logger, which
    doesn't write through pytest's `capsys` (its stream handler is bound to
    the original stdout at import time, before capsys patches it). caplog
    still works because it attaches via the stdlib logging handler/propagate
    mechanism, which powertools Logger goes through."""
    with caplog.at_level(logging.INFO):
        ms.push_daily_summary()

    assert any(
        "push_daily_summary: pushed to 2/2 active subscribers" in r.message
        for r in caplog.records
    )


def test_push_daily_summary_skips_send_when_no_news(local_store, mock_groq, mock_quotes, monkeypatch):
    from agent.db.subscribers import subscribe

    fake_send = MagicMock()
    monkeypatch.setattr(ms, "send_message", fake_send)
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: True)
    subscribe("111")

    ms.push_daily_summary()

    fake_send.assert_not_called()
    mock_groq.chat.completions.create.assert_not_called()


def test_push_daily_summary_skips_send_when_no_subscribers(local_store, mock_finnhub, mock_groq, mock_quotes, monkeypatch):
    mock_groq.chat.completions.create.return_value = _text_response("*📊 Big 7 動態* 摘要內容")
    fake_send = MagicMock()
    monkeypatch.setattr(ms, "send_message", fake_send)
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: True)

    ms.push_daily_summary()

    fake_send.assert_not_called()


def test_push_daily_summary_send_failure_does_not_stop_other_subscribers(push_mocks):
    push_mocks["send"].side_effect = [RuntimeError("telegram down"), None]

    ms.push_daily_summary()

    assert push_mocks["send"].call_count == 2


def test_push_daily_summary_refresh_false_skips_news_refetch(push_mocks, monkeypatch):
    ms.refresh_news(days_back=1)  # seed the store, as if the 08:00 sync stage already ran
    fake_refresh = MagicMock()
    monkeypatch.setattr(ms, "refresh_news", fake_refresh)

    ms.push_daily_summary(refresh=False)

    fake_refresh.assert_not_called()
    assert push_mocks["send"].call_count == 2


def test_push_daily_summary_is_idempotent_per_summary_date(push_mocks):
    ms.push_daily_summary()
    assert push_mocks["send"].call_count == 2

    # Same day rerun: every subscriber already notified, no duplicate sends.
    ms.push_daily_summary()
    assert push_mocks["send"].call_count == 2


def test_push_daily_summary_send_failure_is_not_marked_notified_and_retries(push_mocks):
    push_mocks["send"].side_effect = [RuntimeError("telegram down"), None]

    ms.push_daily_summary()
    assert push_mocks["send"].call_count == 2

    # Rerun same day: "222" already notified and skipped; "111" (failed
    # last time, never marked) retries.
    push_mocks["send"].side_effect = None
    ms.push_daily_summary()
    assert push_mocks["send"].call_count == 3
    chat_ids = {call.args[0] for call in push_mocks["send"].call_args_list}
    assert chat_ids == {"111", "222"}


def test_push_daily_summary_end_to_end_on_dynamodb_backend(
    aws, mock_finnhub, mock_groq, mock_quotes, monkeypatch
):
    """Same flow as `push_mocks`, but against DynamoDBBackend (ADR-0006):
    news written to NewsTable, read back via list_news_since, summarized,
    and pushed — proving push_daily_summary/generate_market_summary/
    select_news/refresh_news work unmodified on the dynamodb backend too."""
    from agent.db.backend import get_backend
    from agent.db.subscribers import subscribe

    mock_groq.chat.completions.create.return_value = _text_response(
        "*📊 Big 7 動態* 摘要內容"
    )
    fake_send = MagicMock()
    monkeypatch.setattr(ms, "send_message", fake_send)
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: True)
    subscribe("111")

    ms.push_daily_summary()

    assert fake_send.call_count == 1
    assert "*📊 Big 7 動態* 摘要內容" in fake_send.call_args.args[1]

    stored = get_backend().list_news_since("2000-01-01T00:00:00+00:00")
    assert len(stored) > 0
    assert all(row["id"] == row["headline"] for row in stored)


def test_push_daily_summary_is_idempotent_on_dynamodb_backend(
    aws, mock_finnhub, mock_groq, mock_quotes, monkeypatch
):
    from agent.db.subscribers import subscribe

    mock_groq.chat.completions.create.return_value = _text_response(
        "*📊 Big 7 動態* 摘要內容"
    )
    fake_send = MagicMock()
    monkeypatch.setattr(ms, "send_message", fake_send)
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: True)
    subscribe("111")

    ms.push_daily_summary()
    assert fake_send.call_count == 1

    # Same day rerun: already notified, no duplicate push.
    ms.push_daily_summary()
    assert fake_send.call_count == 1


def test_push_daily_summary_on_non_trading_day_pushes_news_only_without_quotes(
    local_store, mock_finnhub, mock_groq, monkeypatch
):
    """Non-trading days (weekends / US holidays) still refresh news and push a
    news-only summary when there is unpushed news, skipping index/stock quotes."""
    from agent.db.subscribers import subscribe

    subscribe("111")
    fake_send = MagicMock()
    fake_quote = MagicMock(side_effect=AssertionError("get_quote must not be called on non-trading day"))
    mock_groq.chat.completions.create.return_value = _text_response("*📰 科技股新聞焦點* 純新聞摘要")
    monkeypatch.setattr(ms, "send_message", fake_send)
    monkeypatch.setattr(ms, "get_quote", fake_quote)
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: False)

    ms.push_daily_summary()

    fake_quote.assert_not_called()
    mock_groq.chat.completions.create.assert_called_once()
    messages = mock_groq.chat.completions.create.call_args.kwargs["messages"]
    assert "非美股交易日" in messages[0]["content"]
    assert "嚴禁編造報價" in messages[0]["content"]
    assert "[大盤收盤]" not in messages[1]["content"]
    assert "[科技股個股報價]" not in messages[1]["content"]
    assert "非美股交易日" in messages[1]["content"]

    fake_send.assert_called_once()
    pushed_text = fake_send.call_args.args[1]
    assert "*📈 大盤收盤指標*" not in pushed_text
    assert pushed_text == "*📰 科技股新聞焦點* 純新聞摘要"


def test_push_daily_summary_logs_non_trading_day_with_ny_date_not_system_today(
    local_store, monkeypatch, caplog
):
    """Regression: the non-trading-day log must report the NY date
    `_is_trading_day()` actually evaluated, not `date.today()` (system/UTC date)."""
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: False)
    monkeypatch.setattr(ms, "_ny_today", lambda: date(2099, 3, 1))
    monkeypatch.setattr(ms, "_fetch_company_news", lambda *a, **k: [])
    monkeypatch.setattr(ms, "_fetch_tech_news", lambda: [])

    with caplog.at_level(logging.INFO):
        ms.push_daily_summary()

    non_trading_logs = [r.message for r in caplog.records if "not a US trading day" in r.message]
    assert len(non_trading_logs) == 1
    assert "ny_date=2099-03-01" in non_trading_logs[0]
    assert date.today().isoformat() not in non_trading_logs[0]


# ---------------------------------------------------------------------------
# generate_market_summary() request trace observability (all 3 exit paths)
# ---------------------------------------------------------------------------


def test_generate_market_summary_saves_trace_on_completed_and_cache_hit(
    local_store, mock_finnhub, mock_groq, mock_quotes
):
    from agent.db.backend import get_backend

    ms.refresh_news(days_back=1)
    mock_groq.chat.completions.create.return_value = _text_response("*📊 科技股動態* 摘要內容")

    out1 = ms.generate_market_summary(days_back=1)
    out2 = ms.generate_market_summary(days_back=1)

    traces = get_backend().list_traces(chat_id="__market_summary__")
    assert len(traces) == 3

    # list_traces returns newest first: [cache_hit, completed, sync_completed]
    cache_trace, completed_trace, sync_trace = traces[0], traces[1], traces[2]
    assert sync_trace["outcome"] == "sync_completed"

    assert completed_trace["chat_id"] == "__market_summary__"
    assert completed_trace["outcome"] == "completed"
    assert completed_trace["user_message"] == "market_summary(days_back=1)"
    assert completed_trace["fast_path"] is False
    assert completed_trace["iterations"] == 1
    assert completed_trace["usage"] == {
        "prompt_tokens": 10,
        "completion_tokens": 20,
        "total_tokens": 30,
    }
    assert len(completed_trace["usage_by_iteration"]) == 1
    u = completed_trace["usage_by_iteration"][0]
    assert u["iteration"] == 1
    assert datetime.fromisoformat(u["started_at"]).tzinfo is not None
    assert u["duration_ms"] >= 0
    assert u["prompt"] == 10
    assert u["completion"] == 20
    assert u["action"] == "final_reply"
    assert completed_trace["reply"] == out1["summary"]
    assert completed_trace["reply_char_count"] == len(out1["summary"])
    assert [t["name"] for t in completed_trace["tools"]] == [
        "select_news",
        "fetch_index_quotes",
        "fetch_stock_quotes",
    ]
    select_tool, index_tool, stock_tool = completed_trace["tools"]
    assert select_tool["ok"] is True
    assert select_tool["date_range"] == "2027-01-15"
    # Capped at 20 items even though 12 tech symbols * 2 + 1 AI > 20
    assert len(select_tool["evidence_preview"]) == 20
    assert all(len(it["headline"]) <= 100 for it in select_tool["evidence_preview"])
    assert all(
        {"symbol", "published_at", "source", "headline"} <= set(it.keys())
        for it in select_tool["evidence_preview"]
    )
    assert index_tool["args"] == "{}"
    assert index_tool["result_type"] == "list"
    assert index_tool["result_size"] == 4
    assert index_tool["ok"] is True
    assert "SPY 742.09 (-0.16%)" in index_tool["summary_preview"]
    assert len(index_tool["summary_preview"]) <= 200
    assert json.loads(stock_tool["args"]) == {"symbols": len(ms.TECH_SYMBOLS)}
    assert stock_tool["result_type"] == "list"
    assert stock_tool["result_size"] == len(ms.TECH_SYMBOLS)
    assert stock_tool["ok"] is True
    assert stock_tool["summary_preview"] == f"{len(ms.TECH_SYMBOLS)}/{len(ms.TECH_SYMBOLS)}"

    assert cache_trace["chat_id"] == "__market_summary__"
    assert cache_trace["outcome"] == "cache_hit"
    assert cache_trace["iterations"] == 0
    assert cache_trace["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    assert cache_trace["usage_by_iteration"] == []
    assert cache_trace["reply"] == out2["summary"]
    assert cache_trace["reply_char_count"] == len(out2["summary"])
    assert [t["name"] for t in cache_trace["tools"]] == ["select_news"]
    assert len(cache_trace["tools"][0]["evidence_preview"]) == 20


def test_generate_market_summary_saves_trace_on_no_news(local_store, mock_groq, mock_quotes):
    from agent.db.backend import get_backend

    out = ms.generate_market_summary(days_back=2)

    traces = get_backend().list_traces(chat_id="__market_summary__")
    assert len(traces) == 1
    trace = traces[0]
    assert trace["chat_id"] == "__market_summary__"
    assert trace["outcome"] == "no_news"
    assert trace["user_message"] == "market_summary(days_back=2)"
    assert trace["iterations"] == 0
    assert trace["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    assert trace["usage_by_iteration"] == []
    assert [t["name"] for t in trace["tools"]] == ["select_news", "fetch_index_quotes"]
    assert trace["tools"][0]["evidence_preview"] == []
    assert trace["tools"][1]["result_size"] == 4
    assert trace["tools"][1]["ok"] is True
    assert trace["reply"] == out["summary"]
    assert trace["reply_char_count"] == len(out["summary"])


def test_generate_market_summary_survives_save_trace_failure(
    local_store, mock_finnhub, mock_groq, mock_quotes, monkeypatch, caplog
):
    from agent.db.backend import get_backend

    ms.refresh_news(days_back=1)
    mock_groq.chat.completions.create.return_value = _text_response("正常摘要")

    def boom(_trace):
        raise RuntimeError("trace store down")

    monkeypatch.setattr(get_backend(), "save_trace", boom)

    with caplog.at_level(logging.WARNING):
        out = ms.generate_market_summary(days_back=1)

    assert out["summary"].endswith("正常摘要")
    assert any("save_trace failed" in r.message for r in caplog.records)


def test_generate_market_summary_saves_trace_with_missing_stock_quotes(
    local_store, mock_finnhub, mock_groq, monkeypatch
):
    from agent.db.backend import get_backend

    def flaky_quote(symbol):
        if symbol == "AMD":
            raise RuntimeError("finnhub down")
        return {"current_price": 100.0, "change_percent": 1.0}

    monkeypatch.setattr(ms, "get_quote", flaky_quote)
    ms.refresh_news(days_back=1)
    mock_groq.chat.completions.create.return_value = _text_response("摘要內容")

    ms.generate_market_summary(days_back=1)

    traces = get_backend().list_traces(chat_id="__market_summary__")
    completed = next(t for t in traces if t["outcome"] == "completed")
    stock_tool = next(t for t in completed["tools"] if t["name"] == "fetch_stock_quotes")
    assert stock_tool["result_size"] == 11
    assert stock_tool["ok"] is True
    assert "11/12" in stock_tool["summary_preview"]
    assert "missing: AMD" in stock_tool["summary_preview"]


def test_generate_market_summary_saves_trace_groq_error_and_reraises(
    local_store, mock_finnhub, mock_groq, mock_quotes
):
    from agent.db.backend import get_backend

    ms.refresh_news(days_back=1)

    class _FakeGroqError(RuntimeError):
        status_code = 503

    mock_groq.chat.completions.create.side_effect = _FakeGroqError(
        "service unavailable https://api.groq.com?token=secret_groq_key"
    )

    with pytest.raises(_FakeGroqError):
        ms.generate_market_summary(days_back=1)

    traces = get_backend().list_traces(chat_id="__market_summary__")
    err_trace = next(t for t in traces if t["outcome"] == "groq_error")
    assert err_trace["user_message"] == "market_summary(days_back=1)"
    assert err_trace["iterations"] == 1
    assert err_trace["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    assert [t["name"] for t in err_trace["tools"]] == [
        "select_news",
        "fetch_index_quotes",
        "fetch_stock_quotes",
    ]
    assert len(err_trace["usage_by_iteration"]) == 1
    u = err_trace["usage_by_iteration"][0]
    assert u["iteration"] == 1
    assert datetime.fromisoformat(u["started_at"]).tzinfo is not None
    assert u["duration_ms"] >= 0
    assert u["action"] == "error"
    assert u["event"] == "groq_error"
    assert u["status_code"] == 503
    assert "secret_groq_key" not in u["error"]
    assert "token=***" in u["error"]
    assert err_trace["reply"].startswith("Groq 呼叫失敗：")
    assert "secret_groq_key" not in err_trace["reply"]


def test_generate_market_summary_sanitizes_evidence_preview_headline(
    local_store, mock_groq, mock_quotes, monkeypatch
):
    from agent.db.backend import get_backend

    def fake_company_news(symbol, date_from, date_to):
        if symbol != "AAPL":
            return []
        return [
            {
                "headline": "Apple update https://finnhub.io/x?token=super_secret_token&a=1 " + "x" * 120,
                "summary": "s",
                "datetime": 1_800_000_000,
                "source": "Reuters",
            }
        ]

    monkeypatch.setattr(ms, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(ms, "_fetch_tech_news", lambda: [])
    mock_groq.chat.completions.create.return_value = _text_response("摘要")

    ms.refresh_news(days_back=1)
    ms.generate_market_summary(days_back=1)

    traces = get_backend().list_traces(chat_id="__market_summary__")
    completed = next(t for t in traces if t["outcome"] == "completed")
    ev = completed["tools"][0]["evidence_preview"][0]
    assert "super_secret_token" not in ev["headline"]
    assert "token=***" in ev["headline"]
    assert len(ev["headline"]) <= 100


# ---------------------------------------------------------------------------
# refresh_news() trace observability
# ---------------------------------------------------------------------------


def test_refresh_news_saves_trace_sync_completed_with_filter_drop_counts(
    local_store, monkeypatch
):
    from agent.db.backend import get_backend

    def fake_company_news(symbol, date_from, date_to):
        if symbol != "AAPL":
            return []
        return [
            {"headline": "Apple launches new chip", "summary": "s", "datetime": 1_800_000_000},
            {"headline": "", "summary": "junk empty", "datetime": 1_800_000_000},
            {"headline": "Intel earnings surprise", "summary": "irrel", "datetime": 1_800_000_000},
            {"headline": "Apple missing date", "summary": "s", "datetime": None},
            {"headline": "Apple ancient story", "summary": "s", "datetime": 1_000_000_000},
        ]

    def fake_tech_news():
        return [
            {"headline": "OpenAI unveils new model", "summary": "AI", "datetime": 1_800_000_000},
            {"headline": "", "summary": "junk", "datetime": 1_800_000_000},
            {"headline": "Retail sales rise", "summary": "no keyword", "datetime": 1_800_000_000},
            {"headline": "AI story missing date", "summary": "AI", "datetime": None},
            {"headline": "AI ancient story", "summary": "AI", "datetime": 1_000_000_000},
        ]

    monkeypatch.setattr(ms, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(ms, "_fetch_tech_news", fake_tech_news)

    inserted = ms.refresh_news(days_back=1)
    assert inserted == 2

    traces = get_backend().list_traces(chat_id="__market_summary__")
    assert len(traces) == 1
    trace = traces[0]
    assert trace["outcome"] == "sync_completed"
    assert trace["user_message"] == "refresh_news(days_back=1)"
    assert trace["iterations"] == 0
    assert trace["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    assert trace["usage_by_iteration"] == []
    assert [t["name"] for t in trace["tools"]] == [
        "fetch_company_news",
        "fetch_tech_news",
        "insert_news",
    ]
    comp_t, tech_t, ins_t = trace["tools"]
    assert comp_t["ok"] is True
    assert comp_t["result_size"] == 1
    assert "ok=12/12" in comp_t["summary_preview"]
    assert "kept=1/5" in comp_t["summary_preview"]
    assert "junk=1" in comp_t["summary_preview"]
    assert "irrel=1" in comp_t["summary_preview"]
    assert "nodate=1" in comp_t["summary_preview"]
    assert "stale=1" in comp_t["summary_preview"]

    assert tech_t["ok"] is True
    assert tech_t["result_size"] == 1
    assert "kept=1/5" in tech_t["summary_preview"]
    assert "junk=1" in tech_t["summary_preview"]
    assert "non_ai=1" in tech_t["summary_preview"]
    assert "nodate=1" in tech_t["summary_preview"]
    assert "stale=1" in tech_t["summary_preview"]

    assert ins_t["ok"] is True
    assert ins_t["result_size"] == 2
    assert ins_t["result_type"] == "int"
    assert ins_t["date_range"] == "2027-01-15"
    assert ins_t["summary_preview"] == "candidates=2, inserted=2, duplicates=0"
    assert "候選 2 則" in trace["reply"]
    assert "新寫入 2 則" in trace["reply"]


def test_refresh_news_saves_trace_sync_empty(local_store, monkeypatch):
    from agent.db.backend import get_backend

    monkeypatch.setattr(ms, "_fetch_company_news", lambda *a, **k: [])
    monkeypatch.setattr(ms, "_fetch_tech_news", lambda: [])

    assert ms.refresh_news(days_back=1) == 0

    traces = get_backend().list_traces(chat_id="__market_summary__")
    assert len(traces) == 1
    trace = traces[0]
    assert trace["outcome"] == "sync_empty"
    assert all(t["ok"] is True for t in trace["tools"])
    assert trace["tools"][2]["summary_preview"] == "candidates=0, inserted=0, duplicates=0"


def test_refresh_news_saves_trace_sync_partial_error_symbol_and_tech(local_store, monkeypatch):
    from agent.db.backend import get_backend

    def fake_company_news(symbol, date_from, date_to):
        if symbol == "AAPL":
            raise RuntimeError("HTTP 429 https://finnhub.io/company-news?token=secret_finnhub_1")
        return [{"headline": f"{symbol} story", "summary": "s", "datetime": 1_800_000_000}]

    def fake_tech_news():
        raise RuntimeError("HTTP 500 https://finnhub.io/news?token=secret_finnhub_2")

    monkeypatch.setattr(ms, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(ms, "_fetch_tech_news", fake_tech_news)

    inserted = ms.refresh_news(days_back=1)
    assert inserted == len(ms.TECH_SYMBOLS) - 1

    traces = get_backend().list_traces(chat_id="__market_summary__")
    trace = traces[0]
    assert trace["outcome"] == "sync_partial_error"
    comp_t, tech_t, ins_t = trace["tools"]
    assert comp_t["ok"] is False
    assert "AAPL" in comp_t["summary_preview"]
    assert "secret_finnhub_1" not in comp_t["error"]
    assert "token=***" in comp_t["error"]
    assert len(comp_t["error"]) <= 300
    assert tech_t["ok"] is False
    assert "secret_finnhub_2" not in tech_t["error"]
    assert "token=***" in tech_t["error"]
    assert ins_t["ok"] is True
    assert "AAPL" in trace["reply"]


def test_refresh_news_saves_trace_sync_error_and_reraises_on_insert_failure(
    local_store, mock_finnhub, monkeypatch
):
    from agent.db.backend import get_backend

    def boom_insert(_items):
        raise RuntimeError("sqlite locked token=db_secret")

    monkeypatch.setattr(get_backend(), "insert_news", boom_insert)

    with pytest.raises(RuntimeError, match="sqlite locked"):
        ms.refresh_news(days_back=1)

    traces = get_backend().list_traces(chat_id="__market_summary__")
    assert len(traces) == 1
    trace = traces[0]
    assert trace["outcome"] == "sync_error"
    ins_t = trace["tools"][2]
    assert ins_t["name"] == "insert_news"
    assert ins_t["ok"] is False
    assert "db_secret" not in ins_t["error"]
    assert "token=***" in ins_t["error"]
    assert trace["reply"].startswith("新聞寫入失敗：")
    assert "db_secret" not in trace["reply"]


def test_refresh_news_survives_save_trace_failure(
    local_store, mock_finnhub, monkeypatch, caplog
):
    from agent.db.backend import get_backend

    monkeypatch.setattr(
        get_backend(), "save_trace", MagicMock(side_effect=RuntimeError("trace down"))
    )

    with caplog.at_level(logging.WARNING):
        inserted = ms.refresh_news(days_back=1)

    assert inserted > 0
    assert any("save_trace failed" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# push_daily_summary() trace observability (all 6 branches)
# ---------------------------------------------------------------------------


def test_push_daily_summary_saves_trace_on_non_trading_day_push_completed(
    local_store, mock_finnhub, mock_groq, monkeypatch
):
    """On a non-trading day with unpushed news, check_trading_day records
    result_size=0, generate_market_summary skips quote tools, and push_daily_summary
    completes with outcome='push_completed'."""
    from agent.db.backend import get_backend
    from agent.db.subscribers import subscribe

    subscribe("111")
    mock_groq.chat.completions.create.return_value = _text_response("純新聞摘要")
    monkeypatch.setattr(ms, "send_message", MagicMock())
    monkeypatch.setattr(ms, "_ny_today", lambda: date(2026, 12, 25))
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: False)

    ms.push_daily_summary()

    traces = get_backend().list_traces(chat_id="__market_summary__")
    push_trace = next(t for t in traces if t["user_message"] == "push_daily_summary")
    assert push_trace["outcome"] == "push_completed"
    assert [t["name"] for t in push_trace["tools"]] == ["check_trading_day", "push_subscribers"]
    chk = push_trace["tools"][0]
    assert json.loads(chk["args"]) == {"ny_date": "2026-12-25"}
    assert chk["result_type"] == "bool"
    assert chk["result_size"] == 0
    assert chk["ok"] is True

    gen_trace = next(t for t in traces if t["user_message"] == "market_summary(days_back=1)")
    assert gen_trace["outcome"] == "completed"
    assert [t["name"] for t in gen_trace["tools"]] == ["select_news"]


def test_push_daily_summary_saves_trace_push_no_news(
    local_store, mock_groq, mock_quotes, monkeypatch
):
    from agent.db.backend import get_backend

    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: True)
    monkeypatch.setattr(ms, "_fetch_company_news", lambda *a, **k: [])
    monkeypatch.setattr(ms, "_fetch_tech_news", lambda: [])

    ms.push_daily_summary()

    traces = get_backend().list_traces(chat_id="__market_summary__")
    push_trace = next(t for t in traces if t["user_message"] == "push_daily_summary")
    assert push_trace["outcome"] == "push_no_news"
    assert [t["name"] for t in push_trace["tools"]] == ["check_trading_day"]
    assert push_trace["tools"][0]["result_size"] == 1


def test_push_daily_summary_saves_trace_push_no_subscribers(
    local_store, mock_finnhub, mock_groq, mock_quotes, monkeypatch
):
    from agent.db.backend import get_backend

    mock_groq.chat.completions.create.return_value = _text_response("摘要內容")
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: True)
    monkeypatch.setattr(ms, "send_message", MagicMock())

    ms.push_daily_summary()

    traces = get_backend().list_traces(chat_id="__market_summary__")
    push_trace = next(t for t in traces if t["user_message"] == "push_daily_summary")
    assert push_trace["outcome"] == "push_no_subscribers"
    assert [t["name"] for t in push_trace["tools"]] == [
        "check_trading_day",
        "push_subscribers",
    ]
    push_tool = push_trace["tools"][1]
    assert push_tool["ok"] is True
    assert push_tool["result_size"] == 0
    assert push_tool["summary_preview"] == "total=0, sent=0, already_notified=0, failed=0"


def test_push_daily_summary_saves_trace_completed_and_already_notified(push_mocks):
    from agent.db.backend import get_backend

    ms.push_daily_summary()
    ms.push_daily_summary()

    traces = get_backend().list_traces(chat_id="__market_summary__")
    push_traces = [t for t in traces if t["user_message"] == "push_daily_summary"]
    assert len(push_traces) == 2
    # Newest first: [push_already_notified, push_completed]
    second_trace, first_trace = push_traces[0], push_traces[1]

    assert first_trace["outcome"] == "push_completed"
    first_push_tool = first_trace["tools"][1]
    assert first_push_tool["ok"] is True
    assert first_push_tool["result_size"] == 2
    assert first_push_tool["summary_preview"] == "total=2, sent=2, already_notified=0, failed=0"
    assert first_push_tool["date_range"] == "2027-01-15"
    assert "成功 2 / 已通知跳過 0 / 失敗 0" in first_trace["reply"]

    assert second_trace["outcome"] == "push_already_notified"
    second_push_tool = second_trace["tools"][1]
    assert second_push_tool["ok"] is True
    assert second_push_tool["result_size"] == 0
    assert second_push_tool["summary_preview"] == "total=2, sent=0, already_notified=2, failed=0"


def test_push_daily_summary_saves_trace_partial_error_and_sanitizes_bot_token(push_mocks):
    from agent.db.backend import get_backend

    push_mocks["send"].side_effect = [
        RuntimeError("403 for https://api.telegram.org/bot123456:SECRET_BOT_TOK/sendMessage"),
        None,
    ]

    ms.push_daily_summary()

    assert push_mocks["send"].call_count == 2
    traces = get_backend().list_traces(chat_id="__market_summary__")
    push_trace = next(t for t in traces if t["user_message"] == "push_daily_summary")
    assert push_trace["outcome"] == "push_partial_error"
    push_tool = push_trace["tools"][1]
    assert push_tool["ok"] is False
    assert push_tool["result_size"] == 1
    assert push_tool["summary_preview"] == "total=2, sent=1, already_notified=0, failed=1"
    assert "SECRET_BOT_TOK" not in push_tool["error"]
    assert "bot***" in push_tool["error"]
    assert "成功 1 / 已通知跳過 0 / 失敗 1" in push_trace["reply"]


def test_push_daily_summary_survives_save_trace_failure(push_mocks, monkeypatch, caplog):
    from agent.db.backend import get_backend

    monkeypatch.setattr(
        get_backend(), "save_trace", MagicMock(side_effect=RuntimeError("trace down"))
    )

    with caplog.at_level(logging.WARNING):
        ms.push_daily_summary()

    assert push_mocks["send"].call_count == 2
    assert any("save_trace failed" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# Daily news dedup across days, retry semantics, and tool isolation
# ---------------------------------------------------------------------------


def test_push_daily_summary_skips_next_day_when_all_news_already_pushed(
    local_store, mock_finnhub, mock_groq, mock_quotes, monkeypatch
):
    """Day 1 pushes news and marks all candidate rows pushed_date=Day 1.
    Day 2 with no new news skips quotes, Groq, and push with outcome='push_no_new_news'
    (even though each symbol had > MAX_NEWS_PER_SYMBOL stories stored on Day 1)."""
    from agent.db.backend import get_backend
    from agent.db.subscribers import subscribe

    subscribe("111")
    fake_send = MagicMock()
    mock_groq.chat.completions.create.return_value = _text_response("Day 1 摘要")
    monkeypatch.setattr(ms, "send_message", fake_send)
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: True)

    current_day = {"d": date(2026, 12, 27)}
    monkeypatch.setattr(ms, "taipei_today", lambda: current_day["d"])

    ms.push_daily_summary()
    assert fake_send.call_count == 1
    assert mock_groq.chat.completions.create.call_count == 1

    # Next day: same news in DB, no fresh items inserted
    current_day["d"] = date(2026, 12, 28)
    fake_quote = MagicMock(side_effect=AssertionError("should not fetch quotes when no new news"))
    monkeypatch.setattr(ms, "get_quote", fake_quote)

    ms.push_daily_summary()

    assert fake_send.call_count == 1
    assert mock_groq.chat.completions.create.call_count == 1
    fake_quote.assert_not_called()

    traces = get_backend().list_traces(chat_id="__market_summary__")
    latest_push = next(t for t in traces if t["user_message"] == "push_daily_summary")
    assert latest_push["outcome"] == "push_no_new_news"


def test_push_daily_summary_next_day_only_summarizes_new_unpushed_news(
    local_store, mock_groq, mock_quotes, monkeypatch
):
    """Day 1 pushes Story A. Day 2 has Story A (pushed on Day 1) + Story B (new).
    Only Story B is fed to Groq and pushed on Day 2."""
    from agent.db.subscribers import subscribe

    subscribe("111")
    fake_send = MagicMock()
    mock_groq.chat.completions.create.side_effect = [
        _text_response("Day 1 摘要"),
        _text_response("Day 2 摘要"),
    ]
    monkeypatch.setattr(ms, "send_message", fake_send)
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: False)

    current_day = {"d": date(2026, 12, 27)}
    monkeypatch.setattr(ms, "taipei_today", lambda: current_day["d"])

    day_news = {"stories": [{"headline": "Apple launches product A", "summary": "s", "datetime": 1_800_000_000}]}

    def fake_company_news(symbol, date_from, date_to):
        return day_news["stories"] if symbol == "AAPL" else []

    monkeypatch.setattr(ms, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(ms, "_fetch_tech_news", lambda: [])

    ms.push_daily_summary()
    assert fake_send.call_count == 1

    # Day 2: Story A still returned by Finnhub, plus brand-new Story B
    current_day["d"] = date(2026, 12, 28)
    day_news["stories"] = [
        {"headline": "Apple launches product A", "summary": "s", "datetime": 1_800_000_000},
        {"headline": "Apple announces chip B", "summary": "s", "datetime": 1_800_000_100},
    ]

    ms.push_daily_summary()

    assert fake_send.call_count == 2
    assert mock_groq.chat.completions.create.call_count == 2
    day2_user_content = mock_groq.chat.completions.create.call_args.kwargs["messages"][1]["content"]
    assert "Apple announces chip B" in day2_user_content
    assert "Apple launches product A" not in day2_user_content


def test_push_daily_summary_cross_day_dedup_on_dynamodb_backend(
    aws, mock_finnhub, mock_groq, mock_quotes, monkeypatch
):
    """Cross-day news dedup works identically on DynamoDBBackend without schema changes."""
    from agent.db.backend import get_backend
    from agent.db.subscribers import subscribe

    subscribe("111")
    fake_send = MagicMock()
    mock_groq.chat.completions.create.return_value = _text_response("DynamoDB Day 1 摘要")
    monkeypatch.setattr(ms, "send_message", fake_send)
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: False)

    current_day = {"d": date(2026, 12, 27)}
    monkeypatch.setattr(ms, "taipei_today", lambda: current_day["d"])

    ms.push_daily_summary()
    assert fake_send.call_count == 1
    assert mock_groq.chat.completions.create.call_count == 1

    # Next day, no new news -> skipped with push_no_new_news
    current_day["d"] = date(2026, 12, 28)
    ms.push_daily_summary()

    assert fake_send.call_count == 1
    assert mock_groq.chat.completions.create.call_count == 1
    traces = get_backend().list_traces(chat_id="__market_summary__")
    latest_push = next(t for t in traces if t["user_message"] == "push_daily_summary")
    assert latest_push["outcome"] == "push_no_new_news"


def test_push_daily_summary_two_stage_cloud_sync_then_notify_marks_pushed_only_after_push(
    local_store, mock_finnhub, mock_groq, mock_quotes, monkeypatch
):
    """Cloud 08:00 sync (`refresh_news`) leaves `pushed_date=None`;
    10:00 notify (`push_daily_summary(refresh=False)`) pushes and marks `pushed_date`."""
    from agent.db.subscribers import subscribe

    subscribe("111")
    fake_send = MagicMock()
    mock_groq.chat.completions.create.return_value = _text_response("摘要內容")
    monkeypatch.setattr(ms, "send_message", fake_send)
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: True)

    inserted = ms.refresh_news(days_back=1)
    assert inserted > 0
    assert all(row["pushed_date"] is None for row in ms.list_stored_news(days_back=1))

    ms.push_daily_summary(refresh=False)

    assert fake_send.call_count == 1
    today_iso = ms.taipei_today().isoformat()
    assert all(row["pushed_date"] == today_iso for row in ms.list_stored_news(days_back=1))


def test_push_daily_summary_partial_failure_same_day_retry_delivers_to_failed_subscriber_using_cache(
    push_mocks, mock_groq
):
    """ADR-0007 §4 retry semantics: subscriber 1 succeeds (news marked pushed_date=today),
    subscriber 2 fails. Same-day retry skips subscriber 1, delivers today's cached
    summary to subscriber 2 without re-calling Groq."""
    push_mocks["send"].side_effect = [None, RuntimeError("telegram down")]

    ms.push_daily_summary()
    assert push_mocks["send"].call_count == 2
    assert mock_groq.chat.completions.create.call_count == 1

    # Same-day retry: subscriber 2 succeeds, Groq is NOT called again (cache hit)
    push_mocks["send"].side_effect = None
    ms.push_daily_summary()

    assert push_mocks["send"].call_count == 3
    assert mock_groq.chat.completions.create.call_count == 1
    retried_chat_id = push_mocks["send"].call_args_list[2].args[0]
    first_succeeded_chat_id = push_mocks["send"].call_args_list[0].args[0]
    assert retried_chat_id != first_succeeded_chat_id


def test_push_daily_summary_all_sends_failed_does_not_mark_news_pushed(
    local_store, mock_finnhub, mock_groq, mock_quotes, monkeypatch
):
    """If every subscriber push fails (sent == 0), news remain unpushed so the
    next run (even next day within days_back window) still retries them."""
    from agent.db.subscribers import subscribe

    subscribe("111")
    fake_send = MagicMock(side_effect=RuntimeError("telegram outage"))
    mock_groq.chat.completions.create.return_value = _text_response("摘要內容")
    monkeypatch.setattr(ms, "send_message", fake_send)
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: True)

    ms.push_daily_summary()

    assert all(row["pushed_date"] is None for row in ms.list_stored_news(days_back=1))


def test_push_daily_summary_no_subscribers_does_not_mark_news_pushed(
    local_store, mock_finnhub, mock_groq, mock_quotes, monkeypatch
):
    """When there are no active subscribers, news must not be marked as pushed."""
    mock_groq.chat.completions.create.return_value = _text_response("摘要內容")
    monkeypatch.setattr(ms, "send_message", MagicMock())
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: True)

    ms.push_daily_summary()

    assert all(row["pushed_date"] is None for row in ms.list_stored_news(days_back=1))


def test_get_market_summary_tool_unaffected_by_pushed_state_and_cache_isolated_from_news_only(
    local_store, mock_finnhub, mock_groq, mock_quotes, monkeypatch
):
    """1. User calling get_market_summary tool still sees news even after those news
          were pushed on an earlier day, and does not mark unpushed news as pushed.
       2. Non-trading-day news-only summary cache does not collide with an on-demand
          full (with quotes) summary on the same day for the same news set."""
    from agent.db.subscribers import subscribe
    from agent.tools.market_summary_tool import get_market_summary

    subscribe("111")
    mock_groq.chat.completions.create.side_effect = [
        _text_response("週末純新聞推播版"),
        _text_response("使用者手動查詢完整版"),
    ]
    monkeypatch.setattr(ms, "send_message", MagicMock())
    monkeypatch.setattr(ms, "_is_trading_day", lambda ny_date: False)

    # 1. Non-trading day push generates and caches news-only summary
    ms.push_daily_summary()
    assert mock_groq.chat.completions.create.call_count == 1

    # 2. Same day, user asks via tool -> must NOT hit the news-only cache, must include quotes
    tool_out = get_market_summary(days_back=1)
    assert mock_groq.chat.completions.create.call_count == 2
    assert tool_out["summary"].startswith("*📈 大盤收盤指標*")
    assert tool_out["summary"].endswith("使用者手動查詢完整版")

    # 3. Next day: user calls tool -> still sees the already-pushed news (unaffected by pushed_date)
    next_day = ms.taipei_today() + timedelta(days=1)
    monkeypatch.setattr(ms, "taipei_today", lambda: next_day)
    mock_groq.chat.completions.create.side_effect = [_text_response("隔日手動查詢版")]
    tool_out_next_day = get_market_summary(days_back=1)
    assert tool_out_next_day["summary"].endswith("隔日手動查詢版")


def test_sqlite_migrates_legacy_news_table_without_pushed_date_column(tmp_path):
    """Pre-existing SQLite DBs without `pushed_date` on `news` auto-migrate on open."""
    from agent.db.backend import LocalSQLiteBackend

    db_path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE news (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                symbol TEXT,
                headline TEXT NOT NULL UNIQUE,
                summary TEXT NOT NULL,
                url TEXT,
                published_at TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                source TEXT,
                high_credibility INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            INSERT INTO news (category, symbol, headline, summary, published_at, fetched_at)
            VALUES ('big7', 'AAPL', 'Legacy Apple story', 's', '2026-12-27T00:00:00+08:00', '2026-12-27T00:00:00+00:00')
            """
        )

    backend = LocalSQLiteBackend(db_path)
    rows = backend.list_news_since("2026-12-26")
    assert len(rows) == 1
    assert rows[0]["headline"] == "Legacy Apple story"
    assert rows[0]["pushed_date"] is None

    backend.mark_news_pushed(["Legacy Apple story"], "2026-12-27")
    rows_after = backend.list_news_since("2026-12-26")
    assert rows_after[0]["pushed_date"] == "2026-12-27"
