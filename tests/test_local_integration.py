import json
import sqlite3
import threading
import time
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from agent import local_server, market_summary, processor_handler, scheduler_handler
from agent.db.backend import get_backend
from agent.local_server import app
from agent.time_utils import taipei_now, taipei_today
from agent.tools import _http as tools_http
from agent.tools import earnings, news as news_tool
from agent.webhook_handler import handler as webhook_handler
from tests.conftest import clear_db_caches


CTX = SimpleNamespace(
    function_name="test",
    memory_limit_in_mb=128,
    invoked_function_arn="arn:aws:lambda:test",
    aws_request_id="req-1",
)


def _event(body: dict) -> dict:
    return {
        "body": json.dumps(body),
        "headers": {"x-telegram-bot-api-secret-token": "fake-secret"},
    }


def test_rest_webhook_rejects_missing_secret(local_store):
    response = TestClient(app).post(
        "/webhook",
        content=json.dumps({"update_id": 401, "message": {"chat": {"id": 1}, "text": "/start"}}),
    )

    assert response.status_code == 401


def test_rest_webhook_accepts_valid_secret(aws, local_store, monkeypatch):
    fake_send = MagicMock()
    monkeypatch.setattr(processor_handler, "send_message", fake_send)
    body = {"update_id": 402, "message": {"chat": {"id": 1}, "text": "/start"}}

    response = TestClient(app).post(
        "/webhook",
        content=json.dumps(body),
        headers={"x-telegram-bot-api-secret-token": "fake-secret"},
    )

    assert response.status_code == 200
    fake_send.assert_called_once()


def test_rest_webhook_first_delivery_succeeds_without_real_sqs_queue(
    local_store, monkeypatch
):
    """Regression test for local /webhook 500s: webhook_handler.handler() sends
    to real SQS (used by the Lambda path), but no queue is provisioned locally.
    The local /webhook route must not depend on that SQS call succeeding.

    Uses mock_aws() directly (not the `aws` fixture) and deliberately does NOT
    create the SQS queue, so a real QueueDoesNotExist error is reachable if the
    route still calls SQS for real.
    """
    monkeypatch.setenv(
        "UPDATES_QUEUE_URL",
        "https://sqs.ap-northeast-1.amazonaws.com/123456789012/does-not-exist",
    )
    fake_send = MagicMock()
    monkeypatch.setattr(processor_handler, "send_message", fake_send)
    body = {"update_id": 403, "message": {"chat": {"id": 1}, "text": "/start"}}

    with mock_aws():
        clear_db_caches()
        response = TestClient(app, raise_server_exceptions=False).post(
            "/webhook",
            content=json.dumps(body),
            headers={"x-telegram-bot-api-secret-token": "fake-secret"},
        )
        clear_db_caches()

    assert response.status_code == 200
    fake_send.assert_called_once()


def test_local_webhook_duplicate_update_enqueues_once(aws, local_store):
    event = _event({"update_id": 300, "message": {"chat": {"id": 1}, "text": "hi"}})

    assert webhook_handler(event, CTX)["statusCode"] == 200
    assert webhook_handler(event, CTX)["statusCode"] == 200

    msgs = aws["sqs"].receive_message(QueueUrl=aws["queue_url"], MaxNumberOfMessages=10)
    assert len(msgs.get("Messages", [])) == 1

    with sqlite3.connect(local_store) as conn:
        rows = conn.execute("SELECT update_id FROM processed_updates").fetchall()
    assert rows == [(300,)]


def test_processor_subscribe_and_scheduler_share_local_store(local_store, monkeypatch):
    fake_send = MagicMock()
    monkeypatch.setattr(processor_handler, "send_message", fake_send)
    monkeypatch.setattr(scheduler_handler, "send_message", fake_send)
    # `_run()` notifies on earnings releasing within the next 24 hours, keyed
    # by today's (Asia/Taipei) date — see scheduler_handler._run().
    today = taipei_today().isoformat()

    def fake_earnings(*_, symbol):
        # Mimics the real tool: persists fetched rows into the local store.
        items = [{"symbol": symbol, "date": today}] if symbol == "AAPL" else []
        get_backend().upsert_earnings_calendar(items)
        return items

    monkeypatch.setattr(scheduler_handler, "get_earnings_calendar", fake_earnings)
    monkeypatch.setattr(scheduler_handler, "run_agent", lambda *_: "summary")

    processor_handler._process_update({"message": {"chat": {"id": 777}, "text": "/subscribe"}})
    assert scheduler_handler.sync_earnings() == []
    # notify mode only (ADR-0007 split); refresh=False avoids a real Finnhub
    # call from push_daily_summary, and the empty local news store makes it
    # a no-op push (no Groq call).
    assert scheduler_handler.handler({"mode": "notify"}, CTX) == {"statusCode": 200}

    assert fake_send.call_args_list[-1].args[0] == "777"
    assert "summary" in fake_send.call_args_list[-1].args[1]


def test_rest_watchlist_returns_user_watchlist(local_store):
    get_backend().add_to_watchlist("111", "AAPL")
    get_backend().add_to_watchlist("111", "NVDA")
    get_backend().add_to_watchlist("222", "TSM")

    response = TestClient(app).get("/watchlist/111")

    assert response.status_code == 200
    assert response.json() == {
        "chat_id": "111",
        "count": 2,
        "watchlist": [
            {"symbol": "AAPL"},
            {"symbol": "NVDA"},
        ],
    }


def test_rest_watchlist_earnings_scoped_to_chat_and_window(local_store):
    backend = get_backend()
    backend.add_to_watchlist("111", "AAPL")
    backend.add_to_watchlist("222", "NVDA")

    in_window = (date.today() + timedelta(days=3)).isoformat()
    out_of_window = (date.today() + timedelta(days=60)).isoformat()
    backend.upsert_earnings_calendar(
        [
            {"symbol": "AAPL", "date": in_window, "hour": "amc", "epsEstimate": 2.35},
            {"symbol": "AAPL", "date": out_of_window, "hour": "bmo"},
            {"symbol": "NVDA", "date": in_window, "hour": "amc"},  # not on 111's list
        ]
    )

    response = TestClient(app).get("/watchlist/111/earnings", params={"days": 14})

    assert response.status_code == 200
    body = response.json()
    assert body["chat_id"] == "111"
    assert body["count"] == 1
    row = body["earnings"][0]
    assert row["symbol"] == "AAPL"
    assert row["earning_date"] == in_window
    assert row["extended_hour"] == "amc"
    assert row["eps_estimate"] == 2.35


def test_rest_watchlist_earnings_empty_for_unknown_chat(local_store):
    response = TestClient(app).get("/watchlist/999/earnings")

    assert response.status_code == 200
    assert response.json()["count"] == 0


def _groq_text_response(text: str):
    message = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
    )


@pytest.fixture
def mock_groq_client(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(market_summary, "_client", lambda: client)
    return client


@pytest.fixture
def mock_finnhub_news(monkeypatch):
    now_ts = int(taipei_now().timestamp())

    def fake_company_news(symbol, date_from, date_to):
        return [{"headline": f"{symbol} beats estimates", "summary": "s", "datetime": now_ts}]

    def fake_tech_news():
        return [{"headline": "New AI model launched", "summary": "", "datetime": now_ts}]

    monkeypatch.setattr(market_summary, "_fetch_company_news", fake_company_news)
    monkeypatch.setattr(market_summary, "_fetch_tech_news", fake_tech_news)


@pytest.fixture
def mock_index_quotes(monkeypatch):
    monkeypatch.setattr(
        market_summary, "get_quote", lambda symbol: {"current_price": 100.0, "change_percent": 1.0}
    )


def test_rest_market_summary_refreshes_and_generates_summary(
    local_store, mock_finnhub_news, mock_groq_client, mock_index_quotes
):
    mock_groq_client.chat.completions.create.return_value = _groq_text_response("摘要內容")

    response = TestClient(app).get("/market-summary", params={"days_back": 1})

    assert response.status_code == 200
    body = response.json()
    assert body["stored_news"] == len(market_summary.TECH_SYMBOLS) + 1  # N tech symbols + 1 AI item
    assert body["summary"].endswith("摘要內容")
    assert "summary_id" in body

    with sqlite3.connect(local_store) as conn:
        count = conn.execute("SELECT COUNT(*) FROM news").fetchone()[0]
    assert count == body["stored_news"]


def test_rest_market_summary_timeout_returns_504(local_store, monkeypatch):
    def boom(days_back):
        raise httpx.TimeoutException("finnhub timeout")

    monkeypatch.setattr(local_server, "refresh_news", boom)

    response = TestClient(app).get("/market-summary")

    assert response.status_code == 504


def test_rest_news_returns_stored_news_items(local_store, mock_finnhub_news):
    inserted = market_summary.refresh_news(days_back=1)

    response = TestClient(app).get("/news", params={"days_back": 1})

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == inserted
    assert len(body["news"]) == inserted
    headlines = {item["headline"] for item in body["news"]}
    assert "New AI model launched" in headlines
    assert any(item["symbol"] == "AAPL" and item["category"] == "big7" for item in body["news"])


def test_rest_market_summary_skips_groq_when_store_empty(
    local_store, monkeypatch, mock_groq_client, mock_index_quotes
):
    monkeypatch.setattr(market_summary, "_fetch_company_news", lambda *a, **k: [])
    monkeypatch.setattr(market_summary, "_fetch_tech_news", lambda: [])

    response = TestClient(app).get("/market-summary")

    assert response.status_code == 200
    body = response.json()
    assert body["stored_news"] == 0
    assert "請先執行新聞抓取" in body["summary"]
    mock_groq_client.chat.completions.create.assert_not_called()


class FinnhubStubHandler(BaseHTTPRequestHandler):
    requests: list[dict] = []
    status = 200
    payload: dict | list | None = None
    routes: dict | None = None
    raw_body: bytes | None = None
    delay = 0.0

    def do_GET(self):
        parsed = urlparse(self.path)
        self.__class__.requests.append(
            {"method": "GET", "path": parsed.path, "query": parse_qs(parsed.query)}
        )
        if self.__class__.delay:
            time.sleep(self.__class__.delay)
        self.send_response(self.__class__.status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        body = self.__class__.raw_body
        if body is None:
            routes = self.__class__.routes
            if routes is not None and parsed.path in routes:
                route_val = routes[parsed.path]
                payload = route_val(parsed) if callable(route_val) else route_val
            else:
                payload = self.__class__.payload if self.__class__.payload is not None else {}
            body = json.dumps(payload).encode()
        self.wfile.write(body)

    def log_message(self, *_):
        return


@pytest.fixture
def finnhub_stub():
    FinnhubStubHandler.requests = []
    FinnhubStubHandler.status = 200
    FinnhubStubHandler.payload = {}
    FinnhubStubHandler.routes = None
    FinnhubStubHandler.raw_body = None
    FinnhubStubHandler.delay = 0.0
    server = ThreadingHTTPServer(("127.0.0.1", 0), FinnhubStubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", FinnhubStubHandler
    finally:
        server.shutdown()
        server.server_close()


def _use_finnhub_stub(monkeypatch, base_url: str, timeout: float = 10.0):
    client = httpx.Client(base_url=base_url, timeout=timeout)
    monkeypatch.setattr(tools_http, "_client", client)
    return client


def test_earnings_calendar_fetch_writes_sqlite_with_local_finnhub_stub(
    local_store, finnhub_stub, monkeypatch
):
    base_url, handler = finnhub_stub
    handler.payload = {
        "earningsCalendar": [
            {
                "symbol": "AAPL",
                "date": "2026-07-23",
                "hour": "amc",
                "epsEstimate": 1.42,
                "revenueEstimate": 82000000000,
            },
            {
                "symbol": "MSFT",
                "date": "2026-07-24",
                "hour": "bmo",
                "epsEstimate": 3.1,
                "revenueEstimate": 70000000000,
            },
        ]
    }
    client = _use_finnhub_stub(monkeypatch, base_url)

    try:
        out = earnings.get_earnings_calendar("2026-07-20", "2026-07-24", symbol="AAPL")
        earnings.get_earnings_calendar("2026-07-20", "2026-07-24", symbol="AAPL")
    finally:
        client.close()

    assert out == [handler.payload["earningsCalendar"][0]]
    assert handler.requests[0]["method"] == "GET"
    assert handler.requests[0]["path"] == "/calendar/earnings"
    assert handler.requests[0]["query"] == {
        "from": ["2026-07-20"],
        "to": ["2026-07-24"],
        "symbol": ["AAPL"],
        "token": ["fake-finnhub"],
    }
    with sqlite3.connect(local_store) as conn:
        rows = conn.execute(
            """
            SELECT symbol, earning_date, extended_hour, eps_estimate, revenue_estimate
            FROM earnings_calendar
            """
        ).fetchall()
    assert rows == [("AAPL", "2026-07-23", "amc", 1.42, 82000000000)]


def test_earnings_calendar_returns_data_even_when_cache_write_fails(
    local_store, finnhub_stub, monkeypatch
):
    base_url, handler = finnhub_stub
    handler.payload = {
        "earningsCalendar": [
            {
                "symbol": "AAPL",
                "date": "2026-07-23",
                "hour": "amc",
                "epsEstimate": 1.42,
                "revenueEstimate": 82000000000,
            },
        ]
    }
    client = _use_finnhub_stub(monkeypatch, base_url)
    monkeypatch.setattr(
        get_backend(),
        "upsert_earnings_calendar",
        MagicMock(side_effect=Exception("AccessDeniedException")),
    )

    try:
        out = earnings.get_earnings_calendar("2026-07-20", "2026-07-24", symbol="AAPL")
    finally:
        client.close()

    assert out == handler.payload["earningsCalendar"]


@pytest.mark.parametrize("status", [401, 429, 500])
def test_earnings_calendar_http_errors_do_not_write_sqlite(
    local_store, finnhub_stub, monkeypatch, status
):
    get_backend()
    base_url, handler = finnhub_stub
    handler.status = status
    handler.payload = {"error": "failed"}
    client = _use_finnhub_stub(monkeypatch, base_url)

    try:
        with pytest.raises(httpx.HTTPStatusError):
            earnings.get_earnings_calendar("2026-07-20", "2026-07-24")
    finally:
        client.close()

    with sqlite3.connect(local_store) as conn:
        count = conn.execute("SELECT COUNT(*) FROM earnings_calendar").fetchone()[0]
    assert count == 0


def test_earnings_calendar_malformed_response_does_not_write_sqlite(
    local_store, finnhub_stub, monkeypatch
):
    get_backend()
    base_url, handler = finnhub_stub
    handler.raw_body = b"{"
    client = _use_finnhub_stub(monkeypatch, base_url)

    try:
        with pytest.raises(json.JSONDecodeError):
            earnings.get_earnings_calendar("2026-07-20", "2026-07-24")
    finally:
        client.close()

    with sqlite3.connect(local_store) as conn:
        count = conn.execute("SELECT COUNT(*) FROM earnings_calendar").fetchone()[0]
    assert count == 0


def test_earnings_calendar_timeout_does_not_write_sqlite(
    local_store, finnhub_stub, monkeypatch
):
    get_backend()
    base_url, handler = finnhub_stub
    handler.delay = 0.2
    handler.payload = {"earningsCalendar": [{"symbol": "AAPL", "date": "2026-07-23"}]}
    client = _use_finnhub_stub(monkeypatch, base_url, timeout=0.01)

    try:
        with pytest.raises(httpx.TimeoutException):
            earnings.get_earnings_calendar("2026-07-20", "2026-07-24")
    finally:
        client.close()

    with sqlite3.connect(local_store) as conn:
        count = conn.execute("SELECT COUNT(*) FROM earnings_calendar").fetchone()[0]
    assert count == 0


def test_rest_earnings_returns_finnhub_envelope_and_writes_sqlite(
    local_store, finnhub_stub, monkeypatch
):
    base_url, handler = finnhub_stub
    handler.payload = {
        "earningsCalendar": [
            {
                "symbol": "AAPL",
                "date": "2026-07-23",
                "hour": "amc",
                "epsEstimate": 1.42,
                "revenueEstimate": 82000000000,
            },
            {
                "symbol": "MSFT",
                "date": "2026-07-24",
                "hour": "bmo",
                "epsEstimate": 3.1,
                "revenueEstimate": 70000000000,
            },
        ]
    }
    client = _use_finnhub_stub(monkeypatch, base_url)

    try:
        api = TestClient(app)
        response = api.get(
            "/earnings",
            params={
                "date_from": "2026-07-20",
                "date_to": "2026-07-24",
                "symbol": "AAPL",
            },
        )
        response2 = api.get(
            "/earnings",
            params={
                "date_from": "2026-07-20",
                "date_to": "2026-07-24",
                "symbol": "AAPL",
            },
        )
    finally:
        client.close()

    assert response.status_code == 200
    assert response.json() == {"earningsCalendar": [handler.payload["earningsCalendar"][0]]}
    assert response2.status_code == 200
    assert handler.requests[0]["method"] == "GET"
    assert handler.requests[0]["path"] == "/calendar/earnings"
    assert handler.requests[0]["query"] == {
        "from": ["2026-07-20"],
        "to": ["2026-07-24"],
        "symbol": ["AAPL"],
        "token": ["fake-finnhub"],
    }
    with sqlite3.connect(local_store) as conn:
        rows = conn.execute(
            """
            SELECT symbol, earning_date, extended_hour, eps_estimate, revenue_estimate
            FROM earnings_calendar
            """
        ).fetchall()
    assert rows == [("AAPL", "2026-07-23", "amc", 1.42, 82000000000)]


def test_rest_earnings_rejects_invalid_date_range(local_store):
    response = TestClient(app).get(
        "/earnings",
        params={"date_from": "2026-07-24", "date_to": "2026-07-20"},
    )

    assert response.status_code == 422


def test_rest_earnings_rejects_invalid_date_format(local_store):
    response = TestClient(app).get(
        "/earnings",
        params={"date_from": "07/20/2026", "date_to": "2026-07-24"},
    )

    assert response.status_code == 422


@pytest.mark.parametrize("status", [401, 429, 500])
def test_rest_earnings_upstream_http_errors_do_not_leak_token_or_write_sqlite(
    local_store, finnhub_stub, monkeypatch, status
):
    get_backend()
    base_url, handler = finnhub_stub
    handler.status = status
    handler.payload = {"error": "failed"}
    client = _use_finnhub_stub(monkeypatch, base_url)

    try:
        response = TestClient(app).get(
            "/earnings",
            params={"date_from": "2026-07-20", "date_to": "2026-07-24"},
        )
    finally:
        client.close()

    assert response.status_code == 502
    assert "fake-finnhub" not in response.text
    with sqlite3.connect(local_store) as conn:
        count = conn.execute("SELECT COUNT(*) FROM earnings_calendar").fetchone()[0]
    assert count == 0


def test_rest_earnings_malformed_response_returns_502_and_does_not_write_sqlite(
    local_store, finnhub_stub, monkeypatch
):
    get_backend()
    base_url, handler = finnhub_stub
    handler.raw_body = b"{"
    client = _use_finnhub_stub(monkeypatch, base_url)

    try:
        response = TestClient(app).get(
            "/earnings",
            params={"date_from": "2026-07-20", "date_to": "2026-07-24"},
        )
    finally:
        client.close()

    assert response.status_code == 502
    assert "fake-finnhub" not in response.text
    with sqlite3.connect(local_store) as conn:
        count = conn.execute("SELECT COUNT(*) FROM earnings_calendar").fetchone()[0]
    assert count == 0


def test_rest_earnings_timeout_returns_504_and_does_not_write_sqlite(
    local_store, finnhub_stub, monkeypatch
):
    get_backend()
    base_url, handler = finnhub_stub
    handler.delay = 0.2
    handler.payload = {"earningsCalendar": [{"symbol": "AAPL", "date": "2026-07-23"}]}
    client = _use_finnhub_stub(monkeypatch, base_url, timeout=0.01)

    try:
        response = TestClient(app).get(
            "/earnings",
            params={"date_from": "2026-07-20", "date_to": "2026-07-24"},
        )
    finally:
        client.close()

    assert response.status_code == 504
    assert "fake-finnhub" not in response.text
    with sqlite3.connect(local_store) as conn:
        count = conn.execute("SELECT COUNT(*) FROM earnings_calendar").fetchone()[0]
    assert count == 0


def test_news_freshness_across_finnhub_http_stub_and_sqlite(
    local_store, finnhub_stub, monkeypatch
):
    """End-to-end HTTP + SQLite boundary test for news freshness:
    - get_stock_news() filters missing/old timestamps, sorts newest-first,
      and attaches Asia/Taipei ISO8601 `published_at`.
    - refresh_news() drops missing/old items from both /company-news and /news
      before persisting to SQLite with +08:00 `published_at`.
    """
    base_url, handler = finnhub_stub
    now_ts = int(taipei_now().timestamp())
    older_valid_ts = now_ts - 3600
    stale_ts = now_ts - 20 * 24 * 3600

    def company_news_route(parsed):
        symbol = (parse_qs(parsed.query).get("symbol") or [""])[0]
        if symbol != "AAPL":
            return []
        return [
            {"headline": "Apple missing datetime", "summary": "s", "url": "u", "source": "Reuters"},
            {"headline": "Apple stale story", "summary": "s", "url": "u", "datetime": stale_ts, "source": "Reuters"},
            {"headline": "Apple older valid story", "summary": "s", "url": "u", "datetime": older_valid_ts, "source": "Reuters"},
            {"headline": "Apple newest valid story", "summary": "s", "url": "u", "datetime": now_ts, "source": "Reuters"},
        ]

    handler.routes = {
        "/company-news": company_news_route,
        "/news": [
            {"headline": "Old AI story", "summary": "AI", "url": "u", "datetime": stale_ts, "source": "Bloomberg"},
            {"headline": "AI missing datetime", "summary": "AI", "url": "u", "source": "Bloomberg"},
            {"headline": "Fresh AI breakthrough", "summary": "AI", "url": "u", "datetime": now_ts, "source": "Bloomberg"},
        ],
    }
    client = _use_finnhub_stub(monkeypatch, base_url)

    try:
        items = news_tool.get_stock_news("AAPL", days_back=3)
        inserted = market_summary.refresh_news(days_back=1)
    finally:
        client.close()

    assert [it["headline"] for it in items] == [
        "Apple newest valid story",
        "Apple older valid story",
    ]
    assert all(it["published_at"].endswith("+08:00") for it in items)

    assert inserted == 3
    with sqlite3.connect(local_store) as conn:
        rows = conn.execute(
            "SELECT headline, published_at FROM news ORDER BY headline"
        ).fetchall()
    assert [r[0] for r in rows] == [
        "Apple newest valid story",
        "Apple older valid story",
        "Fresh AI breakthrough",
    ]
    assert all(r[1].endswith("+08:00") for r in rows)


def test_daily_news_push_non_trading_day_and_dedup_across_http_stub_and_sqlite(
    local_store, finnhub_stub, mock_groq_client, monkeypatch
):
    """End-to-end HTTP stub + SQLite integration test for daily news push:
    1. Non-trading day (holiday) fetches news over HTTP, skips /quote entirely,
       synthesizes news-only summary, pushes to subscriber, and marks pushed_date.
    2. Next day with no new news skips Groq & push (`push_no_new_news`).
    3. Next day when a new story arrives, only the new story is sent to Groq."""
    base_url, handler = finnhub_stub
    now_ts = int(taipei_now().timestamp())
    state = {"extra_story": False}

    def company_news_route(parsed):
        symbol = (parse_qs(parsed.query).get("symbol") or [""])[0]
        if symbol != "AAPL":
            return []
        stories = [
            {"headline": "Apple weekend launch", "summary": "s", "url": "u", "datetime": now_ts, "source": "Reuters"},
        ]
        if state["extra_story"]:
            stories.append(
                {"headline": "Apple Sunday follow-up", "summary": "s", "url": "u", "datetime": now_ts + 60, "source": "Reuters"}
            )
        return stories

    handler.routes = {
        "/stock/market-holiday": {
            "data": [{"eventName": "Holiday", "atDate": "2026-12-25", "tradingHour": ""}]
        },
        "/company-news": company_news_route,
        "/news": [],
    }

    get_backend().subscribe("111")
    fake_send = MagicMock()
    mock_groq_client.chat.completions.create.side_effect = [
        _groq_text_response("假日純新聞摘要 1"),
        _groq_text_response("假日純新聞摘要 2"),
    ]
    monkeypatch.setattr(market_summary, "send_message", fake_send)
    monkeypatch.setattr(market_summary, "_ny_today", lambda: date(2026, 12, 25))
    current_day = {"d": taipei_today()}
    monkeypatch.setattr(market_summary, "taipei_today", lambda: current_day["d"])

    client = _use_finnhub_stub(monkeypatch, base_url)
    try:
        # Day 1 (non-trading holiday): pushes news-only summary, never hits /quote
        market_summary.push_daily_summary(refresh=True)
        assert fake_send.call_count == 1
        assert "*📈 大盤收盤指標*" not in fake_send.call_args.args[1]
        assert not any(req["path"] == "/quote" for req in handler.requests)

        with sqlite3.connect(local_store) as conn:
            pushed_dates = conn.execute("SELECT headline, pushed_date FROM news").fetchall()
        assert pushed_dates == [("Apple weekend launch", current_day["d"].isoformat())]

        # Day 2 (still same news only): skips Groq and push
        current_day["d"] = current_day["d"] + timedelta(days=1)
        market_summary.push_daily_summary(refresh=True)
        assert fake_send.call_count == 1
        assert mock_groq_client.chat.completions.create.call_count == 1

        # Day 2 later: a brand-new story arrives -> pushed, only new story fed to Groq
        state["extra_story"] = True
        market_summary.push_daily_summary(refresh=True)
        assert fake_send.call_count == 2
        assert mock_groq_client.chat.completions.create.call_count == 2
        day2_prompt = mock_groq_client.chat.completions.create.call_args.kwargs["messages"][1]["content"]
        assert "Apple Sunday follow-up" in day2_prompt
        assert "Apple weekend launch" not in day2_prompt
        assert not any(req["path"] == "/quote" for req in handler.requests)
    finally:
        client.close()
