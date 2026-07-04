from datetime import datetime, timezone

from app.candles import CandleFetcher

from .conftest import FakeAccount, FakeConnection

ANCHOR = datetime(2026, 7, 3, 10, 0, tzinfo=timezone.utc)


async def test_fetch_success_and_prewarm(candle_cache):
    account = FakeAccount()
    connection = FakeConnection()
    fetcher = CandleFetcher(account, connection, candle_cache, timeout_seconds=0.5)

    candles = await fetcher.fetch("XAUUSD", "5m", anchor_time=ANCHOR, limit=80)
    assert candles is not None
    assert len(candles) == 80
    assert {"time", "open", "high", "low", "close", "volume"} <= set(candles[0])
    assert connection.subscribed == ["XAUUSD"]  # pre-warmed before fetching


async def test_cache_prevents_second_api_call(candle_cache):
    account = FakeAccount()
    fetcher = CandleFetcher(account, FakeConnection(), candle_cache, timeout_seconds=0.5)

    first = await fetcher.fetch("XAUUSD", "5m", anchor_time=ANCHOR)
    assert account.calls == 1
    second = await fetcher.fetch("XAUUSD", "5m", anchor_time=ANCHOR)
    assert account.calls == 1  # served from cache
    assert second == first


async def test_timeout_retry_then_redeploy_then_success(candle_cache):
    # Hangs on more attempts than `retries`, so only the redeploy unblocks it.
    account = FakeAccount(hang_first_n=5)
    fetcher = CandleFetcher(
        account, FakeConnection(), candle_cache, timeout_seconds=0.05, retries=2
    )
    candles = await fetcher.fetch("XAUUSD", "5m", anchor_time=ANCHOR)
    assert candles is not None
    assert account.redeploys == 1
    assert account.calls == 3  # 2 timed-out retries + 1 post-redeploy success


async def test_gives_up_gracefully_after_redeploy_fails(candle_cache):
    account = FakeAccount(fail_forever=True)
    fetcher = CandleFetcher(
        account, FakeConnection(), candle_cache, timeout_seconds=0.05, retries=2,
        redeploy_timeout_seconds=0.5,
    )
    candles = await fetcher.fetch("XAUUSD", "5m", anchor_time=ANCHOR)
    assert candles is None  # no exception: caller journals without a chart
    assert account.redeploys == 1


async def test_prewarm_failure_is_not_fatal(candle_cache):
    class BrokenConnection(FakeConnection):
        async def subscribe_to_market_data(self, symbol, *a, **k):
            raise RuntimeError("symbol not found")

    account = FakeAccount()
    fetcher = CandleFetcher(account, BrokenConnection(), candle_cache, timeout_seconds=0.5)
    candles = await fetcher.fetch("XAUUSD", "5m", anchor_time=ANCHOR)
    assert candles is not None
