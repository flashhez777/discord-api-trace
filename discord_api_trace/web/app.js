(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const state = {
    agent: null,
    telemetry: null,
    diagnosticReport: null,
    autoTimer: null,
    installPrompt: null,
    running: false,
    currentView: "dashboard",
    activity: null,
    refreshFailures: 0,
    apiOverview: null,
    apiEndpoints: []
  };

  const pages = {
    dashboard: ["LIVE SERVICE MONITOR", "Overview", "Service availability and edge connectivity from this network vantage."],
    diagnostics: ["TRANSPORT MATRIX", "Network diagnostics", "Inspect DNS, TCP, UDP, TLS, HTTPS, WebSocket, ICMP and route paths."],
    api: ["DOCUMENTED REST SURFACE", "API observatory", "Track Discord REST reachability, rate-limit metadata and OpenAPI contract drift."],
    events: ["SERVICE HISTORY", "Incidents & events", "Published incidents, maintenance and detected API changes."],
    settings: ["WORKSPACE CONFIGURATION", "Settings", "Refresh policy, platform capabilities and app installation."]
  };

  function toast(message) {
    const element = $("toast");
    element.textContent = message;
    element.classList.add("show");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => element.classList.remove("show"), 3200);
  }

  function setNotice(kind, title, body) {
    const notice = $("mode-notice");
    notice.className = "notice " + (kind || "notice-info");
    notice.setAttribute("role", kind === "error" ? "alert" : "status");
    notice.setAttribute("aria-live", kind === "error" ? "assertive" : "polite");
    notice.replaceChildren();
    const mark = document.createElement("span");
    mark.className = "notice-mark";
    mark.textContent = kind === "success" ? "✓" : kind === "error" ? "!" : "i";
    const content = document.createElement("div");
    const strong = document.createElement("strong");
    strong.textContent = title;
    const paragraph = document.createElement("p");
    paragraph.textContent = body;
    content.append(strong, paragraph);
    notice.append(mark, content);
  }

  function reportRuntimeError(title, error) {
    const message = error && error.message ? error.message : String(error || 'Unknown browser error');
    console.error('Discord API Trace ' + title, error);
    setNotice('error', title, message + ' Check the connection, then use Refresh to retry.');
    if ($('overall-state')) $('overall-state').textContent = 'UNAVAILABLE';
    if ($('overall-subtitle')) $('overall-subtitle').textContent = 'Dashboard runtime error';
    if ($('agent-mode')) $('agent-mode').textContent = 'Dashboard error';
    if ($('agent-pulse')) $('agent-pulse').className = 'pulse bad';
    toast(title + ': ' + message);
  }

  function setupRuntimeDiagnostics() {
    window.addEventListener('error', (event) => {
      reportRuntimeError('Dashboard script error', event.error || event.message);
    });
    window.addEventListener('unhandledrejection', (event) => {
      reportRuntimeError('Dashboard background task failed', event.reason);
    });
    window.addEventListener('offline', () => {
      setNotice('warning', 'Device is offline', 'The app can remain open, but live Discord checks need an internet connection. Results will refresh when the device reconnects.');
    });
    window.addEventListener('online', () => {
      setNotice('warning', 'Network connection restored', 'Refreshing browser-safe Discord checks.');
      if (!state.running) refresh().finally(scheduleAutoRefresh);
    });
    const appleMobile = /iPhone|iPad|iPod/i.test(navigator.userAgent) ||
      (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    if (appleMobile) {
      $('diagnostic-mode-help').textContent = 'iPhone and iPad use browser-only mode. No Python installer or local agent is required; Safari provides HTTPS, DNS-over-HTTPS, CDN and Gateway WebSocket checks.';
    }
    if (!window.isSecureContext && location.hostname !== 'localhost') {
      setNotice('error', 'Secure HTTPS connection required', 'Open this dashboard from its HTTPS website. iPhone/iPad Home Screen installation and service-worker caching require a secure context.');
    }
  }
  function navigate(view) {
    if (!pages[view]) return;
    state.currentView = view;
    document.querySelectorAll(".view").forEach((item) => item.classList.toggle("active", item.id === "view-" + view));
    document.querySelectorAll(".nav-item, .server-rail-link").forEach((item) => {
      const active = item.dataset.view === view;
      item.classList.toggle("active", active);
      item.classList.toggle("is-active", item.classList.contains("server-rail-link") && active);
      if (item.classList.contains("nav-item")) {
        if (active) item.setAttribute("aria-current", "page");
        else item.removeAttribute("aria-current");
      }
    });
    $("page-eyebrow").textContent = pages[view][0];
    $("page-title").textContent = pages[view][1];
    $("page-description").textContent = pages[view][2];
    document.title = pages[view][1] + " · Discord API Trace";
    if (view === "api") loadApiObservatory();
  }

  function escapeText(value) {
    return value == null || value === "" ? "—" : String(value);
  }

  function statePill(value) {
    const name = escapeText(value).toLowerCase();
    const span = document.createElement("span");
    span.className = "state-pill state-" + name.replace(/[^a-z0-9_-]/g, "");
    span.textContent = name.toUpperCase();
    return span;
  }

  function cell(row, value) {
    const td = document.createElement("td");
    if (value instanceof Node) td.append(value);
    else td.textContent = escapeText(value);
    row.append(td);
  }


  function showDetail(title, category, payload) {
    const backdrop = $("detail-backdrop");
    $("detail-title").textContent = title || "Record details";
    $("detail-category").textContent = category || "RECORD DETAILS";
    $("detail-subtitle").textContent = "Full source data and diagnostic context";
    $("detail-json").textContent = JSON.stringify(payload ?? {}, null, 2);
    backdrop.hidden = false;
    document.body.classList.add("dialog-open");
    $("detail-close").focus();
  }

  function closeDetail() {
    $("detail-backdrop").hidden = true;
    document.body.classList.remove("dialog-open");
  }

  function bindDetail(element, title, category, payload) {
    element.classList.add("clickable-row");
    element.tabIndex = 0;
    element.setAttribute("role", "button");
    element.setAttribute("aria-label", "View details for " + title);
    element.addEventListener("click", () => showDetail(title, category, payload));
    element.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        showDetail(title, category, payload);
      }
    });
  }


  function renderDomainIndicators(probes) {
    const targets = {
      "discord.com": new Set(["discord-web", "discord-api"]),
      "gateway.discord.gg": new Set(["discord-gateway"]),
      "cdn.discordapp.com": new Set(["discord-cdn", "discord-cdn-avif"]),
      "media.discordapp.net": new Set(["discord-media-proxy"]),
      "discordstatus.com": new Set(["discord-status"]),
      "docs.discord.com": new Set(["discord-docs"]),
      "discord.gg": new Set(["discord-invites"])
    };
    const byHost = new Map(Object.keys(targets).map((host) => [host, []]));
    for (const probe of probes || []) {
      const id = String(probe.id || "");
      let host = String(probe.host || "").toLowerCase().replace(/\.$/, "");
      if (!host) {
        host = Object.keys(targets).find((candidate) => targets[candidate].has(id)) || "";
      }
      if (!host) {
        const label = String(probe.label || probe.name || "").toLowerCase();
        if (label.includes("gateway")) host = "gateway.discord.gg";
        else if (label.includes("cdn")) host = "cdn.discordapp.com";
        else if (label.includes("statuspage")) host = "discordstatus.com";
      }
      if (!byHost.has(host)) continue;
      const status = String(probe.status || "unknown").toLowerCase();
      byHost.get(host).push(
        ["up", "operational", "healthy"].includes(status) ? "up" :
        ["down", "failed", "error", "outage"].includes(status) ? "down" :
        ["degraded", "rate_limited"].includes(status) ? "degraded" : "unknown"
      );
    }
    document.querySelectorAll("[data-target-host]").forEach((button) => {
      const host = button.dataset.targetHost;
      const samples = byHost.get(host) || [];
      let stateLabel = "unknown";
      if (samples.length && samples.every((value) => value === "up")) stateLabel = "up";
      else if (samples.includes("up") && (samples.includes("down") || samples.includes("degraded"))) stateLabel = "degraded";
      else if (samples.includes("down")) stateLabel = "down";
      else if (samples.includes("degraded")) stateLabel = "degraded";
      const indicator = button.querySelector(".domain-state");
      if (indicator) indicator.className = "domain-state state-" + stateLabel;
      button.dataset.domainState = stateLabel;
      button.title = host + " · " + stateLabel + " from this network vantage";
      button.setAttribute("aria-label", "Run diagnostics for " + host + "; latest measured state: " + stateLabel);
    });
  }

  function renderServiceRows(probes) {
    renderDomainIndicators(probes);
    const body = $("service-rows");
    body.replaceChildren();
    if (!probes.length) {
      const row = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 8;
      td.className = "empty-state";
      td.textContent = "No service probes have been returned yet. The local monitor is warming up.";
      row.append(td);
      body.append(row);
      return;
    }
    for (const probe of probes) {
      const row = document.createElement("tr");
      const dns = probe.dns || {};
      const tls = probe.tls || {};
      const label = probe.label || probe.id || probe.name || "Service probe";
      cell(row, label);
      cell(row, statePill(probe.status));
      cell(row, probe.http_status);
      cell(row, typeof probe.latency_ms === "number" ? probe.latency_ms.toFixed(2) + " ms" : probe.details);
      cell(row, typeof probe.tcp_connect?.avg_ms === "number" ? probe.tcp_connect.avg_ms.toFixed(2) + " ms" : "—");
      cell(row, typeof probe.ping_rtt_ms === "number" ? probe.ping_rtt_ms.toFixed(2) + " ms" : "—");
      cell(row, Array.isArray(dns.addresses) ? dns.addresses.length : "—");
      let tlsText = tls.version || probe.tls_version || "—";
      if (typeof tls.days_remaining === "number") tlsText += " · " + tls.days_remaining + "d";
      cell(row, tlsText);
      bindDetail(row, label, "SERVICE CONNECTIVITY PROBE", probe);
      body.append(row);
    }
    $("service-caption").textContent = probes.length + " measured service paths · select a row for details";
  }



  
  function renderStatusComponentGrid(targetId, items, category, emptyText) {
    const target = $(targetId);
    target.replaceChildren();
    if (!items.length) {
      const empty = document.createElement("p");
      empty.className = "muted";
      empty.textContent = emptyText;
      target.append(empty);
      return;
    }
    for (const item of items) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "status-component state-" + String(item.status || "unknown").toLowerCase().replace(/[^a-z0-9_-]/g, "");
      const name = document.createElement("strong");
      name.textContent = item.name || item.id || "Unnamed component";
      const status = document.createElement("span");
      status.textContent = String(item.status || "unknown").replace(/_/g, " ").toUpperCase();
      button.append(name, status);
      button.addEventListener("click", () => showDetail(item.name || item.id, category, item));
      target.append(button);
    }
  }

  function renderGlobalStatus(page) {
    const components = Array.isArray(page.components) ? page.components : [];
    const regions = Array.isArray(page.regions) ? page.regions : components.filter((item) => item.scope === "region");
    const services = Array.isArray(page.services) ? page.services : components.filter((item) => item.scope !== "region");
    const groups = Array.isArray(page.groups) ? page.groups : [];
    const counts = page.component_counts || {};
    const byStatus = counts.by_status || {};
    const healthy = Number(byStatus.operational || 0);
    const impaired = components.filter((item) => ["degraded_performance", "partial_outage", "major_outage", "under_maintenance"].includes(String(item.status).toLowerCase())).length;
    const total = Number(counts.total ?? components.length);
    $("global-status-counts").replaceChildren();
    for (const [value, label] of [
      [total, "Published components"],
      [healthy, "Operational"],
      [impaired, "Degraded / outage"],
      [regions.length, "Voice regions"]
    ]) {
      const card = document.createElement("div");
      card.className = "global-count";
      const strong = document.createElement("strong");
      strong.textContent = String(value);
      const span = document.createElement("span");
      span.textContent = label;
      card.append(strong, span);
      $("global-status-counts").append(card);
    }
    $("global-status-updated").textContent = page.page_updated_at
      ? "Official page updated " + new Date(page.page_updated_at).toLocaleString()
      : "Official Discord Statuspage feed";
    renderStatusComponentGrid("global-status-groups", groups, "DISCORD STATUSPAGE GROUP", "No group summary was published.");
    renderStatusComponentGrid("global-status-components", services, "DISCORD SERVICE COMPONENT", "No service components were returned.");
    renderStatusComponentGrid("global-status-regions", regions, "DISCORD VOICE REGION", "The Statuspage did not publish separate Voice region components.");
    $("global-region-caption").textContent = regions.length + " published Voice region component(s)";
  }

  function renderStatus(telemetry) {
    const page = telemetry.status_page || {};
    const summary = page.status || {};
    const incidents = page.incidents || [];
    const indicator = String(summary.indicator || "unknown").toLowerCase();
    const statusText = summary.description || "Status unavailable";
    $("status-state").textContent = statusText;
    $("status-subtitle").textContent = page.page_name || page.page?.name || "Discord Statuspage";
    $("incident-count").textContent = String(incidents.length);
    $("incident-subtitle").textContent = incidents.length ? "Published active incidents" : "No active incidents reported";
    $("sample-time").textContent = telemetry.timestamp ? new Date(telemetry.timestamp).toLocaleTimeString() : new Date().toLocaleTimeString();
    $("sample-source").textContent = telemetry.vantage || "Local network vantage";
    $("status-details").replaceChildren();

    const lines = [
      ["Published state", statusText],
      ["Status indicator", indicator.toUpperCase()],
      ["Components", (page.components || []).length],
      ["Voice regions", (page.regions || []).length],
      ["Scheduled maintenance", (page.scheduled_maintenances || []).length]
    ];
    for (const [label, value] of lines) {
      const line = document.createElement("div");
      line.className = "status-line";
      const left = document.createElement("span");
      const right = document.createElement("span");
      left.textContent = label;
      right.textContent = escapeText(value);
      line.append(left, right);
      $("status-details").append(line);
    }
    renderGlobalStatus(page);
  }



    function updateWorkspaceSnapshot(stateLabel, probeCount, timestamp, vantage) {
    $("workspace-health").textContent = String(stateLabel || "UNKNOWN").toUpperCase();
    $("workspace-probe-count").textContent = String(probeCount ?? 0);
    $("workspace-sample-time").textContent = timestamp
      ? new Date(timestamp).toLocaleString()
      : "Waiting for telemetry";
    $("workspace-vantage").textContent = vantage || "Unknown network vantage";
  }

  function renderLocalTelemetry(result) {
    state.telemetry = result;
    const overall = String(result.overall || "unknown").toUpperCase();
    $("overall-state").textContent = overall;
    $("overall-subtitle").textContent = (result.probes || []).length + " service probes";
    renderServiceRows(result.probes || []);
    renderStatus(result);
    renderEvents(result);
    $("last-updated").textContent = result.timestamp
      ? "Updated " + new Date(result.timestamp).toLocaleTimeString()
      : "Background monitor warming up";
    updateWorkspaceSnapshot(overall, (result.probes || []).length, result.timestamp, result.vantage || "Local network vantage");
    state.refreshFailures = 0;
    setNotice(
      overall === "OPERATIONAL" ? "success" : overall === "DEGRADED" ? "warning" : "error",
      "Local agent connected · " + overall,
      "Full operating-system diagnostics are available from the Network diagnostics tab."
    );
  }

  function renderBrowserTelemetry(rows, statusResult) {
    const browserState = rows.every((item) => item.status === "up") ? "BROWSER OK" : "PARTIAL";
    $("overall-state").textContent = browserState;
    updateWorkspaceSnapshot(browserState, rows.length, new Date().toISOString(), "Browser network vantage");
    state.refreshFailures = 0;
    $("overall-subtitle").textContent = rows.filter((item) => item.status === "up").length + "/" + rows.length + " browser probes operational";
    renderServiceRows(rows.map((item) => ({
      label: item.name, status: item.status, http_status: item.http_status,
      latency_ms: item.rtt_ms, details: item.details
    })));
    if (statusResult) {
      renderStatus({ status_page: statusResult });
      $("status-state").textContent = statusResult.status?.description || statusResult.description || "Unavailable";
      $("status-subtitle").textContent = statusResult.page?.name || "Discord Statuspage";
      $("incident-count").textContent = String((statusResult.incidents || []).length);
    } else {
      $("status-state").textContent = "Limited";
      $("status-subtitle").textContent = "Browser request unavailable";
      $("incident-count").textContent = "—";
    }
    $("incident-subtitle").textContent = "Statuspage incidents";
    $("sample-time").textContent = new Date().toLocaleTimeString();
    $("sample-source").textContent = "Browser network vantage";
    $("last-updated").textContent = "Updated " + new Date().toLocaleTimeString();
    $("status-details").replaceChildren();
    const note = document.createElement("p");
    note.className = "muted";
    note.textContent = "Browser mode reports only browser-permitted requests. Raw TCP, UDP, ICMP, route tracing and peer certificate details require a local operating-system agent.";
    $("status-details").append(note);
    renderGlobalStatus(statusResult || {});
    $("global-status-updated").textContent = "Browser vantage · official status feed";
    $("activity-rows").innerHTML = '<tr><td colspan="4" class="empty-state">Local monitor logs require the desktop agent.</td></tr>';
    $("activity-caption").textContent = "Desktop agent required";
    $("event-list").textContent = "Install the desktop agent for incident history and change tracking.";
    $("mode-summary").innerHTML = "<strong>Browser-only mode</strong><p>HTTPS, DNS-over-HTTPS, Discord CDN and Gateway WebSocket checks. A local desktop agent unlocks the complete protocol matrix.</p>";
    setNotice("warning", "Running in browser mode", "The cross-platform PWA is active. Browser sandbox limits are clearly marked; connect a local desktop agent for raw TCP, UDP, ICMP and route tracing.");
  }


  function renderEvents(telemetry) {
    const container = $("event-list");
    container.replaceChildren();
    const page = telemetry.status_page || {};
    const history = telemetry.status_history || {};
    const combined = [];
    for (const item of page.incidents || []) combined.push({ ...item, source: "Discord Statuspage", title: item.name, date: item.updated_at || item.created_at, description: item.impact || item.status });
    for (const item of page.scheduled_maintenances || []) combined.push({ ...item, source: "Scheduled maintenance", title: item.name, date: item.updated_at || item.scheduled_for, description: item.status });
    for (const item of history.incidents || []) combined.push({ ...item, source: "Incident archive", title: item.name, date: item.updated_at || item.created_at });
    for (const item of history.maintenances || []) combined.push({ ...item, source: "Maintenance archive", title: item.name, date: item.updated_at || item.created_at });
    for (const item of telemetry.new_events || []) combined.push({ ...item, source: item.source_label || item.source || "Discord publication", title: item.title, date: item.published_at || item.detected_at });
    combined.sort((a, b) => String(b.date || "").localeCompare(String(a.date || "")));
    if (!combined.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "No active incidents or new publications were detected in the latest sample.";
      container.append(empty);
      return;
    }
    for (const item of combined.slice(0, 100)) {
      const card = document.createElement("article");
      card.className = "event-card clickable-card";
      const top = document.createElement("div");
      top.className = "event-top";
      const date = document.createElement("time");
      date.textContent = item.date ? new Date(item.date).toLocaleString() : "Date not published";
      const source = document.createElement("span");
      source.className = "event-source";
      source.textContent = item.source;
      const status = statePill(item.status || item.impact || "event");
      top.append(date, source, status);
      const heading = document.createElement("h3");
      heading.textContent = item.title || "Discord event";
      const description = document.createElement("p");
      description.textContent = item.description || item.body || "No additional description was published.";
      card.append(top, heading, description);
      bindDetail(card, heading.textContent, item.source.toUpperCase(), item);
      container.append(card);
    }
    $("events-caption").textContent = combined.length + " current and historical records · select for full details";
  }

  function renderActivityLogs(data) {
    state.activity = data;
    const body = $("activity-rows");
    body.replaceChildren();
    const items = [];
    for (const item of data?.logs || []) {
      items.push({
        timestamp: item.timestamp, level: item.level || "INFO", source: item.source || "monitor",
        message: item.message || "Monitor log record", category: "LOG", detail: item
      });
    }
    for (const item of data?.events || []) {
      items.push({
        timestamp: item.detected_at || item.published_at || item.timestamp,
        level: String(item.impact || item.type || "EVENT").toUpperCase(),
        source: item.source_label || item.source_id || "Discord event",
        message: item.title || item.summary || item.id || "Discord service event",
        category: "EVENT", detail: item
      });
    }
    items.sort((a, b) => String(b.timestamp || "").localeCompare(String(a.timestamp || "")));
    if (!items.length) {
      const row = document.createElement("tr");
      const empty = document.createElement("td");
      empty.colSpan = 4;
      empty.className = "empty-state";
      empty.textContent = "No log records or Discord events have been recorded yet.";
      row.append(empty);
      body.append(row);
      $("activity-caption").textContent = "No activity recorded";
      return;
    }
    for (const item of items.slice(0, 120)) {
      const row = document.createElement("tr");
      cell(row, item.timestamp ? new Date(item.timestamp).toLocaleString() : "—");
      const level = document.createElement("span");
      level.className = "log-level level-" + item.level.toLowerCase().replace(/[^a-z0-9_-]/g, "");
      level.textContent = item.level;
      cell(row, level);
      cell(row, item.source);
      cell(row, item.message);
      bindDetail(row, item.message, item.category, item.detail);
      body.append(row);
    }
    $("activity-caption").textContent = items.length + " persisted log/event records · click a row for details";
  }



    function renderDiagnosticRows(probes) {
    const body = $("diagnostic-rows");
    body.replaceChildren();
    if (!probes.length) {
      const row = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 4;
      td.className = "empty-state";
      td.textContent = "No diagnostic probes were returned.";
      row.append(td);
      body.append(row);
      return;
    }
    for (const probe of probes) {
      const row = document.createElement("tr");
      cell(row, probe.name);
      cell(row, probe.protocol);
      cell(row, statePill(probe.status));
      const details = [];
      for (const [key, label] of [["rtt_ms","RTT"],["avg_ms","avg"],["query_rtt_ms","DNS"],["quic_connect_ms","QUIC"],["request_rtt_ms","HTTP/3"]]) {
        if (typeof probe[key] === "number") details.push(label + " " + probe[key].toFixed(2) + " ms");
      }
      if (probe.http_version) details.push(probe.http_version);
      if (probe.http_status) details.push("HTTP " + probe.http_status);
      if (probe.alpn) details.push("ALPN " + probe.alpn);
      if (probe.family) details.push(probe.family);
      if (probe.hop_count != null) details.push(probe.hop_count + " hops");
      if (probe.path_mtu_bytes != null) details.push("PMTU " + probe.path_mtu_bytes + " B");
      if (Array.isArray(probe.hops) && probe.hops.length) {
        details.push("path " + probe.hops.slice(0, 6).map((hop) => hop.hop + ":" + (hop.address || "*")).join(" → "));
      }
      if (probe.reason) details.push(probe.reason);
      if (probe.error) details.push(probe.error);
      cell(row, details.join(" · ") || "—");
      body.append(row);
    }
  }

  function renderDiagnosticSummary(summary) {
    $("diag-up").textContent = summary.up ?? 0;
    $("diag-degraded").textContent = summary.degraded ?? 0;
    $("diag-down").textContent = summary.down ?? 0;
    $("diag-unavailable").textContent = summary.unavailable ?? 0;
  }

  function retryDelay(response, attempt) {
    const header = response && response.headers ? response.headers.get("Retry-After") : null;
    if (header) {
      const seconds = Number(header);
      if (Number.isFinite(seconds)) return Math.max(100, Math.min(4000, seconds * 1000));
      const date = Date.parse(header);
      if (Number.isFinite(date)) return Math.max(100, Math.min(4000, date - Date.now()));
    }
    return Math.min(3000, 250 * (2 ** Math.max(0, attempt - 1))) * (0.9 + Math.random() * 0.2);
  }

  function waitForRetry(milliseconds) {
    return new Promise((resolve) => setTimeout(resolve, milliseconds));
  }

  async function fetchJson(url, options = {}) {
    const timeoutMs = Number.isFinite(options.timeoutMs) ? Math.max(500, options.timeoutMs) : 15000;
    const method = String(options.method || "GET").toUpperCase();
    const retries = Number.isInteger(options.retries)
      ? Math.max(0, Math.min(2, options.retries))
      : method === "GET" ? 1 : 0;
    const requestOptions = Object.assign({}, options);
    delete requestOptions.timeoutMs;
    delete requestOptions.retries;

    for (let attempt = 0; attempt <= retries; attempt += 1) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      try {
        const response = await fetch(url, Object.assign(
          { cache: "no-store", credentials: "same-origin" },
          requestOptions,
          { signal: controller.signal }
        ));
        const body = await response.text();
        let payload = {};
        if (body) {
          try { payload = JSON.parse(body); }
          catch { throw new Error("The local service returned an invalid JSON response."); }
        }
        if (!response.ok) {
          const error = new Error(payload.error || ("HTTP " + response.status));
          error.status = response.status;
          error.retryDelay = retryDelay(response, attempt + 1);
          if (response.status === 429) {
            const retryAfter = response.headers.get("Retry-After");
            error.message = "Local service rate limited this request" +
              (retryAfter ? " (Retry-After " + retryAfter + ")" : "") + ".";
          }
          if (method !== "GET" || attempt >= retries || ![502, 503, 504].includes(response.status)) throw error;
          await waitForRetry(error.retryDelay);
          continue;
        }
        return payload;
      } catch (error) {
        const retryable = method === "GET" && attempt < retries && (
          error instanceof TypeError || error.name === "AbortError" ||
          [502, 503, 504].includes(error.status)
        );
        if (!retryable) throw error;
        await waitForRetry(error.retryDelay || retryDelay(null, attempt + 1));
      } finally {
        clearTimeout(timer);
      }
    }
    throw new Error("The local service request could not be completed.");
  }

  async function detectAgent() {
    try {
      const response = await fetchJson("./api/v1/health", { timeoutMs: 3500, retries: 0 });
      if (response.mode === "local-agent" && response.full_network_diagnostics) {
        state.agent = response;
        $("agent-mode").textContent = "Local agent connected";
        $("agent-pulse").className = "pulse ok";
        $("local-agent-panel").hidden = false;
        const monitor = response.monitor || {};
        const proxy = (response.connection || {}).proxy || {};
        const describeRoute = (route) => route && route.enabled
          ? String(route.scheme || "proxy").toUpperCase() + " proxy (" + (route.source || "configured") + ")"
          : "direct";
        $("local-agent-location").textContent =
          "Loopback-only service · telemetry " +
          (monitor.running ? "running" : "starting") + " · every " +
          (monitor.interval_seconds || 30) + "s · HTTPS " + describeRoute(proxy.https) +
          " · Gateway " + describeRoute(proxy.websocket) + " · data: " + response.data_dir;
        $("mode-summary").innerHTML = "<strong>Full desktop diagnostics</strong><p>Local agent is connected. Raw TCP/UDP, TLS, ICMP, route tracing, DNS transports and HTTP/3 are available.</p>";
        $("diagnostic-mode-help").textContent = "The local agent executes the complete OS-level diagnostic suite. Network operations run outside the browser UI thread.";
        $("version-text").textContent = "Version " + response.version;
        $("footer-version").textContent = response.version;
        return true;
      }
    } catch { /* A hosted mobile PWA normally has no loopback agent. */ }
    state.agent = null;
    $("agent-mode").textContent = "Browser-only mode";
    $("agent-pulse").className = "pulse";
    $("mode-summary").innerHTML = "<strong>Browser-only mode</strong><p>HTTPS, DNS-over-HTTPS, CDN and Gateway WebSocket checks. A desktop local agent adds OS-level transports.</p>";
    $("diagnostic-mode-help").textContent = "Browser-safe probes only. Raw TCP/UDP, ICMP, route tracing and peer-certificate inspection require a desktop local agent.";
    return false;
  }

  function timeoutSignal(milliseconds) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), milliseconds);
    return { signal: controller.signal, clear: () => clearTimeout(timer) };
  }

  async function probeDoH(host) {
    const started = performance.now();
    const timed = timeoutSignal(8000);
    try {
      const query = new URL("https://cloudflare-dns.com/dns-query");
      query.searchParams.set("name", host);
      query.searchParams.set("type", "A");
      const response = await fetch(query, {
        headers: { Accept: "application/dns-json" },
        cache: "no-store",
        signal: timed.signal
      });
      const payload = await response.json();
      const elapsed = performance.now() - started;
      if (!response.ok || payload.Status !== 0) throw new Error("DoH returned HTTP " + response.status + ", DNS status " + payload.Status);
      const answers = (payload.Answer || []).filter((answer) => answer.type === 1).map((answer) => answer.data);
      return { name: "Cloudflare DNS-over-HTTPS", protocol: "DNS/HTTPS", status: answers.length ? "up" : "degraded", rtt_ms: elapsed, details: answers.join(", ") || "DNS response contained no A records" };
    } finally { timed.clear(); }
  }

  async function probeStatusPage() {
    const started = performance.now();
    const timed = timeoutSignal(8000);
    try {
      const response = await fetch("https://discordstatus.com/api/v2/summary.json", { cache: "no-store", signal: timed.signal });
      const payload = await response.json();
      if (!response.ok) throw new Error("Statuspage returned HTTP " + response.status);
      const elapsed = performance.now() - started;
      const rawComponents = Array.isArray(payload.components) ? payload.components : [];
      const groupById = new Map(
        rawComponents.filter((item) => item?.group === true && item.id)
          .map((item) => [String(item.id), item])
      );
      const groups = rawComponents.filter((item) => item?.group === true).map((item) => ({
        id: String(item.id || ""),
        name: String(item.name || item.id || "Unknown"),
        status: String(item.status || "unknown"),
        components: Array.isArray(item.components) ? item.components : []
      }));
      const components = rawComponents.filter((item) => item && item.group !== true).map((item) => {
        const parent = groupById.get(String(item.group_id || ""));
        const groupName = parent ? String(parent.name || "") : null;
        return {
          id: String(item.id || ""),
          name: String(item.name || item.id || "Unknown"),
          status: String(item.status || "unknown"),
          group_name: groupName,
          scope: groupName?.toLowerCase() === "voice" ? "region" : "service",
          description: item.description || null,
          updated_at: item.updated_at || null,
          showcase: Boolean(item.showcase)
        };
      });
      const byStatus = {};
      for (const component of components) {
        byStatus[component.status] = (byStatus[component.status] || 0) + 1;
      }
      const statusPage = {
        page_name: payload.page?.name || "Discord",
        page_url: payload.page?.url || "https://discordstatus.com",
        page_updated_at: payload.page?.updated_at || null,
        status: payload.status || {},
        groups,
        components,
        services: components.filter((item) => item.scope === "service"),
        regions: components.filter((item) => item.scope === "region"),
        component_counts: {
          total: components.length,
          by_status: byStatus,
          regions: components.filter((item) => item.scope === "region").length
        },
        incidents: payload.incidents || [],
        scheduled_maintenances: payload.scheduled_maintenances || []
      };
      return {
        row: { name: "Discord Statuspage API", protocol: "HTTPS/JSON", status: "up", http_status: response.status, rtt_ms: elapsed, details: payload.status?.description || "Status received" },
        status: statusPage
      };
    } finally { timed.clear(); }
  }

  function probeCdn() {
    return new Promise((resolve) => {
      const started = performance.now();
      const image = new Image();
      const timer = setTimeout(() => {
        image.src = "";
        resolve({ name: "Discord CDN image edge", protocol: "HTTPS/image", status: "down", details: "Image request timed out" });
      }, 8000);
      image.onload = () => {
        clearTimeout(timer);
        resolve({ name: "Discord CDN image edge", protocol: "HTTPS/image", status: "up", rtt_ms: performance.now() - started, details: image.naturalWidth + "×" + image.naturalHeight + " image loaded" });
      };
      image.onerror = () => {
        clearTimeout(timer);
        resolve({ name: "Discord CDN image edge", protocol: "HTTPS/image", status: "down", details: "Browser could not load the Discord CDN image" });
      };
      image.src = "https://cdn.discordapp.com/embed/avatars/0.png?probe=" + Date.now();
    });
  }

  function probeGatewayWebSocket() {
    return new Promise((resolve) => {
      const url = "wss://gateway.discord.gg/?v=10&encoding=json";
      const started = performance.now();
      let openedAt = 0;
      let settled = false;
      let pingStarted = 0;
      let socket;
      let timer;
      const finish = (result) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        try { if (socket) socket.close(1000, "diagnostic complete"); } catch {}
        resolve(result);
      };
      timer = setTimeout(() => finish({
        name: "Discord Gateway WebSocket",
        protocol: "WSS",
        status: "down",
        details: "Gateway handshake or heartbeat timed out"
      }), 12000);
      try {
        socket = new WebSocket(url);
      } catch (error) {
        finish({ name: "Discord Gateway WebSocket", protocol: "WSS", status: "down", details: String(error) });
        return;
      }
      socket.onopen = () => { openedAt = performance.now(); };
      socket.onmessage = (event) => {
        let packet;
        try { packet = JSON.parse(event.data); } catch { return; }
        if (packet.op === 10 && !pingStarted) {
          pingStarted = performance.now();
          try { socket.send(JSON.stringify({ op: 1, d: null })); }
          catch (error) { finish({ name: "Discord Gateway WebSocket", protocol: "WSS", status: "degraded", details: String(error) }); }
        } else if (packet.op === 11 && pingStarted) {
          finish({
            name: "Discord Gateway WebSocket",
            protocol: "WSS",
            status: "up",
            rtt_ms: performance.now() - pingStarted,
            details: "Handshake " + (openedAt - started).toFixed(2) + " ms · Hello received · heartbeat acknowledged"
          });
        }
      };
      socket.onerror = () => finish({
        name: "Discord Gateway WebSocket",
        protocol: "WSS",
        status: "down",
        details: "Browser WebSocket connection failed"
      });
      socket.onclose = (event) => {
        if (!settled) finish({
          name: "Discord Gateway WebSocket",
          protocol: "WSS",
          status: "down",
          details: "Closed before heartbeat acknowledgement (code " + event.code + ")"
        });
      };
    });
  }

  async function runBrowserChecks(host) {
    const tasks = await Promise.allSettled([
      probeDoH(host),
      probeStatusPage(),
      probeCdn(),
      probeGatewayWebSocket()
    ]);
    const rows = [];
    let status = null;
    const labels = ["Cloudflare DNS-over-HTTPS", "Discord Statuspage API", "Discord CDN image edge", "Discord Gateway WebSocket"];
    for (let index = 0; index < tasks.length; index += 1) {
      const result = tasks[index];
      if (result.status === "fulfilled") {
        if (index === 1) {
          rows.push(result.value.row);
          status = result.value.status;
        } else rows.push(result.value);
      } else {
        rows.push({ name: labels[index], protocol: "Browser", status: "down", details: result.reason?.message || String(result.reason) });
      }
    }
    return { rows, status };
  }

  async function refresh() {
    if (state.running) return;
    state.running = true;
    $("refresh-button").disabled = true;
    $("refresh-button").innerHTML = '<span class="button-symbol">↻</span> Refreshing…';
    try {
      if (!state.agent) await detectAgent();
      if (state.agent) {
        const result = await fetchJson("./api/v1/telemetry");
        renderLocalTelemetry(result);
        try {
          renderActivityLogs(await fetchJson("./api/v1/logs", { timeoutMs: 8000, retries: 1 }));
        } catch (logError) {
          $("activity-caption").textContent = "Log endpoint unavailable: " + logError.message;
        }
      } else {
        const result = await runBrowserChecks($("target-host").value.trim() || "discord.com");
        renderBrowserTelemetry(result.rows, result.status);
      }
    } catch (error) {
      state.refreshFailures = Math.min(3, state.refreshFailures + 1);
      setNotice("error", "Refresh failed", error.message);
      $("overall-state").textContent = "UNAVAILABLE";
    } finally {
      state.running = false;
      $("refresh-button").disabled = false;
      $("refresh-button").innerHTML = '<span class="button-symbol">↻</span> Refresh';
    }
  }

  async function runDiagnostics() {
    if (state.running) return;
    const host = $("target-host").value.trim();
    const timeout = Number($("target-timeout").value);
    const samples = Number($("target-samples").value);
    if (!host || /[\s/?#]/.test(host)) {
      toast("Enter a hostname or IP address, not a URL.");
      $("target-host").focus();
      return;
    }
    state.running = true;
    $("run-diagnostics").disabled = true;
    $("run-diagnostics").textContent = "Testing network…";
    $("diagnostic-rows").innerHTML = '<tr><td colspan="4" class="empty-state">Running network probes…</td></tr>';
    try {
      if (!state.agent) await detectAgent();
      let report;
      if (state.agent) {
        report = await fetchJson("./api/v1/diagnostics", {
          method: "POST",
          timeoutMs: 90000,
          retries: 0,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ host, timeout, samples })
        });
      } else {
        const result = await runBrowserChecks(host);
        report = {
          host: host,
          probes: result.rows.map((item) => ({
            name: item.name, protocol: item.protocol, status: item.status,
            rtt_ms: item.rtt_ms, http_status: item.http_status,
            error: item.status === "down" ? item.details : undefined,
            reason: item.status === "degraded" ? item.details : undefined
          })),
          summary: { up: 0, degraded: 0, down: 0, unavailable: 0 }
        };
        for (const probe of report.probes) {
          if (Object.prototype.hasOwnProperty.call(report.summary, probe.status)) report.summary[probe.status] += 1;
        }
      }
      state.diagnosticReport = report;
      renderDiagnosticRows(report.probes || []);
      renderDiagnosticSummary(report.summary || {});
      navigate("diagnostics");
      if (state.agent) setNotice("success", "Full network test completed", (report.probes?.length || 0) + " probes returned by the local diagnostics agent.");
      else setNotice("warning", "Browser-only test completed", "This browser can test HTTPS, DNS-over-HTTPS, CDN and Gateway WebSocket. Raw socket checks require a desktop agent.");
    } catch (error) {
      setNotice("error", "Network test failed", error.message);
      toast(error.message);
    } finally {
      state.running = false;
      $("run-diagnostics").disabled = false;
      $("run-diagnostics").innerHTML = 'Run full network test <span>→</span>';
    }
  }

  function renderCapabilities() {
    const list = $("capability-list");
    list.replaceChildren();
    const available = [
      ["HTTPS / HTTP requests", true],
      ["DNS over HTTPS", true],
      ["WebSocket / WSS", true],
      ["Discord CDN image edge", true],
      ["Raw TCP and UDP sockets", Boolean(state.agent)],
      ["ICMP Echo and route tracing", Boolean(state.agent)],
      ["TLS peer certificate details", Boolean(state.agent)]
    ];
    for (const entry of available) {
      const item = document.createElement("div");
      item.className = "capability-item" + (entry[1] ? "" : " unavailable");
      item.textContent = entry[0];
      list.append(item);
    }
  }

  function setupNavigation() {
    document.querySelectorAll("[data-view]").forEach((button) => {
      button.addEventListener("click", () => navigate(button.dataset.view));
    });
    document.querySelectorAll("[data-navigate]").forEach((button) => {
      button.addEventListener("click", () => navigate(button.dataset.navigate));
    });
    document.querySelectorAll("[data-target-host]").forEach((button) => {
      button.addEventListener("click", () => {
        const host = button.dataset.targetHost;
        if (!host) return;
        $("target-host").value = host;
        navigate("diagnostics");
        $("target-host").focus();
        toast("Diagnostic target set to " + host);
      });
    });
  }

  function setupAutoRefresh() {
    clearTimeout(state.autoTimer);
    state.autoTimer = null;
    scheduleAutoRefresh();
  }

  function scheduleAutoRefresh() {
    clearTimeout(state.autoTimer);
    state.autoTimer = null;
    if (!$("auto-refresh").checked || document.hidden || !navigator.onLine) return;
    const interval = Math.max(15, Math.min(3600, Number($("refresh-interval").value) || 30));
    const backoff = Math.min(4, 2 ** Math.min(2, state.refreshFailures));
    const jitter = 0.92 + Math.random() * 0.16;
    state.autoTimer = setTimeout(async () => {
      await refresh();
      scheduleAutoRefresh();
    }, interval * backoff * jitter * 1000);
  }

  async function stopLocalAgent() {
    if (!state.agent) return;
    try {
      await fetchJson("./api/v1/shutdown", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      toast("Local agent stopped. Reopen it from the installed application launcher when needed.");
      state.agent = null;
      $("local-agent-panel").hidden = true;
      $("agent-mode").textContent = "Local agent stopped";
      $("agent-pulse").className = "pulse";
    } catch (error) {
      toast("Could not stop local agent: " + error.message);
    }
  }

  function setupInstallPrompt() {
    window.addEventListener("beforeinstallprompt", (event) => {
      event.preventDefault();
      state.installPrompt = event;
      $("install-button").hidden = false;
    });
    $("install-button").addEventListener("click", async () => {
      if (state.installPrompt) {
        state.installPrompt.prompt();
        await state.installPrompt.userChoice;
        state.installPrompt = null;
        $("install-button").hidden = true;
      } else {
        navigate("settings");
        toast("On iPhone or iPad, use Safari Share → Add to Home Screen.");
      }
    });
    window.addEventListener("appinstalled", () => toast("Discord API Trace was installed."));
    if ("serviceWorker" in navigator && window.isSecureContext) {
      navigator.serviceWorker.register("./sw.js").catch((error) => {
        console.warn("PWA offline cache unavailable:", error);
        setNotice("warning", "Offline cache unavailable", "The dashboard can still run while online, but this browser could not enable offline app caching. On iPhone/iPad, use the latest iOS Safari and open the HTTPS website.");
      });
    } else if (!window.isSecureContext) {
      setNotice("warning", "Offline app installation unavailable", "Open the dashboard from HTTPS. A secure connection is required for Home Screen app caching.");
    }
  }

  function renderApiEndpoints() {
    const tbody = $("api-endpoint-rows");
    if (!tbody) return;
    tbody.replaceChildren();
    const query = String($("api-route-filter")?.value || "").trim().toLowerCase();
    const rows = state.apiEndpoints.filter((item) => {
      const text = [item.method, item.path, item.source, item.probe_policy,
        item.operation_id, item.summary].join(" ").toLowerCase();
      return !query || text.includes(query);
    });
    if (!rows.length) {
      const row = document.createElement("tr");
      const empty = document.createElement("td");
      empty.colSpan = 5;
      empty.className = "empty-state";
      empty.textContent = "No endpoint matches this filter.";
      row.append(empty);
      tbody.append(row);
      return;
    }
    for (const item of rows.slice(0, 500)) {
      const row = document.createElement("tr");
      const method = document.createElement("td");
      method.textContent = item.method || "—";
      const route = document.createElement("td");
      route.textContent = item.path || "—";
      const source = document.createElement("td");
      source.textContent = item.source || "—";
      const policy = document.createElement("td");
      policy.textContent = item.probe_policy === "allowlisted_public_get"
        ? "SAFE PUBLIC GET" : "METADATA ONLY";
      const operation = document.createElement("td");
      operation.textContent = item.summary || item.operation_id || "—";
      row.append(method, route, source, policy, operation);
      bindDetail(row, (item.method || "API") + " " + (item.path || ""),
        "OPENAPI ENDPOINT POLICY", item);
      tbody.append(row);
    }
  }

  function renderApiHistory(history) {
    const tbody = $("api-history-rows");
    if (!tbody) return;
    tbody.replaceChildren();
    const rows = Array.isArray(history) ? [...history].reverse() : [];
    if (!rows.length) {
      const row = document.createElement("tr");
      const empty = document.createElement("td");
      empty.colSpan = 6;
      empty.className = "empty-state";
      empty.textContent = "No API observations recorded yet. Run a safe observation to start the history.";
      row.append(empty);
      tbody.append(row);
      return;
    }
    for (const observation of rows.slice(0, 20)) {
      const probe = Array.isArray(observation.probes) ? (observation.probes[0] || {}) : {};
      const rate = probe.rate_limit || {};
      const routeChanges = (observation.changes || {}).routes || {};
      const drift = [routeChanges.added_count || 0, routeChanges.removed_count || 0,
        routeChanges.changed_count || 0].join(" / ");
      const row = document.createElement("tr");
      const values = [
        observation.timestamp ? new Date(observation.timestamp).toLocaleString() : "—",
        String(probe.status || "unknown").toUpperCase(),
        probe.http_status == null ? "—" : String(probe.http_status),
        Number.isFinite(probe.duration_ms) ? Number(probe.duration_ms).toFixed(2) + " ms" : "—",
        rate.remaining == null ? "—" : String(rate.remaining) + (rate.limit == null ? "" : " / " + rate.limit),
        drift
      ];
      for (const value of values) {
        const cell = document.createElement("td");
        cell.textContent = value;
        row.append(cell);
      }
      bindDetail(row, "API observation " + (observation.timestamp || ""), "DISCORD API OBSERVATION", observation);
      tbody.append(row);
    }
  }

  async function loadApiObservatory() {
    const note = $("api-observer-note");
    if (!state.agent) {
      if (note) note.textContent = "The API observatory runs through the desktop loopback agent. Open the installed desktop dashboard to load the cached OpenAPI catalogue and run local observations.";
      return;
    }
    try {
      const payload = await fetchJson("./api/v1/api/overview?limit=500", {
        timeoutMs: 12000, retries: 0
      });
      state.apiOverview = payload;
      state.apiEndpoints = Array.isArray(payload.endpoints) ? payload.endpoints : [];
      const surface = payload.surface || {};
      const stable = (surface.sources || {}).stable || {};
      $("api-stable-version").textContent = "Stable API v" + (stable.api_version || "unknown");
      $("api-route-count").textContent = String(surface.route_count ?? 0);
      $("api-safe-count").textContent = String(surface.probeable_count ?? 0);
      $("api-deprecated-count").textContent = String(surface.deprecated_count ?? 0);
      const latest = payload.latest || null;
      const probe = latest && Array.isArray(latest.probes) ? (latest.probes[0] || {}) : {};
      const changes = latest && latest.changes ? latest.changes : {};
      const routes = changes.routes || {};
      $("api-probe-state").textContent = String(probe.status || "NOT RUN").toUpperCase();
      $("api-probe-http").textContent = probe.http_status == null ? "—" : String(probe.http_status);
      $("api-probe-duration").textContent = Number.isFinite(probe.duration_ms)
        ? Number(probe.duration_ms).toFixed(2) + " ms" : "—";
      $("api-drift-summary").textContent = [
        routes.added_count || 0, routes.removed_count || 0, routes.changed_count || 0
      ].join(" / ");
      const rate = probe.rate_limit || {};
      $("api-rate-remaining").textContent = rate.remaining == null
        ? "—" : String(rate.remaining) + (rate.limit == null ? "" : " / " + rate.limit);
      if (note) {
        note.textContent = latest
          ? "Last observation: " + (latest.timestamp || "unknown") +
            ". Rate-limit remaining: " + ((probe.rate_limit || {}).remaining ?? "—") +
            ". The active probe was a single unauthenticated GET with redirects and retries disabled."
          : "Catalogue loaded. No active observation has been recorded yet.";
      }
      renderApiEndpoints();
      renderApiHistory(payload.history);
    } catch (error) {
      if (note) note.textContent = "API observatory unavailable: " + error.message +
        ". Run 'discord-api-trace api sync' once to cache the official stable/preview OpenAPI catalog.";
      $("api-endpoint-rows").replaceChildren();
      $("api-history-rows").replaceChildren();
    }
  }

  async function runApiObservation() {
    const button = $("api-observe-button");
    if (!state.agent) {
      toast("API observation requires the desktop local agent.");
      return;
    }
    button.disabled = true;
    button.textContent = "Refreshing specification…";
    try {
      await fetchJson("./api/v1/api/observe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ timeout: 8, refresh_catalog: true }),
        timeoutMs: 120000,
        retries: 0
      });
      await loadApiObservatory();
      toast("Official API specification refreshed and safe observation completed.");
    } catch (error) {
      toast("API observation failed: " + error.message);
    } finally {
      button.disabled = false;
      button.textContent = "Refresh spec + observe ↗";
    }
  }

  function setupEvents() {
    $("refresh-button").addEventListener("click", refresh);
    $("detail-close").addEventListener("click", closeDetail);
    $("detail-backdrop").addEventListener("click", (event) => {
      if (event.target === $("detail-backdrop")) closeDetail();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !$("detail-backdrop").hidden) closeDetail();
    });
    document.querySelectorAll("[data-help]").forEach((button) => {
      button.addEventListener("click", () => showDetail("Dashboard hint", "HELP", {
        explanation: button.dataset.help
      }));
    });
    $("run-diagnostics").addEventListener("click", runDiagnostics);
    $("api-observe-button").addEventListener("click", runApiObservation);
    $("api-route-filter").addEventListener("input", renderApiEndpoints);
    $("auto-refresh").addEventListener("change", setupAutoRefresh);
    $("refresh-interval").addEventListener("change", setupAutoRefresh);
    $("stop-agent").addEventListener("click", stopLocalAgent);
    $("copy-diagnostics").addEventListener("click", async () => {
      if (!state.diagnosticReport) { toast("Run a network test first."); return; }
      try {
        await navigator.clipboard.writeText(JSON.stringify(state.diagnosticReport, null, 2));
        toast("Diagnostic JSON copied.");
      } catch { toast("Clipboard access is unavailable in this browser context."); }
    });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        clearTimeout(state.autoTimer);
        state.autoTimer = null;
        return;
      }
      if ($("auto-refresh").checked) refresh().finally(scheduleAutoRefresh);
    });
  }

  async function start() {
    setupRuntimeDiagnostics();
    setupNavigation();
    setupEvents();
    setupInstallPrompt();
    await detectAgent();
    renderCapabilities();
    await refresh();
    setupAutoRefresh();
  }

  start().catch((error) => {
    reportRuntimeError("Dashboard startup failed", error);
  });
})();
