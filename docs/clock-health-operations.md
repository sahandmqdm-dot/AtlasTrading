# Atlas Clock Health Operations

## Scope and safety

Clock Health is an operational diagnostic for the local host clock versus the
OKX public time endpoint. It is not a time source, PIT certification, exchange
matching-engine clock proof, or execution authorization. It never enables live
trading. Keep all execution and PIT gates independent and fail-closed.

The SQLite journal is append-only through database triggers and uses a
SHA-256 hash chain to detect accidental or unauthorized record changes. This
is tamper-evident integrity, not a digital signature against an attacker with
full filesystem/database control.

## Collecting a baseline

From the Atlas repository root, run:

```powershell
.\.venv\Scripts\python.exe scripts/collect_clock_health.py --samples 2880 --interval-seconds 30
```

This requests one public OKX time sample every 30 seconds for approximately
24 hours and writes to `runtime/clock_health.sqlite3`. Use a smaller
`--samples` value for a short smoke test. The collector is opt-in and does
not run automatically. It does not read API keys or submit orders. By default,
transient transport failures, HTTP 408/429, and upstream 5xx responses are retried
up to two times with exponential backoff (1s, then 2s). Permanent HTTP errors,
invalid provider payloads, and journal validation/integrity errors are not retried.
Use `--max-retries 0` to disable retries or adjust `--retry-backoff-seconds`.

Do not run multiple collectors against the same journal as a baseline
procedure. Duplicate evidence is idempotent, but concurrent polling can
distort cadence and load the public endpoint. Preserve the journal and its
filesystem metadata when collecting a calibration dataset.

## Reading the summary

Authenticated endpoint:

`GET /api/v1/market-data/clock-health/summary?limit=2880`

The API verifies the complete journal hash chain before returning statistics.
The summary includes median offset, median absolute deviation (MAD), maximum
absolute offset, median and p95 RTT, sample span, and latest sample age.
`limit` is a sample count, not a time duration.

`POLICY_NOT_CONFIGURED` means the statistics are descriptive only.
`UNKNOWN` means no journal exists or no samples are available.
Neither state is a healthy status. No NORMAL/WARNING/CRITICAL labels are
produced until a reviewed calibration policy exists.

## Calibration requirements

Before proposing thresholds, collect multiple representative windows across
different times of day and network conditions. Review:
- sample count, gaps, total span, and latest-sample age;
- offset distribution (median, MAD, tails, and sign changes);
- RTT distribution and its relationship to offset uncertainty;
- outliers, endpoint failures, host sleep/resume, VPN/proxy changes, and
  local NTP synchronization events.

Do not derive thresholds from a single short window. Separate network latency
from clock offset uncertainty; a large RTT makes the midpoint estimate less
certain. Document the chosen policy, evidence window, rationale, and version.
A policy must not imply PIT certification or execution permission.

## Runtime activation

The API source changes require an intentional service deployment/restart before
they are available to a running process. No service restart is performed by
this development workflow. The collector can be run independently after
review, but no production runtime journal is created automatically.
