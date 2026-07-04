from datetime import timedelta

from app.bridge import Bridge, CredentialsError, translate_setup_error
from app.candles import CandleFetcher
from app.events import EventStore

from .conftest import (
    T0,
    FakeAccount,
    FakeConnection,
    deal_in,
    deal_out,
    make_settings,
)


def make_bridge(tmp_path, settings=None, **fetcher_kwargs):
    from app.models import CandleCache, OpenPositionStore, make_engine

    settings = settings or make_settings(tmp_path)
    engine = make_engine(settings.db_path)
    bridge = Bridge(
        settings,
        EventStore(settings.events_path),
        OpenPositionStore(engine),
        CandleCache(engine),
    )
    account = FakeAccount()
    connection = FakeConnection()
    bridge._account = account
    bridge._connection = connection
    bridge._fetcher = CandleFetcher(
        account, connection, bridge.candle_cache, timeout_seconds=0.5, **fetcher_kwargs
    )
    return bridge, account


async def test_completed_trade_writes_event_and_charts(tmp_path):
    bridge, _ = make_bridge(tmp_path)
    await bridge.handle_deal(deal_in())
    await bridge.handle_deal(deal_out())

    records = bridge.event_store.read_all()
    assert len(records) == 1
    ev = records[0]
    assert ev["event_id"] == "trade-500-1002"
    assert ev["type"] == "trade_closed"
    assert ev["symbol"] == "XAUUSD"
    assert ev["direction"] == "buy"
    assert ev["entry_price"] == 2400.0
    assert ev["exit_price"] == 2410.0
    assert ev["profit"] == 100.0
    assert ev["stop_loss"] == 2390.0
    assert ev["take_profit"] == 2420.0
    assert ev["charts"]["m5"] == "charts/500-1002_XAUUSD_M5.png"
    assert ev["charts"]["m15"] == "charts/500-1002_XAUUSD_M15.png"
    for rel in ev["charts"].values():
        png = bridge.settings.data_dir / rel
        assert png.exists() and png.stat().st_size > 0


async def test_duplicate_deal_on_resync_writes_single_event(tmp_path):
    bridge, account = make_bridge(tmp_path)
    await bridge.handle_deal(deal_in())
    await bridge.handle_deal(deal_out())
    calls_after_first = account.calls

    # resync replays both deals
    await bridge.handle_deal(deal_in())
    await bridge.handle_deal(deal_out())

    assert len(bridge.event_store.read_all()) == 1
    assert bridge.health.trades_skipped_duplicates == 1
    assert account.calls == calls_after_first  # no re-fetch / re-render


async def test_candle_failure_still_writes_event(tmp_path):
    bridge, account = make_bridge(tmp_path, redeploy_timeout_seconds=0.5)
    account.fail_forever = True
    bridge._fetcher._timeout = 0.05

    await bridge.handle_deal(deal_in())
    await bridge.handle_deal(deal_out())

    records = bridge.event_store.read_all()
    assert len(records) == 1
    assert records[0]["charts"] == {"m5": None, "m15": None}
    assert records[0]["profit"] == 100.0


async def test_render_failure_still_writes_event(tmp_path, monkeypatch):
    bridge, _ = make_bridge(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("mplfinance exploded")

    monkeypatch.setattr("app.bridge.render_trade_chart", boom)
    await bridge.handle_deal(deal_in())
    await bridge.handle_deal(deal_out())

    records = bridge.event_store.read_all()
    assert len(records) == 1
    assert records[0]["charts"] == {"m5": None, "m15": None}


async def test_listener_survives_poison_deal(tmp_path):
    bridge, _ = make_bridge(tmp_path)
    # a deal missing everything must not raise out of handle_deal
    await bridge.handle_deal({"id": None})
    await bridge.handle_deal(deal_in())
    await bridge.handle_deal(deal_out())
    assert len(bridge.event_store.read_all()) == 1


async def test_backfill_disabled_skips_old_closes_but_tracks_old_opens(tmp_path):
    settings = make_settings(tmp_path, journal_backfill=False)
    bridge, _ = make_bridge(tmp_path, settings=settings)
    # both deals dated long before the bridge started
    old_in = deal_in(time=T0 - timedelta(days=30))
    old_out = deal_out(time=T0 - timedelta(days=29))
    await bridge.handle_deal(old_in)
    await bridge.handle_deal(old_out)
    assert bridge.event_store.read_all() == []

    # but an old open closed NOW is journaled with full entry data
    await bridge.handle_deal(deal_in(deal_id="7001", position_id="900", time=T0 - timedelta(days=5)))
    fresh_close = deal_out(deal_id="7002", position_id="900", time=bridge.started_at + timedelta(minutes=1))
    await bridge.handle_deal(fresh_close)
    records = bridge.event_store.read_all()
    assert len(records) == 1
    assert records[0]["position_id"] == "900"
    assert records[0]["entry_price"] == 2400.0


def test_error_translation_otp():
    err = translate_setup_error(RuntimeError("This account requires a one-time password"))
    assert isinstance(err, CredentialsError)
    assert "OTP" in str(err) or "one-time" in str(err)


def test_error_translation_investor_password():
    err = translate_setup_error(RuntimeError("E_AUTH: invalid credentials for login"))
    assert isinstance(err, CredentialsError)
    assert "investor" in str(err).lower()


def test_error_translation_region():
    err = translate_setup_error(ValueError("region singapore not available for your plan"))
    assert isinstance(err, CredentialsError)
    assert "METAAPI_REGION" in str(err)


def test_error_translation_passthrough():
    original = RuntimeError("some transient socket error")
    assert translate_setup_error(original) is original
