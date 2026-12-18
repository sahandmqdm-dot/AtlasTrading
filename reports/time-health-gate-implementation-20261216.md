# Atlas Local Time Health Gate — Implementation Record

Date: 2026-12-16

## Scope

Implemented a fail-closed local clock health policy for Atlas timestamp ingestion and guarded the Atlas-to-APEX snapshot export route. This is an operational timestamping control only; it does not certify point-in-time (PIT) provenance and never authorizes execution.

## Policy

The gate requires all of the following:

- Windows Time reports a synchronized state, a valid stratum (1–15), a non-CMOS source, and a successful sync no older than 300 seconds.
- At least 5 HTTPS UTC observations from the configured diagnostic provider.
- Observation window spans at least 20 seconds; latest sample age is no more than 60 seconds.
- Absolute offset is no more than 100 ms; maximum uncertainty is no more than 100 ms; maximum RTT is no more than 500 ms.
- The append-only clock evidence journal must verify before samples are evaluated.

Any missing, malformed, stale, or out-of-policy evidence fails closed.

## Code changes

- Added `atlas/market_data/time_health_gate.py`:
  - deterministic policy evaluator;
  - conservative parser for `w32tm /query /status`;
  - explicit reason codes and metrics;
  - always returns `pit_certified=false`, `pit_gate_passed=false`, and `execution_authorized=false`.
- Added authenticated API route:
  - `GET /api/v1/market-data/clock-health/gate`
  - capability `local-time-health-gate.v1`
- Guarded `GET /api/v1/research/apex-snapshot/collect` with the local time gate. A failed gate returns HTTP 503 and prevents PIT export before any exchange request.
- Added deterministic tests for thresholds, malformed evidence, W32Time parsing, authentication, and export blocking.
- Backup before editing API:
  - `atlas/api/app.py.pre_time_gate_20261216-152354.bak`

## Validation

- Focused regression: 69 passed.
- Full Atlas Git suite: 894 passed.
- Ruff on changed Python files: passed.
- Python compilation: passed.
- API 8767 restarted with the new route and health capability; health returned HTTP 200.
- Authenticated gate endpoint returned HTTP 503 / BLOCKED, as expected from current evidence.
- Snapshot export route returned HTTP 503 / LOCAL_TIME_HEALTH_GATE_BLOCKED; no export was attempted.
- Ports 8766 and 8767 are listening on loopback. Port 8766 remains on the older process; its controlled restart was refused because required credentials were absent/weak. No security checks were bypassed.
- No APEX Collector Python process was found.
- Windows Time remains unsynchronized: Leap Indicator 3, Stratum 0, Source Local CMOS Clock, Last Successful Sync Time unspecified.

## Operational disposition

- Timestamp ingestion gate: BLOCKED.
- Atlas-to-APEX PIT export: BLOCKED.
- APEX Collector: remains stopped.
- PIT certification: NOT GRANTED.
- Live trading and order submission: remain disabled.
- No system clock, timezone, firewall, NTP peer configuration, or collector process was modified.
- No Git commit, push, reset, clean, or checkout was performed.

## Remaining blocker

Restore verifiable Windows NTP synchronization or establish an independently auditable time source with a properly specified trust model. Then collect at least five fresh HTTPS observations over at least 20 seconds, re-evaluate the gate, and rerun the end-to-end export checks. HTTPS diagnostics alone are insufficient to certify PIT provenance.


## Post-deployment live diagnostic window

A further five HTTPS samples were collected into the API's actual diagnostic journal (not the isolated test database):

- 5/5 persisted; journal now verifies 11 records.
- Two samples were HIGH_RTT; observed offsets ranged approximately +209 ms to +553 ms.
- Maximum reported uncertainty was approximately 613 ms.
- Gate re-evaluation remained HTTP 503 / BLOCKED.
- Blocking reasons now specifically include unsynchronized Windows Time, CMOS/invalid stratum/no successful sync, excessive offset, uncertainty, and RTT.
- The authenticated APEX snapshot export endpoint was confirmed to return HTTP 503 / LOCAL_TIME_HEALTH_GATE_BLOCKED before any exchange snapshot request.

This confirms the guard is active and fail-closed under the actual current machine/network conditions.

## Follow-up Windows Time and NTP path diagnostics — 2026-12-17

Read-only checks on DESKTOP-PL1LVKO:

- Windows Time service is currently Running, StartMode=Manual, service status OK; registry Start=3 (Manual). This corrects the earlier assumption that it was currently stopped.
- `w32tm /query /status` still reports Leap Indicator 3 (not synchronized), Stratum 0, no successful sync time, and Source `Local CMOS Clock`.
- Current NTP client configuration is enabled with Type=NTP and configured peer `time.nist.gov,0x9`.
- `w32tm /stripchart` to both `time.nist.gov` (resolved to 132.163.97.2:123) and `time.google.com` (216.239.35.8:123) returned `0x800705B4` timeout for all three samples per peer.
- Current network profile is Public on Wi-Fi named `Galaxy A06 2558`; default route uses gateway `10.235.226.156`.
- Recent Time-Service Event ID 47 records peer-unreachable errors for previously configured public NTP peers. Event ID 158 for VMICTimeProvider states unsupported non-Hyper-V environment and is informational/expected.
- No service, registry, timezone, clock, firewall, or network settings were changed. No collector was started.

Assessment: the immediate blocker is not that the Windows Time service is stopped; it is that the machine cannot obtain NTP samples over UDP/123 on the current network path. The current evidence does not distinguish hotspot/carrier filtering from upstream/router/VPN filtering. HTTPS time diagnostics remain diagnostic only and do not substitute for an NTP-synchronized system clock or PIT certification. The Time Health Gate and APEX export fail-closed behavior remain required.
