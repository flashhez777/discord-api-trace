# Source policy

Discord API Trace v0.0.0 starts with a small first-party source set. It prefers upstream-maintained sources over third-party mirrors and treats source types according to their documented authority.

## Primary sources

1. **Discord Developer Changelog** — <https://docs.discord.com/developers/change-log> and its source file at <https://raw.githubusercontent.com/discord/discord-api-docs/main/developers/change-log.mdx>. This is the human-readable record for announced platform and API changes.
2. **Discord Developer Documentation repository** — <https://github.com/discord/discord-api-docs>. This repository describes the public Developer Platform intended for third-party developers. Its commit history is broader than API behavior alone, so a repository commit is surfaced as a documentation change, not automatically labeled as a breaking API change.

## Secondary source

3. **Discord API OpenAPI specification** — <https://github.com/discord/discord-api-spec>. This helps detect structural changes in documented REST operations and schemas. Discord calls it a public preview and says that the docs take precedence when the two disagree. A spec update by itself is not proof that an endpoint is live or supported in production.

## Additional sources for manual investigation

- Official API reference: <https://docs.discord.com/developers/reference>
- REST rate limits: <https://docs.discord.com/developers/topics/rate-limits>
- Gateway: <https://docs.discord.com/developers/events/gateway>
- Gateway events: <https://docs.discord.com/developers/events/gateway-events>
- OAuth2: <https://docs.discord.com/developers/topics/oauth2>
- Interactions: <https://docs.discord.com/developers/interactions/receiving-and-responding>
- Permissions: <https://docs.discord.com/developers/topics/permissions>
- Discord developer docs repository: <https://github.com/discord/discord-api-docs>
- Discord OpenAPI spec repository: <https://github.com/discord/discord-api-spec>

## Source confidence labels

| Label | Meaning |
|---|---|
| `primary` | A statement or change published in Discord's official changelog or docs. |
| `documentation-history` | A commit to Discord's docs repository; the diff still needs review to determine behavioral impact. |
| `spec-preview` | A commit to Discord's preview OpenAPI specification; it may be incomplete or inconsistent with the docs. |
| `community` | Third-party commentary, wrapper libraries, issue discussions, or examples. Not currently polled automatically. |

## What the tracker does not collect

- No user tokens, bot tokens, cookies, browser profiles, or local Discord client files.
- No private or internal Discord endpoints.
- No automated probing of endpoints or permissions.
- No third-party pages as authoritative descriptions of Discord behavior.

The tool performs unauthenticated GET requests to public documentation and public GitHub APIs. It does not call Discord's authenticated REST or Gateway APIs.
