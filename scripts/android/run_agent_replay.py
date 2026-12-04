#!/usr/bin/env python3
"""Run deterministic 15-specialist historical replay on the local research DB.

Research only: never changes agent weights or enables execution.
"""
from __future__ import annotations
import argparse
import json
import sys
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone, timedelta
from enum import Enum
from pathlib import Path
from math import isfinite

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from atlas.research.ohlcv_store import OHLCVDatasetStore
from atlas.backtesting.agent_replay import run_agent_replay


def clean(value):
    if is_dataclass(value):
        return clean(asdict(value))
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, float) and not isfinite(value):
        # Strict JSON has no Infinity/NaN literals. Null plus an explicit
        # metric-status field preserves meaning without corrupting the report.
        return None
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default='runtime/state/research_90d_clean.sqlite3')
    parser.add_argument('--symbols', nargs='+', default=['BTCUSDT','ETHUSDT','SOLUSDT','XRPUSDT','DOGEUSDT'])
    parser.add_argument('--timeframe', default='15m')
    parser.add_argument('--limit', type=int, default=None)
    parser.add_argument('--horizon', type=int, default=5)
    parser.add_argument('--funding-source', default=None, help='Funding venue; required when the DB contains multiple venue series')
    parser.add_argument('--execution-source', default=None, help='Exact order-book venue, e.g. bitget_linear')
    parser.add_argument('--require-observed-execution-costs', action='store_true', help='Mark replay ineligible if any trade entry/exit lacks a fresh as-of top-of-book quote or sufficient top-level size')
    parser.add_argument('--execution-quote-max-age-seconds', type=float, default=60.0, help='Maximum age of a prior order-book snapshot; future quotes are never used')
    parser.add_argument('--require-l2-execution-costs', action='store_true', help='Require full depth snapshots and use depth-swept VWAP; otherwise mark promotion ineligible')
    parser.add_argument('--start-index', type=int, default=50,
                        help='First evaluated candle; use a late index for chronological holdout diagnostics.')
    parser.add_argument('--output', default='runtime/reports/agent_replay_90d.json')
    args = parser.parse_args()
    if args.limit is not None and args.limit < 60:
        parser.error('--limit must be >= 60')
    store = OHLCVDatasetStore(args.db)
    results = []
    for symbol in args.symbols:
        candles = store.get_candles(symbol, args.timeframe, args.limit)
        if len(candles) < 60:
            raise SystemExit(f'{symbol}: insufficient candles ({len(candles)})')
        funding = store.get_funding_rates(symbol, start=candles[0].timestamp, end=candles[-1].timestamp, source=args.funding_source)
        if args.start_index < 50 or args.start_index >= len(candles) - 1:
            raise SystemExit(f'{symbol}: --start-index must be in [50, {len(candles) - 2}]')
        quote_start = candles[args.start_index].timestamp - timedelta(seconds=args.execution_quote_max_age_seconds)
        order_book = (store.get_order_book_snapshots(symbol, start=quote_start, end=candles[-1].timestamp, source=args.execution_source) if args.execution_source else [])
        order_book_l2 = (store.get_order_book_levels(
            symbol, start=quote_start, end=candles[-1].timestamp,
            source=args.execution_source,
            require_execution_authorized=args.require_l2_execution_costs,
        ) if args.execution_source else [])
        report = run_agent_replay(candles, funding_rate_by_timestamp=funding,
                                  start_index=args.start_index,
                                  performance_horizon_candles=args.horizon,
                                  order_book_snapshots=order_book,
                                  execution_source=args.execution_source,
                                  require_observed_execution_costs=args.require_observed_execution_costs,
                                  execution_quote_max_age_seconds=args.execution_quote_max_age_seconds,
                                  order_book_l2_snapshots=order_book_l2,
                                  require_l2_execution_costs=args.require_l2_execution_costs)
        backtest = report.backtest
        results.append({
            'symbol': symbol, 'timeframe': args.timeframe,
            'first_candle': candles[0].timestamp.isoformat(),
            'last_candle': candles[-1].timestamp.isoformat(),
            'start_index': args.start_index,
            'evaluation_start_candle': candles[args.start_index].timestamp.isoformat(),
            'evaluation_window_candles': report.evaluated_candles,
            'candle_count': len(candles),
            'funding_source': args.funding_source or ((store.funding_manifest(symbol)['sources'] or [None])[0]),
            'execution_cost_status': report.execution_cost_status,
            'execution_cost_source': report.execution_cost_source,
            'observed_execution_quotes': report.observed_execution_quotes,
            'missing_execution_quote_count': len(report.missing_execution_quote_timestamps),
            'missing_execution_quote_timestamps': list(report.missing_execution_quote_timestamps),
            'execution_cost_promotion_eligible': report.execution_cost_promotion_eligible,
            'strategy_promotion_eligible': False,
            'strategy_promotion_note': 'Execution-cost coverage is not evidence of strategy edge; this replay is diagnostic and does not promote strategies.',
            'fee_model_status': report.fee_model_status,
            'fee_rate_assumption': report.fee_rate_assumption,
            'execution_quote_max_age_seconds': report.execution_quote_max_age_seconds,
            'l2_execution_cost_status': report.l2_execution_cost_status,
            'observed_l2_execution_quotes': report.observed_l2_execution_quotes,
            'missing_l2_execution_quote_count': len(report.missing_l2_execution_quote_timestamps),
            'missing_l2_execution_quote_timestamps': list(report.missing_l2_execution_quote_timestamps),
            'estimated_l2_market_impact_bps': report.estimated_l2_market_impact_bps,
            'funding_events_in_range': len(funding),
            'funding_events_from_evaluation_start': sum(
                timestamp >= candles[args.start_index].timestamp.isoformat() for timestamp in funding
            ),
            'evaluated_candles': report.evaluated_candles,
            'long_consensus': report.long_consensus, 'short_consensus': report.short_consensus,
            'hold_or_veto': report.hold_or_veto,
            'trade_count': backtest.trade_count, 'net_pnl': backtest.net_pnl,
            'gross_pnl': backtest.gross_pnl, 'fees': backtest.fees,
            'funding': backtest.funding, 'win_rate': backtest.win_rate,
            'profit_factor': clean(backtest.profit_factor),
            'profit_factor_status': ('NO_LOSING_TRADES_IN_SAMPLE' if backtest.profit_factor == float('inf') else 'FINITE' if isfinite(backtest.profit_factor) else 'UNDEFINED'),
            'max_drawdown_pct_notional_baseline': backtest.max_drawdown_pct,
            'account_drawdown_valid': report.account_drawdown_valid,
            'drawdown_basis': report.drawdown_basis,
            'sharpe_per_trade_unannualized': backtest.sharpe_ratio,
            'performance_horizon_candles': report.performance_horizon_candles,
            'scope': report.scope,
            'performance_matrix': clean(report.performance_matrix),
            'regime_reliability': clean(report.regime_reliability),
            'coverage_rows': clean(report.coverage_rows),
            'performance_drift': clean(report.performance_drift),
            'independence_report': clean(report.independence_report),
            'stability_report': clean(report.stability_report),
        })
        print(f"DONE {symbol}: candles={len(candles)} trades={backtest.trade_count} net={backtest.net_pnl:.6f} fees={backtest.fees:.6f} funding={backtest.funding:.6f}", flush=True)
    payload = {
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'research_only': True, 'agent_weights_changed': False,
        'strategy_promotion_eligible': False,
        'execution_cost_coverage_only': True,
        'live_trading_enabled': False, 'dry_run': True,
        'database': str(Path(args.db)), 'timeframe': args.timeframe,
        'start_index': args.start_index,
        'chronological_holdout_diagnostic': args.start_index > 50,
        'holdout_caveat': 'Time-sliced chronological diagnostic only; not pristine OOS if strategy logic or parameters were selected after inspecting this full dataset.',
        'funding_source_note': 'Persisted funding events applied only at exact matching candle timestamps by replay engine.',
        'execution_cost_policy': 'Top-of-book bid/ask is selected as-of each trade timestamp: latest quote at or before execution, never a future quote, and only within the configured maximum age and when top-level size covers quantity. When --require-l2-execution-costs is enabled, full depth is swept by side and quantity to compute execution VWAP and depth impact; missing/stale/insufficient L2 is fail-closed and never promotion-eligible. Spot and Futures sources are never mixed. Fee rate remains an explicit configured assumption, not a verified venue/tier schedule.',
        'execution_source': args.execution_source,
        'require_l2_execution_costs': args.require_l2_execution_costs,
        'require_observed_execution_costs': args.require_observed_execution_costs,
        'symbols': results,
    }
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + '.tmp')
    temp.write_text(json.dumps(clean(payload), ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    temp.replace(target)
    print(f'REPORT {target} symbols={len(results)}', flush=True)

if __name__ == '__main__':
    main()
