import json

from app.events import EventStore


def rec(event_id="trade-500-1002", **extra):
    base = {"event_id": event_id, "type": "trade_closed", "symbol": "XAUUSD", "profit": 100.0}
    base.update(extra)
    return base


def test_append_and_read_roundtrip(tmp_path):
    store = EventStore(tmp_path / "events.jsonl")
    assert store.append(rec()) is True
    records = store.read_all()
    assert len(records) == 1
    assert records[0]["event_id"] == "trade-500-1002"
    assert records[0]["profit"] == 100.0


def test_append_is_idempotent(tmp_path):
    store = EventStore(tmp_path / "events.jsonl")
    assert store.append(rec()) is True
    assert store.append(rec()) is False
    assert len(store.read_all()) == 1
    assert store.count() == 1


def test_idempotency_survives_restart(tmp_path):
    path = tmp_path / "events.jsonl"
    EventStore(path).append(rec())
    reopened = EventStore(path)
    assert reopened.has_event("trade-500-1002")
    assert reopened.append(rec()) is False


def test_repair_truncates_torn_trailing_line(tmp_path):
    path = tmp_path / "events.jsonl"
    good = json.dumps(rec()) + "\n"
    path.write_text(good + '{"event_id": "trade-501', encoding="utf-8")  # torn write

    store = EventStore(path)
    records = store.read_all()
    assert len(records) == 1
    assert path.read_text().endswith("\n")
    # appending after repair keeps the file valid
    store.append(rec(event_id="trade-502-1"))
    assert len(store.read_all()) == 2


def test_read_skips_malformed_middle_line(tmp_path):
    path = tmp_path / "events.jsonl"
    lines = [json.dumps(rec()), "not-json-at-all", json.dumps(rec(event_id="trade-501-1"))]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    store = EventStore(path)
    assert [r["event_id"] for r in store.read_all()] == ["trade-500-1002", "trade-501-1"]


def test_each_record_is_single_line_json(tmp_path):
    path = tmp_path / "events.jsonl"
    store = EventStore(path)
    store.append(rec(note="multi\nline\nvalue"))
    raw = path.read_text()
    assert raw.count("\n") == 1
    assert json.loads(raw.strip())["note"] == "multi\nline\nvalue"
