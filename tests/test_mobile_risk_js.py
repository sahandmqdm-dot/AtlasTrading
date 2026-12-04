"""Node-based edge-case tests for the mobile risk calculator."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is not installed")


def run_calculator(values, tier_state=None):
    values = dict(values)
    if tier_state is not None:
        values["__tierState"] = tier_state
    source = (Path(__file__).resolve().parents[1] / "mobile_server.py").read_text()
    match = re.search(r"function calcRisk\(\)\s*\{[\s\S]*?\n\}", source)
    assert match, "calcRisk function not found in dashboard"
    bootstrap = """
const inputs = JSON.parse(process.argv[1]);
const tierState = inputs.__tierState || null;
delete inputs.__tierState;
const elements = Object.fromEntries(Object.entries(inputs).map(([key,value]) => [key,{value,textContent:'',className:''}]));
for (const key of ['pnl','liqdist','risknote']) elements[key] = {textContent:'—',className:'value'};
function $(id){return elements[id];}
let atlasLanguage='en';
let riskTierState=tierState || {loaded:false,symbol:null,selected:null};
function fmt(value,digits=6){return Number.isFinite(value)?value.toLocaleString('en-US',{maximumFractionDigits:digits}):String(value);}
"""
    script = bootstrap + match.group(0) + "\ncalcRisk();\nconsole.log(JSON.stringify({pnl:elements.pnl.textContent,liqdist:elements.liqdist.textContent,risknote:elements.risknote.textContent}));"
    result = subprocess.run(
        [NODE, "-e", script, json.dumps(values)],
        capture_output=True, text=True, check=True, timeout=5,
    )
    return json.loads(result.stdout)


def valid_inputs(**overrides):
    values = {
        "side": "long", "lev": "5", "entry": "100", "markInput": "105",
        "notional": "1000", "mmr": "0.5",
    }
    values.update(overrides)
    return values



def test_risk_calculator_computes_valid_long_position():
    result = run_calculator(valid_inputs())
    assert result["pnl"] == "+50 USDT"
    assert result["liqdist"].startswith("23.43% · 80.402")
    assert "Estimated isolated linear liquidation" in result["risknote"]



def test_risk_calculator_rejects_infinite_input_and_clears_stale_output():
    result = run_calculator(valid_inputs(entry="1e999"))
    assert result["pnl"] == "—"
    assert result["liqdist"] == "—"
    assert "Invalid inputs" in result["risknote"]



def test_risk_calculator_rejects_overflowed_position_quantity():
    result = run_calculator(valid_inputs(entry="1e-308", notional="1e308"))
    assert result["pnl"] == "—"
    assert result["liqdist"] == "—"
    assert "Invalid inputs" in result["risknote"]


def test_risk_calculator_uses_exchange_tier_mmr_and_deduction():
    tier = {
        "tier": 2, "maintenance_margin_rate": 0.01,
        "maintenance_margin_deduction": 510, "max_leverage": 50,
        "source": "bybit_public_risk_limit",
    }
    state = {"loaded": True, "symbol": "BTCUSDT", "selected": tier}
    result = run_calculator(valid_inputs(symbol="BTCUSDT", lev="10", entry="100",
                                         markInput="100", notional="500000", mmr="0.5"),
                            tier_state=state)
    assert result["liqdist"].startswith("9.19% · 90.806")
    assert "Bybit exchange tier 2" in result["risknote"]


def test_risk_calculator_blocks_when_exchange_tier_is_missing():
    state = {"loaded": True, "symbol": "BTCUSDT", "selected": None}
    result = run_calculator(valid_inputs(symbol="BTCUSDT"), tier_state=state)
    assert result["pnl"] == "—"
    assert "No matching exchange risk tier" in result["risknote"]


def test_risk_calculator_blocks_leverage_above_exchange_tier_maximum():
    tier = {"tier": 1, "maintenance_margin_rate": 0.005,
            "maintenance_margin_deduction": 0, "max_leverage": 3,
            "source": "bybit_public_risk_limit"}
    state = {"loaded": True, "symbol": "BTCUSDT", "selected": tier}
    result = run_calculator(valid_inputs(symbol="BTCUSDT", lev="5"), tier_state=state)
    assert result["pnl"] == "—"
    assert "exceeds the selected exchange tier maximum" in result["risknote"]


def test_risk_calculator_identifies_bitget_tier_and_discloses_missing_deduction():
    tier = {
        "tier": 2, "maintenance_margin_rate": 0.01,
        "maintenance_margin_deduction": 0, "maintenance_margin_deduction_verified": False,
        "max_leverage": 75, "source": "bitget_public_position_tier",
    }
    state = {"loaded": True, "symbol": "ZECUSDT", "selected": tier}
    result = run_calculator(
        valid_inputs(symbol="ZECUSDT", lev="10", entry="100",
                     markInput="100", notional="50000", mmr="0.5"),
        tier_state=state,
    )
    assert result["pnl"] == "+0 USDT"
    assert "Bitget exchange tier 2" in result["risknote"]
    assert "Public API does not publish MMR deduction" in result["risknote"]
    assert "may be optimistic" in result["risknote"]
