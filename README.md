# Discord API Trace

**Live Discord service telemetry and public API change tracking.** Discord API Trace watches Discord's web/API/CDN/Gateway paths, reads Discord's official worldwide Statuspage components, measures the network path from the machine running the monitor, and keeps a local timeline of service changes.

[![CI](https://github.com/flashhez777/discord-api-trace/actions/workflows/ci.yml/badge.svg)](https://github.com/flashhez777/discord-api-trace/actions/workflows/ci.yml)

- **Version:** `0.2.0`
- **Runtime:** Python 3.11+
- **Windows installer:** PowerShell 5.1+
- **Platforms:** Windows, Linux, and macOS

## Install on Windows

Open PowerShell and run:

```powershell
irm https://github.com/flashhez777/discord-api-trace/releases/latest/download/install.ps1 | iex
```

The installer installs the monitor under:

```text
%USERPROFILE%\discord-api-trace
```

It verifies the downloaded ZIP against the release SHA-256 manifest, checks for Python 3.11+ (and can install Python 3.12 through `winget`), creates an isolated `.venv`, installs the Python runtime dependencies, verifies the CLI and writes a timestamped installer log.

Node.js/npm are development-only tools for Markdown formatting and linting. They are not required by the monitor.

## Live Discord telemetry

Use these commands in PowerShell:

```powershell
# One complete live sample
discord-api-trace trace

# Continuous near-real-time monitoring (default: 30 seconds)
discord-api-trace watch

# Explicit interval; minimum 15 seconds
discord-api-trace watch --interval 30

# Machine-readable sample / newline-delimited samples while watching
discord-api-trace trace --json
discord-api-trace watch --json

# Latest sample, component health and local 24-hour metrics
discord-api-trace status
# Full live status report as JSON
discord-api-trace status --json

# Detected outages, recoveries, incidents and maintenance changes
discord-api-trace history
discord-api-trace history --json
```

### What is checked

| Signal | Live check | Data exposed |
|---|---|---|
| Discord Web | HTTPS request to `discord.com` | HTTP response, redirect target and request latency |
| Discord REST API | Unauthenticated `GET /api/v10/gateway` on first run; URL cached and refreshed after a failed Gateway connection | API discovery and cached public Gateway URL |
| Gateway | Opens the returned WSS URL and validates the Gateway Hello (opcode 10) | WebSocket handshake latency and advertised heartbeat interval |
| Developer documentation | HTTPS request to `docs.discord.com` | Reachability, HTTP status, latency and TLS details |
| CDN | HTTPS request to `cdn.discordapp.com` | CDN edge reachability, DNS results, HTTP status and TLS details |
| Media Proxy | HTTPS request to `media.discordapp.net` | Media edge reachability, DNS results, HTTP status and TLS details |
| Invite edge | HTTPS request to `discord.gg` | Redirect/edge reachability and latency |
| Official status | `https://discordstatus.com/api/v2/summary.json` | Discord's published rollup, component groups, Voice regions, incidents and scheduled maintenance |

The Gateway check is intentionally read-only. It connects only far enough to receive and validate the documented Hello payload, then closes cleanly. Discord’s returned Gateway URL is cached and requested again only when a connection using the cached URL fails. It does not send Identify, authenticate, subscribe to guild events, or require a bot/user token.

### Worldwide status versus local network measurements

Discord's official Statuspage publishes service components and grouped Voice-region components such as Atlanta, Brazil, Frankfurt, Hong Kong, India, Japan, Rotterdam, Singapore, South Africa, South Korea, Sydney and US regions. Discord API Trace discovers these components dynamically from the official response; it does not hard-code a frozen region list.

Those regional states are **Discord-reported status**, not direct measurements from each region. DNS answers, TLS certificate details, HTTP response codes and latency are measured from the machine where Discord API Trace runs. A single PC cannot independently measure RTT from every Discord point of presence. To obtain genuine multi-vantage latency, run separate agents on remote machines in those regions and aggregate their samples.

### Results and history

Each sample records:

- HTTP status, final URL, response size and request latency.
- Local DNS A/AAAA answers and resolver duration.
- TLS protocol, negotiated cipher and certificate expiry when the HTTP transport exposes them.
- Gateway connection/Hello latency and Discord's advertised heartbeat interval.
- The official Statuspage rollup, service components, grouped Voice regions, incidents and maintenance.
- State transitions, outage/recovery events and a bounded rolling history.

`status` calculates sample availability and p50/p95 latency for each local probe over the last 24 hours. These are sample-based measurements from the monitor's own network path, not Discord's internal metrics.

## Public API change tracking

The original publication/specification scanner remains available separately:

```powershell
discord-api-trace scan
```

It monitors:

| Source | Behavior |
|---|---|
| [Discord Developer Changelog](https://docs.discord.com/developers/change-log) | Parses official structured changelog entries |
| [discord/discord-api-docs](https://github.com/discord/discord-api-docs) | Tracks official documentation repository commits and changed paths |
| [Stable OpenAPI document](https://github.com/discord/discord-api-spec/blob/main/specs/openapi.json) | Fingerprints stable HTTP operations and reusable schema components |
| [Preview OpenAPI document](https://github.com/discord/discord-api-spec/blob/main/specs/openapi_preview.json) | Independently tracks preview operations and components |

Use `scan` for published API changes. Use `trace` or `watch` for live service telemetry. They share the same local event history but have separate baselines and schedules.

## State and logs

Default Windows paths:

```text
%LOCALAPPDATA%\discord-api-trace\state.json
%LOCALAPPDATA%\discord-api-trace\logs\monitor.log
%LOCALAPPDATA%\discord-api-trace\logs\installer-YYYYMMDD-HHMMSS.log
```

Override the state directory with `DISCORD_API_TRACE_DATA`.

Logging controls:

```powershell
discord-api-trace --log-level DEBUG trace
discord-api-trace --json-logs watch --interval 30
discord-api-trace --log-file "$env:TEMP\discord-api-trace.jsonl" trace
discord-api-trace --no-log-file trace
```

File logs use JSON records and rotate at 5 MB with four backups. Console logs go to stderr, leaving JSON telemetry clean on stdout.

## Rate limits, credentials and privacy

Live telemetry uses a small set of unauthenticated public GET requests and a short unauthenticated Gateway handshake. The default watch interval is 30 seconds; the minimum is 15 seconds. Use a sensible interval and avoid running many redundant monitors against the same network.

The monitor does not need a Discord account, bot token or OAuth token. It does not call authenticated Discord endpoints, send Gateway Identify, read local Discord client files, inspect account content, join servers, or change settings. No Discord credential is collected or written to telemetry.

The optional `GITHUB_TOKEN` is used only by the separate publication scanner and is attached only to `api.github.com` requests. It is never sent to Discord or raw-content hosts and is never written to logs.

The monitor sees only public status information and the network path from its own machine. It cannot reveal Discord's private internal metrics, hidden server state, individual guild health, or unreported incidents.

## Development

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
npm install
.\.venv\Scripts\python.exe -m pytest -q
npm run lint:md
```

See [telemetry architecture](docs/TELEMETRY.md), [source policy](docs/SOURCES.md), and [Discord API research notes](docs/DISCORD_API_RESEARCH.md).

## License

MIT. See [LICENSE](LICENSE).
