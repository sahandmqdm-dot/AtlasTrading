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
AI_ENABLED=false
AI_PROVIDER=none
GEMINI_API_KEY=your-key-set-locally
GEMINI_MODEL=gemini-3.5-flash-lite
AI_MAX_TOKENS_PER_REQUEST=1024
AI_TOTAL_TOKEN_BUDGET=8192
AI_TIMEOUT_SECONDS=15
AI_MAX_RETRIES=1
```

Keep `AI_ENABLED=false` and `AI_PROVIDER=none` by default. Only an explicit
operator decision after reviewing the pilot should change these to `true` and
`gemini`. The selected model passed a JSON-schema connectivity smoke test on
2026-11-29; the four-role pilot also completed against a synthetic HOLD-only
snapshot. That synthetic run verifies wiring only and is not market validation.
Never print the key or include it in logs,
screenshots, backups or reports. The backup utility excludes `.env`.

The adapter uses Google's Gemini Developer API over HTTPS and the Python
standard library; no new package is required. The selected model is explicit
rather than silently assuming a model alias remains available.

## Initial pilot protocol

1. Run the three independent specialist prompts on the same validated,
   timestamped market snapshot.
2. Do not expose another specialist's answer to a specialist during its own
   analysis.
3. Reject malformed JSON, evidence paths that do not resolve against the
   supplied context, missing responses, timeouts and budget exhaustion. Nested
   object keys and array indices are validated as exact context paths. An
   incomplete pilot is not a trade signal.
4. Run Commander synthesis only when all three specialist reports pass.
5. Store the input fingerprint, model, token usage and output for replay/audit.
6. Compare against the deterministic fifteen-agent baseline on a fixed
   out-of-sample period, including fees, slippage and funding.
7. Do not promote the pilot into a live execution path based on a small sample.

## Important limitations

- The Android System tab now exposes the optional provider settings and bounded connection test. The provider remains disabled until explicitly enabled after review.
- No API call is made unless AI is explicitly enabled and a local key/model are
  configured.
- A model's confidence score is not a calibrated probability.
- The futures risk analyst only comments on supplied risk fields. It is not
  the authoritative liquidation or margin calculator.
- Current local project copy has no Git metadata. Keep verified off-device
  backups before further changes.


## Android dashboard API settings

The Android System tab exposes the optional AI provider settings. No dashboard-settings-password or encrypted-vault-password field is required in the UI. The server creates a random device-local vault key under the ignored `runtime/secrets/` directory and writes it with restrictive file permissions; exchange and AI credentials are encrypted locally, and status responses never return credential values. Do not copy the vault key or encrypted vault into source control or backups shared outside the device. Saving provider settings deliberately keeps `AI_ENABLED=false` and `AI_PROVIDER=none`; a connection test is read-only and does not enable AI or trading. Use the form only on a trusted private network; HTTP traffic on an untrusted network can expose credentials. This form is for optional AI advisory research only, not exchange trading or withdrawals.
