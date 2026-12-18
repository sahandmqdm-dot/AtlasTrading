# PriceToDay USD/IRR Integration

## Purpose

Atlas now reads the public endpoint:

`GET https://api.priceto.day/v1/latest/irr/usd`

The endpoint is documented as an Iranian Rial free-market price lookup. Atlas validates the response fields (`success`, `price`, `high`, `low`, `time`) and treats `price` as IRR per USD. It preserves the source timestamp and normalizes a display/storage copy to Toman by dividing by 10.

## Critical market separation

- `USDT` observations remain the multi-provider USDT/IRR consensus (Nobitex, Wallex, Bitpin, Ramzinex).
- `USD` observations from PriceToDay are stored separately.
- USD cash and USDT are not interchangeable. Atlas does not add PriceToDay into the USDT median, and does not replace the Ramzinex USDT/IRR conversion rate with the USD/IRR quote.
- The dashboard may show the USDT premium/discount versus the independent USD cash reference. This is informational only and is not fed into strategy, sizing, PnL, or Futures Risk Engine calculations.

## Freshness and validation

- Source timestamp must be timezone-aware.
- Price/high/low must be finite and positive, with low <= price <= high.
- Quotes older than one hour are marked stale; they remain visibly stale and must not be presented as current.
- Dashboard cache TTL: five minutes.
- Network/API failure does not block Atlas market research or execution safety controls.

## Persistence and operation

The FX history store records PriceToDay under market key `USD`, provider `PriceToDay`. Existing USDT history remains untouched.

One-shot collection:

```powershell
.\.venv\Scripts\python.exe scripts\collect_fx.py --once
```

Continuous collection (minimum 15 seconds; default 60 seconds):

```powershell
.\.venv\Scripts\python.exe scripts\collect_fx.py --interval-seconds 60
```

Stop continuous collection with Ctrl+C. The collector is not silently started by dashboard rendering; run it explicitly or wire it into a separately supervised service after operational review.

## Current limitations

PriceToDay is a reference feed, not a broker execution quote. Its market methodology and tick-level latency are not yet independently audited. Do not use it for order pricing, collateral valuation, liquidation calculations, or backtest fills. Compare it with local exchange USD/IRR and USDT/IRR observations before relying on any derived premium metric.
