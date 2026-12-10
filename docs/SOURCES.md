# Source policy

Discord API Trace is a public-source monitor. It prefers upstream-maintained Discord sources and keeps each source's authority and stability level explicit.

## Primary Discord sources

1. **Discord Developer Changelog** — <https://docs.discord.com/developers/change-log> and its published MDX source at <https://raw.githubusercontent.com/discord/discord-api-docs/main/developers/change-log.mdx>. The parser extracts Discord's structured \`<Update>\` entries and treats them as official announcements.
2. **Discord Developer Documentation repository** — <https://github.com/discord/discord-api-docs>. The monitor reads the 100 newest commits and uses GitHub's compare endpoint to enumerate changed file paths when the previous head is still within the returned history window. This is official documentation history, but individual changes can be editorial, example-only, or behavioral.

## Structural API signals

The official <https://github.com/discord/discord-api-spec> repository contains two OpenAPI 3.1 documents:

| File | Project source ID | Interpretation |
|---|---|---|
| <https://raw.githubusercontent.com/discord/discord-api-spec/main/specs/openapi.json> | \`discord-api-spec-stable\` | Standard specification describing the stable, public API surface |
| <https://raw.githubusercontent.com/discord/discord-api-spec/main/specs/openapi_preview.json> | \`discord-api-spec-preview\` | Preview specification containing unstable and/or experimental API features |

Discord describes the OpenAPI repository as a public preview, says it can change without notice, and explicitly directs developers to follow the official docs when the spec disagrees. Therefore:

- Stable and preview documents have separate baselines and event source IDs.
- The monitor fingerprints operations and component definitions; it does not treat the preview document as a stable production contract.
- A structural diff is evidence that the published spec changed, not proof that the endpoint has shipped or that every client experiences the change.
- Removal-based \`potentially-breaking\` classifications are heuristics that prioritize human review. They are not a full OpenAPI semantic compatibility check.

## Source confidence labels

| Label | Meaning |
|---|---|
| \`primary-announcement\` | An entry in Discord's official Developer Changelog. |
| \`official-docs-history\` | A commit or changed file in Discord's official developer-docs repository. Inspect the diff to determine behavioral impact. |
| \`stable-spec-structure\` | An operation or component change in the standard OpenAPI document. Treat as a structural signal and verify against the docs. |
| \`preview-spec-structure\` | An operation or component change in the preview OpenAPI document. Experimental; do not assume production availability. |
| \`community\` | Third-party commentary, wrapper libraries, issue discussions, and examples. These are not automatically polled or treated as authority. |

## API request behavior

- Requests are unauthenticated by default and only read public changelog, repository, and specification resources.
- An optional \`GITHUB_TOKEN\` environment variable is sent only to \`api.github.com\`. It is not sent to Discord or raw-content hosts and is not included in application logs.
- Conditional GETs use upstream ETags and \`Last-Modified\` values when available.
- GitHub commit feeds request up to 100 commits. A compare request is made only when the documentation repository head changes and the previous head remains in the returned commit window.
- Explicit short \`Retry-After\` delays are honored within a configured bound. Long delays and primary rate-limit exhaustion are reported rather than silently retried.
- The monitor does not call Discord's authenticated REST API or Gateway, and does not probe private or undocumented endpoints.

## Data handling

The local state file stores scan timestamps, per-source validators and repository heads, parsed OpenAPI fingerprints, source health, and a bounded event history. It does not store raw bot tokens, OAuth credentials, Discord user data, or full OpenAPI response documents.

Default state and log locations on Windows:

- State: \`%LOCALAPPDATA%\\discord-api-trace\\state.json\`
- Monitor logs: \`%LOCALAPPDATA%\\discord-api-trace\\logs\\monitor.log\`
- Installer logs: \`%LOCALAPPDATA%\\discord-api-trace\\logs\\installer-*.log\`

The state directory can be changed with \`DISCORD_API_TRACE_DATA\`. The monitor log location can be overridden with \`--log-file\`, or disabled with \`--no-log-file\`.

## Primary references

- [Discord API Reference](https://docs.discord.com/developers/reference)
- [Discord Developer Changelog](https://docs.discord.com/developers/change-log)
- [Discord official developer docs source](https://github.com/discord/discord-api-docs)
- [Discord OpenAPI specification and caveats](https://github.com/discord/discord-api-spec#readme)
- [GitHub REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)
