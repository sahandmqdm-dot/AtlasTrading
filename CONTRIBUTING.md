# Contributing

Thank you for contributing.

## Before changes
1. Discuss substantial features or architectural changes in an issue first.
2. Keep provider capabilities specific to exchange, instrument and endpoint; never infer unsupported derivatives features.
3. Prefer read-only data additions. Do not casually add account, wallet or live-order access.
4. Preserve fail-closed behavior for stale, missing, malformed or unsupported evidence.
5. Binance support is intentionally out of scope.

## Local checks
Use Python 3.12:

    python -m pytest -q
    ruff check .
    python -m compileall -q atlas core app.py
    git diff --check

## Pull requests
- Describe the user-visible change and impacted modules.
- Include tests for normal, malformed, stale and boundary cases.
- Do not commit secrets, runtime data, databases, logs or virtual environments.
- Label mocked tests and live endpoint checks clearly.
- Avoid profitability, accuracy or production-readiness claims without repeatable evidence.

## Trading safety
Research signals and paper positions are not live orders. Any proposal changing this boundary must be reviewed separately and must not silently enable execution.
