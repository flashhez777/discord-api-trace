# Discord API Trace

**A persistent monitor for Discord API changes.** Discord API Trace watches Discord's published developer changelog, official documentation history, and both variants of Discord's OpenAPI specification. It compares API operations and schema components instead of treating every Git commit as an API change.

[![CI](https://github.com/flashhez777/discord-api-trace/actions/workflows/ci.yml/badge.svg)](https://github.com/flashhez777/discord-api-trace/actions/workflows/ci.yml)

- **Version:** \`0.1.0\`
- **Runtime:** Python 3.11+
- **Windows installer:** PowerShell 5.1+
- **Platform:** Windows, Linux, and macOS for the Python CLI

## Install on Windows

Open PowerShell and run:

\`\`\`powershell
irm https://github.com/flashhez777/discord-api-trace/releases/latest/download/install.ps1 | iex
\`\`\`

The installer installs the monitor under:

\`\`\`text
%USERPROFILE%\\discord-api-trace
\`\`\`

It verifies the downloaded ZIP against the release SHA-256 manifest, checks for Python 3.11+ (and can install Python 3.12 through \`winget\`), creates an isolated \`.venv\`, installs the Python monitor, verifies the CLI, and adds the install directory to the current user's \`PATH\`.

**Node.js and npm are not runtime requirements.** They are used only by the repository's optional Markdown formatting and lint tooling.

The installer writes a timestamped log under:

\`\`\`text
%LOCALAPPDATA%\\discord-api-trace\\logs\\installer-YYYYMMDD-HHMMSS.log
\`\`\`

To select a custom installation path when running a downloaded installer:

\`\`\`powershell
.\\install.ps1 -InstallDir "$env:USERPROFILE\\tools\\discord-api-trace"
\`\`\`

## Monitor Discord API changes

Run these commands in a new PowerShell window:

\`\`\`powershell
discord-api-trace scan
discord-api-trace status
discord-api-trace history
discord-api-trace history --json
discord-api-trace watch --interval 900
\`\`\`

- \`scan\` fetches all configured public sources and reports newly detected events.
- The first successful scan creates a quiet baseline; it records what exists without flooding the event history with old changes.
- \`watch\` repeats scans. Its default interval is 3,600 seconds; the minimum is 300 seconds without a GitHub token, or 60 seconds with a token.
- \`status\` shows each source's last health state, last attempt, last successful check, saved repository heads, and the number of OpenAPI operations/components being monitored.
- \`history\` displays the locally stored event history; \`--json\` emits machine-readable records.

State is stored outside the project directory:

\`\`\`text
%LOCALAPPDATA%\\discord-api-trace\\state.json
\`\`\`

The default rotating monitor log is:

\`\`\`text
%LOCALAPPDATA%\\discord-api-trace\\logs\\monitor.log
\`\`\`

Log controls:

\`\`\`powershell
discord-api-trace --log-level DEBUG scan
discord-api-trace --json-logs watch --interval 900
discord-api-trace --log-file "$env:TEMP\\discord-api-trace.jsonl" scan
discord-api-trace --no-log-file scan
\`\`\`

File logs use JSON records and rotate at 5 MB with four backups. Console logs go to stderr, leaving JSON scan output clean on stdout.

## Sources and what is detected

| Source | Monitor behavior | How to interpret it |
|---|---|---|
| [Discord Developer Changelog](https://docs.discord.com/developers/change-log) | Parses each MDX \`<Update>\` entry, including date, title, summary, category tags, and source URL | Discord's primary published announcement |
| [discord/discord-api-docs](https://github.com/discord/discord-api-docs) | Polls recent commits and compares the previous and current repository heads to surface changed file paths, change counts, and API-area categories | Official docs history; a file or commit change is not automatically an API behavior change |
| [discord/discord-api-spec commit history](https://github.com/discord/discord-api-spec/commits/main) | Records recent repository activity and the tracked revision | Repository activity indicator; the structural OpenAPI diffs below show the actual monitored API elements |
| [Stable OpenAPI document](https://github.com/discord/discord-api-spec/blob/main/specs/openapi.json) | Fingerprints HTTP operations, path-level parameters, and named schema/component definitions | Structural signal from the standard public specification |
| [Preview OpenAPI document](https://github.com/discord/discord-api-spec/blob/main/specs/openapi_preview.json) | Independently fingerprints and compares preview operations and components | Experimental signal; do not treat as a production contract |

OpenAPI comparisons detect added, removed, and changed HTTP operations and components such as schemas, parameters, responses, request bodies, headers, and security schemes. The fingerprinting step normalizes object keys and order-insensitive arrays (including \`required\`, \`enum\`, and operation parameters) to reduce alerts caused by formatting-only reordering.

A removed operation or schema is marked **potentially-breaking**; an added definition is marked **new-surface**; a changed definition is marked **review**. These are review-priority heuristics, not proof of runtime behavior or a complete semantic compatibility analysis.

Discord describes its OpenAPI repository as a public preview, distinguishes the standard and preview files, and says to follow the official developer documentation when the specification disagrees with it. Discord API Trace therefore keeps the two spec feeds separate and does not let a preview-only change masquerade as an announced stable API change. See [source policy](docs/SOURCES.md).

## Rate limits and credentials

The monitor does not need a Discord account, bot token, or OAuth token. It only makes unauthenticated GET requests to public Discord documentation and public GitHub resources.

GitHub's unauthenticated REST API limit is 60 requests per hour per originating IP. The monitor polls two GitHub commit feeds per scan. Its 1-hour default interval is conservative; the 5-minute minimum allows 24 commit-feed requests per hour in steady state, leaving headroom for compare requests. For more frequent polling, configure a valid GitHub token:

\`\`\`powershell
$env:GITHUB_TOKEN = "YOUR_GITHUB_TOKEN"
discord-api-trace watch --interval 60
\`\`\`

Use a token with only the permissions needed to read public repository data. The client attaches it only to \`api.github.com\` requests, never to Discord or raw-content hosts, and never writes it to logs. Avoid putting tokens directly in scripts, command history, or source control. The monitor continues to work without a token.

## State, reliability, and logging

- HTTP requests use ETag and \`Last-Modified\` conditional headers when supported by the upstream.
- Network and server errors use bounded retries. Rate-limit responses are surfaced, and short explicit \`Retry-After\` delays are honored within a configured bound.
- A failed source fetch or parse does not advance that source's ETag, commit head, or spec snapshot. A failed documentation comparison remains pending and is retried.
- Each source has separate health metadata, including last attempt, last check, and last successful check. Health and attempt time are saved even when every upstream fails.
- State writes use a same-directory temporary file and atomic replacement.
- State schema v1 is migrated to v2 while preserving existing changelog IDs, repository heads, and stored events.
- Full OpenAPI documents are parsed in memory; compact SHA-256 fingerprints are stored instead of copying the JSON documents into local state.
- Repository commit polling is bounded to the 100 most recent commits per source. A history-gap warning is emitted when a saved head falls outside the returned window.
- Documentation-file events are categorized where possible (Gateway, permissions, OAuth2, interactions, components, REST resources, changelog, and reference docs) and include commit timestamps when available.

## Privacy and scope

Discord API Trace is a read-only public-source monitor. It does not call Discord's authenticated REST API or Gateway, probe undocumented endpoints, access user accounts, read local Discord client files, change servers/apps, or collect bot credentials. It monitors the public source material described above; it cannot detect private internal Discord changes that have not appeared in a monitored public source.

## Development

The application is Python. Node.js/npm is used only for repository documentation quality tooling.

\`\`\`powershell
py -3.11 -m venv .venv
.\\.venv\\Scripts\\python.exe -m pip install -e ".[dev]"
npm install
.\\.venv\\Scripts\\python.exe -m pytest -q
npm run lint:md
\`\`\`

See [Discord API research notes](docs/DISCORD_API_RESEARCH.md) and [source policy](docs/SOURCES.md).

## License

MIT. See [LICENSE](LICENSE).
