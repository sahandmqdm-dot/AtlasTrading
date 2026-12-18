# Atlas Clock Authority

This package collects and evaluates clock evidence. It is intentionally not an OS
time synchronizer and cannot authorize PIT certification, order submission, or live trading.

## Components
- Registry: source identity, protocol, trust class and independence group.
- NTP probe: validates LI/version/mode/stratum/originate timestamp and computes
  offset/delay from the four NTP timestamps. It never sends clock-control packets.
- HTTPS/exchange probes: use monotonic RTT, validate payload shape, reject wall-clock
  steps during a probe, and optionally accept an explicitly configured HTTPS proxy.
- Consensus: median/MAD outlier handling and one observation per independence group.
- Policy: requires Windows Time synchronization, independent quorum, NTP evidence,
  and bounded offset/uncertainty. Timestamping pass is not PIT certification.
- Journal: append-only SQLite hash chain with tamper verification.
- Supervisor: source failures are isolated and persisted; other sources continue.

## Safety boundary
No module calls the Windows time resynchronization command, changes Windows Time
configuration, sets the system clock, accesses private exchange APIs, or submits orders.
A healthy clock is only one precondition for trustworthy event timestamps. PIT eligibility
still requires independent validation of source timestamps, receipt timestamps, sequence
integrity, venue lineage and data freshness.

## Current limitations
The registry is a reviewed starting set, not a claim that every endpoint is reachable
or independent in every network environment. Independence groups must be audited
against operator, ASN, hosting and upstream time source before production use.
HTTPS time is secondary evidence and cannot substitute for NTP protocol validation.
The Windows Time status parser and existing legacy gate are not silently replaced.
