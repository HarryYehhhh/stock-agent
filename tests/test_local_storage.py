import sqlite3

from agent.db.conversations import build_messages, get_history, save_message
from agent.db.dedup import claim_update_id
from agent.db.subscribers import get_all_active, subscribe, unsubscribe


def test_local_history_ordering_limit_and_build_messages(local_store):
    for idx in range(5):
        save_message("c1", "user", f"msg-{idx}")

    history = get_history("c1", limit=3)

    assert [item["content"] for item in history] == ["msg-2", "msg-3", "msg-4"]
    built = build_messages("c1")
    assert built[-1]["role"] == "user"
    assert built[-1]["content"] == "msg-4"
    assert built[-1]["timestamp"]


def test_local_history_isolated_per_chat(local_store):
    save_message("c1", "user", "a")
    save_message("c2", "assistant", "b")

    c1 = build_messages("c1")
    c2 = build_messages("c2")
    assert len(c1) == 1 and c1[0]["role"] == "user" and c1[0]["content"] == "a" and c1[0]["timestamp"]
    assert len(c2) == 1 and c2[0]["role"] == "assistant" and c2[0]["content"] == "b" and c2[0]["timestamp"]


def test_local_subscriber_active_filtering(local_store):
    subscribe("c1")
    subscribe("c2")
    unsubscribe("c1")

    assert get_all_active() == ["c2"]


def test_local_dedup_first_claim_wins(local_store):
    assert claim_update_id(123) is True
    assert claim_update_id(123) is False

    with sqlite3.connect(local_store) as conn:
        rows = conn.execute("SELECT update_id FROM processed_updates").fetchall()
    assert rows == [(123,)]
