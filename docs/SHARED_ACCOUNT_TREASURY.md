# Atlas Shared Treasury

## Status
The current per-bot BotLedger is paper-only, not an exchange wallet ledger. A Ramzinex private
read-only wallet adapter now authenticates with the locally encrypted API key/secret pair and reads
`GET /exchange/api/v1.0/exchange/users/me/funds/summaryDesktop` plus public currency metadata.
The dashboard displays native per-asset total, available (`total - in_order`) and locked balances.
It does not sum unlike assets or invent a USDT/Rial valuation.

The adapter is spot-wallet scope only. It does not expose verified Futures account equity, used
margin, withdrawable balance, account P&L, or leveraged positions. Those fields remain unavailable
until Ramzinex's relevant authenticated Futures endpoints and payload semantics are independently
verified. A partial wallet connection is never labeled a fully reconciled Futures treasury.

## Shared account
The exchange account is the source of truth for wallet balance, equity, free balance, margin,
withdrawable balance and account-level P&L. Bot allocations are virtual reservations, not
separate wallets. Realized P&L must come from bot-attributed fills after actual fees and funding.
Open P&L is exchange mark-to-market less entry fee, estimated exit fee and accrued funding.
Positions without explicit bot attribution remain unassigned; symbol guessing is forbidden.

## Reconciliation
Validate snapshot freshness (90 seconds), equity vs wallet + unrealized P&L, aggregate position
P&L vs account unrealized P&L, available balance + margin vs equity, withdrawable vs available,
and allocation sum vs wallet. Any stale or mismatched data is flagged.

## Shared-position constraint
In one-way/netted mode, multiple bots cannot independently own opposite positions in the same
symbol. Require hedge mode with stable position identifiers or enforce one bot owner per symbol.

## Ramzinex adapter safety
Only the token-login endpoint, wallet summary GET and public currency metadata GET are called.
The short-lived bearer token is cached in memory only. API credentials remain encrypted at rest;
no account values or tokens are written to logs. There are no order, cancel, transfer, withdrawal,
deposit-address generation or API-key-management calls in the adapter.

## Security
Use a dedicated read-only API key with no trading, transfer or withdrawal permissions. Keep
secrets server-side. DRY_RUN remains True and LIVE_TRADING_ENABLED remains False. Treasury has
no order-placement capability.
