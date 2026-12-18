# Atlas Futures Universe Catalog API

## Endpoint

`GET /api/v1/market-data/futures-universe`

- Protected by the existing Atlas bearer-token policy.
- Reads the public OKX instruments catalog through Atlas's canonical OKX adapter.
- Includes only live USDT-settled linear perpetual swaps.
- Returns provider symbol and normalized `BASE-USDT-SWAP` identity.
- Returns a SHA-256 registry version over the canonical sorted instrument list.
- Current declared research scope is 1m with candles, Mark Price, Index Price,
  Funding Rate and Open Interest.
- Explicitly reports diagnostic-only and false risk/execution/order flags.

## Response contract

Schema: `atlas.futures-universe-catalog.v1`

The `registry_version` is computed over the canonical `instruments` array using
UTF-8 JSON with sorted keys and compact separators. Consumers must recompute and
verify this hash before creating a local registry.

## Safety and ownership

Atlas is the source of truth for instrument identity and enabled-market scope.
APEX may materialize a versioned registry for coverage calculations, but it
must not independently discover or redefine the canonical universe.

The endpoint does not expose private account information, credentials, leverage
authorization, order routes or execution controls. Upstream catalog failures
return an unavailable status and never fall back to a cached or fabricated
instrument list.

The new route is covered by API tests. It becomes available to the running
Atlas API only after a separately approved service restart.
