# Live telemetry architecture

## Execution model

- `trace` collects one live sample and exits.
- `watch` repeats full service telemetry samples (default 30 seconds; minimum 15 seconds), using a start-to-start cadence.
- `agent` runs the same local ICMP/TCP measurements and uploads each sample to an authenticated multi-vantage collector.
- `collect` runs the HMAC-authenticated collector bound to `127.0.0.1`.
- `vantages` groups remote RTT, availability and packet-loss samples by agent, reported region, target and transport.
- `ping` continuously samples a selected public Discord service edge (default: Gateway, one sample per second). Windows IPv4 uses native IP Helper ICMP; Windows IPv6 and Linux/macOS use the platform `ping` utility. In `auto` mode, unavailable or blocked ICMP falls back to a clearly labelled direct TCP/443 handshake. `--mode icmp` requires ICMP, while `--mode tcp` forces TCP. `--target all` samples supported hosts in parallel, `--count N` stops after N rounds, and `--json` emits JSON lines.
- `status` renders the last sample and computes sample-based local availability and p50/p95 latency.
- `history` renders persisted incident, component, service-probe and publication events.
- `metrics` exports local telemetry plus stored remote-agent RTT and availability rollups in Prometheus text format.
- `doctor` inspects the local runtime, state directory, DNS resolver and proxy configuration without displaying credentials.
- `scan` remains independent and tracks the official changelog, developer documentation history and stable/preview OpenAPI definitions.

The live sampler probes the public web, REST, developer docs, CDN, media and invite edges concurrently. For each distinct service hostname it also records three direct TCP/443 connect samples; the two deep-history endpoints share the Statuspage host and avoid duplicate TCP samples. It then performs a short Gateway WebSocket handshake. The public Statuspage summary is sampled each cycle; deeper resolved-incident and completed-maintenance feeds refresh every five minutes with an 8-second response-read idle timeout and one clean retry. Incident and maintenance feeds refresh independently: a successful feed is retained when its sibling is unavailable, and the complete-history refresh timestamp advances only after both feeds succeed. State schema v4 migrates v1/v2/v3 without discarding previous baselines.

## Probe sequence

1. Resolve each target hostname through the shared operating-system resolver using one AF_UNSPEC call for both A/AAAA families. Transient resolver errors (including Windows WSAHOST_NOT_FOUND 11001) receive up to five bounded attempts with 0.2/0.4/0.8/1.2-second backoff; per-family TCP diagnostics reuse the resulting addresses rather than issuing separate AF_INET and AF_INET6 lookups.
2. Perform bounded HTTPS requests to Discord Web, developer docs, CDN, media proxy, invite edge and the official Statuspage summary. Each target has a body-size limit; JSON endpoints are rejected when their body is truncated or malformed.
3. On first use, call the documented `GET /api/v10/gateway`, validate that the returned WSS URL uses the official `discord.gg` domain, and cache it in local state. Reuse it for routine samples.
4. For the Gateway host, record direct TCP connect RTT separately. Open the cached Gateway WebSocket and time the WebSocket connect call separately from the wait for the JSON Hello event (opcode 10) and positive `d.heartbeat_interval`. Then issue one RFC 6455 Ping and wait up to three seconds for Pong. Report TCP connect RTT, connect-to-Hello duration, Hello wait and Ping/Pong RTT as distinct values, then close normally.
5. If the cached Gateway WebSocket cannot be established or does not yield a valid Hello, request Get Gateway once, validate/cache the new URL and make one retry. Do not send Identify or authenticate.
6. Normalize the Statuspage summary. Discover service groups and Voice-region children from the returned `group_id` relationships rather than a hard-coded region list.
7. Every five minutes, fetch the documented recent incident and scheduled-maintenance endpoints. Preserve resolved incidents, completed maintenance and the latest five public updates per record. If either history feed fails, retain the previous snapshot and retry no sooner than 60 seconds.
8. Compare current and previous snapshots. Emit events for probe-state transitions, component/group add/remove/state changes, rollup transitions, incident updates/resolution and maintenance changes.
9. Save only caller-owned state sections using a cross-process file lock and merge-safe atomic replacement. Scanner and telemetry events/state are merged instead of overwriting one another.

## HTTP request spans

Every outbound HTTP probe now receives a local trace ID and one span ID per HTTP attempt. A retryable response-read failure creates another span under the same trace ID, so a failed attempt and its successful retry remain correlated. Spans record the HTTP method, host, redacted route shape, attempt number, UTC timestamps, monotonic elapsed duration, response status/outcome, redirect count, and allowlisted response correlation/rate-limit metadata.

The IDs are local only; the monitor does not send W3C trace-propagation headers to Discord. Query strings and fragments are omitted, snowflake-like route values and opaque tokens are redacted, and request bodies, authorization headers, cookies and arbitrary response headers are never persisted. The CLI `traces` command reads the spans retained in the bounded local telemetry history. See [Request tracing](REQUEST_TRACING.md).

## Metric semantics

| Metric | Measurement origin | Meaning |
|---|---|---|
| HTTP response and latency | Local machine / configured HTTP client | End-to-end request duration; may include an HTTP proxy path |
| HTTP time to first byte (TTFB) | Local machine / configured HTTP client | Time until response headers arrive; includes the HTTP client's connection setup |
| HTTP body download duration | Local machine / configured HTTP client | Time spent reading the bounded response body after headers |
| Direct TCP connect RTT | Local machine / direct socket to a resolved IP | Time for a new TCP connection handshake to port 443; bypasses HTTP proxy settings, is not ICMP and is not server processing time |
| TCP fallback diagnostics | Local machine | A failed preferred IP followed by a successful alternate resolver answer is recorded separately from sample packet loss |
| HTTP status class | Local machine | Success, client error, server error, rate-limited, invalid JSON or transport error |
| HTTP body size | Local machine | Bytes actually read before completion or the target's configured body cap |
| Redirect chain | Local machine | HTTP status and destination host for each redirect; no query or credential values are copied |
| Retry-After and rate-limit remaining | Discord HTTP response | Safe rate-limit metadata returned by the endpoint |
| DNS addresses and duration | Local OS resolver | Addresses returned by this machine's resolver; not necessarily the resolver used by a configured proxy |
| TLS protocol, cipher and certificate expiry | Local HTTPS connection | TLS session details when exposed by the HTTP transport |
| Gateway connect duration | Local machine / WebSocket client | Duration of the WebSocket connect call, including its transport/TLS/upgrade work and any proxy behavior supported by the client |
| Gateway Hello wait | Local machine | Time spent waiting for the initial Hello after the WebSocket connect call completed |
| Gateway connect-to-Hello duration | Local machine | Connect duration plus Hello wait; excludes DNS, the separately sampled TCP probe and the following Ping/Pong sample |
| Gateway WebSocket Ping/Pong RTT | Local machine | Time for one WebSocket Ping control frame and its matching Pong response |
| Continuous `ping` RTT | Local machine / ICMP Echo or direct TCP socket | Once-per-interval ICMP Echo reply when available, otherwise a distinctly labelled TCP/443 handshake; rolling min/average/median/max/jitter and failed-sample percentage |
| Gateway URL | Local state cache | Reused between samples; refreshed only after a failed Gateway connection |
| Voice-region state | Discord Statuspage | State Discord publishes for each component under its Voice group |
| Incident and maintenance history | Discord Statuspage | Recent public incidents, resolved states, maintenance records and recent public updates |
| 24-hour availability / p50 / p95 | Local stored samples | Sample-based values for each local probe; not a provider SLA |

**Worldwide-status distinction:** the monitor reports every region and service component exposed by Discord's live Statuspage, but it does not pretend a local machine can ping each region. Regional states are Discord-reported. The public Gateway URL is not a map of voice-region hosts. Discord only supplies an actual voice server endpoint as part of a voice session; direct voice-server measurements would require a real voice-state handshake and temporary session credentials. v0.6.0 adds authenticated remote agents: each separately located host measures public Discord edges from its own network path and uploads samples to a central collector. The `vantages` command compares those node-level paths; region labels are self-reported and not verified. These measurements do not directly ping every Discord Voice region. A real per-region voice RTT measurement still requires a voice-session handshake and temporary session credentials.

## TCP connect and continuous ping

`ping` defaults to the `gateway` target and one sample per second. Windows IPv4 uses the native IP Helper API; Windows IPv6 and Linux/macOS use the platform `ping`/`ping6` executable without a shell, with numeric addresses to avoid a second DNS lookup. If ICMP is unavailable, blocked, or receives no reply, `auto` mode records the reason and measures a direct TCP/443 handshake instead. `--mode icmp` disables fallback; `--mode tcp` forces direct TCP. Each ICMP sample tries resolver-returned IPv4/IPv6 addresses in order and falls back to the next address before counting packet loss. TCP samples use the same address failover policy. Successful TCP sockets are immediately closed. Rolling statistics retain the latest 60 samples per target and transport. If a platform reports only `time<1ms`, the parser records the midpoint estimate (0.5 ms) rather than zero.

ICMP Echo RTT measures the network-layer round trip to the resolved IPv4 or IPv6 endpoint. TCP fallback measures the local machine-to-edge TCP handshake and does not include TLS, HTTP request processing, response download or Gateway application handling. HTTP checks may use a configured proxy, whereas direct TCP probes use a direct socket; the two paths are intentionally reported separately. A server may accept TCP/443 while rejecting a root HTTP request, or vice versa through a proxy.

## Multi-vantage agent and collector

See [Multi-vantage deployment](MULTI_VANTAGE.md) for a step-by-step secure configuration. Agents run the existing local `ping` measurement engine and upload compact sample records with per-node HMAC-SHA256 authentication. The signature covers the authenticated node ID, exact request timestamp, one-time nonce and JSON body; each node must use a unique secret. Requests outside the 90-second authentication freshness window are rejected; replayed nonces are persisted in the collector's SQLite database so a collector restart does not reset replay protection. Upload bodies are limited to 64 KiB, timestamps are bounded, and host/target pairs must match a fixed Discord-host allowlist. The collector listens only on `127.0.0.1`; remote agents must connect through an HTTPS reverse proxy. The collector key file contains unique per-node secrets and must be protected by the host operating system. Configure reverse-proxy rate limiting and keep node clocks synchronized.

Remote sample storage is separate from the local JSON state file, in `vantages.sqlite3`. Retention is bounded (default maximum 500,000 samples); expired replay nonces are cleaned automatically. `vantages` computes per-agent/per-reported-region rollups for ICMP and TCP independently. `metrics` emits remote Prometheus gauges alongside the existing local metrics. Region metadata is marked `agent_reported`; it is not inferred from IP or independently verified. An agent's RTT is measured to the configured public Discord service host from the agent's network and does not prove that the target is physically in the agent's reported region.

## HTTP response and rate-limit handling

- JSON responses are fully parsed only when the response stays within that target's byte limit.
- Non-JSON reachability probes read only a bounded prefix. The response is closed after the cap is reached.
- HTTP 429 responses are labelled `rate_limited`, and `Retry-After` is parsed as either seconds or an HTTP date.
- Only a small safe header allowlist is retained: server, Cloudflare Ray ID, request ID, rate-limit remaining and Retry-After. Authorization, cookies, proxy credentials and arbitrary response headers are not recorded.
- Redirect history stores status codes and hostnames, not full URLs with query strings.
- History-feed failures do not change the overall service rollup. They are reported separately and retried with bounded backoff.

## State model and retention

State schema v4 includes:

- `telemetry_latest`: last complete telemetry sample.
- `telemetry_history`: up to 2,880 local samples.
- `status_page_snapshot`: prior rollup, groups, components, active incidents and scheduled maintenance.
- `status_incident_history` and `status_maintenance_history`: recent deep-history response snapshots.
- `status_history_last_fetched_at`, `status_history_last_attempt_at` and `status_history_last_error`: refresh/backoff metadata.
- `gateway_url` and `gateway_url_fetched_at`: cached public Gateway endpoint.
- `source_health`: scanner and telemetry namespaces stored separately.
- `events`: bounded combined timeline (10,000 entries).

The publication scanner retains its existing heads, ETags, Last-Modified values, known changelog entries and stable/preview OpenAPI fingerprints.

### Concurrent writer safety

The scanner and telemetry watcher can run in separate processes. Writes use a cross-process lock and atomic file replacement. Each workflow reloads the latest document and updates only the top-level sections it owns; scanner and telemetry health namespaces are merged by prefix, and event history is deduplicated and sorted. This avoids a stale scan write erasing newer telemetry state or vice versa.

## Diagnostics and Prometheus

`doctor` reports Python/runtime details, state-file read/write access, schema version, telemetry sample count, Gateway cache presence, local DNS results and which proxy schemes are configured. It reports proxy bypass decisions for Discord hosts but never prints proxy URLs, usernames or passwords.

`metrics` prints Prometheus text exposition for:

- Current overall status and Statuspage indicator.
- Per-probe state, reachability, HTTP request latency, direct TCP connect RTT and TCP sample loss.
- Gateway WebSocket Ping/Pong RTT and 24-hour TCP/Ping percentiles when available.
- Per-component published status.
- 24-hour sample availability, p50 latency and p95 latency.
- Remote agent sample counts, availability, average/p50/p95/min/max RTT, average packet loss and last-sample timestamps, labelled by node, agent-reported region, target and transport.

The command writes metrics to stdout so it can be redirected to a Prometheus textfile collector. This release does not run an HTTP metrics server.

## Limits and failure interpretation

- Discord Statuspage can lag incidents and does not expose Discord's private internal metrics.
- A successful HTTP response proves only that the requested URL responded; it does not prove every authenticated Discord operation works.
- CDN/media roots may reject empty-root requests; a client error can still indicate that the edge responded, so those checks treat HTTP client errors below 500 as reachable.
- A successful Gateway Hello confirms the public handshake path. It does not prove any particular bot can Identify, that privileged intents are enabled, or that guild events are being delivered.
- A successful Ping/Pong is an additional local RTT sample, not a regional or Discord-internal metric.
- DNS answers depend on local resolver configuration. If an HTTP proxy is used, the actual connection may resolve the destination remotely; the DNS measurement is still labelled as the local OS resolver.
- Certificate metadata is omitted when the HTTP transport does not expose the TLS socket.
- The monitor does not access undocumented/private endpoints, authenticate as a user or bot, send intents, inspect client state or generate user-level traffic. HTTPX clients and direct TLS/DoT/WebSocket diagnostics share the verified native OS trust context and optional application CA bundle; aioquic keeps certifi's public-root baseline and adds the configured CA file/directory without disabling verification.
