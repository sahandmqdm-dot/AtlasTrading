from datetime import datetime, timezone, timedelta
from decimal import Decimal
import pytest
from atlas.execution.ramzinex_margin import RamzinexLeveragedPosition, MarginDataUnavailable, assess_position
from atlas.research.ramzinex_shadow import compare_basis, estimate_shadow_fill, ShadowDataError


def position(**overrides):
    row={"position_id":"p1","symbol":"BTCUSDT","side":"long","leverage":"3","collateral":"100","debt":"200","mark_price":"100","liquidation_price":"96","commitment_ratio":"1.4","exchange_timestamp":datetime.now(timezone.utc).isoformat(),"source":"verified_export"}
    row.update(overrides)
    return RamzinexLeveragedPosition.from_exchange_payload(row)


def test_margin_requires_exchange_reported_liquidation_inputs():
    with pytest.raises(MarginDataUnavailable): RamzinexLeveragedPosition.from_exchange_payload({"symbol":"BTC"})


def test_margin_risk_uses_reported_liquidation_price_not_invented_formula():
    result=assess_position(position())
    assert result["risk_level"]=="WARNING"
    assert Decimal(result["distance_to_liquidation_pct"])==Decimal("4")
    assert result["is_exchange_liquidation_calculation"] is False


def test_margin_short_distance_and_stale_fail_closed():
    p=position(side="short",mark_price="100",liquidation_price="101")
    assert assess_position(p)["risk_level"]=="CRITICAL"
    stale=position(exchange_timestamp=(datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat())
    with pytest.raises(MarginDataUnavailable): assess_position(stale)


def test_cross_market_basis_blocks_quote_currency_mismatch():
    with pytest.raises(ShadowDataError): compare_basis({"best_bid":"99","best_ask":"101"},{"mark_price":"100"},ramzinex_quote="IRR",global_quote="USDT")


def test_cross_market_basis_same_quote_is_blocked_without_verified_book_timestamp():
    now=datetime.now(timezone.utc)
    book={"best_bid":"99","best_ask":"101","retrieved_at":now.isoformat()}
    mark={"mark_price":"100","timestamp":now.isoformat()}
    result=compare_basis(book,mark,ramzinex_quote="USDT",global_quote="USDT",now=now,max_spread_pct=3.0)
    assert result["basis_pct"]=="0" and result["signal_transferable"] is False
    assert result["status"]=="BLOCKED_UNVERIFIED_LOCAL_BOOK_TIMESTAMP"
    assert result["freshness_status"]=="BLOCKED_UNVERIFIED_LOCAL_BOOK_TIMESTAMP"


def test_cross_market_basis_blocks_stale_or_future_mark_and_capture():
    now=datetime.now(timezone.utc)
    book={"best_bid":"99","best_ask":"101","retrieved_at":(now-timedelta(seconds=90)).isoformat()}
    mark={"mark_price":"100","timestamp":now.isoformat()}
    result=compare_basis(book,mark,ramzinex_quote="USDT",global_quote="USDT",now=now,max_spread_pct=3.0)
    assert result["status"]=="BLOCKED_STALE_CAPTURE_OR_MARK"
    future={"mark_price":"100","timestamp":(now+timedelta(seconds=10)).isoformat()}
    with pytest.raises(ShadowDataError):
        compare_basis({**book,"retrieved_at":now.isoformat()},future,ramzinex_quote="USDT",global_quote="USDT",now=now,max_spread_pct=3.0)


def test_shadow_fill_accounts_for_depth_fees_and_partial_fill():
    book={"asks":[{"price":"100","amount":"1"},{"price":"102","amount":"1"}],"bids":[{"price":"99","amount":"1"}]}
    result=estimate_shadow_fill(book,side="buy",quantity="1.5",fee_rate="0.001")
    assert result["filled_estimate"]=="1.5" and result["unfilled_quantity"]=="0.0"
    assert Decimal(result["vwap_estimate"]).quantize(Decimal("0.0001"))==Decimal("100.6667")
    assert result["execution_sent"] is False
