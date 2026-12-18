# Discord API Trace

**Live Discord service telemetry and public API change tracking.** Discord API Trace watches Discord's web/API/CDN/Gateway paths, reads Discord's official worldwide Statuspage components, measures the network path from the machine running the monitor, and keeps a local timeline of service changes.

[![CI](https://github.com/flashhez777/discord-api-trace/actions/workflows/ci.yml/badge.svg)](https://github.com/flashhez777/discord-api-trace/actions/workflows/ci.yml)

- **Version:** `0.12.0`
- **Runtime:** Python 3.11+
- **Windows installer:** PowerShell 5.1+
- **Platforms:** iOS/iPadOS (PWA), Windows, Linux, and macOS

## Install on Windows

Open PowerShell and run:

```powershell
irm https://github.com/flashhez777/discord-api-trace/releases/latest/download/install.ps1 | iex
```

The installer installs the desktop app under:

```text
%USERPROFILE%\discord-api-trace
```

It verifies the release ZIP, installs Python 3.11+ when needed, creates an isolated environment, installs the networking stack (including optional QUIC support), verifies the desktop runtime, creates Start Menu and Desktop shortcuts, and opens the main window once after installation. It does not create a Scheduled Task or configure automatic boot/sign-in startup. Start it manually from a shortcut whenever you need it.

Node.js/npm are development-only tools for Markdown formatting and linting. They are not required by the monitor.

## Install on Linux and macOS

Open a terminal and run:

```bash
curl -fsSL https://github.com/flashhez777/discord-api-trace/releases/latest/download/install.sh | bash
```

The installer verifies the release ZIP, creates an isolated Python 3.11+ environment, installs the runtime and optional QUIC networking stack, verifies the dashboard assets, creates application launchers, and opens the same responsive web dashboard automatically. The interface itself is browser-based, not a separate native UI implementation.

On macOS, the installer creates a lightweight app launcher. On Linux, it creates an application-menu entry. In a graphical session, both start the same dashboard without opening a terminal monitor.

## iPhone and iPad (PWA)

The same responsive dashboard is packaged as an installable Progressive Web App. To publish it for iPhone/iPad, enable **Settings → Pages → Build and deployment → Source: GitHub Actions** in this repository, then run **Actions → Deploy PWA to GitHub Pages → Run workflow**. After deployment succeeds, open [the PWA](https://flashhez777.github.io/discord-api-trace/) in Safari, tap **Share → Add to Home Screen**, enable **Open as Web App**, and add it. The PWA can run browser-safe HTTPS, DNS-over-HTTPS, CDN image and Gateway WebSocket checks. iOS browser apps cannot open arbitrary raw TCP/UDP sockets, send ICMP, inspect the system route table or expose TLS peer certificates; use the desktop local agent for those OS-level probes.

## Interactive CLI and complete Discord API catalog

Run `discord-api-trace` in an interactive terminal to open the redesigned terminal workspace, or start it explicitly with `discord-api-trace ui`. The workspace brings monitoring, diagnostics, API exploration, change tracking, history, system checks, metrics and multi-vantage tools into one menu.

The API explorer downloads and caches Discord's official public sources on first use:

```powershell
discord-api-trace api sync
discord-api-trace api summary
discord-api-trace api routes
discord-api-trace api routes --method GET --query guild
discord-api-trace api routes --preview
discord-api-trace api schemas
discord-api-trace api schemas --show Message
discord-api-trace api gateway --section all
discord-api-trace api gateway --section intents
discord-api-trace api docs --query oauth
discord-api-trace api search interaction
discord-api-trace api endpoints
discord-api-trace api endpoints --show-all
discord-api-trace api observe
discord-api-trace api observe --refresh-catalog
discord-api-trace api observe --json
discord-api-trace api history
discord-api-trace api --offline summary
```

The catalog includes stable and preview REST operations, reusable OpenAPI components, documented Gateway send/receive events, intents, opcodes and the complete published Discord Developer Documentation index. Preview remains separate from stable; documentation wins when the public spec is incomplete or disagrees. Full definitions are cached locally in `api-catalog.json`, so subsequent browsing can work offline. See [API catalog coverage and limitations](docs/API_CATALOG.md).

## Discord REST API observatory

Version 0.12.0 adds a local API observatory for the documented Discord REST surface:

```powershell
# Classify operations using the current stable and preview OpenAPI catalogue
discord-api-trace api endpoints
discord-api-trace api endpoints --show-all --query channel

# Make one bounded, unauthenticated GET /api/v10/gateway observation
discord-api-trace api observe
discord-api-trace api observe --json
discord-api-trace api history
```

The catalogue is metadata, not an execution plan. The active probe allowlist currently contains only the parameter-free public `GET /gateway` operation. It does not send bot/user credentials, follow redirects, retry rate-limited requests, or retain response bodies, cookies or arbitrary headers. All other OpenAPI operations—including resource-specific, authenticated and write operations—remain metadata-only. The observer retains only safe correlation and rate-limit fields.

Each observation compares stable and preview OpenAPI route signatures and reusable component definitions with the prior snapshot, reporting additions, removals and changed contracts. This tracks the documented API contract; it does not claim undocumented client routes are supported. See [API observatory design and privacy](docs/API_OBSERVATORY.md).

The loopback dashboard exposes `/healthz`, `/metrics`, `/api/v1/server/metrics`, and the versioned API observatory endpoints. Prometheus exports the local server metrics plus the latest Discord Gateway availability, status, duration, rate-limit budget and OpenAPI drift once an observation exists. It remains bound to `127.0.0.1`, enforces same-origin local writes, caps concurrent handler workers, applies connection timeouts, and records bounded route-only HTTP metrics without client addresses, query strings, headers or request bodies.

## Desktop dashboard and live Discord telemetry

The installed desktop app opens directly to a workspace-style live dashboard. Use the navigation rail and service channels to view service health, launch domain-specific diagnostics, inspect incidents, and adjust refresh behavior. A live inspector keeps the vantage, sample coverage, and distinct transport paths visible alongside the active workspace. The command-line interface remains available for automation, scripting, and headless systems:

```powershell
# One complete live sample
discord-api-trace trace

# Branded live dashboard (default: 30 seconds); no startup/log spam on the console
discord-api-trace watch

# Explicit interval; minimum 15 seconds
discord-api-trace watch --interval 30

# Continuous 1-second live ping to the public Discord Gateway edge
# True ICMP Echo on Windows, Linux and macOS where the platform ping facility is available; labelled TCP/443 fallback otherwise
discord-api-trace ping

# Select a service edge, run ten samples, or stream JSON lines
discord-api-trace ping --target cdn --count 10
discord-api-trace ping --target all --interval 1
discord-api-trace ping --target gateway --json

# Require true ICMP Echo only, or force TCP connect RTT
discord-api-trace ping --mode icmp
discord-api-trace ping --mode tcp

# Machine-readable sample / newline-delimited samples while watching
discord-api-trace trace --json
discord-api-trace watch --json

# Latest sample, component health and local 24-hour metrics
discord-api-trace status

# Recent outbound HTTP request spans, including retries and correlation IDs
discord-api-trace traces --limit 50
discord-api-trace traces --probe discord-api --json
# Full live status report as JSON
discord-api-trace status --json

# Deep local diagnostics (proxy credentials are never displayed)
discord-api-trace doctor
discord-api-trace doctor --json

# Diagnose TLS, proxy CONNECT, DNS and network timeout issues
# See docs/NETWORKING_TROUBLESHOOTING.md

# Deep network stack: ICMP, Happy Eyeballs, route trace, DNS UDP/TCP/DoT/DoH/DoQ/DoH3, IPv4/IPv6 TCP/TLS, HTTP/1.1/2/3, WSS and STUN
discord-api-trace netdiag
discord-api-trace netdiag --host gateway.discord.gg --samples 5 --json
# Skip optional route tracing or DNS-over-HTTP/3
# discord-api-trace netdiag --no-path --no-doh3

# Install the optional QUIC/HTTP/3 implementation
python -m pip install "discord-api-trace[quic]"

# Prometheus text exposition for local and remote-vantage metrics
discord-api-trace metrics

# Remote multi-vantage measurements (agents run on separate hosts)
discord-api-trace collect --key-file agent-keys.json
discord-api-trace agent --collector-url https://monitor.example.net --node-id eu-frankfurt-1 --region Frankfurt --target all --interval 5
discord-api-trace vantages --hours 24

# Detected outages, recoveries, incidents and maintenance changes
discord-api-trace history
discord-api-trace history --json
```

### What is checked

| Signal | Live check | Data exposed |
|---|---|---|
| Discord Web | HTTPS request to `discord.com` | HTTP response, redirect target and request latency |
| Discord REST API | Unauthenticated `GET /api/v10/gateway` on first run; URL cached and refreshed after a failed Gateway connection | API discovery and cached public Gateway URL |
| Gateway | Direct TCP/443 samples, opens the returned WSS URL, validates Hello (opcode 10), then sends one WebSocket Ping | TCP connect RTT, connect-to-Hello duration, advertised heartbeat interval and separate WebSocket Ping/Pong RTT |
| Developer documentation | HTTPS request to `docs.discord.com` | Reachability, HTTP status, latency and TLS details |
| CDN | HTTPS request to `cdn.discordapp.com` | CDN edge reachability, DNS results, HTTP status and TLS details |
| CDN AVIF | Bounded range request to the public Discord Developers server icon as animated `.avif` (`?animated=true`) | AVIF delivery, `image/avif` content type and AVIF file signature, independently of generic CDN reachability |
| Media Proxy | HTTPS request to `media.discordapp.net` | Media edge reachability, DNS results, HTTP status and TLS details |
| Invite edge | HTTPS request to `discord.gg` | Redirect/edge reachability and latency |
| Direct service-edge RTT | Repeated TCP connection handshakes to resolved public service hosts on port 443 | Per-edge connect RTT samples, min/average/max/jitter and failed-sample percentage; direct socket path, not ICMP and not the HTTP proxy path |
| Official status | `https://discordstatus.com/api/v2/summary.json` | Discord's published rollup, component groups, Voice regions, active incidents and upcoming maintenance |
| Deep status history | `/api/v2/incidents.json` and `/api/v2/scheduled-maintenances.json` | Recent resolved incidents, completed maintenance and their latest public updates; refreshed every five minutes |

The Gateway check is intentionally read-only. It records direct TCP/443 connect samples, measures the WebSocket connect-to-Hello duration, measures one WebSocket Ping/Pong round-trip separately, then closes cleanly. A Ping timeout is recorded separately and does not erase a successful Hello. Discord’s returned Gateway URL is cached and requested again only when a connection using the cached URL fails. It does not send Identify, authenticate, subscribe to guild events, or require a bot/user token.

### Request-level HTTP tracing

Each outbound HTTP probe receives a local trace ID, with a separate span ID for each attempt. Trace records include normalized routes, response status, outcome, request duration, retry count, redirect count, safe request-correlation identifiers and rate-limit fields. Query strings and sensitive route segments are redacted; request/response bodies, authorization headers and cookies are not retained.

```powershell
discord-api-trace traces
discord-api-trace traces --limit 100
discord-api-trace traces --probe discord-api --json
```

These traces cover requests made by Discord API Trace itself. They do not intercept Discord's desktop/browser client or collect individual users' activity. See [Request tracing and privacy](docs/REQUEST_TRACING.md).

The [third-party Discord client endpoint inventory](https://gist.github.com/hackermondev/5c928ca12b4f4e6320100b11f798c23b) is linked as historical research only (API v9 snapshot, marked last updated July 22, 2025). It is not an official API contract and its undocumented or account-scoped paths are not executed or replayed. See [client endpoint inventory notes](docs/CLIENT_ENDPOINT_INVENTORY.md).

### Advanced network diagnostics

The dedicated \`netdiag\` command runs a bounded protocol matrix independently of the continuous dashboard. It separates name resolution, transport establishment, encryption, and application response timing rather than collapsing them into one latency number.

| Layer | Measurements |
|---|---|
| DNS | OS resolver A/AAAA answers and latency; classic DNS over UDP and TCP; EDNS(0), DNSSEC DO/AD signals; AAAA and HTTPS/SVCB (types 64/65), including ECH-config presence |
| Encrypted DNS | Cloudflare DNS-over-TLS (DoT), Cloudflare/Google DNS-over-HTTPS (DoH), optional Quad9 DNS-over-QUIC (DoQ), and DNS-over-HTTPS over HTTP/3 (DoH3) |
| ICMP | Platform-native ICMP Echo RTT with bounded samples, packet loss and address failover; ICMP filtering is reported separately from TCP/HTTPS availability |
| Route trace | Windows tracert (ICMP) or POSIX traceroute / tracepath (UDP where supported), per-hop RTT, responding-hop count and discovered path-MTU hints |
| TCP | Direct TCP connect RTT with separate IPv4 and IPv6 probes, repeated samples, loss and jitter; Happy Eyeballs v2 races interleaved address families with a bounded 250 ms attempt delay |
| UDP | DNS request/response RTT plus STUN Binding RTT, loss, jitter and NAT-mapped endpoint |
| TLS | Separate TCP and TLS handshake timings, TLS version, cipher, ALPN, certificate expiry and SHA-256 fingerprint; system certificate and hostname verification remain enabled |
| HTTPS | Independent HTTP/1.1 and HTTP/2 requests with negotiated protocol, response code, RTT and available TLS metadata |
| WebSocket | Discord Gateway WSS upgrade timing, Hello wait and application Ping/Pong RTT; does not Identify or authenticate |
| HTTP/3 / QUIC | Optional HTTP/3 over UDP/443, DNS-over-QUIC (DoQ), and binary DNS-over-HTTPS over HTTP/3 (DoH3) using aioquic; install with `python -m pip install "discord-api-trace[quic]"` |

Direct socket probes do not use HTTP proxy settings. HTTPS and DoH use HTTPX and honour its environment proxy and CA configuration. A blocked UDP path can make STUN/QUIC fail while HTTPS remains healthy; those are separate findings, not proof that the whole network is down. STUN reports the public mapped endpoint locally; diagnostic output is not uploaded. DNSSEC AD is the resolver's assertion and is not a local cryptographic DNSSEC validation result. ECH visibility reports only the DNS-advertised ECH config; it does not claim that ECH was negotiated by the TLS client.

### Worldwide status versus local network measurements

Discord's official Statuspage publishes service components and grouped Voice-region components such as Atlanta, Brazil, Frankfurt, Hong Kong, India, Japan, Rotterdam, Singapore, South Africa, South Korea, Sydney and US regions. Discord API Trace discovers these components dynamically from the official response; it does not hard-code a frozen region list.

Those regional states are **Discord-reported status**, not direct measurements from each region. DNS answers, direct TCP connect RTT, TLS details, HTTP response codes and WebSocket Ping/Pong RTT are measured from the machine where the monitor runs. The `ping` command defaults to one real ICMP Echo sample per second. Windows IPv4 uses the native IP Helper API; Windows IPv6 and Linux/macOS use the platform `ping` utility without a shell. In `auto` mode, unavailable or blocked ICMP falls back to a clearly labelled direct TCP/443 handshake. ICMP and TCP measurements remain separate, and each ICMP sample can fail over through resolver-returned IPv4/IPv6 addresses. `--mode icmp` requires ICMP with no fallback; `--mode tcp` forces TCP. Choose `--target gateway|api|web|cdn|media|invites|status|docs|all`, `--count N`, and `--json` for JSON-lines output. TCP fallback RTT is explicitly labelled and is not an ICMP Echo measurement. A single PC cannot measure RTT from every Discord point of presence.

### Multi-vantage live RTT

Version 0.6.0 adds remote agents and a central collector. Each agent measures the same public Discord edges from its own network path and sends signed samples to the collector. You can compare RTT, p50/p95, availability and packet loss across independently hosted nodes with `discord-api-trace vantages`; `discord-api-trace metrics` also exports remote rollups for Prometheus. See [Multi-vantage deployment](docs/MULTI_VANTAGE.md) for the collector, HTTPS reverse proxy and per-agent key setup.

The collector binds to `127.0.0.1` only. Put an HTTPS reverse proxy in front before accepting remote agents. Each node uses its own HMAC secret, supplied to the agent through an environment variable and configured on the collector in a protected key file. Uploads are time-bounded, nonce-protected and stored in bounded SQLite retention. Region names are **agent-reported labels**, not independently verified geolocation; remote RTT is measured to the public Discord target host from the agent, not necessarily to a specific Discord datacenter. Voice-region health remains Discord-reported Statuspage data, not a direct voice-server ping.

### Results and history

Each sample records:

- HTTP status, final URL, response size, end-to-end request latency, time to first byte and body-download duration.
- Direct TCP/443 connection RTT to the resolved service address, including min/average/max/jitter, fallback-address diagnostics and failed-sample percentage.
- Local DNS A/AAAA answers and resolver duration.
- TLS protocol, negotiated cipher and certificate expiry when the HTTP transport exposes them.
- Gateway direct TCP RTT, WebSocket connect duration, Hello wait, one optional Ping/Pong RTT and Discord's advertised heartbeat interval.
- The official Statuspage rollup, service components, grouped Voice regions, active incidents and maintenance.
- Recent resolved incidents and completed maintenance, including the latest five public update bodies per record.
- HTTP status classification, response-size truncation, redirect chain, safe request metadata and parsed Retry-After/rate-limit remaining values.
- State transitions, outage/recovery events and a bounded rolling history.

`ping` produces continuous ICMP Echo RTT samples across Windows, Linux and macOS when the platform ping facility is available, with explicit TCP-connect fallback. Ping rolling statistics are in-memory for that command session, independently of `watch`. `status` calculates sample availability and p50/p95 for request latency, direct TCP-connect RTT, packet loss and Gateway Ping/Pong RTT over retained telemetry samples. `metrics` exports local telemetry and stored multi-vantage node rollups in Prometheus text format. `doctor` checks the local Python runtime, state read/write access, DNS and proxy configuration; it reports proxy schemes/bypass decisions only and never prints proxy URLs or credentials. These are sample-based measurements from the monitor's own network path, not Discord's internal metrics.

## GitHub App authorization

The optional `discord-api-trace auth` command uses GitHub App Device Flow. It verifies the signed-in GitHub identity, whether the account starred this repository, and whether it follows `flashhez777`. It never modifies stars or follows: complete missing actions yourself on GitHub, then run `discord-api-trace auth` again. The temporary access token remains in memory and is discarded when the command exits.

Create and configure your own GitHub App Client ID by following [GitHub App setup](docs/GITHUB_APP_SETUP.md). Discord API Trace does not use a Discord account, bot token, or Discord OAuth. GitHub authorization is separate from network telemetry.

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

Use `scan` for published API changes. Use `trace` or `watch` for full service telemetry. Use `ping` for continuous, one-second edge latency samples. They share the same local event history but have separate baselines and schedules.

## State, safety and diagnostics

The v0.7.0 local state schema remains version 4. Older v1/v2/v3 state files migrate additively. Multi-vantage measurements are stored separately in `vantages.sqlite3` with bounded retention. A cross-process lock plus merge-safe atomic writes protect the shared state when `scan` and `watch` run at the same time; scanner baselines, telemetry samples and event history are retained independently.

HTTP bodies have per-target size caps, and JSON endpoints reject truncated or malformed payloads instead of parsing partial data. HTTP 429 responses are labelled as rate-limited with Retry-After details. Optional incident-history feeds refresh every five minutes; failed refreshes back off for at least 60 seconds and do not mark Discord's live service health as degraded.

With `watch --json`, standard output contains only one compact JSON object per sample. Startup/stop notices are sent to standard error. The interval is measured start-to-start, so slow probes do not add their entire execution time on top of the selected cadence.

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

The monitor does not need a Discord account, bot token or OAuth token. It does not call authenticated Discord endpoints, send Gateway Identify, read local Discord client files, inspect account content, join servers, or change settings. No Discord credential is collected or written to telemetry. Remote agents use a separate per-node HMAC secret only to authenticate uploads to your collector; these are not Discord credentials and are never included in telemetry or logs. Keep the collector key file private and use HTTPS for remote uploads.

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

See [dashboard UX and transport design](docs/DASHBOARD_UX_AND_TRANSPORT.md), [telemetry architecture](docs/TELEMETRY.md), [network/TLS troubleshooting](docs/NETWORKING_TROUBLESHOOTING.md), [multi-vantage deployment](docs/MULTI_VANTAGE.md), [source policy](docs/SOURCES.md), and [Discord API research notes](docs/DISCORD_API_RESEARCH.md).

The Windows classic console uses the bundled Discord `.ico` mark when the host supports programmatic console icons. Windows Terminal and other terminal emulators may use their own profile icon settings.

On Windows, the installer opens the dashboard once after installation and never creates a Scheduled Task or configures automatic boot/sign-in startup. During installation and upgrades it removes only legacy Discord API Trace task registrations left by older releases; unrelated scheduled tasks are untouched. Pass `-NoLaunch` to suppress the one-time launch. On Linux, `install.sh` creates a desktop application-menu entry and opens the dashboard once; it does not create a systemd user service, cron job or desktop-session autostart entry. During upgrades it removes the exact legacy systemd unit and autostart file created by older versions. Pass `--no-launch` to install without opening the dashboard. macOS retains its separate LaunchAgent behavior. Interactive installer failures remain visible and include a persistent diagnostic log; pass `--no-pause` for automation. The shell installer smoke-tests Python by creating a temporary virtual environment before it starts modifying the application directory. On iPhone and iPad, use the HTTPS PWA from Safari → Share → Add to Home Screen; iOS does not install or run the desktop Python agent, and browser-only diagnostics are expected.

## License

MIT. See [LICENSE](LICENSE).

## Local dashboard operations

The Windows installer opens the loopback dashboard once and never creates a Scheduled Task, Run key, Startup-folder entry, or sign-in trigger. It removes only legacy Discord API Trace task registrations left by older releases. Linux creates a desktop menu launcher but no systemd service, cron job or login autostart; upgrades remove the exact legacy service/autostart files from older releases. Both platforms require manual launch after sign-in or reboot. macOS retains a separate LaunchAgent with KeepAlive.

The dashboard includes clickable service probes, incident and activity records, detailed JSON drill-downs, contextual help, and Discord's published global Statuspage components and Voice-region status. This is Discord's published status inventory plus measurements from the installed machine's network vantage, not a claim that the program independently probes every country or region.

The monitor samples every 30 seconds and stores its history locally. It runs only while the host is powered on and available; sleep, shutdown, internet outages, and platform session rules can pause collection. For continuous monitoring across host restarts and outages, install it on an always-on server or VPS. See [Always-on dashboard operations](docs/ALWAYS_ON_DASHBOARD.md).

The telemetry client uses the native operating-system CA trust store with certificate and hostname verification enabled. It retries transient DNS resolution failures and reports persistent DNS or certificate-chain errors with actionable diagnostics. See [TLS and DNS troubleshooting](docs/TLS_DNS_TROUBLESHOOTING.md).
