"""Deal correlation: match DEAL_ENTRY_OUT closes back to their DEAL_ENTRY_IN.

MetaApi delivers deals as dicts with camelCase keys (verified against
metaapi-cloud-sdk 29.1.1 models: MetatraderDeal is a TypedDict). A round trip
is: DEAL_ENTRY_IN opens position N, DEAL_ENTRY_OUT (or OUT_BY / the closing
half of INOUT) closes it; both carry positionId.

Handled shapes:
  - full close            → one CompletedTrade
  - partial closes        → one CompletedTrade per closing deal, remaining
                            volume stays open
  - INOUT (reversal)      → CompletedTrade for the old position + a new open
                            position in the opposite direction
  - orphan OUT (no IN seen, e.g. position opened before the service existed
    and backfill window didn't include the IN) → CompletedTrade with entry
    fields None; the journal still records the close.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .models import OpenPositionStore

logger = logging.getLogger("journal.correlator")

TRADE_DEAL_TYPES = {"DEAL_TYPE_BUY": "buy", "DEAL_TYPE_SELL": "sell"}
_VOLUME_EPS = 1e-9


@dataclass
class CompletedTrade:
    position_id: str
    symbol: str
    direction: str | None  # 'buy' | 'sell' (of the position, not the closing deal)
    volume: float | None  # closed volume
    entry_time: datetime | str | None
    entry_price: float | None
    exit_time: datetime | str | None
    exit_price: float | None
    profit: float | None
    commission: float | None
    swap: float | None
    stop_loss: float | None
    take_profit: float | None
    deal_in_id: str | None
    deal_out_id: str

    @property
    def event_id(self) -> str:
        # Keyed on the closing deal so partial closes are distinct events and
        # the same deal replayed on resync maps to the same id (idempotency).
        return f"trade-{self.position_id}-{self.deal_out_id}"


def _invert(direction: str) -> str:
    return "sell" if direction == "buy" else "buy"


def _iso(value) -> str | None:
    """Times are persisted as ISO strings (open positions survive restarts
    via SQLite, which round-trips JSON, not datetimes)."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return value


class DealCorrelator:
    def __init__(self, store: OpenPositionStore):
        self._store = store

    def process_deal(self, deal: dict[str, Any]) -> CompletedTrade | None:
        deal_type = deal.get("type")
        if deal_type not in TRADE_DEAL_TYPES:
            return None
        position_id = deal.get("positionId")
        if not position_id:
            return None
        entry_type = deal.get("entryType")

        if entry_type == "DEAL_ENTRY_IN":
            self._open(deal)
            return None
        if entry_type in ("DEAL_ENTRY_OUT", "DEAL_ENTRY_OUT_BY"):
            return self._close(deal)
        if entry_type == "DEAL_ENTRY_INOUT":
            trade = self._close(deal, reversal=True)
            return trade
        return None

    def _open(self, deal: dict[str, Any]) -> None:
        position_id = str(deal["positionId"])
        existing = self._store.get(position_id)
        if existing and existing.get("deal_in_id") == str(deal.get("id")):
            return  # same IN replayed on resync
        state = {
            "position_id": position_id,
            "deal_in_id": str(deal.get("id")),
            "symbol": deal.get("symbol"),
            "direction": TRADE_DEAL_TYPES[deal["type"]],
            "volume": deal.get("volume"),
            "entry_time": _iso(deal.get("time")),
            "entry_price": deal.get("price"),
            "stop_loss": deal.get("stopLoss"),
            "take_profit": deal.get("takeProfit"),
        }
        self._store.put(position_id, state)
        logger.info(
            "event=position_opened position=%s symbol=%s direction=%s volume=%s",
            position_id, state["symbol"], state["direction"], state["volume"],
        )

    def _close(self, deal: dict[str, Any], reversal: bool = False) -> CompletedTrade:
        position_id = str(deal["positionId"])
        stored = self._store.get(position_id)
        closing_volume = deal.get("volume")

        if stored is None:
            logger.warning("event=orphan_close position=%s deal=%s", position_id, deal.get("id"))
            trade = CompletedTrade(
                position_id=position_id,
                symbol=deal.get("symbol"),
                direction=_invert(TRADE_DEAL_TYPES[deal["type"]]),
                volume=closing_volume,
                entry_time=None,
                entry_price=None,
                exit_time=deal.get("time"),
                exit_price=deal.get("price"),
                profit=deal.get("profit"),
                commission=deal.get("commission"),
                swap=deal.get("swap"),
                stop_loss=deal.get("stopLoss"),
                take_profit=deal.get("takeProfit"),
                deal_in_id=None,
                deal_out_id=str(deal.get("id")),
            )
        else:
            open_volume = stored.get("volume") or 0.0
            closed = closing_volume if closing_volume is not None else open_volume
            if reversal:
                closed = min(closed, open_volume)
            trade = CompletedTrade(
                position_id=position_id,
                symbol=deal.get("symbol") or stored.get("symbol"),
                direction=stored.get("direction"),
                volume=closed,
                entry_time=stored.get("entry_time"),
                entry_price=stored.get("entry_price"),
                exit_time=deal.get("time"),
                exit_price=deal.get("price"),
                profit=deal.get("profit"),
                commission=deal.get("commission"),
                swap=deal.get("swap"),
                stop_loss=deal.get("stopLoss") if deal.get("stopLoss") is not None else stored.get("stop_loss"),
                take_profit=deal.get("takeProfit") if deal.get("takeProfit") is not None else stored.get("take_profit"),
                deal_in_id=stored.get("deal_in_id"),
                deal_out_id=str(deal.get("id")),
            )
            remaining = round(open_volume - (closed or 0.0), 8)
            if not reversal and remaining > _VOLUME_EPS:
                stored["volume"] = remaining
                self._store.put(position_id, stored)
                logger.info(
                    "event=partial_close position=%s closed=%s remaining=%s",
                    position_id, closed, remaining,
                )
            else:
                self._store.remove(position_id)

        if reversal:
            # The INOUT deal closes the old position and opens the reverse one
            # with whatever volume exceeded the old position's size.
            open_volume = (stored or {}).get("volume") or 0.0
            new_volume = (closing_volume or 0.0) - open_volume
            if new_volume > _VOLUME_EPS:
                self._store.put(
                    position_id,
                    {
                        "position_id": position_id,
                        "deal_in_id": str(deal.get("id")),
                        "symbol": deal.get("symbol"),
                        "direction": TRADE_DEAL_TYPES[deal["type"]],
                        "volume": round(new_volume, 8),
                        "entry_time": _iso(deal.get("time")),
                        "entry_price": deal.get("price"),
                        "stop_loss": deal.get("stopLoss"),
                        "take_profit": deal.get("takeProfit"),
                    },
                )
                logger.info(
                    "event=position_reversed position=%s new_volume=%s", position_id, new_volume
                )

        logger.info(
            "event=trade_completed position=%s symbol=%s direction=%s profit=%s",
            trade.position_id, trade.symbol, trade.direction, trade.profit,
        )
        return trade
