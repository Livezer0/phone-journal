from datetime import timedelta

from app.correlator import DealCorrelator

from .conftest import T0, deal_in, deal_out


def test_in_then_out_full_close(position_store):
    c = DealCorrelator(position_store)
    assert c.process_deal(deal_in()) is None

    trade = c.process_deal(deal_out())
    assert trade is not None
    assert trade.position_id == "500"
    assert trade.symbol == "XAUUSD"
    assert trade.direction == "buy"
    assert trade.volume == 0.10
    assert trade.entry_price == 2400.0
    assert trade.exit_price == 2410.0
    assert trade.entry_time == T0.isoformat()  # stored times round-trip as ISO strings
    assert trade.exit_time == T0 + timedelta(hours=2)
    assert trade.profit == 100.0
    assert trade.stop_loss == 2390.0
    assert trade.take_profit == 2420.0
    assert trade.deal_in_id == "1001"
    assert trade.deal_out_id == "1002"
    assert trade.event_id == "trade-500-1002"
    # position removed after full close
    assert position_store.get("500") is None


def test_partial_closes_emit_two_trades(position_store):
    c = DealCorrelator(position_store)
    c.process_deal(deal_in(volume=0.10))

    t1 = c.process_deal(deal_out(deal_id="2001", volume=0.04, profit=40.0))
    assert t1.volume == 0.04
    assert position_store.get("500")["volume"] == 0.06

    t2 = c.process_deal(deal_out(deal_id="2002", volume=0.06, profit=60.0))
    assert t2.volume == 0.06
    assert t2.event_id != t1.event_id
    assert position_store.get("500") is None


def test_orphan_out_still_produces_trade(position_store):
    c = DealCorrelator(position_store)
    trade = c.process_deal(deal_out())
    assert trade is not None
    assert trade.entry_price is None
    assert trade.entry_time is None
    assert trade.deal_in_id is None
    assert trade.direction == "buy"  # closing SELL deal → position was a buy
    assert trade.exit_price == 2410.0


def test_duplicate_in_on_resync_is_harmless(position_store):
    c = DealCorrelator(position_store)
    c.process_deal(deal_in())
    c.process_deal(deal_in())  # replayed by synchronization
    assert position_store.get("500")["volume"] == 0.10


def test_duplicate_out_maps_to_same_event_id(position_store):
    c = DealCorrelator(position_store)
    c.process_deal(deal_in())
    t1 = c.process_deal(deal_out())
    t2 = c.process_deal(deal_out())  # replayed → orphan path, same deal id
    assert t1.event_id == t2.event_id


def test_inout_reversal(position_store):
    c = DealCorrelator(position_store)
    c.process_deal(deal_in(volume=0.10))
    trade = c.process_deal(
        deal_out(deal_id="3001", volume=0.30, entry_type="DEAL_ENTRY_INOUT", profit=-15.0)
    )
    assert trade is not None
    assert trade.direction == "buy"
    assert trade.volume == 0.10  # only the old position's size was closed
    new_pos = position_store.get("500")
    assert new_pos is not None
    assert new_pos["direction"] == "sell"
    assert abs(new_pos["volume"] - 0.20) < 1e-9


def test_non_trade_deals_ignored(position_store):
    c = DealCorrelator(position_store)
    balance = {"id": "9", "type": "DEAL_TYPE_BALANCE", "entryType": "DEAL_ENTRY_IN", "profit": 500.0}
    assert c.process_deal(balance) is None
