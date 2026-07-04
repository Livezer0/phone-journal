"""Environment-driven configuration.

Secrets come from environment variables (Codespaces secrets / .env) only.
The loader hard-refuses master-password style variables: this bridge is
read-only by design and must run on the investor password.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# If any of these are present we assume someone wired in a trading-capable
# password and refuse to start. Investor password only.
FORBIDDEN_PASSWORD_VARS = ("MT_PASSWORD", "MT_MASTER_PASSWORD", "MASTER_PASSWORD")


class ConfigError(RuntimeError):
    pass


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    metaapi_token: str | None
    mt_login: str | None
    mt_investor_password: str | None
    mt_server: str | None
    metaapi_region: str
    metaapi_account_id: str | None
    watch_symbols: tuple[str, ...]
    journal_backfill: bool
    candle_limit: int
    candle_timeout_seconds: float
    candle_retries: int
    data_dir: Path
    log_level: str

    @property
    def events_path(self) -> Path:
        return self.data_dir / "events.jsonl"

    @property
    def charts_dir(self) -> Path:
        return self.data_dir / "charts"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "journal.sqlite3"

    @property
    def bridge_enabled(self) -> bool:
        """The bridge runs only when MetaApi credentials are configured."""
        if not self.metaapi_token:
            return False
        if self.metaapi_account_id:
            return True
        return bool(self.mt_login and self.mt_investor_password and self.mt_server)

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.charts_dir.mkdir(parents=True, exist_ok=True)


def load_settings(environ: dict[str, str] | None = None) -> Settings:
    env = os.environ if environ is None else environ

    present = [v for v in FORBIDDEN_PASSWORD_VARS if env.get(v)]
    if present:
        raise ConfigError(
            f"Refusing to start: {', '.join(present)} is set. This bridge is "
            "read-only and must use the INVESTOR password via "
            "MT_INVESTOR_PASSWORD. Remove the master-password variable(s)."
        )

    symbols = tuple(
        s.strip().upper()
        for s in env.get("WATCH_SYMBOLS", "").split(",")
        if s.strip()
    )

    return Settings(
        metaapi_token=env.get("METAAPI_TOKEN") or None,
        mt_login=env.get("MT_LOGIN") or None,
        mt_investor_password=env.get("MT_INVESTOR_PASSWORD") or None,
        mt_server=env.get("MT_SERVER") or None,
        metaapi_region=env.get("METAAPI_REGION", "singapore"),
        metaapi_account_id=env.get("METAAPI_ACCOUNT_ID") or None,
        watch_symbols=symbols,
        journal_backfill=(
            env.get("JOURNAL_BACKFILL", "").strip().lower() in ("1", "true", "yes", "on")
        ),
        candle_limit=int(env.get("CANDLE_LIMIT", "80")),
        candle_timeout_seconds=float(env.get("CANDLE_TIMEOUT_SECONDS", "90")),
        candle_retries=int(env.get("CANDLE_RETRIES", "2")),
        data_dir=Path(env.get("DATA_DIR", "data")),
        log_level=env.get("LOG_LEVEL", "INFO").upper(),
    )
