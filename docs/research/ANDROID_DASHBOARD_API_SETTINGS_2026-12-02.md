> **Historical snapshot (2026-12-02):** The password-entry and manual vault-migration flow described below has been superseded. The current Android System UI does not request a dashboard-settings password or encrypted-vault password; the server creates a device-local vault key under ignored `runtime/secrets/`. Do not follow the older password-setup instructions in this report for the current build.

# Android dashboard API settings upgrade — 2026-12-02

## Delivered
- Added provider selector for Google Gemini, OpenAI, Anthropic Claude, and Disabled.
- Added editable model ID field with provider-specific suggestions.
- Added a password-protected, same-origin connection test endpoint. It calls each provider's read-only model catalogue API with an 8-second timeout and reports whether the selected model is listed for that credential.
- Added provider-specific local key storage (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`) and model settings in `.env`.
- Settings status reports only provider, model, and configured boolean; never returns API key material.
- Existing Futures API priority dropdown persists and controls primary-first order with failover.

## Safety boundaries
- Saving credentials does not enable AI execution. `AI_PROVIDER=none` and `AI_ENABLED=false` remain enforced.
- Connection test is read-only and does not send trading instructions or market data to the AI provider.
- No exchange credentials are accepted in this panel.
- `.env` writer retains atomic replacement and mode `0600`.
- Dashboard is served over HTTP on a private LAN; use only on a trusted network. Basic Auth and dashboard settings password are both required on LAN routes, but HTTP does not encrypt credentials in transit. Do not expose the port to the public internet.

## Not yet delivered
- OpenAI and Anthropic are not yet wired into Atlas agent execution/router. This change only stores credentials and validates API/model access.
- Gemini remains the only provider adapter in the current AI router; AI remains disabled until a separately reviewed provider integration and explicit enablement.
- Model suggestions are convenience defaults; provider model catalogue is authoritative during connection testing.


## Exchange credential vault extension
- Added exchange credential management for Bitget, OKX, Bybit, Nobitex, and Ramzinex.
- API key/token, secret, and exchange passphrase fields are masked in the UI.
- Credentials are encrypted in `runtime/secrets/exchange-vault.json.enc` using PBKDF2-HMAC-SHA256 (600,000 iterations), AES-256-CBC with random IV, and HMAC-SHA256 encrypt-then-MAC. The vault password is never persisted. Directory/file permissions are 0700/0600 and writes are atomic.
- Non-secret status metadata is stored separately; status APIs never return credential material.
- Bitget, OKX and Bybit can be checked against signed read-only account endpoints. Tests return only authentication status and never retain account balances.
- Nobitex and Ramzinex credentials may be encrypted and stored, but private endpoint testing is deliberately disabled until official authenticated endpoint contracts are verified. No guessed endpoints are called.
- No exchange order, transfer, or withdrawal API is called; credentials are not connected to agent execution.
- Use exchange keys with read-only account permissions, no trading/withdrawal permissions, and IP restrictions wherever supported.

- Sensitive settings POST endpoints reject remote LAN clients and accept only loopback or the Android host IP, keeping exchange and AI credential submissions on the Android device rather than sending them from another LAN computer.


## Shared encrypted vault for AI and exchange credentials
- Gemini, OpenAI and Anthropic API keys are now stored under `ai:<provider>` entries in the same encrypted vault as exchange keys. Model IDs and non-secret preferences remain in `.env` / metadata.
- The AI settings form has a shared vault-password field. Saving a provider key encrypts it first; only after the encrypted vault and non-secret metadata are written is the corresponding legacy plaintext `.env` key removed.
- A one-click legacy migration action imports every discovered Gemini/OpenAI/Anthropic key into the encrypted vault, preserves existing exchange-vault entries, and removes all legacy plaintext API-key lines only after the encrypted write succeeds.
- If vault unlock/encryption fails, the migration stops and leaves `.env` unchanged. The settings status reports only which providers have legacy plaintext keys; it never returns key contents.
- AI execution remains disabled (`AI_PROVIDER=none`, `AI_ENABLED=false`). This migration does not unlock credentials into an AI runtime or activate model calls. A separately reviewed short-lived in-memory vault-unlock lifecycle is required before any agent can consume the encrypted credentials.
- Existing AI keys are not automatically migrated in the background because the vault password must be chosen by the user and is never persisted. Open System → AI API Configuration on the Android device, enter the dashboard password and a new 16+ character vault password, then use **Migrate legacy .env keys**. Use that same vault password for future exchange credentials.
