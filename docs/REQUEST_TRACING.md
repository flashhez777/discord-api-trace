# HTTP request tracing

Discord API Trace records local client spans for the outbound HTTP GET requests made by its own monitor.

## Commands

Run a sample first, then inspect the request spans retained with local telemetry history:

```powershell
discord-api-trace trace
discord-api-trace traces
discord-api-trace traces --limit 100
discord-api-trace traces --probe discord-api --json
```

The interactive terminal workspace exposes the same view under **Change Tracking → Request traces**. The JSON form is suitable for local scripts and diagnostics.

## Trace model

Each logical probe request receives one 128-bit `trace_id`. Each actual HTTP attempt receives its own 64-bit `span_id`; attempts made after a transient response-read failure share the trace ID and are retained as separate spans. The records include the method, host, normalized route, attempt number, start/end timestamps, duration, HTTP status, outcome, redirect count, and a small allowlist of response correlation/rate-limit fields.

The trace IDs are generated locally. Discord does not receive a `traceparent` header or any other trace-propagation header. Timing uses a monotonic performance clock for elapsed time; timestamps are wall-clock UTC for ordering and export.

## Privacy and scope

- Spans are stored in the user's local `state.json` telemetry history. Existing retention remains bounded by the 2,880-sample history limit.
- URL query strings and fragments are never copied into span records. Snowflake-like identifiers, long opaque segments, and values following sensitive route prefixes such as `webhooks`, `invites`, `auth`, and `tokens` are redacted from the route.
- Request bodies, authorization headers, cookies, proxy credentials, and arbitrary response headers are not recorded.
- Only allowlisted response metadata such as `X-Request-ID`, `CF-Ray`, rate-limit remaining, and Retry-After can be retained.
- These are traces of requests made by Discord API Trace itself. This is not a packet capture, TLS interception proxy, Discord desktop-client monitor, or user-activity tracker.

The monitor continues to use the documented public, unauthenticated GET checks configured in `telemetry.py`. It does not authenticate as a Discord user or bot, send Gateway Identify, replay client traffic, or invoke undocumented state-changing routes.

## Research reference: Discord client route inventory

The [hackermondev Discord API endpoint Gist](https://gist.github.com/hackermondev/5c928ca12b4f4e6320100b11f798c23b) is included as a historical, third-party research reference. Its heading identifies an API v9 client endpoint inventory last updated July 22, 2025. It is not maintained or endorsed by Discord, does not define supported API contracts, and does not consistently specify methods, authentication requirements, or permission requirements.

That inventory includes account, authentication, message, guild, moderation, billing, and other client routes. It must not be treated as a list of safe targets to probe or replay. Runtime route discovery and structural change detection continue to use Discord's official Developer Documentation and the stable/preview OpenAPI specifications. Where a client-only route appears in the Gist but not in an official contract, it remains unverified reference material rather than an executable monitor target.

## Windows installer behavior

The Windows installer does not register a Scheduled Task, Run key, Startup-folder entry, or sign-in trigger. It may open the dashboard once immediately after an interactive install; this is a one-time process launch, not persistence. It also retains narrowly scoped cleanup for legacy Discord API Trace scheduled-task registrations created by older releases.
