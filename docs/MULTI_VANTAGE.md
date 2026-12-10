# Multi-vantage deployment

Discord API Trace v0.6.0 compares public-edge latency measured by separate machines. A remote **agent** runs the same ICMP-first/TCP-fallback probe engine as the local ping command, then sends each result to a central **collector**. The collector stores samples in SQLite; vantages and metrics read the aggregated results.

A single computer still measures only its own network path. To obtain useful multi-vantage data, deploy agents on independently routed hosts (for example, VPS instances in different cloud regions or machines on different ISPs). Two VMs behind the same NAT or provider edge are not necessarily independent paths.

## Architecture and trust boundaries

- **Agent:** measures public Discord endpoints from its own machine. Each agent has one stable node ID, one unique random HMAC key and an optional self-reported region label.
- **Collector:** listens on 127.0.0.1 only, authenticates each node using HMAC-SHA256, validates the measurement schema and stores bounded rows in vantages.sqlite3.
- **HTTPS reverse proxy:** exposes the collector to remote agents. TLS terminates here; the collector's own HTTP listener remains loopback-only.
- **Reports:** vantages displays per-node/per-target/per-transport latency and availability. metrics exports both local and remote Prometheus metrics.

The collector never accepts a probe URL from an agent. The target must be one of the known public Discord host/target pairs. This prevents the upload endpoint from becoming an arbitrary URL fetcher or SSRF relay.

## 1. Create a unique key for every agent

Generate a cryptographically random key on a trusted machine:

~~~powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
~~~

Generate a different value for each agent. Treat each key like a password; do not commit it to Git, paste it into public logs, or reuse it between nodes. The generated value is 64 URL-safe characters and exceeds the minimum 32-byte secret requirement.

Create a collector-side agent-keys.json file:

~~~json
{
  "eu-frankfurt-1": "REPLACE_WITH_THE_RANDOM_KEY_FOR_FRANKFURT",
  "us-east-1": "REPLACE_WITH_A_DIFFERENT_RANDOM_KEY_FOR_US_EAST"
}
~~~

Replace both placeholders with independently generated secrets. The key on each agent must match only its own entry. Store this file outside the repository and restrict read access to the collector service account. On Linux, use chmod 600 agent-keys.json; on Windows, use an ACL that grants access only to the collector's service account and administrators.

The collector's key file is not sent to agents. An agent receives only its own key through the DISCORD_API_TRACE_AGENT_KEY environment variable.

## 2. Start the collector

On the machine that will aggregate samples:

~~~powershell
discord-api-trace collect --key-file C:/secure/discord-api-trace/agent-keys.json --port 8787 --max-samples 500000
~~~

The collector binds exclusively to 127.0.0.1:8787. It does not expose a public listener and should not be changed to bind to 0.0.0.0.

Its health endpoint is <http://127.0.0.1:8787/healthz>. The upload endpoint is POST /api/v1/samples.

### Put an HTTPS reverse proxy in front

Configure your HTTPS reverse proxy to forward the upload path to <http://127.0.0.1:8787>. For example, with Caddy and a DNS name that points to the collector host:

~~~text
monitor.example.net {
    reverse_proxy 127.0.0.1:8787
}
~~~

Use your own domain and TLS/reverse-proxy setup. Remote agents must use a public HTTPS origin. Plain HTTP is deliberately allowed only for loopback development/testing. Keep the collector port inaccessible from the public network, and configure the reverse proxy/firewall with request-rate and connection limits appropriate for the number of agents. Do not remove the HTTPS requirement or expose the collector directly.

## 3. Configure each remote agent

On a Windows agent, set only that node's secret in the current PowerShell session:

~~~powershell
$env:DISCORD_API_TRACE_AGENT_KEY = "PASTE_THIS_NODES_UNIQUE_RANDOM_KEY"
~~~

Then start the agent:

~~~powershell
discord-api-trace agent --collector-url https://monitor.example.net --node-id eu-frankfurt-1 --region Frankfurt --target all --interval 5
~~~

For Linux or macOS:

~~~bash
export DISCORD_API_TRACE_AGENT_KEY='PASTE_THIS_NODES_UNIQUE_RANDOM_KEY'
discord-api-trace agent --collector-url https://monitor.example.net --node-id eu-frankfurt-1 --region Frankfurt --target all --interval 5
~~~

Use the same node ID as the key-file entry. Choose a stable, unique ID of up to 64 ASCII letters, digits, dot, underscore or hyphen. The region label is optional; use a clear label such as Frankfurt, Virginia or Home-ISP.

The all target samples the supported public Discord edges in parallel. For a lower upload rate, use one target (for example gateway) or raise the interval. The default sampling interval is one second; the example uses five seconds. The command keeps running until Ctrl+C unless count N is supplied.

Install and run an agent on every independent host that should contribute measurements. The software does not create VPS instances or deploy itself to remote machines.

## 4. View and export the results

On the collector:

~~~powershell
# Per-agent, per-target RTT / availability / packet-loss table
discord-api-trace vantages --hours 24

# Machine-readable rollups
discord-api-trace vantages --hours 24 --json

# Local + multi-vantage Prometheus text exposition
discord-api-trace metrics
~~~

vantages separates ICMP Echo and TCP-connect results. It reports sample count, successful count, availability, min/average/p50/p95/max RTT, average sample packet loss and last-seen timestamp. metrics exports remote gauges labelled by node, reported_region, target and transport. Redirect stdout to a Prometheus textfile collector when desired.

Remote results are stored at vantages.sqlite3 under the collector's data directory. The default retention cap is 500,000 samples across all agents and targets. Set a different --max-samples when starting the collector to choose a different cap. Keep a backup policy for the SQLite database if you need long-term history.

## Authentication and ingestion limits

Each upload is signed with HMAC-SHA256 over the authenticated node ID, exact request timestamp, random nonce and exact JSON body. Every agent must have a unique secret; the collector rejects reused keys. The collector checks that the signed request is fresh (90-second window), verifies the per-node signature with a constant-time comparison, and stores the nonce in SQLite. Reusing the same signed request is rejected, including after a collector restart. The sender and collector clocks must remain synchronized; use normal operating-system time synchronization/NTP on both.

The collector also enforces:

- A maximum 64 KiB JSON request body.
- A fixed target-to-host allowlist; arbitrary hosts and IP destinations are rejected.
- Timezone-aware measurement timestamps, limited to 15 minutes old and 2 minutes in the future.
- Finite, bounded RTT and packet-loss values.
- A bounded retained-sample database and expiring replay-nonce records.
- No redirects on agent uploads, to avoid forwarding signed requests to another origin.

The agent secret is not a Discord token. Agents only make the same unauthenticated public GET/ICMP/TCP/Gateway probes as the local monitor. Do not place Discord bot tokens, user tokens or OAuth secrets in the key file.

## Interpreting region and RTT fields

The region field is **self-reported agent metadata**, not IP geolocation and not independently verified. An agent labelled Frankfurt proves only that the operator assigned it that label. Place agents in genuinely different networks and verify their hosting location separately.

RTT is measured from the agent to the public Discord target host chosen by the probe. DNS, anycast and CDN routing may cause different agents to reach different physical edges; the measurements are useful for comparing observed paths, but they do not prove which internal Discord machine handled a request. Discord Voice-region component health still comes from Discord's official Statuspage. This collector does not establish a voice session or directly ping each Voice-region server.

For a useful multi-vantage comparison, keep agent clocks synchronized, use the same targets and intervals, retain ICMP and TCP as separate transports, and compare several minutes of samples rather than relying on one ping.
