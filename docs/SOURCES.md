# Source policy

Discord API Trace separates **live service telemetry** from **published API-change tracking**. Each source is labelled so Discord-reported service state is not confused with measurements taken from the monitor's own network.

## Live service telemetry

### Discord Statuspage

- Public summary endpoint: <https://discordstatus.com/api/v2/summary.json>
- Human-readable status: <https://discordstatus.com/>
- The summary exposes the page-level status indicator/description, service components, component groups, unresolved incidents, scheduled maintenances and component update times.
- Components are discovered from the returned JSON. The monitor follows the published group_id relationship and identifies children of the Voice group as Discord-reported Voice regions.
- A component's reported state is authoritative only as a statement of what Discord has published on its Statuspage. It is not a direct measurement of packet loss, RTT, or service health from every end-user location.

### Discord REST API and Gateway

- Public API base and version: <https://discord.com/api/v10>
- Get Gateway endpoint: <https://discord.com/api/v10/gateway>
- Gateway documentation: <https://docs.discord.com/developers/events/gateway>
- The monitor performs an unauthenticated GET /gateway on the first sample, validates and caches the returned WSS URL against the official discord.gg domain, opens a WebSocket connection, and waits for the documented Hello event (opcode 10). It reuses the cached URL and requests a fresh one only when a WebSocket connection fails.
- It validates heartbeat_interval, then closes the WebSocket normally. It does not send Identify, authenticate, request intents, subscribe to guild events, or access user/bot account data.

### Local network vantage

| Target | Signal |
|---|---|
| <https://discord.com/> | Web HTTPS response, redirect and latency |
| <https://discord.com/api/v10/gateway> | REST reachability and Gateway discovery |
| Gateway WSS URL returned by Discord | WebSocket connection and Hello latency |
| <https://docs.discord.com/developers/reference> | Developer docs HTTPS availability |
| <https://cdn.discordapp.com/> | CDN edge HTTP/DNS/TLS availability |
| <https://media.discordapp.net/> | Media proxy HTTP/DNS/TLS availability |
| <https://discord.gg/> | Invite edge HTTP/redirect availability |

DNS A/AAAA answers and resolver duration are queried using the local operating system resolver. HTTP latency is measured by the local HTTP client. TLS protocol/cipher and certificate expiry are included only when exposed by the HTTP transport.

These metrics describe the network path from the machine that runs Discord API Trace. They are **not global probe results**. A single PC cannot calculate RTT from all Discord regions. Real multi-vantage latency requires agents running on remote machines in those regions and a separate aggregation layer.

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
| local-network-probe | DNS, HTTP, TLS and latency observed from this monitor's own machine |
| gateway-handshake | A WebSocket connection to the public Gateway endpoint received a valid Hello without authentication |
| primary-announcement | An entry in Discord's official Developer Changelog |
| official-docs-history | A commit or changed file in Discord's official developer-docs repository; inspect the diff for behavior |
| stable-spec-structure | An operation or component change in the standard OpenAPI document |
| preview-spec-structure | An operation or component change in the preview OpenAPI document; experimental |

## Request behavior, credentials and data handling

- Live checks use public unauthenticated GET requests and a short public Gateway WebSocket handshake.
- The minimum live watch interval is 15 seconds; the default is 30 seconds. Use reasonable intervals and avoid excessive duplicate polling.
- GITHUB_TOKEN applies only to the publication scanner and is attached only to api.github.com. It is never sent to Discord, raw-content hosts or the Gateway.
- The monitor does not call authenticated Discord REST routes, send Gateway Identify, read local Discord client files, collect bot tokens/OAuth credentials, join servers, or mutate Discord data.
- The local state stores source health, last sample, rolling telemetry samples, a compact Statuspage snapshot and bounded event history. It does not store raw authentication credentials.

## Primary references

- [Discord Status API](https://discordstatus.com/api)
- [Discord API Reference](https://docs.discord.com/developers/reference)
- [Discord Gateway](https://docs.discord.com/developers/events/gateway)
- [Discord Developer Changelog](https://docs.discord.com/developers/change-log)
- [Discord official developer docs source](https://github.com/discord/discord-api-docs)
- [Discord OpenAPI specification and caveats](https://github.com/discord/discord-api-spec#readme)
- [GitHub REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)
