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

### 2. Certificate trust and TLS inspection

Discord's published API reference states that its HTTP and WebSocket services use TLS 1.2. The monitor leaves Python/HTTPX certificate verification enabled. When a company security appliance intercepts TLS, install or reference the organization's trusted root CA using the supported Python/OpenSSL trust configuration:

```powershell
$env:SSL_CERT_FILE = "C:\\Certificates\\organisation-ca-bundle.pem"
```

```bash
export SSL_CERT_FILE="$HOME/certs/organisation-ca-bundle.pem"
# or use SSL_CERT_DIR for a prepared CA directory
```

Check that the machine clock is correct, the CA file contains the full required chain, the proxy certificate SAN matches its host, and the proxy is not presenting an expired certificate. Never set `verify=False`, disable hostname checks, or install an untrusted CA to force a health check green.

### 3. DNS, VPN, firewall and dual-stack routing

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
- **DNS/UDP and DNS/TCP** query Cloudflare and Google directly on port 53. HTTPS/SVCB type 65 checks modern service-binding records; EDNS(0) advertises a 1232-byte UDP payload and sets the DNSSEC OK bit.
- **DoT** uses TLS on port 853 with hostname verification. **DoH** uses HTTPS and HTTP/2 where negotiated. Resolver AD is reported as metadata only; this client does not validate DNSSEC signatures and trust chains locally.
- **TCP/TLS** are direct connections. TCP connect time and TLS handshake time are independent measurements; TLS uses the system trust store, hostname verification, and TLS 1.2 or newer.
- **HTTP/1.1 and HTTP/2** are independent HTTPS requests and honour HTTPX proxy and CA environment variables.
- **STUN** sends standards-compliant UDP Binding requests to public test services, measuring real UDP request/response RTT, loss and jitter. Its mapped endpoint reflects the public NAT-facing address and port; it is displayed locally and is not uploaded.
- **WSS** checks the public Discord Gateway handshake, Hello and Ping/Pong control frame without sending Identify.
- **HTTP/3** uses QUIC over UDP/443 and is optional. Install it with python -m pip install "discord-api-trace[quic]". An unavailable status means the extra is not installed; a failed probe can indicate UDP/443 filtering or a server that does not offer HTTP/3.

A UDP timeout is inconclusive about arbitrary UDP traffic: a useful UDP RTT measurement needs an application protocol that replies. This tool uses DNS and STUN rather than sending empty datagrams or generating unsolicited traffic. Direct UDP/TCP/TLS probes bypass configured HTTP proxies; use that distinction when comparing them with HTTPX results.

All requests have bounded timeouts and sample counts. The diagnostic suite is not a load test, port scanner, packet sniffer, or firewall bypass. It does not disable certificate verification, install a root certificate, alter DNS settings, or change the machine network configuration.
