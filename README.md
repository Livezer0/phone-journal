# phone-journal — MetaApi cloud bridge

Always-on trade journal for an MT5 account, with **no Windows and no
machines left running**. A small FastAPI service connects to MT5 through
[MetaApi](https://metaapi.cloud) using the **investor (read-only) password**,
listens for deals in real time, and for every closed trade:

1. appends one record to `data/events.jsonl`,
2. renders annotated **M5** and **M15** candlestick PNGs
   (entry ▲ / exit ▼ markers, dashed SL/TP lines, shaded holding period),
3. serves a dark terminal-style dashboard any phone browser can open.

## Quick start (GitHub Codespaces)

```bash
pip install -r requirements.txt
cp .env.example .env          # fill in, or use Codespaces secrets instead
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Then make port **8000 public** in the Codespaces Ports panel and open the
forwarded URL (`https://<codespace>-8000.app.github.dev`) from your phone.
The dashboard uses **relative** URLs (`frontend/config.js` has
`apiBase: ""`), so it works through the forwarded URL as-is — never point
`config.js` at `localhost` when opening from a phone.

Without MetaApi credentials the server still runs (dashboard + API only) and
`/health` reports `bridge: "disabled"`.

### Secrets

Set these as **Codespaces secrets** (repo Settings → Secrets and variables →
Codespaces) or in an untracked `.env` — see `.env.example`:

| Variable | Meaning |
|---|---|
| `METAAPI_TOKEN` | MetaApi auth token — narrow it to the **reader** role in the MetaApi web app so it cannot trade even in theory |
| `MT_LOGIN` / `MT_SERVER` | MT5 account number and broker server name |
| `MT_INVESTOR_PASSWORD` | the **investor (read-only)** password — never the master password |
| `METAAPI_REGION` | deployment region, default `singapore` (nearest to Manila). Must be enabled for your MetaApi account — check the region list in the MetaApi web app; the service fails with a clear error if it isn't |

The service **refuses to start** if `MT_PASSWORD` / `MT_MASTER_PASSWORD` is
set — this bridge is read-only by design.

### 🔴 Kill switch

Rotate (change) the **investor password** at your broker / in the MT5 app.
The bridge — and anyone holding the old credentials — instantly loses
access. Rotating the MetaApi token in the MetaApi web app kills API access
the same way.

## Data contract

> The repo contained no pre-existing schema, so this service defines it;
> the bundled dashboard reads exactly this format.

`data/events.jsonl` — one JSON object per line per closed trade (partial
closes are separate events):

```json
{
  "event_id": "trade-<positionId>-<closingDealId>",
  "type": "trade_closed",
  "position_id": "500", "deal_in_id": "1001", "deal_out_id": "1002",
  "symbol": "XAUUSD", "direction": "buy", "volume": 0.1,
  "entry_time": "2026-07-03T08:00:00+00:00", "entry_price": 2400.0,
  "exit_time": "2026-07-03T10:00:00+00:00", "exit_price": 2410.0,
  "stop_loss": 2390.0, "take_profit": 2420.0,
  "profit": 100.0, "commission": -0.7, "swap": 0.0,
  "charts": {"m5": "charts/500-1002_XAUUSD_M5.png", "m15": "charts/500-1002_XAUUSD_M15.png"},
  "recorded_at": "2026-07-03T10:00:02+00:00"
}
```

`charts.*` are `null` when chart rendering was impossible — the trade is
journaled regardless. PNGs live in `data/charts/`,
named `{positionId}-{closingDealId}_{SYMBOL}_{M5|M15}.png`.

Appends are crash-safe (single `write(2)` + `fsync`; a torn trailing line is
truncated on startup) and idempotent by `event_id`, so deals replayed on
resync never double-write.

## Architecture

```
MT5 broker ──(investor pw)── MetaApi cloud ──ws── Bridge (app/bridge.py)
                                                    │  SynchronizationListener → asyncio queue
                                                    ▼
                                     correlator (IN↔OUT by positionId, SQLite)
                                                    ▼
                          candle fetcher (pre-warm → timeout → retry → redeploy → give up gracefully)
                                                    ▼
                                renderer (mplfinance, dark, M5+M15 PNG)
                                                    ▼
                                events.jsonl  ← atomic, idempotent append
                                                    ▼
                    FastAPI: /  /api/events  /charts/*  /health   ← phone browser
```

Resilience specifics:

- **Candle fetch** (`app/candles.py`): every historical-candle request is
  bounded by `CANDLE_TIMEOUT_SECONDS` (default 90 s; the raw endpoint can
  run past 4 min when the terminal backfills). Symbols are pre-warmed via
  `subscribe_to_market_data` first. After repeated timeouts the account is
  **redeployed** (restarts the cloud MT terminal — the documented remedy for
  the missing-market-data hang), then one final attempt; failing that, the
  event is written with `charts: null`. Fetched windows are cached in SQLite
  so re-renders never re-hit the API.
- **One bad trade ≠ dead service**: the whole per-deal pipeline is guarded;
  failures are logged and the listener keeps running.
- **Reconnect**: the SDK auto-reconnects the socket; a watchdog forces a
  full reconnect + resync if the connection stays down > 5 min. Duplicated
  deals from resync are dropped by the `event_id` idempotency check.
- **Sharp edges surfaced**: OTP-protected accounts (MetaApi can't connect
  to them), demo accounts without an investor password, and unavailable
  regions all fail fast with actionable error messages
  (`app/bridge.py: translate_setup_error`).

## Operations

- `GET /health` — service + bridge status (connected, synchronized, last
  deal, events written, last error).
- Structured logs: `event=connected`, `event=deals_synchronized`,
  `event=deal_received`, `event=candles_fetched`, `event=chart_rendered`,
  `event=event_written`, etc.
- Cost: one regular-reliability (`reliability: regular`) cloud-g2 account,
  no replicas, bounded candle windows (≤ `CANDLE_LIMIT`=80 bars ×2
  timeframes per trade) — stays on the low tier.
- `JOURNAL_BACKFILL=false` (default): only trades closed while the bridge is
  running are journaled; opens are always tracked so a position opened
  before a restart still correlates. Set `true` to also journal closes
  replayed from history on first sync.

## Tests

```bash
python -m pytest
```

The MetaApi client is fully mocked. Covered: IN→OUT correlation (full,
partial, reversal, orphan, resync duplicates), trade→event mapping,
timeout→retry→redeploy→degrade candle path, atomic/idempotent/crash-repair
`events.jsonl` behavior, renderer smoke tests asserting a non-empty PNG with
entry/exit markers, SL/TP lines and span shading, and the API endpoints.

## SDK verification notes

Verified against the **installed `metaapi-cloud-sdk` 29.1.1 source**
(pinned in `requirements.txt`): `MetaApi(token)`,
`metatrader_account_api.create_account({...})` (camelCase DTO),
`get_accounts_with_infinite_scroll_pagination()`, `account.deploy() /
wait_deployed() / wait_connected() / redeploy()`,
`account.get_historical_candles(symbol, timeframe, start_time, limit)` with
MT5 timeframes `5m` / `15m` (loads backwards from `start_time`, limit ≤ 1000),
`get_streaming_connection()`, `connection.connect() / wait_synchronized() /
subscribe_to_market_data()`, `SynchronizationListener.on_deal_added(
instance_index, deal)` with `MetatraderDeal` TypedDict keys (`entryType`,
`positionId`, `stopLoss`, `takeProfit`, …).

**Not verifiable from docs/SDK source** (documented behavior relied on, with
defensive handling either way):

- The exact **error strings** MetaApi returns for OTP-required accounts and
  rejected investor passwords — `translate_setup_error` matches broad
  patterns and falls back to surfacing the raw error.
- Whether the `singapore` region is enabled for *your* MetaApi plan (public
  docs list new-york/london as always-on; region ids come from the
  `/users/current/regions` endpoint). Configurable via `METAAPI_REGION`;
  a clear error is raised if unavailable.
- Whether a master password can be *detected* server-side — it can't from
  the client, hence the env-var guard + investor-password-only policy.
