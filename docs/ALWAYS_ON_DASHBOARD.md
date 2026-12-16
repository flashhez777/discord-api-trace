# Dashboard startup and continuous monitoring

Discord API Trace exposes a local dashboard bound to IPv4 loopback only
(127.0.0.1). It is not exposed as a public web server.

## Startup behavior

- **Windows:** the installer opens the dashboard once after installation. It never registers a Windows Scheduled Task and does not configure automatic startup at boot or sign-in. During an upgrade, it stops and unregisters the legacy per-user task named `Discord API Trace Dashboard`, preventing an old release from relaunching the dashboard.
- **Linux:** the installer enables a systemd user service with Restart=on-failure and a five-second restart delay. If systemd user services are unavailable, it creates desktop-session autostart. The installer attempts to enable user lingering when loginctl permits it; otherwise service lifetime may follow the user's login session.
- **macOS:** the installer creates a LaunchAgent with RunAtLoad and KeepAlive, so launchd brings the monitor up at login and restarts it if the process exits.

On Windows, `-NoLaunch` suppresses only the one-time post-install dashboard launch; there is no scheduled task left behind. On Linux and macOS, `--no-launch` suppresses the immediate launch but leaves the platform's installed background service configuration in place.

## Continuous telemetry

The background worker samples Discord's public service endpoints every 30 seconds while its process is running. It keeps running when the dashboard tab or browser window is closed, stores the latest sample and historical events locally, and makes them available through the loopback dashboard API. On Windows, the process is not automatically restarted at the next boot or sign-in; start the dashboard from its Start Menu/Desktop shortcut when needed. The activity panel reads the rotating structured log and persisted event history; selecting a record opens its full JSON context.

The global server status view is derived from Discord's official Statuspage summary feed. It lists published component groups, services, and Voice-region components, alongside active incidents and scheduled maintenance. Discord decides which components and regions it publishes. Local probes are measurements from this machine's network path and should not be interpreted as simultaneous probe coverage of every country.

## Availability boundary

A running dashboard process can collect samples while the host is powered on and the operating system session/service manager is available. A powered-off computer cannot collect samples. Sleep, hibernation, a lost network connection, platform session policies, or missing permissions can also interrupt collection. For continuous monitoring across a personal computer's shutdowns or internet outages, deploy the monitor on an always-on server or VPS and retain an independent external uptime check.

No Discord bot token or user account token is required for public Statuspage monitoring. Keep the local dashboard bound to loopback; do not reverse-proxy the unauthenticated local API to the public internet.
