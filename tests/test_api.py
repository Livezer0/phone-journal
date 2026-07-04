import json

from fastapi.testclient import TestClient

from app.main import create_app

from .conftest import make_settings


def make_client(tmp_path):
    settings = make_settings(tmp_path)  # no METAAPI_TOKEN → bridge disabled
    app = create_app(settings)
    return TestClient(app), settings


def test_health_with_bridge_disabled(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["bridge"] == "disabled"


def test_events_endpoint_newest_first(tmp_path):
    client, settings = make_client(tmp_path)
    lines = [
        json.dumps({"event_id": "trade-1-1", "profit": 10.0}),
        json.dumps({"event_id": "trade-2-2", "profit": -5.0}),
    ]
    settings.events_path.write_text("\n".join(lines) + "\n")
    with client:
        res = client.get("/api/events")
    events = res.json()
    assert [e["event_id"] for e in events] == ["trade-2-2", "trade-1-1"]

    with client:
        res = client.get("/api/events?limit=1")
    assert [e["event_id"] for e in res.json()] == ["trade-2-2"]


def test_charts_and_frontend_served(tmp_path):
    client, settings = make_client(tmp_path)
    (settings.charts_dir / "x.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    with client:
        assert client.get("/charts/x.png").status_code == 200
        index = client.get("/")
        assert index.status_code == 200
        assert "phone-journal" in index.text
        assert client.get("/config.js").status_code == 200


def test_config_refuses_master_password(tmp_path, monkeypatch):
    from app.config import ConfigError, load_settings

    import pytest

    with pytest.raises(ConfigError, match="INVESTOR"):
        load_settings({"MT_PASSWORD": "super-secret-master"})
