# Dashboard workspace UX and transport design

## Product layout

The local dashboard uses a workspace-oriented navigation model:

- **Workspace rail:** persistent shortcuts to Overview, Network diagnostics, Events, and Settings.
- **Service-channel sidebar:** groups monitor views and provides direct shortcuts for the documented Discord service hostnames monitored by this project.
- **Main workspace:** preserves service tables, Statuspage component groups, Voice-region publications, activity history, diagnostics, and settings.
- **Live inspector:** shows the current measurement vantage, probe coverage, sample time, and the difference between proxy-aware HTTP and direct socket measurements.

This borrows general workspace-navigation conventions from collaboration applications while retaining an original visual system, icons, wording, layout details, and color palette. It does not use Discord's proprietary UI assets or attempt to reproduce its exact product appearance.

## Domain shortcuts

Each domain channel is a target selector for the existing diagnostics form. Selecting a hostname places it in the target field and opens Network diagnostics. The adjacent indicator is derived from the latest matching probe ID/hostname: multiple probes for one edge are combined, mixed success/failure is shown as degraded, and unmeasured hosts remain unknown. In browser-only mode, only targets actually tested by the browser receive a measured state. The entries correspond to documented public hosts used in this repository's telemetry and source policy:

- `discord.com` — public Web and REST edge.
- `gateway.discord.gg` — public Gateway WebSocket host.
- `cdn.discordapp.com` — media/CDN edge.
- `media.discordapp.net` — media proxy.
- `discordstatus.com` — official public Statuspage API.
- `docs.discord.com` — developer documentation host.
- `discord.gg` — invite edge.

These are public service domains, not a discovery mechanism for Discord's private infrastructure. The monitor does not claim that a domain shortcut identifies a particular physical server, Discord point of presence, or Voice-region backend.

## Network transport behavior

The Python agent already uses a bounded HTTPX connection pool with keep-alive reuse, explicit connect/read/write/pool timeouts, certificate verification, configured proxy and CA support, and restricted retries for safe GET requests. Direct TCP and ICMP probes remain separately labelled because they do not follow the HTTP proxy route. The Gateway measurement remains an unauthenticated WebSocket Hello and Ping/Pong check; the monitor does not send Identify or request guild events.

The browser-to-local-agent request path now adds:

1. Finite request deadlines using `AbortController`, so a stuck local HTTP request cannot leave the interface waiting indefinitely.
2. One bounded retry for transient GET network failures and selected gateway/server errors. POST diagnostics are never replayed automatically.
3. No automatic retry for HTTP 429 or other client errors. A returned `Retry-After` delay is retained for retryable server responses.
4. A single-flight refresh loop using recursive `setTimeout`, rather than a fixed `setInterval`, so slow requests cannot build an overlapping polling queue.
5. Page-visibility and online-state awareness. Browser polling pauses while the document is hidden or offline, resumes when visible/online, and uses bounded backoff with jitter after refresh failures.

The desktop telemetry monitor remains independent of the browser page and continues at its configured sampling interval. The browser refresh preference only controls the open dashboard's read requests; it does not change the background collector's cadence.

## Local API and remote vantage boundaries

The desktop dashboard server remains bound to IPv4 loopback and accepts same-origin local requests only. Its HTTP/1.1 keep-alive, gzip response compression, static-asset ETags, bounded request body, and security headers remain in place.

Remote-vantage agents communicate with a central collector over HTTPS through a reverse proxy. Each agent has a unique HMAC secret, fresh signed timestamps and nonces; the collector validates the signature, replay window, measurement schema, sample bounds, and fixed target allowlist before storage. Do not expose the collector's loopback listener publicly or permit arbitrary agent-supplied URLs.

Official Statuspage values are Discord-published status. DNS, TCP, TLS, HTTP and Gateway latency are measured from each agent's own network vantage. A local PC cannot infer worldwide latency or private voice-server health. Refer to [Multi-vantage deployment](MULTI_VANTAGE.md), [Source policy](SOURCES.md), and [Networking troubleshooting](NETWORKING_TROUBLESHOOTING.md) for deployment and measurement interpretation.

## Validation

The dashboard's Python tests cover local HTTP behavior, PWA assets, navigation targets, and the local-agent security boundary. The CI workflow also runs JavaScript syntax validation with Node.js. For a local checkout, run:

```bash
node --check discord_api_trace/web/app.js
python -m pytest -q
```
