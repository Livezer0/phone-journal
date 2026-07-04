from datetime import timedelta

from app.renderer import chart_filename, render_trade_chart

from .conftest import T0, make_candles


def render(tmp_path, candles=None, **overrides):
    candles = candles or make_candles(n=80, start=T0 - timedelta(minutes=5 * 40), minutes=5)
    kwargs = dict(
        symbol="XAUUSD",
        direction="buy",
        volume=0.10,
        entry_time=T0,
        entry_price=2400.0,
        exit_time=T0 + timedelta(minutes=5 * 20),
        exit_price=2410.0,
        stop_loss=2390.0,
        take_profit=2420.0,
        profit=100.0,
        timeframe_label="M5",
        out_path=tmp_path / "chart.png",
    )
    kwargs.update(overrides)
    return render_trade_chart(candles, **kwargs)


def test_render_smoke_nonempty_png_with_all_annotations(tmp_path):
    result = render(tmp_path)
    assert result.path.exists()
    assert result.path.stat().st_size > 5000  # a real PNG, not a stub
    assert result.path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert result.entry_marked
    assert result.exit_marked
    assert result.sl_drawn
    assert result.tp_drawn
    assert result.span_shaded


def test_entry_outside_window_degrades_gracefully(tmp_path):
    # Entry long before the fetched candle window: no entry marker, but the
    # chart still renders with exit marker and shading from the window start.
    result = render(tmp_path, entry_time=T0 - timedelta(days=10))
    assert result.path.exists()
    assert not result.entry_marked
    assert result.exit_marked
    assert result.span_shaded


def test_render_without_sl_tp(tmp_path):
    result = render(tmp_path, stop_loss=None, take_profit=None)
    assert result.path.exists()
    assert not result.sl_drawn
    assert not result.tp_drawn


def test_chart_filename_convention():
    assert chart_filename("500", "1002", "XAUUSD", "m5") == "500-1002_XAUUSD_M5.png"
    assert chart_filename("500", "1002", "EUR/USD.x", "m15") == "500-1002_EURUSDx_M15.png"
