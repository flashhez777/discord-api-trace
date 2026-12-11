# Cross-platform application and protocol support

Discord API Trace uses one responsive web interface instead of separate native UI implementations.

## Platform matrix

| Platform | User interface | Monitoring source | Installation |
|---|---|---|---|
| iOS / iPadOS | Installable Safari PWA | Browser-safe HTTPS, DNS-over-HTTPS, CDN image and WSS checks | Open the HTTPS dashboard in Safari and choose Share → Add to Home Screen → Open as Web App |
| macOS | Same PWA in the default browser/app window | Local Python agent for the complete OS networking matrix | install.sh; creates a lightweight Applications launcher |
| Windows 10 / 11 | Same PWA in the default browser/app window | Local Python agent for the complete OS networking matrix | install.ps1; creates Start Menu and Desktop shortcuts |
| Linux | Same PWA in Chromium app mode or default browser | Local Python agent for the complete OS networking matrix | install.sh; creates a .desktop application-menu entry |

## Browser-only versus local-agent measurements

A mobile PWA runs inside a browser sandbox. It can perform HTTPS requests, DNS-over-HTTPS through an HTTPS resolver, CDN asset timing, and a public WebSocket connection. Browser security does not expose arbitrary raw TCP/UDP sockets, ICMP Echo, the host route table, interface enumeration, or peer TLS certificate internals to an ordinary web application.

When installed on macOS, Windows, or Linux, the local Python agent binds to 127.0.0.1 only and serves the same static dashboard. The dashboard calls a same-origin JSON API; the agent performs the existing full diagnostic matrix, including raw TCP/UDP, ICMP, native route tracing, TLS, HTTP/1.1–3, DNS UDP/TCP/DoT/DoH/DoQ/DoH3 and Gateway WebSocket RTT. It does not expose an unauthenticated listener on the LAN, change system DNS, alter routes, disable certificate validation, or modify the firewall.

No Discord user token is required for public service checks. The browser does not attempt to authenticate or identify a Discord Gateway session; it opens the public gateway and measures the unauthenticated Hello/heartbeat acknowledgement path.

## PWA hosting

The PWA assets are packaged under `discord_api_trace/web/`. They can be deployed by manually running the Deploy PWA to GitHub Pages workflow after enabling GitHub Pages with the GitHub Actions source in repository settings. Service workers and PWA installation require a secure context; production hosting must use HTTPS. The local desktop agent uses `http://127.0.0.1`, which browsers treat as a trustworthy loopback development origin.

Once enabled, the Pages site is static and contains no API secrets. In browser-only mode, the relative local-agent API request simply fails to find a desktop agent and the PWA switches to browser-safe mode. No local machine data is uploaded to Pages.

## Limits

“Cross-platform” describes the common interface and supported operating environments, not identical kernel permissions. The desktop agent uses documented Python/OS interfaces where available. Browser-only iOS mode intentionally omits probes that the platform does not grant to web apps. Background monitoring duration and refresh behaviour are controlled by the operating system and browser when a PWA is suspended.
