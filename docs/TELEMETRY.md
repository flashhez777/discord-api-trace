# Live telemetry architecture

## Execution model

- trace collects one sample and exits.
- watch repeats the same live sample at a configurable interval (default 30 seconds; minimum 15 seconds).
- status renders the last sample and computes rolling local availability/latency statistics.
- history renders persisted incident, component and probe state transitions.
- scan is independent and continues to track the official changelog, developer documentation history and stable/preview OpenAPI definitions.

The live sampler probes targets concurrently, then performs one short Gateway handshake using the URL returned by the REST API. Results are saved in the same versioned state file as the publication scanner. State schema v3 migrates schema v1 and v2 without discarding existing scan baselines, validators or events.

## Probe sequence

1. Resolve each target hostname with the operating-system DNS resolver and record the A/AAAA answers and elapsed time.
2. Perform a bounded HTTPS request to Discord Web, REST Gateway discovery, developer docs, CDN, media proxy, invite edge and the official Statuspage summary endpoint.
3. On the first sample, call GET /api/v10/gateway and validate that the WSS hostname is discord.gg or a subdomain of it. Cache that URL in local state; do not re-fetch it during routine successful samples.
4. Open the cached public WebSocket, receive a JSON Gateway Hello event (opcode 10), validate d.heartbeat_interval, then close normally. If the cached connection fails, call Get Gateway once and retry with the refreshed URL. Do not send Identify or authenticate.
5. Normalize the Statuspage summary dynamically. Preserve page rollup, leaf components, group relationships, Voice-region children, incidents and scheduled maintenance.
6. Compare the sample with the previous sample and emit events for probe-state transitions, status rollup/component transitions, new or updated incidents, and maintenance changes.
7. Save the latest sample and rolling sample history atomically.

## Metric semantics

| Metric | Measurement origin | Meaning |
|---|---|---|
| HTTP response and latency | Local machine | Reachability of the selected public URL through this machine's configured network |
| DNS addresses and duration | Local OS resolver | Addresses returned by this machine's configured DNS path |
| TLS protocol, cipher and certificate expiry | Local HTTPS connection | TLS session details when available from the HTTP transport |
| Gateway Hello latency | Local machine | Time to establish WSS and receive Discord's first Gateway Hello |
| Gateway URL | Local state cache | Reused between samples; refreshed only after a failed WebSocket connection, following Discord's documented Get Gateway guidance |
| Voice-region state | Discord Statuspage | State Discord publishes for each component under its Voice group |
| Incident and maintenance records | Discord Statuspage | Public incident/maintenance announcements |
| 24-hour availability / p50 / p95 | Local stored samples | Sample-based values for each local probe; not a provider SLA |

**Worldwide-status distinction:** the monitor reports all regions exposed by Discord's live Statuspage, but it does not pretend a local machine can ping each region. Regional states are Discord-reported. Direct multi-region RTT needs separate remote agents, which are outside this release.

## State model and retention

- Latest telemetry sample: telemetry_latest.
- Local sample history: telemetry_history, capped at 2,880 samples (48 hours at a one-minute interval; fewer hours at the default 30-second interval).
- Statuspage baseline: status_page_snapshot.
- Source health: source_health, per probe and per publication source.
- Event stream: events, capped at 10,000 entries.
- Publication scanner data (heads, etags, last_modified, known_updates, spec_snapshots) is preserved unchanged by the schema migration.

A first sample establishes a baseline and does not create false historical outage events. A later change is logged with the detected timestamp and the source record/link when available.

## Limits and failure interpretation

- Discord Statuspage can lag an incident or omit metrics it does not publish.
- A successful HTTP response proves only that the requested URL responded; it does not prove every authenticated Discord operation works.
- CDN/media roots may reject empty-root requests; client errors can still mean the edge is reachable, so these checks use transport response as reachability rather than content validation.
- A Gateway Hello proves the public handshake path is reachable. It does not prove a specific bot can Identify, that privileged intents are enabled, or that guild events are being delivered.
- DNS answers depend on local resolver configuration. IPv4/IPv6 reachability is ultimately reflected by the HTTP connection, not guaranteed by the presence of DNS records.
- Certificate metadata is omitted when the transport does not expose the TLS socket.
- The monitor does not access undocumented/private endpoints, authenticate as a user or bot, send intents, inspect client state, or generate user-level traffic.
