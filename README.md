# Discord API Trace

**Discord API change monitoring, in Python.** Discord API Trace follows Discord's public developer changelog and the two official GitHub repositories that describe the platform's API and documentation.

[![CI](https://github.com/flashhez777/discord-api-trace/actions/workflows/ci.yml/badge.svg)](https://github.com/flashhez777/discord-api-trace/actions/workflows/ci.yml)

- **Version:** `0.0.0`
- **Runtime:** Python 3.11+
- **Project tooling/dependency manager:** Node.js 20+ and npm 10+
- **Platform:** Windows installer included; Python CLI is cross-platform

## Install on Windows

Open PowerShell and run:

```powershell
irm https://github.com/flashhez777/discord-api-trace/releases/latest/download/install.ps1 | iex
```

The installer places the project in:

```text
%USERPROFILE%\discord-api-trace
```

It checks for Python 3.11+ and Node.js 20+, optionally installs missing runtimes through `winget`, creates `.venv`, installs the Python project and its test extra, installs npm-managed formatting/lint tooling, and adds the project directory to the current user's `PATH`. It verifies the downloaded release ZIP against the SHA-256 manifest before extracting it.

The release download is published by the repository's release workflow. For a source checkout, use:

```powershell
git clone https://github.com/flashhez777/discord-api-trace.git "$env:USERPROFILE\discord-api-trace"
Set-Location "$env:USERPROFILE\discord-api-trace"
.
\install.ps1
```

## Commands

Run these from a new PowerShell window after installation:

```powershell
discord-api-trace scan
discord-api-trace status
discord-api-trace history
discord-api-trace history --json
discord-api-trace watch --interval 900
```

`scan` fetches all sources once. The first successful scan creates a quiet baseline; later scans print changes discovered since the preceding scan. `watch` repeats scans at the requested interval (minimum 60 seconds). State is stored outside the Git checkout in `%LOCALAPPDATA%\discord-api-trace\state.json` on Windows.

To use a custom state directory:

```powershell
$env:DISCORD_API_TRACE_DATA = "$env:USERPROFILE\discord-api-trace-data"
discord-api-trace scan
```

## Tracked sources

| Source | What is monitored | Authority |
|---|---|---|
| [Discord Developer Changelog](https://docs.discord.com/developers/change-log) | Published API, Gateway, SDK, component, OAuth2, and platform changes | Primary |
| [discord/discord-api-docs](https://github.com/discord/discord-api-docs) | Commits to Discord's official developer documentation | Primary documentation history |
| [discord/discord-api-spec](https://github.com/discord/discord-api-spec) | Commits to Discord's OpenAPI specification | Secondary structural signal |

Discord labels its OpenAPI specification a public preview, warns that it may be incorrect or change without notice, and explicitly says to follow the docs when they disagree. Discord API Trace therefore keeps OpenAPI-spec changes distinct from documentation/changelog events. It does not interpret a spec-only change as a confirmed production API behavior change.

## What version 0.0.0 does

- Reads the official changelog's MDX `<Update>` records and extracts date, title, summary, category tags, and source URL.
- Tracks recent commit heads in the two official Discord repositories.
- Saves per-source baselines, ETags, last-modified timestamps, and a bounded local event history.
- Uses conditional HTTP requests when upstream servers provide ETags or `Last-Modified` headers.
- Handles transient server/network failures and reports GitHub API rate-limit responses without silently advancing a failed source's baseline.
- Supports JSON output for automation and a repeating watch mode.

This first release is intentionally read-only. It does not authenticate to Discord, access user accounts, make changes to servers/apps, inspect private endpoints, or need a Discord bot token. It monitors public source material only.

## Development

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
npm install
.\.venv\Scripts\python.exe -m pytest -q
npm run format:check
npm run lint:md
```

Node.js/npm manages the repository's JavaScript-based documentation quality tools. The tracker itself is Python; its runtime requirements are declared in `pyproject.toml` and installed into the virtual environment by `install.ps1`.

## Configuration and state

No secrets or environment tokens are required. The only supported configuration in this release is the state directory override `DISCORD_API_TRACE_DATA`. Source URLs are deliberately defined in `discord_api_trace/tracker.py` so that source changes are reviewable in version control.

## Research and limitations

See [Discord API research notes](docs/DISCORD_API_RESEARCH.md) and [source policy](docs/SOURCES.md). Public repository commit polling is bounded to the 50 newest commits per repository on each scan. If the stored head falls outside that window, the tracker raises a history-gap warning rather than claiming a complete diff. Use frequent polling for active development periods.

Discord's API behavior, rate limits, permission model, and supported capabilities can change. Always validate implementation decisions against the live [official developer docs](https://docs.discord.com/developers/intro) and changelog.

## License

MIT. See [LICENSE](LICENSE).
