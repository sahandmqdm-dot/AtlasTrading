# Gemini three-agent pilot

## Safety model

The Gemini integration is an optional research layer. It is disabled by default.
The three pilot roles are `trend_analysis`, `support_resistance`, and
`risk_management`; the separate `technical_analysis` route is reserved for
Gemini Commander synthesis.

The existing fifteen deterministic Python specialists remain the baseline.
Gemini output is advisory only: it cannot submit orders, change risk limits,
enable bots, change `DRY_RUN`, or change `LIVE_TRADING_ENABLED`.
The Python risk engine and human approval remain authoritative.

## Local configuration (Termux)

Set these values in the local `.env` file, never in source control or chat:

```dotenv
AI_ENABLED=true
AI_PROVIDER=gemini
GEMINI_API_KEY=your-key-set-locally
GEMINI_MODEL=gemini-2.5-flash
AI_MAX_TOKENS_PER_REQUEST=1024
AI_TOTAL_TOKEN_BUDGET=8192
AI_TIMEOUT_SECONDS=15
AI_MAX_RETRIES=1
```

Keep `AI_ENABLED=false` until the API key, model access, rate limits and
billing limits have been checked. Never print the key or include it in logs,
screenshots, backups or reports. The backup utility excludes `.env`.

The adapter uses Google's Gemini Developer API over HTTPS and the Python
standard library; no new package is required. The selected model is explicit
rather than silently assuming a model alias remains available.

## Initial pilot protocol

1. Run the three independent specialist prompts on the same validated,
   timestamped market snapshot.
2. Do not expose another specialist's answer to a specialist during its own
   analysis.
3. Reject malformed JSON, unsupported evidence keys, missing responses,
   timeouts and budget exhaustion. An incomplete pilot is not a trade signal.
4. Run Commander synthesis only when all three specialist reports pass.
5. Store the input fingerprint, model, token usage and output for replay/audit.
6. Compare against the deterministic fifteen-agent baseline on a fixed
   out-of-sample period, including fees, slippage and funding.
7. Do not promote the pilot into a live execution path based on a small sample.

## Important limitations

- The mobile API is not yet wired to this pilot; this change adds the provider,
  profile orchestration and tests only.
- No API call is made unless AI is explicitly enabled and a local key/model are
  configured.
- A model's confidence score is not a calibrated probability.
- The futures risk analyst only comments on supplied risk fields. It is not
  the authoritative liquidation or margin calculator.
- Current local project copy has no Git metadata. Keep verified off-device
  backups before further changes.
