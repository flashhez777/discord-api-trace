# Dashboard startup and continuous monitoring

Discord API Trace exposes a local dashboard bound to IPv4 loopback only
(127.0.0.1). It is not exposed as a public web server.

## Startup behavior

- **Windows:** the installer opens the dashboard once after installation. It never registers a Windows Scheduled Task and does not configure automatic startup at boot or sign-in. During install and upgrade, it scans Task Scheduler (including hidden tasks and nested task folders), stops running Discord API Trace tasks, and removes registrations identified by the `Discord API Trace` task-name prefix or an action targeting the app's `discord_api_trace.gui` module / `discord-api-trace` installation path. Unrelated scheduled tasks are left untouched.
- **Linux:** the installer creates a desktop application-menu launcher and opens the dashboard once after installation. It does not create, enable, or start a systemd user service, cron job, or desktop-session autostart entry. During an upgrade, it stops/disables and removes only the legacy `discord-api-trace.service` unit and `discord-api-trace.desktop` autostart entry created by older releases. Other services and global user startup settings are left untouched.
- **macOS:** the installer creates a LaunchAgent with RunAtLoad and KeepAlive, so launchd brings the monitor up at login and restarts it if the process exits.

On Windows and Linux, `-NoLaunch` / `--no-launch` suppresses the one-time post-install launch; no automatic startup is configured. On macOS, `--no-launch` suppresses the immediate launch but leaves the LaunchAgent configured.

## Continuous telemetry

The background worker samples Discord's public service endpoints every 30 seconds while its process is running. It keeps running when the dashboard tab or browser window is closed, stores the latest sample and historical events locally, and makes them available through the loopback dashboard API. On Windows and Linux, the process is not automatically restarted at the next boot or sign-in; start the dashboard manually from its Start Menu/Desktop/application-menu launcher or run the GUI launcher command. The activity panel reads the rotating structured log and persisted event history; selecting a record opens its full JSON context.

The global server status view is derived from Discord's official Statuspage summary feed. It lists published component groups, services, and Voice-region components, alongside active incidents and scheduled maintenance. Discord decides which components and regions it publishes. Local probes are measurements from this machine's network path and should not be interpreted as simultaneous probe coverage of every country.

## Availability boundary

A running dashboard process can collect samples while the host is powered on and the operating system session/service manager is available. A powered-off computer cannot collect samples. Sleep, hibernation, a lost network connection, platform session policies, or missing permissions can also interrupt collection. For continuous monitoring across a personal computer's shutdowns or internet outages, deploy the monitor on an always-on server or VPS and retain an independent external uptime check.

No Discord bot token or user account token is required for public Statuspage monitoring. Keep the local dashboard bound to loopback; do not reverse-proxy the unauthenticated local API to the public internet.
