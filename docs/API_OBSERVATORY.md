# Discord REST API observatory

Version 0.12.0 adds a local observatory for Discord's documented REST surface. It combines the project's cached stable/preview OpenAPI catalogue with a deliberately small active-probe policy and a persisted history of contract changes.

## Commands

    discord-api-trace api sync
    discord-api-trace api endpoints
    discord-api-trace api endpoints --show-all
    discord-api-trace api endpoints --show-all --query channel
    discord-api-trace api observe
    discord-api-trace api observe --refresh-catalog
    discord-api-trace api observe --json
    discord-api-trace api history

The first command builds or refreshes the official stable and preview catalogue. The endpoints command lists operations eligible for the active-probe policy; --show-all includes metadata-only entries and why they are not probed. The observe command makes one bounded observation and compares the cached OpenAPI contract. Add --refresh-catalog to download the current official stable/preview specs and documentation before comparing; the desktop dashboard refreshes these sources automatically when its observation button is used. History reads prior observations without refreshing the catalogue.

## Active-probe policy

An OpenAPI operation appearing in the catalogue does not authorize the monitor to invoke it. The policy checks method, operation-level security, path parameters and a hard-coded active-probe allowlist. The current allowlist is exactly:

- GET /api/v10/gateway — a documented, unauthenticated, parameter-free endpoint that discovers the public Gateway WebSocket URL.

All other operations remain metadata-only. That includes all write methods, authenticated endpoints, routes requiring resource IDs, and public operations that have not been explicitly reviewed and added to the allowlist. Stable and preview routes are classified separately. Preview definitions remain experimental and do not silently replace stable definitions.

The observer sends one GET with a bounded timeout. It does not follow redirects, retry, send bot/user credentials, send Gateway Identify, or invoke account-scoped, undocumented or state-changing routes. A 429 is reported as rate-limited/degraded; Retry-After is recorded as metadata, not slept through or retried.

## Data retained

For the single active probe, the state store retains:

- Timestamp, HTTP method, normalized path, host, local trace ID and span ID.
- HTTP status, negotiated HTTP version, response content type, elapsed duration and received byte count.
- Whether a valid public wss://*.discord.gg Gateway endpoint was advertised. Only its validated hostname is retained.
- A strict allowlist of rate-limit fields (limit, remaining, reset delay, scope, bucket, global flag), request ID and Cloudflare Ray ID when present.

Response bodies, authorization headers, cookies, arbitrary response headers, Gateway session data, user/bot tokens and Discord account data are not persisted. The response is read only in memory to validate the JSON shape and extract the public Gateway hostname; it is discarded after the observation.

The API contract snapshot stores hashes of route-operation signatures and reusable OpenAPI component definitions, rather than retaining another full copy of the source spec. The comparison reports route/schema additions, removals and changed signatures between observations. The observation history is bounded to 1,000 entries. The API catalogue itself remains in the existing local cache.

## Local dashboard API

The installed desktop agent remains IPv4 loopback-only (127.0.0.1) and same-origin for writes. New endpoints:

| Endpoint | Method | Purpose |
|---|---|---|
| /healthz | GET | Health alias for the local agent |
| /metrics | GET | Prometheus text exposition for local HTTP handler metrics |
| /api/v1/server/metrics | GET | JSON view of request totals, status classes, methods, route counts and rolling latency |
| /api/v1/api/overview | GET | API surface summary, endpoint policy map and latest observation |
| /api/v1/api/endpoints | GET | Filtered endpoint inventory (q, limit, show_all=1) |
| /api/v1/api/history | GET | Last 100 stored observations |
| /api/v1/api/observe | POST | Trigger one bounded safe observation; JSON body may set timeout from 1 to 20 seconds |

Prometheus output includes local HTTP counters, bounded route/method/status series, rolling latency quantiles, latest Gateway availability/HTTP status/duration/rate-limit budget, OpenAPI version info and route/component drift counts. The HTTP server caps concurrent handlers at 32, rejects excess connections with 503 and Retry-After: 1, applies a 10-second socket timeout, and caps JSON request bodies at 16 KiB. API observation requests are serialized and cooled down for 60 seconds because the refresh path contacts the published specification/documentation sources. Existing loopback Host and same-origin checks remain in force. Metrics use a small route allowlist and aggregate other paths as /assets; request URLs, client addresses, headers and bodies are excluded. Rolling request-duration percentiles use a bounded 512-sample window.

## Network and measurement boundaries

The active API observation is separate from network diagnostics. It measures one REST request from the local machine and does not infer a Discord datacenter location. Existing transport diagnostics remain responsible for local DNS, TCP, UDP/STUN, ICMP, TLS, HTTP/2/3, Gateway WebSocket and route measurements. Remote multi-vantage measurements remain separately authenticated and explicitly agent-reported.

The monitor does not claim that the complete Discord API can be safely enumerated by issuing live requests. Contract coverage comes from Discord's published stable/preview OpenAPI definitions and developer documentation. Any future active probe must be reviewed as a public, read-only, parameter-free operation and added explicitly to the allowlist with regression tests.

## Design references

The feature set was informed by established observability patterns in:

- [Uptime Kuma](https://github.com/louislam/uptime-kuma) — uptime checks, protocol diversity and operator-facing status history (MIT license).
- [Gatus](https://github.com/TwiN/gatus) — endpoint condition evaluation and health-oriented reporting (Apache-2.0).
- [Prometheus Blackbox Exporter](https://github.com/prometheus/blackbox_exporter) — black-box HTTP, DNS, TCP and ICMP probing, timing metrics and Prometheus exposition (Apache-2.0).

This repository implements its own Python-native integration and does not vendor or copy their source files. Their licenses and attribution remain with their respective upstream projects. The observatory keeps Discord-specific constraints—public endpoints only, explicit request allowlisting, no user/bot credentials and no private client-route replay—as first-class policy.
