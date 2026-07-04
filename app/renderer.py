"""mplfinance candlestick renderer for completed trades.

Adds what a phone screenshot can't: exact entry (▲) / exit (▼) candles at the
traded prices, dashed SL/TP levels, and shading over the holding period.
Dark theme matches the dashboard. PNGs are written atomically
(tmp file + os.replace) to data/charts/{position_id}_{SYMBOL}_{M5|M15}.png.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import mplfinance as mpf  # noqa: E402
import pandas as pd  # noqa: E402

logger = logging.getLogger("journal.renderer")

BG = "#0d1117"
PANEL = "#0d1117"
GRID = "#21262d"
TEXT = "#c9d1d9"
UP = "#26a69a"
DOWN = "#ef5350"
BUY = "#4ade80"
SELL = "#f87171"
SL_COLOR = "#f87171"
TP_COLOR = "#4ade80"
SPAN = "#58a6ff"

_STYLE = mpf.make_mpf_style(
    base_mpf_style="nightclouds",
    marketcolors=mpf.make_marketcolors(
        up=UP, down=DOWN, edge="inherit", wick="inherit", volume="in", inherit=True
    ),
    facecolor=PANEL,
    figcolor=BG,
    edgecolor=GRID,
    gridcolor=GRID,
    gridstyle=":",
    rc={
        "text.color": TEXT,
        "axes.labelcolor": TEXT,
        "xtick.color": TEXT,
        "ytick.color": TEXT,
        "font.size": 9,
    },
)


@dataclass
class RenderResult:
    path: Path
    entry_marked: bool
    exit_marked: bool
    sl_drawn: bool
    tp_drawn: bool
    span_shaded: bool


def _parse_time(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _candles_to_df(candles: list[dict[str, Any]]) -> pd.DataFrame:
    times = [_parse_time(c["time"]).replace(tzinfo=None) for c in candles]
    df = pd.DataFrame(
        {
            "Open": [float(c["open"]) for c in candles],
            "High": [float(c["high"]) for c in candles],
            "Low": [float(c["low"]) for c in candles],
            "Close": [float(c["close"]) for c in candles],
            "Volume": [float(c.get("volume") or 0) for c in candles],
        },
        index=pd.DatetimeIndex(times, name="time"),
    )
    return df.sort_index()


def _locate(df: pd.DataFrame, when: datetime | None) -> int | None:
    """Index (integer position) of the candle containing `when`, or None if
    it falls outside the fetched window."""
    if when is None or df.empty:
        return None
    naive = when.astimezone(timezone.utc).replace(tzinfo=None)
    if naive < df.index[0]:
        return None
    pos = df.index.searchsorted(naive, side="right") - 1
    return int(pos) if 0 <= pos < len(df) else None


def render_trade_chart(
    candles: list[dict[str, Any]],
    *,
    symbol: str,
    direction: str | None,
    volume: float | None,
    entry_time,
    entry_price: float | None,
    exit_time,
    exit_price: float | None,
    stop_loss: float | None,
    take_profit: float | None,
    profit: float | None,
    timeframe_label: str,
    out_path: Path,
) -> RenderResult:
    if not candles:
        raise ValueError("no candles to render")

    df = _candles_to_df(candles)
    entry_dt = _parse_time(entry_time)
    exit_dt = _parse_time(exit_time)
    entry_idx = _locate(df, entry_dt)
    exit_idx = _locate(df, exit_dt)

    dir_color = SELL if direction == "sell" else BUY
    n = len(df)
    addplots = []

    entry_marked = entry_idx is not None and entry_price is not None
    if entry_marked:
        series = [float("nan")] * n
        series[entry_idx] = float(entry_price)
        addplots.append(
            mpf.make_addplot(
                series, type="scatter", marker="^", markersize=130, color=dir_color
            )
        )

    exit_marked = exit_idx is not None and exit_price is not None
    if exit_marked:
        series = [float("nan")] * n
        series[exit_idx] = float(exit_price)
        addplots.append(
            mpf.make_addplot(
                series, type="scatter", marker="v", markersize=130, color=dir_color
            )
        )

    hline_values, hline_colors = [], []
    if stop_loss:
        hline_values.append(float(stop_loss))
        hline_colors.append(SL_COLOR)
    if take_profit:
        hline_values.append(float(take_profit))
        hline_colors.append(TP_COLOR)

    kwargs: dict[str, Any] = dict(
        type="candle",
        style=_STYLE,
        addplot=addplots if addplots else None,
        returnfig=True,
        figsize=(9, 5),
        tight_layout=True,
        xrotation=15,
        datetime_format="%m-%d %H:%M",
        ylabel="",
    )
    if hline_values:
        kwargs["hlines"] = dict(
            hlines=hline_values, colors=hline_colors, linestyle="--", linewidths=1.0, alpha=0.9
        )
    if kwargs["addplot"] is None:
        kwargs.pop("addplot")

    fig, axes = mpf.plot(df, **kwargs)
    ax = axes[0]

    span_shaded = False
    if exit_idx is not None:
        x0 = entry_idx if entry_idx is not None else 0
        ax.axvspan(x0, exit_idx, color=SPAN, alpha=0.08, zorder=0)
        span_shaded = True

    # Widen the y-range so SL/TP/entry/exit levels are never clipped off.
    levels = [v for v in (stop_loss, take_profit, entry_price, exit_price) if v]
    if levels:
        lo = min(float(df["Low"].min()), *map(float, levels))
        hi = max(float(df["High"].max()), *map(float, levels))
        pad = (hi - lo) * 0.04 or 1.0
        ax.set_ylim(lo - pad, hi + pad)

    pnl_txt = f"{profit:+.2f}" if profit is not None else "n/a"
    dir_txt = (direction or "?").upper()
    vol_txt = f"{volume:g}" if volume is not None else "?"
    ax.set_title(
        f"{symbol}  {timeframe_label}   {dir_txt} {vol_txt}   PnL {pnl_txt}",
        color=TEXT, fontsize=10, loc="left",
    )

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    fig.savefig(tmp, format="png", dpi=110, facecolor=BG, bbox_inches="tight")
    plt.close(fig)
    os.replace(tmp, out_path)

    result = RenderResult(
        path=out_path,
        entry_marked=entry_marked,
        exit_marked=exit_marked,
        sl_drawn=bool(stop_loss),
        tp_drawn=bool(take_profit),
        span_shaded=span_shaded,
    )
    logger.info(
        "event=chart_rendered path=%s timeframe=%s entry_marked=%s exit_marked=%s",
        out_path, timeframe_label, entry_marked, exit_marked,
    )
    return result


def chart_filename(position_id: str, deal_out_id: str, symbol: str, timeframe_label: str) -> str:
    safe_symbol = "".join(ch for ch in (symbol or "UNKNOWN") if ch.isalnum())
    return f"{position_id}-{deal_out_id}_{safe_symbol}_{timeframe_label.upper()}.png"
