"""Discord API Trace package."""

__version__ = "0.10.0"


## Always-on local dashboard

The desktop installer starts the loopback dashboard after installation and configures it to start again at user sign-in. The telemetry worker continues sampling Discord's public endpoints in the background, even when the browser window is closed. Windows uses a per-user Task Scheduler task with restart-on-failure; Linux uses a systemd user service where available (with desktop-session autostart fallback); macOS uses a LaunchAgent with KeepAlive.

The dashboard includes clickable service probes, incident and activity records, detailed JSON drill-downs, contextual help, and Discord's published global Statuspage components and Voice-region status. This is Discord's published status inventory plus measurements from the installed machine's network vantage, not a claim that the program independently probes every country or region.

The monitor samples every 30 seconds and stores its history locally. It runs only while the host is powered on and available; sleep, shutdown, internet outages, and platform session rules can pause collection. For continuous monitoring across host restarts and outages, install it on an always-on server or VPS. See [Always-on dashboard operations](docs/ALWAYS_ON_DASHBOARD.md).
