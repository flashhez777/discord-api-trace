# GitHub App setup

Discord API Trace's optional `auth` command uses GitHub App Device Flow. The workflow is inspired by the GitHub login and read-only star/follow checks in [BadgeMaxxer](https://github.com/ItzMeShadow999/BadgeMaxxer), while this repository uses its own implementation and a dedicated app. Do not reuse another project's Client ID.

## 1. Register your GitHub App

Open [GitHub Developer settings](https://github.com/settings/apps/new) while signed in to the GitHub account that owns the project.

Use these settings:

| Setting | Value |
|---|---|
| GitHub App name | Discord API Trace (or another available name) |
| Homepage URL | [Discord API Trace repository](https://github.com/flashhez777/discord-api-trace) |
| Webhook | Inactive; no webhook URL or secret is needed |
| Device Flow | Enabled |
| Repository permissions | Metadata: Read-only |
| Account permissions | Starring: Read-only |
| Organization permissions | No access |
| Events | None |

The app needs only read access to public repository metadata and the signed-in user's star state. The follow-state check uses GitHub's public user-relationship endpoint. No write permission is requested, and Discord API Trace never stars or follows accounts automatically.

For a public release that other GitHub users can authorize, make the GitHub App public after creation. A private app is suitable only when the app is intended for its owner.

## 2. Enable Device Flow and copy the Client ID

In the app's settings, open **General** and enable **Device Flow** in **Identifying and authorizing users**. Device Flow is required for a command-line application. Copy the **Client ID** from the app's General page. The Client ID is different from the App ID.

Open **Install App** for your GitHub App and install it on the account that owns `flashhez777/discord-api-trace`. Choose **Only select repositories** and select `discord-api-trace`. A user can authorize a GitHub App without an installation, but its user access token can only access resources in accounts where the app is installed. This project also passes repository ID `1490786436` in the device token exchange to further restrict the token to this repository.

Do not put a GitHub App private key or client secret in Discord API Trace. The Device Flow client sends the public Client ID and a short-lived device code; the user access token is returned after you approve the login.

## 3. Configure Windows

In PowerShell, replace the example value with your app's Client ID:

```powershell
$clientId = "Iv23YOUR_GITHUB_APP_CLIENT_ID"
[Environment]::SetEnvironmentVariable(
    "DISCORD_API_TRACE_GITHUB_CLIENT_ID",
    $clientId,
    "User"
)
$env:DISCORD_API_TRACE_GITHUB_CLIENT_ID = $clientId
```

Open a new PowerShell window after setting the persistent user variable, or set the current session variable as shown above. When the installer launches the live-monitor window, it runs this GitHub check before `watch` if the Client ID is configured. If no Client ID is set, monitoring starts normally and you can run `discord-api-trace auth` later. The Linux/macOS `install.sh` installer follows the same behavior in the terminal it opens.

For Linux and macOS, add this to your shell profile:

```sh
export DISCORD_API_TRACE_GITHUB_CLIENT_ID="Iv23YOUR_GITHUB_APP_CLIENT_ID"
```

## 4. Authorize and verify

Run:

```powershell
discord-api-trace auth
```

Discord API Trace opens `https://github.com/login/device`, displays a one-time user code, and polls GitHub until you authorize or the code expires. Sign in to GitHub in the browser and approve the Discord API Trace app.

After authorization, the command verifies:

- The authenticated GitHub username.
- Whether that account starred [flashhez777/discord-api-trace](https://github.com/flashhez777/discord-api-trace).
- Whether that account follows [flashhez777](https://github.com/flashhez777).

If an action is missing, the CLI prints the corresponding GitHub page. Complete it manually, then run `discord-api-trace auth` again. GitHub does not allow an account to follow itself, so the maintainer account is exempt from that follow check. The repository-star check is still performed for the owner account.

## Privacy and security

- The flow uses GitHub App Device Flow and the app's public Client ID; no client secret or private key is shipped with the CLI.
- The access token is held in memory only for the duration of the command. It is not written to the telemetry state directory, logs, or configuration files.
- The command makes read-only GitHub API requests. It does not star repositories, follow accounts, change profile data, access private repositories, or request a Discord token.
- The flow is optional and separate from Discord connectivity telemetry.
- A GitHub App can be configured later under [GitHub Developer settings](https://github.com/settings/apps).

## Reference

The device authorization sequence is based on GitHub's official [GitHub App user access token guide](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-user-access-token-for-a-github-app). The star and follow checks use the documented [starring API](https://docs.github.com/en/rest/activity/starring) and [followers API](https://docs.github.com/en/rest/users/followers).
