"""Inspect Bybit Demo account or explicitly place-and-cancel a tiny PostOnly order."""
from __future__ import annotations
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.execution.bybit_demo import BybitDemoClient, BybitDemoError, BybitTestnetClient


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--environment', choices=('testnet', 'demo'), default='testnet', help='explicit sandbox endpoint; never mainnet')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check-account', action='store_true', help='read Demo USDT wallet balance only')
    mode.add_argument('--place-and-cancel', action='store_true', help='create then immediately cancel a capped PostOnly Demo limit order')
    parser.add_argument('--symbol', default='BTCUSDT')
    parser.add_argument('--side', choices=('Buy', 'Sell'), default='Buy')
    parser.add_argument('--qty')
    parser.add_argument('--price')
    parser.add_argument('--order-link-id')
    args = parser.parse_args()
    try:
        client = BybitTestnetClient() if args.environment == 'testnet' else BybitDemoClient()
        environment = 'BYBIT_TESTNET_ONLY' if args.environment == 'testnet' else 'BYBIT_DEMO_ONLY'
        if args.check_account:
            result = client.wallet_balance(coin='USDT')
            print(json.dumps({'environment': environment, 'host': client.base_url,
                              'wallet_response': result}, indent=2, ensure_ascii=False))
            return 0
        if not args.qty or not args.price or not args.order_link_id:
            parser.error('--place-and-cancel requires --qty, --price and --order-link-id')
        placed = client.place_post_only_limit(symbol=args.symbol, side=args.side,
                                              quantity=args.qty, price=args.price,
                                              order_link_id=args.order_link_id)
        order_id = placed.get('orderId')
        if not order_id:
            print(json.dumps({'environment': environment, 'placed': placed,
                              'warning': 'No orderId returned; inspect Demo order history manually.'}, indent=2))
            return 2
        try:
            cancelled = client.cancel_order(symbol=args.symbol, order_id=str(order_id))
            final_status = None
            status_response = None
            for _ in range(6):
                status_response = client.order_status(symbol=args.symbol, order_id=str(order_id))
                rows = status_response.get('list', [])
                if rows:
                    final_status = rows[0].get('orderStatus')
                    if final_status in {'Cancelled', 'Filled', 'PartiallyFilled', 'Rejected'}:
                        break
                time.sleep(0.35)
            print(json.dumps({'environment': environment, 'placed': placed,
                              'cancelled': cancelled, 'final_order_status': final_status,
                              'status_response': status_response,
                              'note': 'PostOnly order submitted; cancellation requested and status rechecked.'}, indent=2))
            return 0 if final_status == 'Cancelled' else 3
        except Exception as exc:
            print(json.dumps({'environment': environment, 'placed': placed,
                              'cancel_error': f'{type(exc).__name__}: {exc}',
                              'urgent': 'Order may remain open in Demo. Cancel it manually in Bybit Demo immediately.'}, indent=2))
            return 3
    except (ValueError, BybitDemoError) as exc:
        print(json.dumps({'status': 'error', 'error': f'{type(exc).__name__}: {exc}'}, indent=2))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
