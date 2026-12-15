# Manual dashboard and on-demand telemetry

Discord API Trace provides a local dashboard that binds to IPv4 loopback only
(127.0.0.1). It is not exposed as a public web server.

## Manual launch and installer behavior

The desktop installer creates application shortcuts and opens the dashboard
once after installation unless `-NoLaunch` (Windows) or `--no-launch`
(Linux/macOS) is supplied.

The installer does **not** register an automatic sign-in or login startup
entry. It also removes legacy startup registrations from earlier releases:

- **Windows:** removes the old per-user Task Scheduler task named
  `Discord API Trace Dashboard`.
- **Linux:** disables/removes the old systemd user unit and removes the old
  desktop-session autostart entry.
- **macOS:** unloads and removes the old LaunchAgent plist.

No replacement task, service, LaunchAgent, or desktop autostart entry is
created. After installation, launch the application manually from the Start
Menu/Desktop shortcut or the Linux/macOS application launcher.

## On-demand telemetry

Opening the dashboard does not start a persistent telemetry worker. The
Refresh action requests one bounded telemetry collection cycle and stores its
results locally. Optional dashboard auto-refresh runs only while the dashboard
is open and follows the interval configured in the UI. Closing the dashboard
stops UI-triggered collection.

The CLI remains available for explicitly requested continuous monitoring:
run `discord-api-trace watch` in a terminal when a live watch session is
wanted, and stop it with Ctrl+C. That command runs only for the lifetime of
the manually started process; it does not register itself for future logins.

The activity panel reads the rotating structured log and persisted event
history. Selecting a record opens its full JSON context.

## Status and measurement scope

The global server status view is derived from Discord's official Statuspage
summary feed. It lists published component groups, services, and Voice-region
components, alongside active incidents and scheduled maintenance. Discord
decides which components and regions it publishes. Local probes are
measurements from this machine's network path and should not be interpreted
as simultaneous probe coverage of every country.

No Discord bot token or user account token is required for public Statuspage
monitoring. Keep the local dashboard bound to loopback; do not reverse-proxy
the unauthenticated local API to the public internet.
