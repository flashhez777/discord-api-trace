# TLS certificate and DNS troubleshooting

Discord API Trace keeps TLS hostname checking and certificate validation enabled. It does not silently accept self-signed certificates and does not disable TLS verification.

## TLS: `CERTIFICATE_VERIFY_FAILED` / self-signed certificate in chain

The telemetry HTTP client now validates using the native operating-system CA store through Truststore:

- Windows: Windows CryptoAPI certificate stores.
- macOS: the macOS Security certificate store.
- Linux: the system OpenSSL trust configuration.

This allows an approved organization root CA already trusted by the machine to be recognized by the monitor, instead of relying only on a Python-bundled CA list. The client also retains HTTPX proxy environment handling.

If the error remains, the presented certificate chain is not trusted by the operating system. This often happens when an HTTPS inspection proxy, antivirus HTTPS scanning, VPN, or corporate gateway presents a certificate issued by a private CA.

1. Open the failing Discord URL in a normal browser on the same machine and inspect the certificate issuer.
2. Obtain the issuing **root CA certificate** and its fingerprint from the network/security administrator or the security product's official documentation.
3. Verify that fingerprint through an independent trusted channel before installing it.
4. Install only that approved root CA in the appropriate system Trusted Root CA store, or provide an approved PEM CA bundle through `SSL_CERT_FILE`. An optional directory of CA certificates can be configured with `SSL_CERT_DIR`.
5. Restart Discord API Trace and run a fresh telemetry sample.

Do not import an unknown certificate, do not install a server/leaf certificate as a root, and do not set `verify=False` or disable certificate checks.

Example for the current PowerShell session when your administrator has supplied an approved PEM bundle:

```powershell
$env:SSL_CERT_FILE = 'C:\Path\To\Approved-Network-Root-CA.pem'
& 'C:\Path\To\discord-api-trace.cmd' telemetry
```

For a persistent setting, configure `SSL_CERT_FILE` in the user's environment and restart the application. The variable must point to a PEM-encoded CA certificate or CA bundle, not a private key or an arbitrary HTTPS server certificate.

## DNS: `[Errno 11001] getaddrinfo failed`

The monitor now retries transient operating-system DNS resolution failures three times with a short bounded delay. If all attempts fail, it reports a DNS-specific diagnostic rather than a generic TLS/connection failure.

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

- Uses the native system trust store for HTTP and Gateway WebSocket TLS.
- Preserves mandatory hostname and certificate validation.
- Adds `SSL_CERT_FILE` and `SSL_CERT_DIR` as additional CA locations.
- Retries transient `getaddrinfo` failures; persistent resolver failures include Windows diagnostic guidance.
- Preserves configured HTTP/HTTPS proxy handling.
