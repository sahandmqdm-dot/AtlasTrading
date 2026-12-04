# Security Policy

## Status
Atlas Trading AI is experimental research software. No formal release support schedule is established.

## Reporting
Please do not publish exploitable vulnerability details in a public issue. Use GitHub private vulnerability reporting (if enabled) or contact the maintainer privately. Include affected files/version, impact, reproduction steps and mitigation suggestions if available.

Never include API keys, passwords, tokens, wallet secrets, personal information or exchange account data.

## Security boundaries
- Never commit .env, credentials, API keys, private keys, account exports, logs, databases or sensitive screenshots.
- Keep live order execution disabled. Changes to execution safety require a separate security design review and explicit authorization.
- Treat public market-data responses as untrusted; validate payloads, symbols, timestamps, units and numeric ranges.
- Do not expose the dashboard publicly without authentication, TLS, rate limiting, secrets management and deployment hardening.
