# Always-on dashboard operations

Discord API Trace installs a local dashboard and a separate background telemetry worker. The dashboard server binds to IPv4 loopback only (127.0.0.1); it is not exposed as a public web server.

## Install and automatic startup

- **Windows:** the installer registers a per-user Task Scheduler task triggered at sign-in. It runs the GUI launcher without a console window and is configured to restart after a process failure.
- **Linux:** the installer enables a systemd user service with Restart=on-failure and a five-second restart delay. If systemd user services are unavailable, it creates desktop-session autostart. The installer attempts to enable user lingering when loginctl permits it; otherwise service lifetime may follow the user's login session.
- **macOS:** the installer creates a LaunchAgent with RunAtLoad and KeepAlive, so launchd brings the monitor up at login and restarts it if the process exits.

The standard installer starts the local server and opens the dashboard after installation. --no-launch / -NoLaunch suppresses the immediate launch but still installs the future-login startup configuration.

## Continuous telemetry

The background worker samples Discord's public service endpoints every 30 seconds. It keeps running when the dashboard tab or browser window is closed, stores the latest sample and historical events locally, and makes them available through the loopback dashboard API. The activity panel reads the rotating structured log and persisted event history; selecting a record opens its full JSON context.

The global server status view is derived from Discord's official Statuspage summary feed. It lists published component groups, services, and Voice-region components, alongside active incidents and scheduled maintenance. Discord decides which components and regions it publishes. Local probes are measurements from this machine's network path and should not be interpreted as simultaneous probe coverage of every country.

## Availability boundary

“Always on” means automatic startup and process recovery while the computer is running and the operating system session/service manager is available. A powered-off computer cannot collect samples. Sleep, hibernation, a lost network connection, platform session policies, or missing permissions can also interrupt collection. For continuous monitoring across a personal computer's shutdowns or internet outages, deploy the monitor on an always-on server or VPS and retain an independent external uptime check.

No Discord bot token or user account token is required for public Statuspage monitoring. Keep the local dashboard bound to loopback; do not reverse-proxy the unauthenticated local API to the public internet.
