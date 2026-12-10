# Discord API research notes

**Monitoring architecture update:** 10 December 2026  
**Scope:** Public Discord Developer Platform API, Gateway, interactions, OAuth2, permissions, and source-monitoring strategy.

This document is a technical research index, not a promise that Discord's API behavior remains unchanged. Discord's live official documentation and changelog should be checked before shipping API-facing changes.

## Source hierarchy

1. Discord's Developer Changelog is the primary signal for announced platform changes.
2. The official \`discord/discord-api-docs\` repository captures changes to Discord's public developer documentation. A commit can be editorial, example-only, or behavioral; inspect its diff before classifying it.
3. Discord's \`discord-api-spec\` repository contains a standard OpenAPI file and a separate preview file. The repository warns that the public preview may change without notice and directs developers to follow the docs when they disagree.
4. Wrapper libraries, community posts, and issue threads can help find edge cases but are not authoritative statements of platform behavior.

## Monitor behavior in version 0.1.0

Discord API Trace performs read-only GET requests to public source material and stores compact local state.

- **Changelog:** Parses structured MDX \`<Update>\` blocks, including multiline and brace-delimited attributes, quoted strings, the \`rss\` object, tags, and fallback Markdown headings/descriptions.
- **Documentation history:** Polls up to 100 recent commits. When the saved head remains in that window, it uses GitHub's compare endpoint to capture changed file paths and change counts.
- **OpenAPI stable source:** Reads \`specs/openapi.json\` and creates fingerprints for each HTTP operation and reusable API component.
- **OpenAPI preview source:** Independently reads \`specs/openapi_preview.json\`. Its baseline and events are kept separate from the stable spec.
- **Change classification:** Added, removed, or changed definitions are emitted as events. Removed routes and selected reusable components receive a \`potentially-breaking\` review priority; added definitions are \`new-surface\`; other modifications are \`review\`. These labels are heuristics, not formal semantic-versioning or compatibility guarantees.
- **State:** Stores source validators, heads, fingerprints, health, and bounded event history. Schema v1 is upgraded to v2 without discarding the previous changelog IDs, repository heads, or event history.
- **Logging:** Console diagnostics go to stderr. Structured JSON records are written to a rotating log file by default; HTTP retries, rate limits, source errors, and scan summaries are recorded.
- **Installer:** PowerShell verifies the published SHA-256 checksum, installs Python 3.11+ into an isolated virtual environment, checks the installed CLI, and writes a timestamped installer log. Node.js/npm are development tooling only, not monitor runtime prerequisites.

### Detection boundaries

This is a monitor of public artifacts, not a live Discord API conformance test. It cannot infer when a staged rollout reaches every application, detect undocumented internal changes, or guarantee that a spec diff corresponds to production behavior. A docs commit may change prose without changing API behavior. The OpenAPI specification has known limitations and can diverge from the documentation.

A history-gap warning is emitted when a saved documentation/spec commit head is outside the 100-commit fetch window. A source's validators and baseline advance only after that source fetch and parse succeeds.

## Core API surface reference

### HTTP REST API

- Discord's API is versioned. The API reference documents the API base and versioned request paths, such as \`/api/v10\`.
- Treat endpoint response schemas, permission requirements, error behavior, and deprecation notes as part of the contract.
- Avoid relying on undocumented or private endpoints. This monitor does not probe Discord endpoints; it only tracks public source changes.

### Rate limits

- REST rate limits can be route-specific and global. Do not hard-code a fixed per-route request count.
- Use response metadata such as \`X-RateLimit-Bucket\`, \`X-RateLimit-Remaining\`, \`X-RateLimit-Reset-After\`, \`Retry-After\`, and documented scope indicators.
- On HTTP 429, honor the returned retry delay and distinguish global, shared, and user-related scopes.
- Gateway connection and Identify concurrency limits are distinct from REST request limits.
- GitHub's unauthenticated REST API limit is 60 requests per hour per originating IP. The monitor uses two commit-feed calls per scan and sets a five-minute minimum watch interval to stay below that budget in steady-state operation; an optional GitHub token provides a larger authenticated budget.

### Gateway

- The Gateway is a persistent WebSocket event interface. Its lifecycle includes connection negotiation, Hello/heartbeat, Identify, Ready, reconnect, and Resume paths.
- Intents determine which event families an application receives. Privileged intents may require enablement or approval.
- Gateway connection and Identify concurrency limits are distinct from REST request limits.
- A bot should request only the intents and permissions it actually needs.

### Interactions and webhooks

- Interaction delivery can occur over the Gateway or through HTTP interactions endpoints, depending on the integration setup.
- An interaction's initial response must be sent within the documented acknowledgement window; the documented deadline is 3 seconds. Follow-up interaction tokens have a limited lifetime (documented as 15 minutes).
- HTTP-delivered interaction/webhook requests include signature metadata. Validate \`X-Signature-Ed25519\` and \`X-Signature-Timestamp\` against the raw request body before trusting the payload.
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
