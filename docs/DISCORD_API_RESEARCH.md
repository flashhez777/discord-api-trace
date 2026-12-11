# Discord API research notes

**Monitoring architecture update:** 11 December 2026  
**Scope:** Public Discord Developer Platform API, Gateway, interactions, OAuth2, permissions, and source-monitoring strategy.

This document is a technical research index, not a promise that Discord's API behavior remains unchanged. Discord's live official documentation and changelog should be checked before shipping API-facing changes.

## Source hierarchy

1. Discord's Developer Changelog is the primary signal for announced platform changes.
2. The official `discord/discord-api-docs` repository captures changes to Discord's public developer documentation. A commit can be editorial, example-only, or behavioral; inspect its diff before classifying it.
3. Discord's `discord-api-spec` repository contains a standard OpenAPI file and a separate preview file. The repository warns that the public preview may change without notice and directs developers to follow the docs when they disagree.
4. Wrapper libraries, community posts, and issue threads can help find edge cases but are not authoritative statements of platform behavior.

## Current publication scanner behavior (v0.7.3)

Discord API Trace performs read-only GET requests to public source material and stores compact local state.

- **Changelog:** Parses structured MDX `<Update>` blocks, including multiline and brace-delimited attributes, quoted strings, the `rss` object, tags, and fallback Markdown headings/descriptions.
- **Documentation history:** Polls up to 100 recent commits. When the saved head remains in that window, it uses GitHub's compare endpoint to capture changed file paths and change counts.
- **OpenAPI stable source:** Reads `specs/openapi.json` and creates fingerprints for each HTTP operation and reusable API component.
- **OpenAPI preview source:** Independently reads `specs/openapi_preview.json`. Its baseline and events are kept separate from the stable spec.
- **Change classification:** Added, removed, or changed definitions are emitted as events. Removed routes and selected reusable components receive a `potentially-breaking` review priority; added definitions are `new-surface`; other modifications are `review`. These labels are heuristics, not formal semantic-versioning or compatibility guarantees.
- **State:** Stores source validators, heads, fingerprints, health, and bounded event history. State schema v1, v2 and v3 migrate to v4 without discarding the previous changelog IDs, repository heads, validators, or event history.
- **Logging:** Console diagnostics go to stderr. Structured JSON records are written to a rotating log file by default; HTTP retries, rate limits, source errors, and scan summaries are recorded.
- **Installers:** Windows PowerShell and the Linux/macOS Bash installer verify the published ZIP SHA-256 manifest, create an isolated Python 3.11+ environment, install and validate the CLI, and can launch GitHub onboarding followed by the live monitor. Node.js/npm are development tooling only, not monitor runtime prerequisites.

### Publication scanner detection boundaries

The changelog/docs/OpenAPI scanner monitors public artifacts, not a complete Discord API conformance test. It cannot infer when a staged rollout reaches every application, detect undocumented internal changes, or guarantee that a spec diff corresponds to production behavior. A docs commit may change prose without changing API behavior. The OpenAPI specification has known limitations and can diverge from the documentation.

A history-gap warning is emitted when a saved documentation/spec commit head is outside the 100-commit fetch window. A source's validators and baseline advance only after that source fetch and parse succeeds.

## Current live telemetry behavior (v0.7.3)

Live telemetry is separate from the publication scanner:

- **Web/API:** Checks Discord Web and the documented unauthenticated Get Gateway REST endpoint.
- **Gateway:** Measures direct TCP/443 connection RTT to the returned Gateway host, times the WebSocket connect call separately from the Hello wait (opcode 10), validates the advertised heartbeat interval, measures one WebSocket Ping/Pong RTT, and closes without sending Identify.
- **HTTP/TLS transport:** Uses verified HTTPS with HTTPX environment proxy and CA configuration intact, explicit connect/read/write/pool timeouts, a bounded keep-alive pool, and small bounded retries for idempotent GET connection failures before response headers. Statuspage incident and maintenance feeds receive a longer connect/read window and two retries; HTTP 429 responses are not retried automatically.
- **Documentation/CDN/media/invites:** Measures local HTTPS/DNS/TLS reachability for the public Discord sites and direct TCP/443 handshake RTT to the resolved service edge. A dedicated CDN probe requests the public Discord Developers server icon as animated AVIF (`.avif?size=64&animated=true`) and verifies both the `image/avif` content type and the ISO BMFF AVIF file-type brand.
- **Continuous ping:** Provides true ICMP Echo measurements with a one-second default cadence, target selection (Gateway, REST host, Web, CDN, media proxy, invite edge, Statuspage, docs or all), optional finite count, JSON-lines output and rolling min/average/median/max/jitter/failed-sample statistics. Windows IPv4 uses the native IP Helper API; Windows IPv6 and Linux/macOS use the native ping utility. Auto mode uses clearly labelled direct TCP-connect RTT fallback when ICMP is unavailable or blocked; forced ICMP does not silently fall back.
- **Statuspage:** Reads the public Statuspage summary endpoint and dynamically enumerates status components, groups, Voice-region children, active incidents and upcoming maintenance. It also polls the documented incidents and scheduled-maintenance history endpoints every five minutes to retain resolved incidents and completed maintenance.
- **Change detection:** Detects local probe transitions, Statuspage rollup/component transitions, and new or updated incident/maintenance entries.
- **Multi-vantage:** Optional remote agents reuse the same ICMP-first/TCP-fallback probe engine and send HMAC-authenticated samples to a loopback-only collector behind an HTTPS reverse proxy. Per-agent keys are unique, timestamp/nonce replay protection is persistent, and SQLite retention is bounded. Agent-reported region labels are never presented as verified geolocation.
- **Metrics:** Stores HTTP request latency, TTFB, body-download duration, direct TCP connect RTT and Gateway Ping/Pong RTT independently in rolling samples. Status reports p50/p95, packet-loss percentage and historical RTT. Prometheus exports local and remote-vantage metrics plus upstream rate-limit retry delays.
- **Console UX:** `watch` renders a single refreshing Rich dashboard without startup banners, per-probe INFO log spam, or cadence chatter. Detailed diagnostics remain in the rotating JSON log file. The packaged Discord icon is applied to classic Windows console windows where supported.
- **State:** Schema v4 stores telemetry, history-feed baselines, Gateway cache and scanner state. Cross-process locking and merge-safe atomic writes prevent concurrent scanner/telemetry processes from clobbering each other's changes.

### Reliability and diagnostics

HTTP response bodies are bounded by per-target byte caps. JSON payloads are parsed only when complete; truncated or malformed responses are marked degraded. HTTP 429 responses retain a rate-limited classification, `Retry-After` seconds (falling back to the documented JSON `retry_after` field), and route bucket/scope/global/reset metadata including fractional `X-RateLimit-Reset-After` seconds. Redirect metadata is reduced to status code and destination host to avoid persisting query strings or credentials.

The optional `doctor` command checks the local Python runtime, state read/write access, DNS and proxy configuration. It reports proxy schemes and bypass decisions only, never proxy URLs, usernames or passwords. JSON watch output is one compact object per sample on stdout, while operator notices remain on stderr. The sample interval is measured start-to-start rather than adding probe execution time to the configured interval.

### TLS, proxies and network recovery

HTTP requests continue to use normal certificate and hostname validation. HTTPX environment proxy settings remain enabled, including `HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY`, `NO_PROXY`, `SSL_CERT_FILE` and `SSL_CERT_DIR`. A TLS interception proxy must have its issuing CA trusted by the local runtime; the monitor never sets `verify=False`.

The transport distinguishes connect, read, write and connection-pool timeouts. The global probe client uses 12-second connect, 20-second read, 10-second write and 10-second pool limits with a 16-connection bounded pool. Statuspage incident and maintenance history use 20-second connect and 30-second read limits, with at most two retries for connection/TLS/proxy setup errors before response headers. Retries are only used for idempotent GET requests; response-body failures and HTTP 429 responses are not retried.

A common cause of HTTPX's `_ssl.c:1130: The handshake operation timed out` is an `HTTPS_PROXY` value using an `https://` scheme when the proxy listener only supports plain HTTP CONNECT. In that case the proxy URL scheme should be `http://` (for example `http://proxy-host:port`); the connection to the Discord destination remains HTTPS and certificate-verified. This is not a universal diagnosis: VPNs, firewalls, interception certificates, routing, DNS, IPv4/IPv6 paths, server-side load and local clock/CA problems can also cause TLS failures. Use `discord-api-trace doctor` and [network/TLS troubleshooting](NETWORKING_TROUBLESHOOTING.md) to investigate. Never paste proxy URLs or credentials into issue reports.

### Worldwide telemetry boundary

Voice-region states come from Discord's own public Statuspage. DNS, direct TCP/443 connect RTT, HTTP timings, TLS and Gateway WebSocket Ping/Pong RTT are measured from the machine running the monitor. ICMP Echo RTT uses the native Windows IP Helper path for IPv4, the native ping utility for Windows IPv6 and Linux/macOS, and a separately labelled direct TCP-connect fallback in auto mode when ICMP is unavailable or blocked. TCP connect RTT is not an ICMP Echo measurement and does not include application/server processing time.

A single PC cannot directly measure the latency of every Discord point of presence. The public Statuspage component list does not expose a probeable host per voice region. A live voice endpoint is returned only after a voice-state update and is tied to a voice session identifier and temporary server token; connecting to it requires the voice protocol's Identify handshake. This monitor does not claim per-region voice-server RTT. Independent multi-vantage edge RTT requires agents in remote locations; genuine voice-region RTT would require a separately designed authenticated voice-session probe and explicit session lifecycle handling.

The official Statuspage may lag an event and does not expose Discord's private internal metrics. A successful Gateway Hello confirms that the public handshake path is reachable, not that any particular bot can Identify, that privileged intents are enabled, or that guild event delivery works.

### Statuspage history endpoints

Discord's public Status API documents a recent incident-history feed and a scheduled-maintenance history feed in addition to the live summary. The monitor consumes:

- `/api/v2/incidents.json` for recent incidents, including resolved/postmortem records.
- `/api/v2/scheduled-maintenances.json` for recent planned maintenance, including completed records.

These are slower history sources, not health probes. They refresh every five minutes; failed attempts are retried no sooner than 60 seconds. A history-feed outage is surfaced as a source error but does not lower the overall service health indicator.

## Core API surface reference

### HTTP REST API

- Discord's API is versioned. The API reference documents the API base and versioned request paths, such as `/api/v10`.
- Treat endpoint response schemas, permission requirements, error behavior, and deprecation notes as part of the contract.
- Avoid relying on undocumented or private endpoints. Live telemetry probes only the documented public Get Gateway endpoint; publication scanning tracks public source changes.

### Rate limits

- REST rate limits can be route-specific and global. Do not hard-code a fixed per-route request count.
- Use response metadata such as `X-RateLimit-Bucket`, `X-RateLimit-Remaining`, `X-RateLimit-Reset-After`, `Retry-After`, and documented scope indicators.
- On HTTP 429, honor the returned retry delay and distinguish global, shared, and user-related scopes.
- Gateway connection and Identify concurrency limits are distinct from REST request limits.
- GitHub's unauthenticated REST API limit is 60 requests per hour per originating IP. The publication scanner uses two commit-feed calls per scan and keeps its polling interval separate from live telemetry. The optional GitHub token is used only for api.github.com.
- Live telemetry polls Discord's public endpoints at a default 30-second interval (minimum 15 seconds); use reasonable intervals and avoid duplicate high-frequency monitors.

### Gateway

- The Gateway is a persistent WebSocket event interface. Its lifecycle includes connection negotiation, Hello/heartbeat, Identify, Ready, reconnect, and Resume paths.
- Live telemetry performs an unauthenticated GET /api/v10/gateway on first use, caches the returned WSS URL, opens it, validates the first Hello (opcode 10) and heartbeat_interval, then closes normally. It refreshes the cached URL only after a failed connection. It does not send Identify, authenticate, request intents, or subscribe to events.
- Intents determine which event families an application receives. Privileged intents may require enablement or approval.
- Gateway connection and Identify concurrency limits are distinct from REST request limits.
- A bot should request only the intents and permissions it actually needs.

### Interactions and webhooks

- Interaction delivery can occur over the Gateway or through HTTP interactions endpoints, depending on the integration setup.
- An interaction's initial response must be sent within the documented acknowledgement window; the documented deadline is 3 seconds. Follow-up interaction tokens have a limited lifetime (documented as 15 minutes).
- HTTP-delivered interaction/webhook requests include signature metadata. Validate `X-Signature-Ed25519` and `X-Signature-Timestamp` against the raw request body before trusting the payload.
- These timing and signature rules are security-sensitive; verify the current docs when changing a production receiver.

### OAuth2 and permissions

- OAuth2 scopes describe what an authorization grants; Discord guild and channel permissions are a separate authorization layer.
- Keep bot tokens, OAuth2 access tokens, refresh tokens, and application secrets out of source control, telemetry, logs, and issue reports.
- Use narrowly scoped authorization flows and the current documented state/PKCE and issuer-validation guidance.
- Do not assume a token or scope bypasses guild roles, channel overwrites, or endpoint-specific permission requirements.

### Data models and components

- Discord API payloads are evolving JSON models. Treat optional and unknown fields defensively.
- Components, embeds, attachments, activities, and interaction payloads may have independent feature and version constraints.
- Distinguish public documentation changes from actual platform rollout dates: a docs update may clarify existing behavior or document a staged rollout.

## Upstream Discord documentation and API-spec audit (11 December 2026)

The current audit uses the official [`discord/discord-api-docs`](https://github.com/discord/discord-api-docs) repository for behavior and changelog announcements, and [`discord/discord-api-spec`](https://github.com/discord/discord-api-spec) for stable and preview OpenAPI structure.

### Current source contracts verified

- The API reference continues to identify API v10 as the currently documented OpenAPI version. The official spec repository contains separate `specs/openapi.json` (stable) and `specs/openapi_preview.json` (preview) files. The repository explicitly warns that the public preview can change without notice and that developer documentation takes precedence when the two disagree.
- The current rate-limit guide defines `X-RateLimit-Reset` as an epoch timestamp in seconds; `X-RateLimit-Reset-After` and JSON `retry_after` as delays in seconds that can include fractions; and the `Retry-After` header as the preferred retry signal. The monitor now captures the route bucket, scope, global flag, limit, remaining count, reset epoch, reset-after delay, and JSON fallback when a response is HTTP 429.
- The December 4, 2026 changelog documents AVIF image output on Discord's CDN, including animated AVIF when `?animated=true` is requested. The probe uses a current public Discord Developers guild-icon asset rather than an expired sample-avatar hash or the default-avatar endpoint (which is documented as PNG-only). It verifies the returned media type and the AVIF ISO BMFF `ftyp` brand, so an HTML/error body that happens to carry an AVIF MIME type cannot pass.
- The December 10, 2026 changelog introduces age-restricted application labels and retires the separate Activities age-gate toggle. This is a Developer Portal/application-policy change, not a public unauthenticated telemetry endpoint; the publication scanner is the appropriate way to surface it.
- The November 16, 2026 channel-obfuscation rollout documents that HTTP `GET /guilds/{guild.id}/channels` omits channels the bot cannot view, while Gateway dispatches can contain obfuscated channel fields and the `CHANNEL_OBFUSCATED` flag. This affects authenticated bot/application consumers and does not change this monitor's unauthenticated Get Gateway probe.
- The documentation scanner continues to treat changelog, documentation commits, stable OpenAPI, and preview OpenAPI as independent source feeds. Preview-only changes must not be presented as stable API behavior, and documentation announcements must not be mistaken for proof of rollout completion.

### Applied implementation improvements

- Parse the body of a bounded HTTP 429 response only to recover Discord's documented `retry_after` fallback when the header is absent.
- Validate rate-limit numeric values as finite and non-negative before storing them.
- Export the measured retry delay as `discord_api_trace_probe_retry_after_seconds` for Prometheus.
- Validate CDN AVIF responses using both the expected `image/avif` MIME type and the ISO BMFF `ftyp` brand, with regression coverage for expired assets and misleading content types.
- Increase bounded HTTPS connect/read/pool timeouts, add safe pre-header retries for history-feed GETs, preserve certificate verification and proxy/CA environment behavior, and provide actionable proxy-handshake diagnostics.
- Replace watch startup/INFO chatter with a compact refreshing Rich dashboard and bundle the Discord icon for classic Windows console windows.
- Add a Linux/macOS installer that mirrors Windows first-run GitHub authorization and monitor launch behavior without storing GitHub access tokens.

## Primary references

- [Discord API Reference](https://docs.discord.com/developers/reference)
- [Discord Rate Limits](https://docs.discord.com/developers/topics/rate-limits)
- [Discord Gateway](https://docs.discord.com/developers/events/gateway)
- [Discord Interactions](https://docs.discord.com/developers/interactions/receiving-and-responding)
- [Discord OAuth2](https://docs.discord.com/developers/topics/oauth2)
- [Discord official developer docs source](https://github.com/discord/discord-api-docs)
- [Discord OpenAPI spec README and caveats](https://github.com/discord/discord-api-spec#readme)
- [GitHub REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)
- [Discord changelog](https://docs.discord.com/developers/change-log)
