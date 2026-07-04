"""SQLite persistence (SQLAlchemy): open-position state and candle cache.

Open positions must survive a restart so a DEAL_ENTRY_OUT arriving after a
reconnect can still be correlated with its DEAL_ENTRY_IN. The candle cache
keeps re-renders from re-hitting the MetaApi historical data endpoint.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


class Base(DeclarativeBase):
    pass


class OpenPositionRow(Base):
    __tablename__ = "open_positions"

    position_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(String(40))


class CandleCacheRow(Base):
    __tablename__ = "candle_cache"

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(40))


def make_engine(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", future=True)
    Base.metadata.create_all(engine)
    return engine


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class OpenPositionStore:
    def __init__(self, engine):
        self._engine = engine

    def get(self, position_id: str) -> dict[str, Any] | None:
        with Session(self._engine) as session:
            row = session.get(OpenPositionRow, str(position_id))
            return json.loads(row.payload) if row else None

    def put(self, position_id: str, state: dict[str, Any]) -> None:
        with Session(self._engine) as session:
            row = session.get(OpenPositionRow, str(position_id))
            payload = json.dumps(state, default=str)
            if row:
                row.payload = payload
                row.updated_at = _now_iso()
            else:
                session.add(
                    OpenPositionRow(
                        position_id=str(position_id), payload=payload, updated_at=_now_iso()
                    )
                )
            session.commit()

    def remove(self, position_id: str) -> None:
        with Session(self._engine) as session:
            row = session.get(OpenPositionRow, str(position_id))
            if row:
                session.delete(row)
                session.commit()


class CandleCache:
    def __init__(self, engine):
        self._engine = engine

    def get(self, key: str) -> list[dict[str, Any]] | None:
        with Session(self._engine) as session:
            row = session.get(CandleCacheRow, key)
            return json.loads(row.payload) if row else None

    def put(self, key: str, candles: list[dict[str, Any]]) -> None:
        with Session(self._engine) as session:
            row = session.get(CandleCacheRow, key)
            payload = json.dumps(candles, default=str)
            if row:
                row.payload = payload
            else:
                session.add(CandleCacheRow(key=key, payload=payload, created_at=_now_iso()))
            session.commit()
