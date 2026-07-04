"""Crash-safe, idempotent append-only event log (events.jsonl).

Each completed trade is one JSON object per line. Appends happen as a single
write(2) on an O_APPEND descriptor followed by fsync, so a crash can at worst
leave one torn trailing line — which `repair()` truncates on startup and
`read_all()` skips defensively. Idempotency is keyed on `event_id`.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger("journal.events")


class EventStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._ids: set[str] = set()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.repair()
        self._load_index()

    def repair(self) -> None:
        """Truncate a torn trailing line left by a crash mid-append."""
        if not self.path.exists():
            return
        data = self.path.read_bytes()
        if not data or data.endswith(b"\n"):
            return
        cut = data.rfind(b"\n") + 1  # 0 if no newline at all
        logger.warning(
            "event=events_repair truncated_bytes=%d path=%s", len(data) - cut, self.path
        )
        with open(self.path, "r+b") as fh:
            fh.truncate(cut)

    def _load_index(self) -> None:
        for record in self.read_all():
            event_id = record.get("event_id")
            if event_id:
                self._ids.add(event_id)

    def read_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        records: list[dict[str, Any]] = []
        with open(self.path, "r", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    logger.warning("event=events_skip_malformed line=%d", lineno)
        return records

    def has_event(self, event_id: str) -> bool:
        return event_id in self._ids

    def append(self, record: dict[str, Any]) -> bool:
        """Append one event. Returns False (no write) if event_id already present."""
        event_id = record["event_id"]
        with self._lock:
            if event_id in self._ids:
                logger.info("event=events_duplicate_skipped event_id=%s", event_id)
                return False
            payload = (json.dumps(record, separators=(",", ":"), default=str) + "\n").encode()
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                os.write(fd, payload)
                os.fsync(fd)
            finally:
                os.close(fd)
            self._ids.add(event_id)
        logger.info("event=event_written event_id=%s", event_id)
        return True

    def count(self) -> int:
        return len(self._ids)
