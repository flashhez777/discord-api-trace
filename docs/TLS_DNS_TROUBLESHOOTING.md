# TLS certificate and DNS troubleshooting

Discord API Trace keeps TLS hostname checking and certificate validation enabled. It does not silently accept self-signed certificates and does not disable TLS verification.

## TLS: `CERTIFICATE_VERIFY_FAILED` / self-signed certificate in chain

All application HTTPX clients (live telemetry, diagnostics, API catalog, GitHub source fetching, GitHub authorization and agent uploads), the direct TLS/DoT probes, and the Discord Gateway WebSocket now share a verified TLS context backed by the native operating-system CA store through Truststore:

- Windows: Windows CryptoAPI certificate stores.
- macOS: the macOS Security certificate store.
- Linux: the system OpenSSL trust configuration.

This allows an approved organization root CA already trusted by the machine to be recognized by the monitor, instead of relying only on a Python-bundled CA list. The client also retains HTTPX proxy environment handling.

If the error remains, the presented certificate chain is not trusted by the operating system. This often happens when an HTTPS inspection proxy, antivirus HTTPS scanning, VPN, or corporate gateway presents a certificate issued by a private CA.

1. Open the failing Discord URL in a normal browser on the same machine and inspect the certificate issuer.
2. Obtain the issuing **root CA certificate** and its fingerprint from the network/security administrator or the security product's official documentation.
3. Verify that fingerprint through an independent trusted channel before installing it.
4. Install only that approved root CA in the appropriate system Trusted Root CA store, or provide an approved PEM CA bundle through `SSL_CERT_FILE` or the application-specific `DISCORD_API_TRACE_CA_FILE`. An optional OpenSSL-hashed CA directory can be configured with `SSL_CERT_DIR`. These locations are loaded into each application's verified TLS context alongside native OS roots; they are not imported into the machine-wide store and never replace certificate validation.
5. Restart Discord API Trace and run `discord-api-trace doctor --json`. Its `tls` section confirms which configured CA sources exist without exposing their local paths, then run a fresh telemetry sample.

Do not import an unknown certificate, do not install a server/leaf certificate as a root, and do not set `verify=False` or disable certificate checks.

Example for the current PowerShell session when your administrator has supplied an approved PEM bundle:

```powershell
$env:DISCORD_API_TRACE_CA_FILE = 'C:\Path\To\Approved-Network-Root-CA.pem'
& 'C:\Path\To\discord-api-trace.cmd' doctor --json
& 'C:\Path\To\discord-api-trace.cmd' trace
```

For a persistent setting, configure `DISCORD_API_TRACE_CA_FILE` or `SSL_CERT_FILE` in the user's environment and restart the application/service so the background process inherits the updated setting. The variable must point to a PEM-encoded CA certificate or CA bundle, not a private key or an arbitrary HTTPS server certificate. `DISCORD_API_TRACE_CA_FILE` is application-specific; `SSL_CERT_FILE` and `SSL_CERT_DIR` retain their standard Python/OpenSSL meanings. Multiple configured CA files/directories are loaded additively alongside the system trust store. The optional aioquic QUIC probes use certifi's public CA bundle as their baseline and append the same approved custom CA file/directory; they still require certificate-chain and hostname validation.

## DNS: `[Errno 11001] getaddrinfo failed`

The monitor now requests A and AAAA results together with `AF_UNSPEC`, which is also Microsoft's recommended resolver pattern for avoiding a documented Windows search-suffix issue involving separate IPv6/IPv4 lookups. Transient resolver failures, including Windows `WSAHOST_NOT_FOUND (11001)` and `WSATRY_AGAIN (11002)`, receive up to five bounded attempts with delays of 0.2, 0.4, 0.8 and 1.2 seconds. Permanent resolver errors are not needlessly retried. The Gateway WebSocket connect path also retries one transient DNS setup failure. If all attempts fail, the monitor reports a DNS-specific diagnostic rather than a generic TLS/connection failure.

On Windows, inspect the active adapter's DNS configuration and test a Discord hostname:

```powershell
Get-DnsClientServerAddress
Resolve-DnsName discord.com
ipconfig /flushdns
Resolve-DnsName discord.com
```

If `Resolve-DnsName` still fails, the problem is below the application: check the adapter's configured DNS server, VPN/corporate DNS policy, router connectivity, and whether the configured resolver is reachable. On managed networks, use the DNS servers supplied by the organization rather than overriding them with public DNS.

A DNS failure and a TLS certificate failure can occur together, but they are separate stages: DNS must resolve the hostname before the client can reach the endpoint, and TLS must then validate the certificate chain. Fixing the CA trust does not repair an unreachable DNS server, and changing DNS does not make an untrusted certificate safe.

## What the fix changes

- Uses the native system trust store for HTTPX, direct TLS/DoT, and Gateway WebSocket TLS across the application.
- Preserves mandatory hostname and certificate validation; certificate-verification errors are never retried as if they were transient network errors.
- Adds `SSL_CERT_FILE`, `SSL_CERT_DIR` and `DISCORD_API_TRACE_CA_FILE` as additional CA locations.
- Reports missing or invalid additional CA paths before starting network operations.
- Requests IPv4/IPv6 resolution with `AF_UNSPEC` and retries transient `getaddrinfo` failures with a bounded backoff.
- Retries transient DNS errors surfaced by the WebSocket client as well as by the standalone resolver.
- Uses certifi plus configured additional CA locations for the optional aioquic QUIC probes, without changing their mandatory certificate verification.
- Preserves configured HTTP/HTTPS proxy handling and never exposes proxy credentials or private CA filesystem paths in the doctor summary.


## Statuspage history read timeouts and latency coverage

The incident and scheduled-maintenance history feeds use bounded 12-second connection and 8-second response-read timeouts, plus one clean retry for a read-idle failure. Each feed is retained independently, so a failed maintenance feed does not discard successful incident history (or vice versa). The complete-history refresh timestamp advances only after both feeds succeed. History-feed failures do not change the live service rollup.

Each distinct monitored Discord service hostname reports DNS resolution time, three direct TCP/443 connect RTT samples, HTTPS request duration, time to first byte (TTFB), and response-body download duration. The Gateway additionally reports WebSocket connect/Hello timing and Ping/Pong RTT. Endpoints sharing a hostname reuse the host-level TCP measurement. These measurements represent the current machine's network vantage point; worldwide per-region latency requires remote agents running in those regions.
