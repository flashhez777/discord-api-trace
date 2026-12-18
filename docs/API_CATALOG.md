# Discord API catalog

Discord API Trace includes an on-demand, locally cached explorer for the documented public Discord Developer Platform.

## What is catalogued

- **HTTP REST API:** every operation published in Discord's stable OpenAPI document, including method, route, operation ID, tags, summary, deprecation marker, parameters, request-body presence, response codes, and security metadata.
- **Preview REST API:** a separate snapshot of the experimental preview OpenAPI document. Preview operations and components are never merged into stable output.
- **Reusable components:** schemas, parameters, responses, request bodies, headers, security schemes, examples, callbacks, links and OpenAPI 3.1 path items. Complete component JSON is retained in the cache.
- **Gateway and Voice transport references:** send and receive event tables, intents, bit values, privileged-intent labels, Gateway opcodes and close codes, Voice opcodes and close codes, HTTP response codes and Discord JSON error codes.
- **Developer documentation:** the full official documentation index from Discord's published llms.txt, including Activities, bots, components, Social SDK, Embedded App SDK, OAuth2, permissions, resources, webhooks, voice and monetization when listed upstream.

The catalog is refreshed from official public Discord specification/documentation sources. It does not use a bot token, user token, OAuth token, or undocumented Discord endpoint. Undocumented or client-internal routes are intentionally excluded.

Discord's public OpenAPI source warns that preview definitions can change without notice and that developer documentation takes precedence when the two disagree. Stable and preview data are preserved independently; source errors are shown rather than silently treating a missing source as an empty API.

## Commands

    discord-api-trace
    discord-api-trace ui
    discord-api-trace api sync
    discord-api-trace api summary
    discord-api-trace api routes
    discord-api-trace api routes --method GET --query guild
    discord-api-trace api routes --preview --limit 0
    discord-api-trace api schemas
    discord-api-trace api schemas --group schemas --query message
    discord-api-trace api schemas --show Message
    discord-api-trace api gateway --section all
    discord-api-trace api gateway --section intents
    discord-api-trace api docs --query oauth
    discord-api-trace api search interaction
    discord-api-trace api --offline summary

The first API command without a cache synchronizes the official source set. Run api sync to refresh it explicitly. The normalized cache is api-catalog.json in the application's state directory. --offline prevents network access and requires an existing catalog.

## Coverage and limitations

This catalog is a navigable inventory of the public, documented developer API. It does not claim that every route is available to every application: authentication, scopes, intents, permissions, installation context, verification, entitlement, feature gates and rate limits still apply. REST route presence does not mean an operation can safely be called without credentials or permissions. OpenAPI snapshots may not include every documentation nuance. The official Developer Documentation remains authoritative.

The monitor's default live service telemetry stays intentionally unauthenticated and read-only. The API catalog does not issue arbitrary API calls, send Gateway Identify, subscribe to private events, or store Discord credentials.


## API observatory

The API catalogue is now paired with a strict active-probe policy and contract drift history. See [API observatory design and privacy](API_OBSERVATORY.md) for the read-only Gateway probe, endpoint policy map, stored metadata, local dashboard endpoints and Prometheus metrics.
