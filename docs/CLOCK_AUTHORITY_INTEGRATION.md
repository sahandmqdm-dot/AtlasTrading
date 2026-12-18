# Central Clock Authority Integration

## Service boundary

Atlas is the sole Clock Authority provider for Atlas, APEX and ChartAnalyzer. Consumers read the versioned status contract:

- `GET /api/v1/market-data/clock-authority`
- schema: `atlas.clock-authority.status.v1`
- default loopback API: `http://127.0.0.1:8766`

The endpoint is read-only. It does not run probes, mutate the system clock, certify PIT, grant risk permission or authorize execution.

## Status contract

The response includes:

- journal integrity and verified record count;
- latest authority cycle and previous consensus cycle;
- per-source protocol, offset, RTT, uncertainty and independence evidence;
- consensus state and offset drift (only when two consensus cycles exist);
- source failures, policy reasons and timestamp-ingestion gate;
- explicit false values for PIT certification, execution authorization and live trading.

Consumers must require all of the following before accepting timestamped input: status `AVAILABLE`, journal integrity `VALID`, policy `PASS_FOR_LOCAL_TIMESTAMPING`, `timestamp_ingestion_allowed=true`, and consensus `CONSENSUS`. Missing, stale, malformed or blocked evidence is a hard deny.

## Consumer integration

- APEX reads the status through `apex_quant.clock_authority_client`. Its `/api/collect` and `/api/fanout` routes fail closed when central time is not ready.
- ChartAnalyzer reads the same contract before requesting candles from Atlas. Its `/api/v1/system/clock-authority` endpoint and UI expose the central status.
- ChartAnalyzer uses the existing read-only integration credential only for the Clock Authority GET route. No order, risk or mutation scopes are added.

## Runtime control

- Start the 60-second background collector: `scripts/start_clock_authority.ps1`.
- Stop only the verified Atlas runner PID: `scripts/stop_clock_authority.ps1`.
- The runner writes evidence to the append-only SQLite journal; stdout is quiet and stderr is isolated under `runtime/logs`.
- The collector is not registered for automatic start after Windows reboot. Start it again after reboot until a reviewed service/task deployment is approved.

## Current operational state

The live journal is hash-valid, but the latest cycle is blocked:

- all three configured NTP probes timed out;
- HTTPS fallback providers are intermittent; the latest cycle measured only `exchange_okx` (earlier cycles also measured `timeapi_io`), producing `FALLBACK_OBSERVATIONS_ONLY`, not a fallback consensus;
- HTTPS source independence flags remain unverified;
- Windows Time Service is running, but its last successful sync is stale (about 3.7 hours old); the reported source is `pool.ntp.org`, stratum 3, with a reported poll interval of 1024 seconds;
- the policy now adapts the sync-age window to twice the reported poll interval, capped at 1800 seconds (and never below 300 seconds); the current 3.7-hour age still exceeds that hard maximum;
- direct UDP/123 probes to the configured sources and additional Windows, Google and NIST NTP hosts timed out; a one-off probe to the current Windows reference IP `194.225.150.25` did respond, estimating the local clock about 505 ms ahead with roughly 87 ms uncertainty, but this peer is not registered as an independent authority;
- independent quorum is absent.

Do not run `w32tm /resync` or change Windows time-service settings without explicit operator approval. The observed blocker is consistent with outbound NTP/UDP reachability plus stale Windows synchronization; it is not evidence that the host clock should be changed blindly.

Therefore timestamp ingestion remains blocked. Do not set any source's independence flag to true without documented operator/network ownership evidence and a reviewed independence audit.

## Safety

The host clock is not changed automatically. PIT certification, risk authorization, order submission and live trading remain disabled. Git commit and push are operator-controlled.
