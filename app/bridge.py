"""MetaApi bridge: connector, streaming deal listener, and trade pipeline.

Flow: connect (investor password) → streaming synchronization → every deal
lands on an asyncio queue → worker correlates IN/OUT → on a completed trade:
fetch M5+M15 candles (resilient) → render PNGs → append events.jsonl.

One bad trade never kills the listener: each stage is guarded and the event
is written even when the chart pipeline fails.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from metaapi_cloud_sdk import MetaApi, SynchronizationListener

from .candles import TIMEFRAME_MINUTES, CandleFetcher
from .config import Settings
from .correlator import CompletedTrade, DealCorrelator
from .events import EventStore
from .models import CandleCache, OpenPositionStore
from .renderer import chart_filename, render_trade_chart

logger = logging.getLogger("journal.bridge")

TIMEFRAMES = (("m5", "5m"), ("m15", "15m"))


class BridgeError(RuntimeError):
    pass


class CredentialsError(BridgeError):
    """Fatal setup problem (bad/missing investor password, OTP account,
    unavailable region). Retrying won't help — surface it and stop."""


def translate_setup_error(err: Exception) -> Exception:
    """Map raw MetaApi errors on the known sharp edges to actionable ones."""
    text = str(err).lower()
    if "one-time password" in text or "otp" in text:
        return CredentialsError(
            "MetaApi cannot connect to accounts that require a one-time "
            "password (OTP). Disable OTP for this MT5 account or use a "
            "different account. Original error: " + str(err)
        )
    if "investor" in text and ("password" in text or "read-only" in text):
        return CredentialsError(
            "The investor password was rejected. Note that some brokers' "
            "DEMO accounts have no investor password at all — check in the "
            "MT5 app under Manage Accounts → Change Password. Original "
            "error: " + str(err)
        )
    if "e_auth" in text or "authorization" in text or "invalid credentials" in text:
        return CredentialsError(
            "MT5 rejected the credentials. Verify MT_LOGIN, MT_SERVER and "
            "MT_INVESTOR_PASSWORD (investor = read-only password; demo "
            "accounts at some brokers do not have one). Original error: "
            + str(err)
        )
    if "region" in text and ("not found" in text or "invalid" in text or "not available" in text):
        return CredentialsError(
            "The configured METAAPI_REGION is not available for your MetaApi "
            "account. Check the regions list in the MetaApi web app and set "
            "METAAPI_REGION accordingly (e.g. singapore, london, new-york). "
            "Original error: " + str(err)
        )
    return err


@dataclass
class HealthState:
    status: str = "starting"
    connected: bool = False
    synchronized: bool = False
    account_id: str | None = None
    region: str | None = None
    last_deal_at: str | None = None
    last_event_at: str | None = None
    events_written: int = 0
    trades_skipped_duplicates: int = 0
    last_error: str | None = None
    disconnected_since: datetime | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "connected": self.connected,
            "synchronized": self.synchronized,
            "account_id": self.account_id,
            "region": self.region,
            "last_deal_at": self.last_deal_at,
            "last_event_at": self.last_event_at,
            "events_written": self.events_written,
            "trades_skipped_duplicates": self.trades_skipped_duplicates,
            "last_error": self.last_error,
        }


class JournalListener(SynchronizationListener):
    """Pushes deals onto the bridge queue; tracks connection health."""

    def __init__(self, queue: asyncio.Queue, health: HealthState):
        super().__init__()
        self._queue = queue
        self._health = health

    async def on_connected(self, instance_index: str, replicas: int):
        self._health.connected = True
        self._health.disconnected_since = None
        logger.info("event=connected instance=%s replicas=%s", instance_index, replicas)

    async def on_disconnected(self, instance_index: str):
        self._health.connected = False
        self._health.synchronized = False
        self._health.disconnected_since = datetime.now(timezone.utc)
        logger.warning("event=disconnected instance=%s (SDK will auto-reconnect)", instance_index)

    async def on_synchronization_started(self, instance_index: str, **kwargs):
        logger.info("event=synchronization_started instance=%s", instance_index)

    async def on_deals_synchronized(self, instance_index: str, synchronization_id: str):
        self._health.synchronized = True
        self._health.status = "synchronized"
        logger.info("event=deals_synchronized instance=%s sync_id=%s", instance_index, synchronization_id)

    async def on_deal_added(self, instance_index: str, deal: dict):
        logger.info(
            "event=deal_received deal=%s entry=%s symbol=%s position=%s",
            deal.get("id"), deal.get("entryType"), deal.get("symbol"), deal.get("positionId"),
        )
        self._queue.put_nowait(deal)


class Bridge:
    def __init__(
        self,
        settings: Settings,
        event_store: EventStore,
        position_store: OpenPositionStore,
        candle_cache: CandleCache,
    ):
        self.settings = settings
        self.event_store = event_store
        self.correlator = DealCorrelator(position_store)
        self.candle_cache = candle_cache
        self.health = HealthState()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.listener = JournalListener(self.queue, self.health)
        self.started_at = datetime.now(timezone.utc)
        self._api: MetaApi | None = None
        self._account = None
        self._connection = None
        self._fetcher: CandleFetcher | None = None
        self._stop = asyncio.Event()

    # ── connector ────────────────────────────────────────────────────────

    async def _ensure_account(self, api: MetaApi):
        account_api = api.metatrader_account_api
        if self.settings.metaapi_account_id:
            return await account_api.get_account(self.settings.metaapi_account_id)

        accounts = await account_api.get_accounts_with_infinite_scroll_pagination()
        for account in accounts:
            if str(account.login) == str(self.settings.mt_login) and account.server == self.settings.mt_server:
                logger.info("event=account_reused account_id=%s region=%s", account.id, account.region)
                return account

        logger.info(
            "event=account_provisioning login=%s server=%s region=%s",
            self.settings.mt_login, self.settings.mt_server, self.settings.metaapi_region,
        )
        try:
            return await account_api.create_account(
                {
                    "name": f"phone-journal {self.settings.mt_login}",
                    "type": "cloud-g2",
                    "login": str(self.settings.mt_login),
                    # Investor (read-only) password — this account can never trade.
                    "password": self.settings.mt_investor_password,
                    "server": self.settings.mt_server,
                    "platform": "mt5",
                    "region": self.settings.metaapi_region,
                    "magic": 0,
                    # 'regular' keeps this on the cheap single-replica tier.
                    "reliability": "regular",
                    "tags": ["phone-journal"],
                }
            )
        except Exception as err:
            raise translate_setup_error(err) from err

    async def connect(self) -> None:
        self.health.status = "connecting"
        self._api = MetaApi(self.settings.metaapi_token)
        try:
            self._account = await self._ensure_account(self._api)
            self.health.account_id = self._account.id
            self.health.region = getattr(self._account, "region", None)

            if self._account.state not in ("DEPLOYING", "DEPLOYED"):
                logger.info("event=account_deploying account_id=%s", self._account.id)
                await self._account.deploy()
            logger.info("event=waiting_broker_connection account_id=%s", self._account.id)
            await self._account.wait_connected()

            self._connection = self._account.get_streaming_connection()
            self._connection.add_synchronization_listener(self.listener)
            await self._connection.connect()
            logger.info("event=waiting_synchronization account_id=%s", self._account.id)
            await self._connection.wait_synchronized({"timeoutInSeconds": 600})
            self.health.connected = True
            self.health.synchronized = True
            self.health.status = "synchronized"
            logger.info("event=synchronized account_id=%s", self._account.id)
        except CredentialsError:
            raise
        except Exception as err:
            raise translate_setup_error(err) from err

        self._fetcher = CandleFetcher(
            self._account,
            self._connection,
            self.candle_cache,
            timeout_seconds=self.settings.candle_timeout_seconds,
            retries=self.settings.candle_retries,
        )
        for symbol in self.settings.watch_symbols:
            await self._fetcher.prewarm(symbol)

    # ── pipeline ─────────────────────────────────────────────────────────

    async def handle_deal(self, deal: dict[str, Any]) -> None:
        """Correlate one deal; on a completed round trip run the full
        chart+event pipeline. Never raises — one bad trade must not kill
        the listener."""
        try:
            self.health.last_deal_at = datetime.now(timezone.utc).isoformat()
            if not self._should_process(deal):
                return
            trade = self.correlator.process_deal(deal)
            if trade is not None:
                await self.handle_trade(trade)
        except Exception:  # noqa: BLE001
            logger.exception("event=deal_processing_failed deal=%s", deal.get("id"))

    def _should_process(self, deal: dict[str, Any]) -> bool:
        if self.settings.journal_backfill:
            return True
        deal_time = deal.get("time")
        if isinstance(deal_time, str):
            try:
                deal_time = datetime.fromisoformat(deal_time.replace("Z", "+00:00"))
            except ValueError:
                return True
        if isinstance(deal_time, datetime):
            if deal_time.tzinfo is None:
                deal_time = deal_time.replace(tzinfo=timezone.utc)
            # Old OUT deals replayed by synchronization are skipped, but old
            # IN deals must still be recorded so later closes correlate.
            if deal_time < self.started_at and deal.get("entryType") != "DEAL_ENTRY_IN":
                logger.info("event=deal_skipped_backfill deal=%s", deal.get("id"))
                return False
        return True

    async def handle_trade(self, trade: CompletedTrade) -> None:
        if self.event_store.has_event(trade.event_id):
            self.health.trades_skipped_duplicates += 1
            logger.info("event=trade_duplicate_skipped event_id=%s", trade.event_id)
            return

        charts: dict[str, str | None] = {}
        for label, timeframe in TIMEFRAMES:
            charts[label] = await self._chart_for(trade, label, timeframe)

        record = self.build_event(trade, charts)
        if self.event_store.append(record):
            self.health.events_written += 1
            self.health.last_event_at = record["recorded_at"]

    async def _chart_for(self, trade: CompletedTrade, label: str, timeframe: str) -> str | None:
        """Fetch + render one timeframe. Any failure degrades to a null chart
        path; the event is still written."""
        if self._fetcher is None or not trade.symbol:
            return None
        try:
            anchor = self._anchor_time(trade, timeframe)
            candles = await self._fetcher.fetch(
                trade.symbol, timeframe, anchor_time=anchor, limit=self.settings.candle_limit
            )
            if not candles:
                return None
            filename = chart_filename(trade.position_id, trade.deal_out_id, trade.symbol, label)
            out_path = self.settings.charts_dir / filename
            render_trade_chart(
                candles,
                symbol=trade.symbol,
                direction=trade.direction,
                volume=trade.volume,
                entry_time=trade.entry_time,
                entry_price=trade.entry_price,
                exit_time=trade.exit_time,
                exit_price=trade.exit_price,
                stop_loss=trade.stop_loss,
                take_profit=trade.take_profit,
                profit=trade.profit,
                timeframe_label=label.upper(),
                out_path=out_path,
            )
            return f"charts/{filename}"
        except Exception:  # noqa: BLE001
            logger.exception(
                "event=chart_failed position=%s timeframe=%s — continuing without chart",
                trade.position_id, timeframe,
            )
            return None

    @staticmethod
    def _anchor_time(trade: CompletedTrade, timeframe: str) -> datetime | None:
        """Anchor the (backwards-loading) candle request a few bars past the
        exit so the window frames the trade."""
        exit_dt = trade.exit_time
        if isinstance(exit_dt, str):
            try:
                exit_dt = datetime.fromisoformat(exit_dt.replace("Z", "+00:00"))
            except ValueError:
                return None
        if not isinstance(exit_dt, datetime):
            return None
        if exit_dt.tzinfo is None:
            exit_dt = exit_dt.replace(tzinfo=timezone.utc)
        minutes = TIMEFRAME_MINUTES.get(timeframe, 5)
        return min(
            datetime.now(timezone.utc), exit_dt + timedelta(minutes=minutes * 5)
        )

    def build_event(self, trade: CompletedTrade, charts: dict[str, str | None]) -> dict[str, Any]:
        def iso(value):
            if isinstance(value, datetime):
                return value.astimezone(timezone.utc).isoformat()
            return value

        return {
            "event_id": trade.event_id,
            "type": "trade_closed",
            "position_id": trade.position_id,
            "deal_in_id": trade.deal_in_id,
            "deal_out_id": trade.deal_out_id,
            "symbol": trade.symbol,
            "direction": trade.direction,
            "volume": trade.volume,
            "entry_time": iso(trade.entry_time),
            "entry_price": trade.entry_price,
            "exit_time": iso(trade.exit_time),
            "exit_price": trade.exit_price,
            "stop_loss": trade.stop_loss,
            "take_profit": trade.take_profit,
            "profit": trade.profit,
            "commission": trade.commission,
            "swap": trade.swap,
            "charts": charts,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }

    # ── supervision ──────────────────────────────────────────────────────

    async def worker(self) -> None:
        while not self._stop.is_set():
            deal = await self.queue.get()
            await self.handle_deal(deal)

    async def watchdog(self, interval: float = 60.0, max_disconnected: float = 300.0) -> None:
        """The SDK auto-reconnects the socket; this guards against a silently
        dead connection by forcing a full reconnect cycle if we've been
        disconnected too long."""
        while not self._stop.is_set():
            await asyncio.sleep(interval)
            since = self.health.disconnected_since
            if since is None:
                continue
            down_for = (datetime.now(timezone.utc) - since).total_seconds()
            if down_for < max_disconnected:
                continue
            logger.warning("event=forcing_reconnect disconnected_seconds=%.0f", down_for)
            try:
                await self.close_connection()
                await self.connect()
            except CredentialsError as err:
                self.health.status = "credentials_error"
                self.health.last_error = str(err)
                logger.error("event=fatal_credentials_error error=%s", err)
                return
            except Exception as err:  # noqa: BLE001
                self.health.last_error = str(err)
                logger.exception("event=reconnect_failed")

    async def close_connection(self) -> None:
        if self._connection is not None:
            try:
                await self._connection.close()
            except Exception:  # noqa: BLE001
                logger.exception("event=connection_close_failed")
            self._connection = None
        self.health.connected = False
        self.health.synchronized = False

    async def run(self) -> None:
        """Supervisor: connect with retry/backoff, then run worker+watchdog."""
        backoff = 5.0
        while not self._stop.is_set():
            try:
                await self.connect()
                backoff = 5.0
                await asyncio.gather(self.worker(), self.watchdog())
                return
            except CredentialsError as err:
                self.health.status = "credentials_error"
                self.health.last_error = str(err)
                logger.error("event=fatal_credentials_error error=%s", err)
                return
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                self.health.status = "reconnecting"
                self.health.last_error = str(err)
                logger.exception("event=bridge_error retry_in=%.0fs", backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 300.0)

    async def stop(self) -> None:
        self._stop.set()
        await self.close_connection()
