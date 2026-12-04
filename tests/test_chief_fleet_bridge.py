from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
import hashlib

from atlas.agents.chief_fleet_bridge import PaperFleetBrainBridge
from atlas.agents.paper_fleet_coordinator import FleetPaperResult
from atlas.agents.fleet_allocation import BotAllocationPolicy, FleetAllocationBook
from atlas.agents.fleet_router import BotProfile, Direction


class CoordinatorStub:
    def __init__(self, result=None):
        self.result = result or FleetPaperResult((), (("bot_a", "BTCUSDT", 0.01, 100.0),), None, None)
        self.calls = []
        self.router = SimpleNamespace(profiles=lambda: (
            BotProfile("bot_a", "trend", ("BTCUSDT",), ("15m",), 0.6, True, (Direction.LONG,)),
        ))

    def process(self, signal, **kwargs):
        self.calls.append((signal, kwargs))
        return self.result




def fleet_book(bot_id="bot_a"):
    return FleetAllocationBook(
        (BotAllocationPolicy(bot_id, 1.0, 100.0, 100.0, 5.0),),
        max_total_notional_quote=100.0,
        max_total_risk_quote=5.0,
    )


def edge_report(*, version="1.0.0", expectancy=0.25, pf=1.35):
    cost = {
        "schema_version": 1, "complete": True, "same_venue": True, "venue_id": "bybit", "evaluation_count": 30,
        "funding_model": "realized_exchange_settlements",
        "spread_model": "timestamped_order_book_half_spread",
        "evaluation_ids": [f"eval-{i}" for i in range(30)],
        "dataset_fingerprints": [hashlib.sha256(f"dataset-{i}".encode()).hexdigest() for i in range(30)],
        "fee_bps_per_side_max": 5.0, "slippage_bps_per_side_max": 2.0,
    }
    return {"status":"RESEARCH_ONLY","ranked_count":1,"execution_enabled":False,"advisory_only":True,
        "candidates":[{"strategy_id":"atlas_test_strategy","version":version,"status":"RANKED","score":72.0,
        "evaluation_count":30,"cost_evidence":cost,
        "regime_coverage":["TRENDING_UP","RANGE","VOLATILITY_EXPANSION"],
        "expectancy_net_r_mean":expectancy,"profit_factor_mean_capped":pf,"positive_evaluation_pct":66.7,"drawdown_r_mean":4.0}]}

def fixtures(now=None):
    now = now or datetime.now(UTC)
    decision = SimpleNamespace(
        symbol="BTCUSDT", timeframe="15m", recommendation="BUY", direction="LONG",
        status="PAPER_CANDIDATE", evidence_strength_score=0.82,
        entry=100.0, stop_loss=98.0, take_profit=105.0,
        reward_risk_net_estimate=2.1, quantity=0.1, notional=10.0, risk_quote=0.2,
        generated_at=now, expires_at=now + timedelta(minutes=15),
        blockers=(), execution_authorization="NONE",
        strategy_id="atlas_test_strategy", strategy_version="1.0.0",
    )
    risk = SimpleNamespace(
        allowed=True, status="NORMAL", symbol="BTCUSDT", direction="LONG",
        mark_price=100.2, mark_price_source="bybit", tier_source="bybit-risk-tier",
        mark_fetched_at=now, tier_fetched_at=now,
    )
    mark = {"symbol": "BTCUSDT", "mark_price": 100.2, "timestamp": now.isoformat(), "source": "bybit"}
    return decision, risk, mark, now


def test_chief_paper_candidate_routes_only_after_independent_risk_and_mark_validation():
    decision, risk, mark, now = fixtures()
    coordinator = CoordinatorStub()
    bridge = PaperFleetBrainBridge(coordinator)
    result = bridge.dispatch(
        decision, risk, mark, allocation_book=fleet_book(), edge_report=edge_report(), now=now,
    )
    assert result.accepted is True
    assert result.reason == "PAPER_FLEET_OPENED"
    assert result.signal_id.startswith("chief-")
    assert len(coordinator.calls) == 1
    signal, kwargs = coordinator.calls[0]
    assert signal.risk_approved is True
    assert signal.source == "atlas-chief-intelligence"
    assert kwargs["price"] == decision.entry
    assert kwargs["stop_distance_pct"] == 2.0


def test_chief_bridge_fails_closed_when_risk_report_is_missing():
    decision, _, mark, now = fixtures()
    coordinator = CoordinatorStub()
    result = PaperFleetBrainBridge(coordinator).dispatch(
        decision, None, mark, allocation_book=fleet_book(), edge_report=edge_report(), now=now,
    )
    assert result.accepted is False
    assert result.reason == "FUTURES_RISK_NOT_APPROVED"
    assert coordinator.calls == []


def test_chief_bridge_rejects_stale_mark_even_if_risk_report_claims_allowed():
    decision, risk, mark, now = fixtures()
    old = now - timedelta(minutes=2)
    risk.mark_fetched_at = old
    mark["timestamp"] = old.isoformat()
    result = PaperFleetBrainBridge(CoordinatorStub()).dispatch(
        decision, risk, mark, allocation_book=fleet_book(), edge_report=edge_report(), now=now,
    )
    assert result.accepted is False
    assert result.reason == "RISK_MARK_STALE_OR_FUTURE"


def test_chief_bridge_rejects_expired_or_blocked_decision():
    decision, risk, mark, now = fixtures()
    decision.status = "BLOCKED"
    result = PaperFleetBrainBridge(CoordinatorStub()).dispatch(
        decision, risk, mark, allocation_book=fleet_book(), edge_report=edge_report(), now=now,
    )
    assert result.accepted is False
    assert result.reason == "CHIEF_STATUS_NOT_PAPER_CANDIDATE"


def test_chief_bridge_rejects_mark_source_and_symbol_mismatch():
    decision, risk, mark, now = fixtures()
    mark["source"] = "other-exchange"
    result = PaperFleetBrainBridge(CoordinatorStub()).dispatch(
        decision, risk, mark, allocation_book=fleet_book(), edge_report=edge_report(), now=now,
    )
    assert result.accepted is False
    assert result.reason == "MARK_SNAPSHOT_SOURCE_MISMATCH"


def test_chief_bridge_rejects_policy_profile_mismatch():
    decision, risk, mark, now = fixtures()
    coordinator = CoordinatorStub()
    result = PaperFleetBrainBridge(coordinator).dispatch(
        decision, risk, mark, allocation_book=fleet_book("bot_b"), edge_report=edge_report(), now=now,
    )
    assert result.accepted is False
    assert result.reason == "FLEET_POLICY_PROFILE_MISMATCH"
    assert coordinator.calls == []


def test_preview_validates_chief_and_calculates_allocations_without_dispatch():
    decision, risk, mark, now = fixtures()
    book = FleetAllocationBook(
        (BotAllocationPolicy("bot_a", 0.5, 200.0, 100.0, 5.0),),
        max_total_notional_quote=100.0,
        max_total_risk_quote=5.0,
    )
    profiles = (BotProfile("bot_a", "trend", ("BTCUSDT",), ("15m",), 0.6, True, (Direction.LONG,)),)
    preview = PaperFleetBrainBridge(None).preview(
        decision, risk, mark, allocation_book=book, profiles=profiles, edge_report=edge_report(), now=now,
    )
    assert preview.ready is True
    assert preview.reason == "FLEET_PREVIEW_READY"
    assert len(preview.allocations) == 1
    assert preview.allocations[0].quantity <= decision.quantity
    assert preview.allocations[0].risk_budget_quote <= 5.0


def test_chief_bridge_rejects_inconsistent_notional_and_risk_sizing():
    decision, risk, mark, now = fixtures()
    decision.notional = 11.0
    coordinator = CoordinatorStub()
    result = PaperFleetBrainBridge(coordinator).dispatch(
        decision, risk, mark, allocation_book=fleet_book(), edge_report=edge_report(), now=now,
    )
    assert result.accepted is False
    assert result.reason == "CHIEF_QUANTITY_NOTIONAL_MISMATCH"
    assert coordinator.calls == []


def test_chief_bridge_blocks_missing_costed_oos_edge_report_before_routing():
    decision,risk,mark,now=fixtures(); coordinator=CoordinatorStub()
    result=PaperFleetBrainBridge(coordinator).dispatch(decision,risk,mark,allocation_book=fleet_book(),now=now)
    assert not result.accepted and "COSTED_OOS_EDGE_REPORT_MISSING" in result.reason and coordinator.calls==[]

def test_chief_bridge_blocks_negative_expectancy_even_with_directional_decision():
    decision,risk,mark,now=fixtures(); coordinator=CoordinatorStub()
    result=PaperFleetBrainBridge(coordinator).dispatch(decision,risk,mark,allocation_book=fleet_book(),edge_report=edge_report(expectancy=-0.1),now=now)
    assert not result.accepted and "NET_EXPECTANCY_NOT_POSITIVE" in result.reason and coordinator.calls==[]

def test_chief_bridge_requires_exact_strategy_version_match():
    decision,risk,mark,now=fixtures(); coordinator=CoordinatorStub()
    result=PaperFleetBrainBridge(coordinator).dispatch(decision,risk,mark,allocation_book=fleet_book(),edge_report=edge_report(version="2.0.0"),now=now)
    assert not result.accepted and "MATCHING_STRATEGY_EDGE_NOT_FOUND" in result.reason and coordinator.calls==[]
