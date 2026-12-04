# Durable execution control state

## Scope

Atlas persists the dashboard request state and emergency-stop latch in a local
SQLite database. SQLite uses WAL mode and BEGIN IMMEDIATE for serialized
cross-process transitions on one host. Every transition appends an audit event;
database triggers reject updates and deletes from the audit table.

The durable state machine intentionally has only two modes:

- PAPER: research/paper mode; a live-routing request may be recorded, but is
  not an authorization and does not change this mode.
- HALTED: emergency stop latched; live requests are rejected until an
  explicitly confirmed reset. Reset returns to PAPER, never to a live state.

## Important security boundary

This is not an authenticated control plane. The Streamlit dashboard currently
has no verified operator identity, so its actor label is local-dashboard and
must not be treated as proof of identity. Do not expose the dashboard to an
untrusted LAN or the public internet. Before multi-user or remote deployment,
put it behind authenticated server-side access control, role checks, CSRF
protection where applicable, and OS-level database permissions.

SQLite is intended for a single host with a local filesystem. Do not place the
database on a network share or use it as a distributed lock across multiple
machines. Back up the database while the application is stopped or use SQLite's
online backup API.

## Live execution remains impossible

- DRY_RUN=True and LIVE_TRADING_ENABLED=False remain mandatory.
- No exchange account adapter or order submission endpoint is added.
- A UI toggle only records operator intent; the mode remains PAPER.
- Emergency stop persists across process restarts.
- Reset requires the exact phrase RESET EMERGENCY STOP and returns to PAPER.
- Never store API keys, secrets, account credentials, or order payload secrets in
  the audit metadata.

## Next release gates

1. Authenticated backend API with server-side identity and role checks.
2. OS-protected secret storage and read-only exchange account verification.
3. Bybit Testnet adapter with symbol metadata and private order/fill/position
   reconciliation; no Mainnet.
4. Failure-injection tests for process restart, duplicate client IDs, partial
   fills, disconnects, and timeout reconciliation.
5. Independent security review and explicit release approval before considering
   any live execution capability.
