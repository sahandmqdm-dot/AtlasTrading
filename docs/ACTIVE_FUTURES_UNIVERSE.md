# Active Futures Universe Contract

The current research and analysis universe is deliberately restricted to:
- BTCUSDT
- ETHUSDT
- ZECUSDT
- SOLUSDT
- XRPUSDT
- NEARUSDT

Reference futures venues: Bitget, Bybit, Gate (USDT perpetual).
Execution destination research: Nobitex Margin only; its margin events are not futures contracts.

The allowlist is enforced at the Atlas APEX evidence-export boundary and the canonical Atlas consumer boundary. Unsupported symbols must be rejected before provider/network work. Futures-universe catalog responses are intersected with this allowlist.

This is a research-data scope, not an execution authorization. Risk approval, maintenance-margin evidence, risk tiers, account state, and liquidation validation remain separate fail-closed requirements.
