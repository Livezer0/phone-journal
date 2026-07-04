"""Candle fetching with the resilience the MetaApi historical endpoint needs.

Known failure modes handled here (see MetaApi docs on readHistoricalCandles):
  - the request can take minutes when the MT terminal has to backfill data,
    so every call is bounded by an explicit asyncio timeout;
  - a symbol with missing market data can hang the MT5 terminal — after
    repeated timeouts we redeploy the account (restarts the terminal), wait
    for it to come back, and try once more;
  - if that still fails we return None so the caller can journal the trade
    without a chart instead of crashing the listener.

Symbols are pre-warmed via subscribe_to_market_data before the first request
so the terminal already holds the data, and results are cached in SQLite so
re-renders never re-hit the API.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from .models import CandleCache

logger = logging.getLogger("journal.candles")

TIMEFRAME_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}


def _normalize(candles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for c in candles:
        t = c.get("time")
        if isinstance(t, datetime):
            t = t.astimezone(timezone.utc).isoformat()
        out.append(
            {
                "time": t,
                "open": c.get("open"),
                "high": c.get("high"),
                "low": c.get("low"),
                "close": c.get("close"),
                "volume": c.get("tickVolume") or c.get("volume") or 0,
            }
        )
    return out


class CandleFetcher:
    def __init__(
        self,
        account,
        connection=None,
        cache: CandleCache | None = None,
        timeout_seconds: float = 90.0,
        retries: int = 2,
        redeploy_timeout_seconds: float = 420.0,
        prewarm_timeout_seconds: float = 30.0,
    ):
        self._account = account
        self._connection = connection
        self._cache = cache
        self._timeout = timeout_seconds
        self._retries = max(1, retries)
        self._redeploy_timeout = redeploy_timeout_seconds
        self._prewarm_timeout = prewarm_timeout_seconds
        self._prewarmed: set[str] = set()

    @staticmethod
    def _cache_key(symbol: str, timeframe: str, anchor: datetime | None, limit: int) -> str:
        anchor_part = anchor.astimezone(timezone.utc).isoformat() if anchor else "latest"
        return f"{symbol}|{timeframe}|{limit}|{anchor_part}"

    async def prewarm(self, symbol: str) -> None:
        """Subscribe to the symbol so market data is resident before we ask
        for candles. Failure is non-fatal — we still attempt the fetch."""
        if self._connection is None or symbol in self._prewarmed:
            return
        try:
            await asyncio.wait_for(
                self._connection.subscribe_to_market_data(symbol),
                self._prewarm_timeout,
            )
            self._prewarmed.add(symbol)
            logger.info("event=symbol_prewarmed symbol=%s", symbol)
        except Exception as err:  # noqa: BLE001 - never let prewarm kill a fetch
            logger.warning("event=prewarm_failed symbol=%s error=%s", symbol, err)

    async def fetch(
        self,
        symbol: str,
        timeframe: str,
        anchor_time: datetime | None = None,
        limit: int = 80,
    ) -> list[dict[str, Any]] | None:
        """Fetch a bounded window of candles ending near anchor_time.

        Returns normalized candle dicts (time as UTC ISO string), or None if
        every attempt including the post-redeploy one failed.
        """
        key = self._cache_key(symbol, timeframe, anchor_time, limit)
        if self._cache is not None:
            cached = self._cache.get(key)
            if cached is not None:
                logger.info("event=candles_cache_hit symbol=%s timeframe=%s", symbol, timeframe)
                return cached

        await self.prewarm(symbol)

        for attempt in range(1, self._retries + 1):
            candles = await self._attempt(symbol, timeframe, anchor_time, limit, attempt)
            if candles is not None:
                return self._store(key, candles, symbol, timeframe)
            if attempt < self._retries:
                await asyncio.sleep(min(2 ** attempt, 15))

        # Repeated timeouts: assume the terminal is wedged on missing market
        # data and redeploy the account (restarts the cloud MT terminal).
        logger.warning("event=candles_redeploying symbol=%s timeframe=%s", symbol, timeframe)
        try:
            await self._account.redeploy()
            await asyncio.wait_for(self._wait_account_ready(), self._redeploy_timeout)
        except Exception as err:  # noqa: BLE001
            logger.error("event=redeploy_failed symbol=%s error=%s", symbol, err)
            return None

        candles = await self._attempt(symbol, timeframe, anchor_time, limit, attempt=0)
        if candles is not None:
            return self._store(key, candles, symbol, timeframe)
        logger.error(
            "event=candles_gave_up symbol=%s timeframe=%s — journaling without chart",
            symbol, timeframe,
        )
        return None

    async def _attempt(self, symbol, timeframe, anchor_time, limit, attempt):
        try:
            candles = await asyncio.wait_for(
                self._account.get_historical_candles(
                    symbol, timeframe, start_time=anchor_time, limit=limit
                ),
                self._timeout,
            )
            logger.info(
                "event=candles_fetched symbol=%s timeframe=%s count=%d",
                symbol, timeframe, len(candles),
            )
            return candles
        except asyncio.TimeoutError:
            logger.warning(
                "event=candles_timeout symbol=%s timeframe=%s attempt=%d timeout=%.0fs",
                symbol, timeframe, attempt, self._timeout,
            )
            return None
        except Exception as err:  # noqa: BLE001 - API errors are retried the same way
            logger.warning(
                "event=candles_error symbol=%s timeframe=%s attempt=%d error=%s",
                symbol, timeframe, attempt, err,
            )
            return None

    async def _wait_account_ready(self):
        await self._account.wait_deployed()
        await self._account.wait_connected()
        if self._connection is not None:
            await self._connection.wait_synchronized({"timeoutInSeconds": 300})

    def _store(self, key, candles, symbol, timeframe):
        normalized = _normalize(candles)
        if self._cache is not None:
            self._cache.put(key, normalized)
        return normalized
