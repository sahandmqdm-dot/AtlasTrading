# Ecosystem Migration and Recovery Runbook

## Purpose

This document defines how to reconstruct the Atlas / APEX / ChartAnalyzer ecosystem on a different local Windows or Linux machine without relying on the original workstation.

This is a pinned GitHub baseline, not yet a certified full-system backup. The local workspaces must first be compared against these repository refs, and runtime databases must be backed up separately.

## Architecture and ownership

- **AtlasTrading** is the canonical market-data infrastructure and single source of truth.
- **APEX-Quant** and **ChartAnalyzer** consume Atlas through versioned contracts and APIs.
- Do not create duplicate canonical collectors in downstream applications.
- Preserve source, exchange event, receive, and processing timestamps.
- Reject stale, missing, malformed, contradictory, or unsupported evidence.
- Keep research/paper execution separated from any live-order capability.

## Pinned baseline

See `ecosystem.lock.json` for exact repository URLs, default branches, commit SHAs, visibility, CI status, and open work excluded from this baseline.

The pinned baseline currently records the three repository `main` commits as of 2026-12-18. It does **not** certify that all local-only work has been recovered.

## Access requirements

- AtlasTrading and ChartAnalyzer are public.
- APEX-Quant is private. The destination machine must authenticate to GitHub with an account that has read access to APEX-Quant.
- Never embed a personal access token in a clone URL, script, command history, repository file, or log. Use Git Credential Manager, SSH agent, or another approved credential helper.

## Clone the pinned baseline (PowerShell)

```powershell
$Root = "C:\Trading-Ecosystem"
New-Item -ItemType Directory -Force -Path $Root | Out-Null
Set-Location $Root

git clone https://github.com/sahandmqdm-dot/AtlasTrading.git AtlasTrading
git clone https://github.com/sahandmqdm-dot/ChartAnalyzer.git ChartAnalyzer
git clone https://github.com/sahandmqdm-dot/APEX-Quant.git APEX-Quant

git -C .\AtlasTrading checkout b705abba31f1f30ba9ee07e36239ea4ac862c1ab
git -C .\ChartAnalyzer checkout a55345af5e526ef504b641a70921d9f134f77d85
git -C .\APEX-Quant checkout 253f0d1ca373322d4494fb88f26c0735a8bf4466
```

The commands intentionally check out exact commits, producing a reproducible detached-HEAD baseline. For ongoing development, create local feature branches from the desired reviewed branch after verifying the baseline.

## Installation sequence

1. Install Git and the runtime versions required by each repository.
2. Read each repository README, CONTRIBUTING guide, dependency lockfiles, and environment example files.
3. Create isolated virtual environments / package installations per project; do not reuse one project environment for another.
4. Configure sanitized environment variables and service endpoints. Supply secrets only through the local secret manager or protected environment.
5. Install and validate Atlas first.
6. Verify Atlas health, Clock Authority, data-source status, schema/API contract, and read-only access.
7. Install APEX and ChartAnalyzer against the compatible Atlas API contract.
8. Run each repository documented test, lint, and build commands.
9. Keep execution in DRY_RUN / paper-only mode during initial recovery.

Do not infer dependency versions or invent startup commands when repository documentation does not specify them. Record missing setup instructions as migration blockers and fix them in the owning repository.

## Runtime data and database recovery

Git is for source code and configuration templates, not live SQLite databases or high-volume market history.

For each runtime database:
- Identify its authoritative path, owner process, schema version, and retention policy.
- Use SQLite backup API or another transactionally consistent backup method; do not copy a live database file blindly while writes are in progress.
- Record backup timestamp, source machine, database integrity-check result, schema version, and SHA-256 checksum.
- Restore into a staging path first, run integrity checks and application-level validation, then promote it.
- Keep raw historical data, derived research snapshots, logs, and caches in separately managed storage tiers.
- Do not delete the source copy until the restored copy has been validated and independently backed up.

Credentials, exchange keys, VPN credentials, and populated `.env` files must never be included in this repository or an ordinary migration archive.

## Required migration acceptance tests

- [ ] All three repositories cloned at the exact SHAs in the lock manifest.
- [ ] No required local-only source files remain outside Git.
- [ ] Dependency installation succeeds on a clean machine.
- [ ] Atlas starts and passes health, clock, and data-quality checks.
- [ ] APEX and ChartAnalyzer consume the intended Atlas contract.
- [ ] Tests, lint, and build pass for each repository.
- [ ] Database backups restore and pass integrity/application checks.
- [ ] Secrets are injected locally and are absent from Git history and logs.
- [ ] DRY_RUN, Kill Switch, and live-order boundary are verified.
- [ ] A recovery report records machine, commit SHAs, test evidence, and unresolved limitations.

## Known exclusions / unresolved items in this baseline

- Atlas PR #6 (validated market context API) is open and is not included in the pinned `main` baseline.
- ChartAnalyzer PR #84 (Windows-native runtime consolidation) is draft and is not included in the pinned `main` baseline.
- Local workspace parity has not yet been certified. Additional Windows worktrees/copies and Android/Termux operational files still require inventory and selective reconciliation.
- Database backup and clean-machine restore have not yet been executed.
- Branch protection settings were not verifiable through the current GitHub integration; do not assume they are enabled.

## Release procedure

For each ecosystem release:
1. Merge only reviewed changes after required CI succeeds.
2. Update `ecosystem.lock.json` with the exact resulting commit SHA for each repository.
3. Run the clean-machine acceptance tests.
4. Tag the manifest commit and publish a release note with the three pinned SHAs.
5. Keep the prior lock manifest and database backup until rollback validation is complete.

## Local workspace audit (2026-12-18)

The Windows primary workspaces were inspected read-only on `F:\TradingProjects`. The three primary working trees were clean, but they do not all point at the current GitHub baseline:

- Atlas local `main` is `ac2ed56579cbe3fb5540cd7e2cdee387b067a7df`, three documentation commits behind GitHub `main`.
- APEX local `main` is `85842d452a76984ad55328559ef8b6b1b221d5a9`, five documentation commits behind GitHub `main`.
- ChartAnalyzer local `feature/windows-native-runtime` is `da56eb1e7bed51d768247d88eeb655b31fad651d`; it is 372 commits ahead and five commits behind the current GitHub `main`. PR #84 therefore remains a review item, not an automatic merge.

### Additional local components requiring a separate publication decision

- `Trading-Market-Data-Contracts` contains draft exchange-neutral schemas, documentation, package skeleton and contract tests. Its Git directory is unborn (zero tracked files, 14 untracked files). It is a candidate for its own repository, but schemas must first be mapped to actual Atlas API payloads and validated by APEX and ChartAnalyzer.
- `FuturesForecastEngine` is a separate research-only component, not yet integrated with APEX. Its directory contains source/tests plus local SQLite archives and CSV research data. Source and research data must be separated before publication.
- `QuantCommandCenter` is a local dashboard/command-center component with extensive backups and runtime material. It needs security and scope review before publication; do not upload browser profiles, caches, logs, runtime state, backups or secrets.

### Android source recovery

The detached `AtlasTrading-MobileBase` worktree remains preserved. Its branch has five commits not in the current Atlas main and is behind main by fifteen commits. The validated `MarketContext` contract was selectively extracted into Atlas PR #6. The legacy `mobile_server.py` and incompatible `provider_snapshot.py` were not copied wholesale.

The `AtlasAndroidSource.zip` archive includes developer caches such as `.pytest_cache` and `.ruff_cache`; it is not accepted as a clean migration artifact. Rebuild Android deployment assets from reviewed source and a reproducible manifest instead.

### Current migration blockers

- The local primary repos need a fast-forward-only update to the latest reviewed GitHub baselines after preserving the current clean heads.
- ChartAnalyzer PR #84 requires a complete deletion inventory, parity review, security review, and full test/build validation before any merge.
- Additional local components must be explicitly classified as first-class ecosystem repositories or archived research tools before they are added to the release lock.
- Runtime databases and market-history datasets need a separate consistent backup/restore pipeline and checksum manifest.

