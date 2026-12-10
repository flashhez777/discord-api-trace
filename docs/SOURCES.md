# Source policy

Discord API Trace separates **live service telemetry** from **published API-change tracking**. Each source is labelled so Discord-reported service state is not confused with measurements taken from the monitor's own network.

## Live service telemetry

### Discord Statuspage

- Public summary endpoint: <https://discordstatus.com/api/v2/summary.json>
- Human-readable status: <https://discordstatus.com/>
- Recent incident history: <https://discordstatus.com/api/v2/incidents.json> (Discord Statuspage's most recent incident records, including resolved/postmortem states).
- Scheduled-maintenance history: <https://discordstatus.com/api/v2/scheduled-maintenances.json> (recent maintenance records, including completed states).
- The summary exposes the page-level status indicator/description, service components, component groups, unresolved incidents, upcoming/in-progress maintenances and component update times.
- The two history endpoints expose recent incident and scheduled-maintenance records, including resolved/completed records. The monitor refreshes these feeds every five minutes and uses a 60-second minimum retry delay after a failed refresh.
- Components are discovered from the returned JSON. The monitor follows the published group_id relationship and identifies children of the Voice group as Discord-reported Voice regions.
- A component's reported state is authoritative only as a statement of what Discord has published on its Statuspage. It is not a direct measurement of packet loss, RTT, or service health from every end-user location.

### Discord REST API and Gateway

- Public API base and version: <https://discord.com/api/v10>
- Get Gateway endpoint: <https://discord.com/api/v10/gateway>
- Gateway documentation: <https://docs.discord.com/developers/events/gateway>
- The monitor performs an unauthenticated GET /gateway on the first sample, validates and caches the returned WSS URL against the official discord.gg domain, opens a WebSocket connection, and waits for the documented Hello event (opcode 10). It reuses the cached URL and requests a fresh one only when a WebSocket connection fails.
- It validates heartbeat_interval, sends one RFC 6455 Ping and measures the matching Pong RTT when supported, then closes the WebSocket normally. It does not send Identify, authenticate, request intents, subscribe to guild events, or access user/bot account data.

### Local network vantage

| Target | Signal |
|---|---|
| <https://discord.com/> | Web HTTPS response, redirect and latency |
| <https://discord.com/api/v10/gateway> | REST reachability and Gateway discovery |
| Gateway WSS URL returned by Discord | WebSocket connection, Hello latency and one Ping/Pong round-trip |
| <https://docs.discord.com/developers/reference> | Developer docs HTTPS availability |
| <https://cdn.discordapp.com/> | CDN edge HTTP/DNS/TLS availability |
| <https://media.discordapp.net/> | Media proxy HTTP/DNS/TLS availability |
| <https://discord.gg/> | Invite edge HTTP/redirect availability |
| Resolved Discord service host on TCP/443 | Direct TCP connection-handshake RTT, independent of HTTP proxy configuration |
| Gateway WSS host returned by Discord | Direct TCP/443 connect RTT plus separate WebSocket connect/Hello/Ping timings |

DNS A/AAAA answers and resolver duration are queried using the local operating system resolver. Direct TCP connect latency is measured by making a real socket connection to a resolved IP address on port 443 and immediately closing it. The probe tries addresses in resolver order and falls back to the next returned address if the preferred one fails. It records handshake duration, jitter and failed sample percentage. This is **TCP connect RTT, not ICMP Echo**; it does not measure application processing time or HTTP download time.

HTTP latency is measured by the local HTTP client and may use a configured HTTP proxy. Direct TCP connect probes use a direct socket, so they intentionally measure a different path when a proxy is configured. HTTP time-to-first-byte and response-body download duration are also kept separate. TLS protocol/cipher and certificate expiry are included only when exposed by the HTTP transport. HTTP bodies are bounded by per-target byte caps; truncated JSON is not parsed. HTTP 429 responses retain parsed Retry-After and rate-limit remaining metadata.

The `ping` command continuously samples the selected Discord service edge once per second by default. On Windows, auto mode measures true IPv4 ICMP Echo RTT through Windows IP Helper, falling back to direct TCP/443 if ICMP is unavailable; Linux/macOS use the labelled TCP fallback in this release. Forced ICMP mode does not fall back, and forced TCP mode bypasses ICMP. It supports the Gateway, REST host, Web, CDN, media proxy, invite edge, Statuspage and developer docs host, as well as an all-target mode. JSON mode emits one record per sample with the actual transport, fallback reason and rolling statistics.

These metrics describe the network path from the machine that runs Discord API Trace. They are **not global probe results**. A single PC cannot calculate RTT from all Discord regions. Voice-region states are Discord-published Statuspage components. A live voice server endpoint is only disclosed as part of an actual voice session and requires the session's temporary credentials; this monitor does not claim per-region voice-server RTT. Real multi-vantage latency requires agents running on remote machines in those regions and a separate aggregation layer.

## Public API-change sources

The scan command retains the original changelog and OpenAPI tracking workflow.

1. **Discord Developer Changelog** — <https://docs.discord.com/developers/change-log> and its published MDX source at <https://raw.githubusercontent.com/discord/discord-api-docs/main/developers/change-log.mdx>. Structured Update entries are treated as primary published announcements.
2. **Discord Developer Documentation repository** — <https://github.com/discord/discord-api-docs>. The monitor reads the 100 newest commits and uses GitHub's compare endpoint to enumerate changed file paths when the previous head remains in the returned history window. A commit can be editorial, example-only or behavioral.
3. **Stable OpenAPI document** — <https://raw.githubusercontent.com/discord/discord-api-spec/main/specs/openapi.json>. Structural fingerprints cover operations and reusable API components.
4. **Preview OpenAPI document** — <https://raw.githubusercontent.com/discord/discord-api-spec/main/specs/openapi_preview.json>. Kept separate from stable because the preview specification may contain experimental API features.

Discord describes the OpenAPI repository as a public preview and directs developers to follow the official docs when the spec disagrees. A structural diff is evidence that the published spec changed, not proof that a feature shipped or that every client experiences it.

## Confidence and interpretation

| Label | Meaning |
|---|---|
| discord-statuspage | State Discord publishes for its page, service components and Voice-region components |
| local-network-probe | DNS, HTTP, TLS, direct TCP connect RTT and WebSocket Ping/Pong latency observed from this monitor's own machine |
| gateway-handshake | A WebSocket connection to the public Gateway endpoint received a valid Hello without authentication |
| primary-announcement | An entry in Discord's official Developer Changelog |
| official-docs-history | A commit or changed file in Discord's official developer-docs repository; inspect the diff for behavior |
| stable-spec-structure | An operation or component change in the standard OpenAPI document |
| preview-spec-structure | An operation or component change in the preview OpenAPI document; experimental |

## Request behavior, credentials and data handling

- Live checks use public unauthenticated GET requests and a short public Gateway WebSocket handshake. Direct TCP connect probes open and close a small number of new TCP/443 connections to public Discord hosts; the `ping` command defaults to one new connection per second for its selected target. The optional incident/maintenance history feeds are polled every five minutes; failed attempts are retried no sooner than 60 seconds.
- The minimum live watch interval is 15 seconds; the default is 30 seconds. Use reasonable intervals and avoid excessive duplicate polling.
- GITHUB_TOKEN applies only to the publication scanner and is attached only to api.github.com. It is never sent to Discord, raw-content hosts or the Gateway.
- The monitor does not call authenticated Discord REST routes, send Gateway Identify, read local Discord client files, collect bot tokens/OAuth credentials, join servers, or mutate Discord data.
- The local state stores source health, last sample, rolling telemetry samples, a compact Statuspage snapshot, recent incident/maintenance histories, cached Gateway URL and bounded event history. Schema v4 uses a cross-process file lock and merge-safe writes so concurrent scanner and telemetry processes do not erase each other's state. It does not store raw authentication credentials.

## Additional local observability

- `doctor` checks the Python runtime, state read/write access, local DNS and proxy environment. It reports proxy schemes and bypass decisions only and does not print proxy URLs or credentials.
- `metrics` exports Prometheus text-format metrics for the overall status, probe states/latency, Gateway Ping/Pong RTT, Discord-published component state and sample-based 24-hour availability/latency.
- JSON watch mode writes compact sample records to stdout and sends startup/stop notices to stderr.

## Primary references

- [Discord Status API](https://discordstatus.com/api)
- [Discord API Reference](https://docs.discord.com/developers/reference)
- [Discord Gateway](https://docs.discord.com/developers/events/gateway)
- [Discord Developer Changelog](https://docs.discord.com/developers/change-log)
- [Discord official developer docs source](https://github.com/discord/discord-api-docs)
- [Discord OpenAPI specification and caveats](https://github.com/discord/discord-api-spec#readme)
- [GitHub REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)
