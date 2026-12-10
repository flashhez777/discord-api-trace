# Discord API research notes

**Research snapshot:** 10 December 2026  
**Scope:** Public Discord Developer Platform API, Gateway, interactions, OAuth2, permissions, and source-monitoring strategy.

This document is a technical research index, not a promise that Discord's API behavior remains unchanged. Discord's own live documentation and changelog should be checked before shipping API-facing changes.

## Source hierarchy

1. Discord's Developer Changelog is the primary signal for announced platform changes.
2. The official `discord/discord-api-docs` repository captures changes to Discord's public developer documentation. A commit can be editorial, example-only, or behavioral; inspect its diff before classifying it.
3. Discord's `discord-api-spec` OpenAPI repository is a secondary structural signal. Discord labels it a public preview, warns that it may be incorrect or change without notice, and explicitly directs developers to follow the docs when they disagree.
4. Wrapper libraries, community posts, and issue threads can help find edge cases but are not authoritative statements of platform behavior.

## Core API surface

### HTTP REST API

- Discord's API is versioned. The API reference documents the API base and versioned request paths, such as `/api/v10`.
- Treat endpoint response schemas, permission requirements, error behavior, and deprecation notes as part of the contract.
- Avoid relying on undocumented or private endpoints. This project does not probe Discord endpoints; it only tracks public source changes.

### Rate limits

- Rate limits can be route-specific and global. Do not hard-code a fixed per-route request count.
- Use response metadata such as `X-RateLimit-Bucket`, `X-RateLimit-Remaining`, `X-RateLimit-Reset-After`, `Retry-After`, and the documented scope indicators.
- On HTTP 429, honor the returned retry delay and distinguish global, shared, and user-related scopes.
- Keep HTTP REST rate-limit policy separate from Gateway event limits.

### Gateway

- The Gateway is a persistent WebSocket event interface. Its lifecycle includes connection negotiation, Hello/heartbeat, Identify, Ready, reconnect, and Resume paths.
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

## Recent changelog snapshot (as seen on 10 December 2026)

The public changelog source available at research time included these recent entries. The tracker does not hard-code this list; it fetches the changelog on every scan and derives events from source content.

| Changelog date | Announced change | Why a developer should review it |
|---|---|---|
| 4 Dec 2026 | AVIF image output on Discord's CDN | CDN consumers may need to account for the `.avif` extension and animated AVIF query behavior. |
| 30 Nov 2026 | `actor` field for bot-join `USER_JOIN` system messages | Consumers of Gateway message payloads may need to handle a new optional actor identity. |
| 16 Nov 2026 | Channel obfuscation rolled out to all bots | Gateway payloads and `GET /guilds/{guild.id}/channels` may expose different visibility behavior for channels the bot cannot view. |
| 30 Oct 2026 | New guild/channel member and role permission endpoints | Integrations can retrieve calculated permission results instead of duplicating all local logic. |
| 29 Oct 2026 | Voice-channel status permission clarification and new channel/role position audit-log events | Permission checks and audit-log consumers may need to recognize the documented change. |
| 14 Oct 2026 | OAuth2 authorization responses include `iss` | OAuth2 redirect handlers should validate the issuer parameter as part of authorization-response validation. |

## Known limits in 0.0.0

- Changelog parsing follows the current MDX `<Update>` structure; a future format change may require a parser update.
- GitHub commit feeds are sampled at the 50 newest commits. A history-gap warning is emitted when the previous head is outside that window; complete historical reconstruction is not guaranteed.
- A documentation commit may change prose, examples, formatting, or a real API contract. The tracker records the commit but does not classify the exact behavioral impact in this version.
- An OpenAPI spec commit can represent corrections, generated updates, preview changes, or structural API changes. Human review is required.
- This project tracks public Discord sources; it does not monitor Discord's internal, private, or undocumented systems.

## Primary references

- [Discord API Reference](https://docs.discord.com/developers/reference)
- [Discord Rate Limits](https://docs.discord.com/developers/topics/rate-limits)
- [Discord Gateway](https://docs.discord.com/developers/events/gateway)
- [Discord Interactions](https://docs.discord.com/developers/interactions/receiving-and-responding)
- [Discord OAuth2](https://docs.discord.com/developers/topics/oauth2)
- [Discord official developer docs source](https://github.com/discord/discord-api-docs)
- [Discord OpenAPI spec README and caveats](https://github.com/discord/discord-api-spec#readme)
- [Discord changelog](https://docs.discord.com/developers/change-log)
