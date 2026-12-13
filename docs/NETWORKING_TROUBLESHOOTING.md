# Discord API Trace · TLS and network troubleshooting

This guide covers the public Discord endpoints used by Discord API Trace and the HTTPX transport used to reach them. A local handshake timeout is not, by itself, evidence that Discord is down.

## Quick diagnosis

Run the built-in diagnostic report first:

```powershell
discord-api-trace doctor
discord-api-trace doctor --json
```

It reports the Python runtime, local state-file health, DNS results and whether proxy bypass rules apply. It shows proxy schemes only and does not print proxy URLs, usernames or passwords.

Compare the local path to the status service:

```powershell
Resolve-DnsName discordstatus.com
Test-NetConnection discordstatus.com -Port 443
```

```bash
getent ahosts discordstatus.com
curl -Iv --connect-timeout 12 https://discordstatus.com/api/v2/summary.json
```

These are independent diagnostics. A successful TCP handshake does not prove that TLS validation or HTTP response delivery will succeed.

## What the handshake timeout can mean

The reported `_ssl.c:1130: The handshake operation timed out` is produced by the TLS/OpenSSL path. It can happen while HTTPX is opening a connection to a proxy or while TLS is being negotiated with the destination. The exception text alone does not identify which hop stalled.

### 1. Check the HTTPS proxy URL scheme

This is a known HTTPX failure mode: `HTTPS_PROXY` is configured with an `https://` URL, but the proxy listener actually accepts plain HTTP CONNECT rather than TLS to the proxy itself. When that is the proxy's supported protocol, configure the proxy address with the `http://` scheme:

```powershell
$env:HTTPS_PROXY = "http://proxy-host:port"
$env:HTTP_PROXY  = "http://proxy-host:port"
```

```bash
export HTTPS_PROXY="http://proxy-host:port"
export HTTP_PROXY="http://proxy-host:port"
```

Replace the example host and port with values supplied by the network administrator. This scheme describes the client-to-proxy connection only. The tunnel destination is still `https://discordstatus.com`, `https://discord.com` or another HTTPS endpoint, and the destination certificate remains verified. Keep `NO_PROXY` / `no_proxy` intentional; do not bypass a required corporate proxy just to hide a failure.

An `https://` proxy URL is appropriate only when the proxy itself accepts TLS on its listening endpoint and its certificate chain is trusted. Do not change the scheme blindly; first confirm what the proxy actually supports.

The application-specific `DISCORD_API_TRACE_CA_FILE` accepts one PEM-encoded root/intermediate CA bundle and is additive to the system trust store. `SSL_CERT_FILE` and `SSL_CERT_DIR` are also loaded additively by the monitor. Run `discord-api-trace doctor --json` to see which CA environment variables are set and whether their configured file/directory exists; the report deliberately omits CA paths. The monitor never imports certificates into the OS store automatically and never falls back to unverified TLS.

### 2. Certificate trust and TLS inspection

Discord's published API reference states that its HTTP and WebSocket services use TLS 1.2. All application HTTPX clients, direct TLS/DoT probes and the Gateway WebSocket use the shared native OS trust store plus any explicitly configured additional CA locations; certificate and hostname verification remain enabled. When a company security appliance intercepts TLS, install or reference the organization's trusted root CA using the supported configuration:

```powershell
$env:DISCORD_API_TRACE_CA_FILE = "C:\\Certificates\\organisation-ca-bundle.pem"
# SSL_CERT_FILE and SSL_CERT_DIR are also supported.
```

```bash
export DISCORD_API_TRACE_CA_FILE="$HOME/certs/organisation-ca-bundle.pem"
# SSL_CERT_FILE and SSL_CERT_DIR are also supported.
```

Check that the machine clock is correct, the CA file contains the full required chain, the proxy certificate SAN matches its host, and the proxy is not presenting an expired certificate. Never set `verify=False`, disable hostname checks, or install an untrusted CA to force a health check green.

### 3. DNS, VPN, firewall and dual-stack routing

The system resolver is queried once with `AF_UNSPEC` so Windows can return A and AAAA records together; separate family-specific calls can trigger a documented Windows `WSAHOST_NOT_FOUND (11001)` search-suffix issue. Transient DNS failures are retried up to five times with a short bounded backoff by the shared resolver, and the Gateway WebSocket connection retries a transient name-resolution failure once. Persistent errors still require repair of the configured resolver or network path.

DNS can return IPv4 and IPv6 destinations with different reachability. Compare DNS answers on and off the VPN only when company policy allows. Check whether a firewall or TLS-inspection product is delaying or dropping outbound TCP/443, whether a captive portal is active, and whether the VPN routes Discord/Statuspage traffic through a congested gateway. MTU/fragmentation problems can also stall larger TLS handshakes or response bodies while small TCP probes succeed.

Do not infer a Discord outage from a single machine. Compare with Discord's official Statuspage and, where possible, another authorized network vantage. A local TCP connect RTT measures the direct socket path; an HTTPS request can use an HTTP proxy and therefore traverse a different route.

## Timeout and retry policy in v0.7.3

- Shared HTTP client: 12-second connect, 20-second read, 10-second write and 10-second connection-pool timeouts.
- Connection pool: up to 16 simultaneous connections with 12 keep-alive connections and a 20-second keep-alive expiry. Probe workers are bounded rather than expanded without limit.
- Statuspage incident and scheduled-maintenance history: 20-second connect and 30-second read timeouts, with no more than two retries for connection, connect-timeout or proxy-setup failures before response headers.
- Retry delay is short and bounded. The requests are GETs, so replaying a connection that failed before HTTP response headers is safe. Once headers/body processing starts, the request is not retried.
- HTTP 429 is treated as a rate-limit response, not retried. `Retry-After` and Discord's rate-limit metadata remain the relevant signals.
- A status-history refresh error preserves the last successful incident/maintenance archive and backs off before the next refresh. History is supplementary and does not by itself mark Discord's live service health as down.

These limits avoid the previous 5-second connect window and the small eight-connection pool without turning timeouts into unbounded waits or creating aggressive request loops.

## TLS protocol and User-Agent

Discord API Trace uses normal HTTPS certificate validation and preserves HTTPX environment-proxy/CA handling (`HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY`, `NO_PROXY`, `SSL_CERT_FILE` and `SSL_CERT_DIR`). The unauthenticated `GET /api/v10/gateway` request now sends the documented Discord-style `DiscordBot (url, version)` User-Agent. Other public web/status/CDN GET checks retain the application User-Agent.

Do not force obsolete TLS versions, disable SNI, pin undocumented cipher suites, or replace the system TLS stack. Let the supported Python/OpenSSL runtime negotiate a compatible secure protocol.

## Interpreting incident-history failures

The incident and scheduled-maintenance endpoints are deep-history feeds refreshed every five minutes. They are not the live Discord availability signal. If either history feed times out, the dashboard reports the history refresh issue and retains its previous successful archive. The web/API/Gateway/CDN and official current Statuspage summary continue to be evaluated independently.

## Safe diagnostics to attach to a bug report

Attach the output of `discord-api-trace doctor --json` only after checking that it contains no local paths or details you do not wish to share, plus the failed probe's `error_type`, `http_classification`, status code, timestamp and whether the machine is behind a VPN/proxy. Do not attach proxy URLs, credentials, bearer tokens, private CA files or full raw exception dumps.

## Primary references

- [HTTPX troubleshooting: SSL handshake operation timed out](https://www.python-httpx.org/troubleshooting/)
- [HTTPX timeouts](https://www.python-httpx.org/advanced/timeouts/)
- [HTTPX environment variables and proxy/CA configuration](https://www.python-httpx.org/environment_variables/)
- [HTTPX transports and connection retries](https://www.python-httpx.org/advanced/transports/)
- [HTTPX exception hierarchy](https://www.python-httpx.org/exceptions/)
- [Discord API Reference](https://docs.discord.com/developers/reference)
- [Discord official Statuspage API](https://discordstatus.com/api)
- [Discord brand guidelines](https://discord.com/branding)
- [Simple Icons Discord source artwork](https://github.com/simple-icons/simple-icons/blob/develop/icons/discord.svg)

## Advanced protocol diagnostics

Run the full, bounded network matrix from the affected machine:

\`\`\`powershell
discord-api-trace netdiag
discord-api-trace netdiag --host gateway.discord.gg --samples 5
discord-api-trace netdiag --json
\`\`\`

The report keeps each layer separate:

- **System DNS** measures the operating-system A/AAAA resolution path.
- **ICMP Echo** measures real echo RTT and packet loss using platform-native tools. Some routers and servers filter ICMP; a failed ping does not mean TCP or HTTPS is unavailable.
- **IPv4 and IPv6 TCP** are measured separately in addition to the dual-stack TCP test, making address-family routing failures visible.
- **Happy Eyeballs v2** races resolver-preferred IPv6/IPv4 stream candidates instead of waiting for a slow address family to fail serially. The default 250 ms connection-attempt delay follows RFC 8305; DNS resolution time and the winning family/address are reported separately.
- **Route trace** uses Windows `tracert` (ICMP) or POSIX `traceroute` / `tracepath` (normally UDP). It reports visible hops and RTT, plus path-MTU hints when the native utility exposes them. Routers commonly filter or rate-limit intermediate-hop replies; a missing hop is not proof of an end-to-end outage.
- **DNS/UDP and DNS/TCP** query Cloudflare and Google directly on port 53. HTTPS/SVCB type 65 checks modern service-binding records; EDNS(0) advertises a 1232-byte UDP payload and sets the DNSSEC OK bit.
- **DoT** uses TLS on port 853 with hostname verification. **DoH** uses HTTPS and HTTP/2 where negotiated. Resolver AD is reported as metadata only; this client does not validate DNSSEC signatures and trust chains locally.
- **TCP/TLS** are direct connections. TCP connect time and TLS handshake time are independent measurements; TLS uses the system trust store, hostname verification, and TLS 1.2 or newer.
- **HTTP/1.1 and HTTP/2** are independent HTTPS requests and honour HTTPX proxy and CA environment variables.
- **STUN** sends standards-compliant UDP Binding requests to public test services, measuring real UDP request/response RTT, loss and jitter. Its mapped endpoint reflects the public NAT-facing address and port; it is displayed locally and is not uploaded.
- **WSS** checks the public Discord Gateway handshake, Hello and Ping/Pong control frame without sending Identify.
- **HTTP/3** uses QUIC over UDP/443 and is optional. Install it with python -m pip install "discord-api-trace[quic]". An unavailable status means the extra is not installed; a failed probe can indicate UDP/443 filtering or a server that does not offer HTTP/3.
- **DoH3** sends a DNS wire-format POST (`application/dns-message`) through HTTP/3/QUIC to Cloudflare, independently measuring QUIC connection setup and the DNS request/response. It is an additional encrypted DNS path, separate from JSON DoH over HTTP/2 and DNS-over-QUIC (DoQ).

A UDP timeout is inconclusive about arbitrary UDP traffic: a useful UDP RTT measurement needs an application protocol that replies. This tool uses DNS and STUN rather than sending empty datagrams or generating unsolicited traffic. Direct UDP/TCP/TLS probes bypass configured HTTP proxies; use that distinction when comparing them with HTTPX results.

All requests have bounded timeouts and sample counts. The diagnostic suite is not a load test, port scanner, packet sniffer, or firewall bypass. It does not disable certificate verification, install a root certificate, alter DNS settings, or change the machine network configuration.

## Cutting-edge DNS discovery and QUIC transports

The matrix includes a Quad9 DNS-over-QUIC (DoQ) probe to 9.9.9.9:853 using dns.quad9.net as its authenticated TLS server name, plus a Cloudflare DNS-over-HTTPS-over-HTTP/3 (DoH3) wire-format POST, when the optional QUIC extra is installed. DoQ follows RFC 9250: QUIC on UDP/853, ALPN doq, a zero DNS message ID, and a length-prefixed DNS message on a QUIC stream. DoH3 sends a DNS wire-format POST over verified HTTP/3/QUIC using application/dns-message. If the optional dependency is absent, these QUIC DNS probes are shown as unavailable rather than failures. The project keeps DNS-over-TLS and DNS-over-HTTPS as separate fallback paths.

HTTPS/SVCB record inspection decodes the type 64 and 65 service parameters, including the ECH parameter (key 5). It reports only whether the DNS response publishes a non-empty ECH configuration. That is discovery evidence, not proof that the TLS client negotiated ECH: the Python ssl API used here does not expose a portable cross-platform ECH client configuration interface, so no ECH handshake is claimed by this diagnostic.

The route-racing implementation uses the RFC 8305 recommended 250 ms connection-attempt delay. DoH3 uses the DNS wire-format HTTP exchange defined by [RFC 8484](https://www.rfc-editor.org/rfc/rfc8484) over HTTP/3 as defined by [RFC 9114](https://www.rfc-editor.org/rfc/rfc9114). The native route trace is diagnostic only and does not change routes or firewall rules. A MASQUE CONNECT-UDP check is not enabled by default because it requires a user-configured RFC 9298-compatible proxy; generic UDP reachability cannot be inferred from an arbitrary empty datagram.
Standards and deployment references: [RFC 8305 Happy Eyeballs v2](https://www.rfc-editor.org/rfc/rfc8305), [RFC 8484 DNS over HTTPS](https://www.rfc-editor.org/rfc/rfc8484), [RFC 9114 HTTP/3](https://www.rfc-editor.org/rfc/rfc9114), [RFC 9298 MASQUE CONNECT-UDP](https://www.rfc-editor.org/rfc/rfc9298), [RFC 9250 DNS over QUIC](https://www.rfc-editor.org/rfc/rfc9250), [RFC 9848 ECH configuration in SVCB/HTTPS](https://www.rfc-editor.org/rfc/rfc9848), [RFC 9849 TLS Encrypted ClientHello](https://www.rfc-editor.org/rfc/rfc9849), and [Quad9's DoQ/DoH3 deployment announcement](https://quad9.net/news/blog/quad9-enables-dns-over-http-3-and-dns-over-quic/).

## HTTP and WebSocket proxy behavior

The HTTPX client honors the `HTTPS_PROXY`, `ALL_PROXY`, and `NO_PROXY`
environment variables for HTTPS requests. With websockets 15 or newer, the
Discord Gateway client also discovers operating-system proxy configuration
and the `WSS_PROXY` / `HTTPS_PROXY` environment variables. The installers
attempt to add optional SOCKS support. Use proxy URLs with an explicit scheme
such as `http://` or `socks5h://`.

The dashboard reports only whether a route is direct or proxied, its protocol
scheme, and whether it came from the environment or system configuration. It
never displays proxy hostnames, usernames, passwords, or full URLs. TLS
certificate and hostname verification remain enabled.

Raw TCP, UDP, ICMP, and route-trace probes intentionally remain direct
measurements from the local machine. They are not tunneled through an HTTP
proxy, so the dashboard labels those transport measurements separately from
HTTP and WebSocket routes. Anonymous public proxy lists are not imported or
selected automatically: their operators can observe traffic, and an extra
relay commonly increases latency and failure rates rather than improving them.


## Statuspage history read timeouts and latency coverage

The incident and scheduled-maintenance history feeds use bounded 12-second connection and 8-second response-read timeouts, plus one clean retry for a read-idle failure. Each feed is retained independently, so a failed maintenance feed does not discard successful incident history (or vice versa). The complete-history refresh timestamp advances only after both feeds succeed. History-feed failures do not change the live service rollup.

Each distinct monitored Discord service hostname reports DNS resolution time, three direct TCP/443 connect RTT samples, HTTPS request duration, time to first byte (TTFB), and response-body download duration. The Gateway additionally reports WebSocket connect/Hello timing and Ping/Pong RTT. Endpoints sharing a hostname reuse the host-level TCP measurement. These measurements represent the current machine's network vantage point; worldwide per-region latency requires remote agents running in those regions.
