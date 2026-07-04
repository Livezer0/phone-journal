from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.config import Settings
from app.events import EventStore
from app.models import CandleCache, OpenPositionStore, make_engine

T0 = datetime(2026, 7, 3, 8, 0, tzinfo=timezone.utc)


def make_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        metaapi_token=None,
        mt_login="12345678",
        mt_investor_password="inv-pass",
        mt_server="Broker-MT5",
        metaapi_region="singapore",
        metaapi_account_id=None,
        watch_symbols=(),
        journal_backfill=True,
        candle_limit=80,
        candle_timeout_seconds=0.2,
        candle_retries=2,
        data_dir=tmp_path / "data",
        log_level="INFO",
    )
    defaults.update(overrides)
    settings = Settings(**defaults)
    settings.ensure_dirs()
    return settings


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def engine(settings):
    return make_engine(settings.db_path)


@pytest.fixture
def position_store(engine):
    return OpenPositionStore(engine)


@pytest.fixture
def candle_cache(engine):
    return CandleCache(engine)


@pytest.fixture
def event_store(settings):
    return EventStore(settings.events_path)


def deal_in(
    deal_id="1001",
    position_id="500",
    symbol="XAUUSD",
    deal_type="DEAL_TYPE_BUY",
    volume=0.10,
    price=2400.0,
    time=T0,
    stop_loss=2390.0,
    take_profit=2420.0,
):
    return {
        "id": deal_id,
        "type": deal_type,
        "entryType": "DEAL_ENTRY_IN",
        "symbol": symbol,
        "positionId": position_id,
        "volume": volume,
        "price": price,
        "time": time,
        "profit": 0.0,
        "stopLoss": stop_loss,
        "takeProfit": take_profit,
        "platform": "mt5",
    }


def deal_out(
    deal_id="1002",
    position_id="500",
    symbol="XAUUSD",
    deal_type="DEAL_TYPE_SELL",
    volume=0.10,
    price=2410.0,
    time=T0 + timedelta(hours=2),
    profit=100.0,
    entry_type="DEAL_ENTRY_OUT",
):
    return {
        "id": deal_id,
        "type": deal_type,
        "entryType": entry_type,
        "symbol": symbol,
        "positionId": position_id,
        "volume": volume,
        "price": price,
        "time": time,
        "profit": profit,
        "commission": -0.7,
        "swap": 0.0,
        "platform": "mt5",
    }


def make_candles(n=80, start=None, minutes=5, base=2400.0, symbol="XAUUSD"):
    start = start or (T0 - timedelta(minutes=minutes * 30))
    out = []
    price = base
    for i in range(n):
        o = price
        c = o + (1.5 if i % 3 else -2.0)
        out.append(
            {
                "symbol": symbol,
                "timeframe": f"{minutes}m",
                "time": start + timedelta(minutes=minutes * i),
                "open": o,
                "high": max(o, c) + 1.0,
                "low": min(o, c) - 1.0,
                "close": c,
                "tickVolume": 100 + i,
            }
        )
        price = c
    return out


class FakeAccount:
    """Mock of MetatraderAccount for the candle-fetch paths."""

    def __init__(self, candles=None, hang_first_n=0, fail_forever=False):
        self.candles = candles if candles is not None else make_candles()
        self.hang_first_n = hang_first_n
        self.fail_forever = fail_forever
        self.calls = 0
        self.redeploys = 0
        self.id = "acct-1"
        self.state = "DEPLOYED"

    async def get_historical_candles(self, symbol, timeframe, start_time=None, limit=None):
        self.calls += 1
        if self.fail_forever or self.calls <= self.hang_first_n:
            await asyncio.sleep(30)  # exceeds test timeout → TimeoutError path
        return self.candles

    async def redeploy(self):
        self.redeploys += 1
        if not self.fail_forever:
            self.hang_first_n = 0  # terminal restarted, data available now

    async def wait_deployed(self):
        return None

    async def wait_connected(self):
        return None


class FakeConnection:
    def __init__(self):
        self.subscribed = []
        self.synchronized = True
        self.closed = False

    async def subscribe_to_market_data(self, symbol, *args, **kwargs):
        self.subscribed.append(symbol)

    async def wait_synchronized(self, opts=None):
        return None

    async def close(self):
        self.closed = True
