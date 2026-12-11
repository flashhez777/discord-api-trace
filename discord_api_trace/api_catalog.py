"""Explore Discord's documented public API surface from a local catalog."""
from __future__ import annotations
import argparse, json, os, re, sys, tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
import httpx
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from . import __version__
from .spec_parser import COMPONENT_GROUPS, HTTP_METHODS, parse_openapi_spec

console = Console()
MAX_DOCUMENT_BYTES = 30 * 1024 * 1024
CACHE_FORMAT = 1
SPEC_URLS = {
    "stable": "https://raw.githubusercontent.com/discord/discord-api-spec/main/specs/openapi.json",
    "preview": "https://raw.githubusercontent.com/discord/discord-api-spec/main/specs/openapi_preview.json",
}
DOCUMENT_URLS = {
    "gateway_events": "https://raw.githubusercontent.com/discord/discord-api-docs/main/developers/events/gateway-events.mdx",
    "gateway": "https://raw.githubusercontent.com/discord/discord-api-docs/main/developers/events/gateway.mdx",
    "opcodes": "https://raw.githubusercontent.com/discord/discord-api-docs/main/developers/topics/opcodes-and-status-codes.mdx",
    "docs_index": "https://docs.discord.com/llms.txt",
}
DOC_LINK_RE = re.compile(r"^- \[(?P<title>.+?)\]\((?P<url>https://docs\.discord\.com/[^)]+)\)(?::\s*(?P<description>.*))?$")
EVENT_ROW_RE = re.compile(r"^\|\s*\[(?P<label>[^\]]+)\]\(/developers/events/gateway-events#(?P<slug>[^)]+)\)\s*\|\s*(?P<description>.*?)\s*\|$")
INTENT_RE = re.compile(r"\b(?P<name>[A-Z][A-Z0-9_]+)\s*\(1\s*<<\s*(?P<bit>\d+)\s*\)")
PRIVILEGED_INTENTS = {"GUILD_MEMBERS", "GUILD_PRESENCES", "MESSAGE_CONTENT"}

def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def _fetch_text(client: httpx.Client, url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in {"raw.githubusercontent.com", "docs.discord.com"}:
        raise ValueError(f"Refusing an unapproved API-catalog source: {url}")
    response = client.get(url)
    response.raise_for_status()
    if len(response.content) > MAX_DOCUMENT_BYTES:
        raise ValueError(f"Source exceeded {MAX_DOCUMENT_BYTES} bytes: {url}")
    return response.content.decode("utf-8-sig")

def _parameter_summary(parameters: Any) -> list[dict[str, Any]]:
    result = []
    if not isinstance(parameters, list):
        return result
    for item in parameters:
        if not isinstance(item, dict):
            continue
        schema = item.get("schema") if isinstance(item.get("schema"), dict) else {}
        result.append({
            "name": str(item.get("name") or ""), "in": str(item.get("in") or ""),
            "required": bool(item.get("required")),
            "type": str(schema.get("type") or schema.get("$ref") or ""),
            "description": str(item.get("description") or "")[:500],
        })
    return result

def _normalise_spec(payload: Any, source: str) -> dict[str, Any]:
    """Retain every REST operation and all reusable OpenAPI component groups."""
    parsed = parse_openapi_spec(payload)
    routes = []
    for path, path_item in payload["paths"].items():
        if not isinstance(path_item, dict):
            continue
        shared = path_item.get("parameters", [])
        for method, operation in path_item.items():
            method = str(method).lower()
            if method not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            tags = operation.get("tags") if isinstance(operation.get("tags"), list) else []
            routes.append({
                "method": method.upper(), "path": str(path),
                "operation_id": str(operation.get("operationId") or ""),
                "summary": str(operation.get("summary") or ""),
                "description": str(operation.get("description") or "")[:1500],
                "tags": [str(tag) for tag in tags], "deprecated": bool(operation.get("deprecated")),
                "parameters": _parameter_summary(list(shared if isinstance(shared, list) else []) + list(operation.get("parameters") or [])),
                "request_body": isinstance(operation.get("requestBody"), dict),
                "responses": sorted(str(key) for key in (operation.get("responses") or {})),
                "security": operation.get("security") or payload.get("security") or [],
                "source": source,
            })
    routes.sort(key=lambda item: (item["path"], item["method"]))
    components = payload.get("components") if isinstance(payload.get("components"), dict) else {}
    component_index = {}
    component_definitions = {}
    for group in COMPONENT_GROUPS:
        definitions = components.get(group)
        if not isinstance(definitions, dict):
            continue
        component_definitions[group] = definitions
        entries = []
        for name, definition in definitions.items():
            definition = definition if isinstance(definition, dict) else {}
            properties = definition.get("properties")
            entries.append({
                "name": str(name), "group": group,
                "type": str(definition.get("type") or ("composed" if definition.get("allOf") else "")),
                "description": str(definition.get("description") or "")[:700],
                "properties": len(properties) if isinstance(properties, dict) else 0,
                "required": list(definition.get("required") or []),
                "deprecated": bool(definition.get("deprecated")),
            })
        component_index[group] = sorted(entries, key=lambda item: item["name"])
    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
    return {
        "source": source, "openapi_version": parsed["openapi_version"],
        "api_version": parsed["api_version"], "title": str(info.get("title") or "Discord API"),
        "description": str(info.get("description") or ""), "routes": routes,
        "components": component_index, "component_definitions": component_definitions,
        "operation_count": len(routes),
        "component_count": sum(len(items) for items in component_index.values()),
    }

def _parse_event_table(markdown: str, heading: str, direction: str) -> list[dict[str, str]]:
    lines = markdown.splitlines()
    heading_re = re.compile(rf"^##\s+{re.escape(heading)}\s*$", re.IGNORECASE)
    start = next((index for index, line in enumerate(lines) if heading_re.match(line.strip())), None)
    if start is None:
        return []
    events = []
    for line in lines[start + 1:]:
        stripped = line.strip()
        if re.match(r"^#{1,2}\s+", stripped):
            break
        match = EVENT_ROW_RE.match(stripped)
        if not match:
            continue
        slug = match.group("slug")
        events.append({
            "name": re.sub(r"[^A-Za-z0-9]+", "_", slug).strip("_").upper(),
            "label": match.group("label").strip(),
            "description": re.sub(r"\s+", " ", match.group("description")).strip(),
            "direction": direction,
            "url": f"https://docs.discord.com/developers/events/gateway-events#{slug}",
        })
    return events

def extract_gateway_events(markdown: str) -> dict[str, Any]:
    return {
        "send_events": _parse_event_table(markdown, "Send Events", "send"),
        "receive_events": _parse_event_table(markdown, "Receive Events", "receive"),
    }

def extract_gateway_intents(markdown: str) -> list[dict[str, Any]]:
    match = re.search(
        r"###\s+List of Intents(?P<body>.*?)(?:###\s+Caveats|###\s+Privileged Intents|$)",
        markdown, flags=re.IGNORECASE | re.DOTALL,
    )
    source = match.group("body") if match else markdown
    intents = {}
    for item in INTENT_RE.finditer(source):
        name = item.group("name")
        bit = int(item.group("bit"))
        intents[name] = {
            "name": name, "bit": bit, "value": 1 << bit,
            "privileged": name in PRIVILEGED_INTENTS,
        }
    return sorted(intents.values(), key=lambda item: item["bit"])

def extract_gateway_opcodes(markdown: str) -> list[dict[str, str]]:
    lines = markdown.splitlines()
    start = next((index for index, line in enumerate(lines) if re.search(r"Gateway Opcodes", line, re.IGNORECASE)), None)
    if start is None:
        return []
    opcodes = []
    for line in lines[start + 1:]:
        stripped = line.strip()
        if stripped.startswith("## ") or stripped.startswith("### "):
            if opcodes:
                break
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) >= 4 and cells[0].isdigit():
            opcodes.append({
                "code": cells[0], "name": cells[1], "direction": cells[2],
                "description": cells[3],
                "url": "https://docs.discord.com/developers/topics/opcodes-and-status-codes",
            })
    return opcodes

def parse_docs_index(markdown: str) -> list[dict[str, str]]:
    pages = []
    seen = set()
    for line in markdown.splitlines():
        match = DOC_LINK_RE.match(line.strip())
        if not match:
            continue
        url = match.group("url")
        if url in seen:
            continue
        seen.add(url)
        path_parts = [part for part in urlsplit(url).path.split("/") if part]
        category = path_parts[1] if len(path_parts) > 1 and path_parts[0] == "developers" else "other"
        pages.append({
            "title": match.group("title").strip(), "url": url,
            "description": (match.group("description") or "").strip(), "category": category,
        })
    return pages

def build_api_catalog(documents: dict[str, str], *, errors: dict[str, str] | None = None, synced_at: str | None = None) -> dict[str, Any]:
    if "stable_spec" not in documents:
        raise ValueError("The stable Discord OpenAPI document is required")
    stable = _normalise_spec(json.loads(documents["stable_spec"]), "stable")
    preview = _normalise_spec(json.loads(documents["preview_spec"]), "preview") if documents.get("preview_spec") else None
    events = extract_gateway_events(documents.get("gateway_events", ""))
    gateway = {
        **events, "intents": extract_gateway_intents(documents.get("gateway", "")),
        "documentation_url": "https://docs.discord.com/developers/events/gateway",
        "opcodes": extract_gateway_opcodes(documents.get("opcodes", "")),
    }
    gateway["event_count"] = len(events["send_events"]) + len(events["receive_events"])
    return {
        "format": CACHE_FORMAT, "product_version": __version__, "synced_at": synced_at or _utc_now(),
        "sources": {"stable_spec": SPEC_URLS["stable"], "preview_spec": SPEC_URLS["preview"], **DOCUMENT_URLS},
        "source_errors": errors or {}, "stable": stable, "preview": preview,
        "gateway": gateway, "docs": parse_docs_index(documents.get("docs_index", "")),
    }

def _cache_path(data_dir: Path) -> Path:
    return data_dir.expanduser() / "api-catalog.json"

def write_api_catalog(data_dir: Path, catalog: dict[str, Any]) -> Path:
    path = _cache_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(catalog, ensure_ascii=False, separators=(",", ":"))
    if len(data.encode("utf-8")) > 2 * MAX_DOCUMENT_BYTES:
        raise ValueError("The normalized API catalog exceeded its local cache size limit")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".api-catalog-", suffix=".tmp", delete=False) as handle:
            temporary = handle.name
            handle.write(data)
            handle.flush()
        Path(temporary).replace(path)
    finally:
        if temporary and Path(temporary).exists():
            Path(temporary).unlink()
    return path

def read_api_catalog(data_dir: Path) -> dict[str, Any] | None:
    path = _cache_path(data_dir)
    if not path.is_file():
        return None
    if path.stat().st_size > 2 * MAX_DOCUMENT_BYTES:
        raise ValueError("The local API catalog is larger than the permitted cache size")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("format") != CACHE_FORMAT:
        raise ValueError("The local API catalog has an unsupported format; run 'api sync'")
    return payload

def sync_api_catalog(data_dir: Path) -> dict[str, Any]:
    documents, errors = {}, {}
    sources = {"stable_spec": SPEC_URLS["stable"], "preview_spec": SPEC_URLS["preview"], **DOCUMENT_URLS}
    with httpx.Client(
        timeout=httpx.Timeout(connect=15.0, read=45.0, write=15.0, pool=15.0),
        follow_redirects=True, trust_env=True,
        headers={"User-Agent": f"discord-api-trace/{__version__}", "Accept": "application/json, text/plain;q=0.9, */*;q=0.8"},
    ) as client:
        for name, url in sources.items():
            try:
                documents[name] = _fetch_text(client, url)
            except (httpx.HTTPError, UnicodeError, ValueError) as exc:
                errors[name] = f"{type(exc).__name__}: {str(exc)[:300]}"
    if "stable_spec" not in documents:
        raise RuntimeError(f"Could not retrieve Discord's stable OpenAPI document: {errors.get('stable_spec', 'no response')}")
    catalog = build_api_catalog(documents, errors=errors)
    write_api_catalog(data_dir, catalog)
    return catalog

def _default_data_dir() -> Path:
    if os.environ.get("DISCORD_API_TRACE_DATA"):
        return Path(os.environ["DISCORD_API_TRACE_DATA"]).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "discord-api-trace"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "discord-api-trace"
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "discord-api-trace"

def _load_or_sync(data_dir: Path, *, offline: bool) -> dict[str, Any]:
    catalog = read_api_catalog(data_dir)
    if catalog is not None:
        return catalog
    if offline:
        raise FileNotFoundError("No API catalog cache exists. Run 'discord-api-trace api sync' first.")
    return sync_api_catalog(data_dir)

def _component_rows(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for group in spec.get("components", {}).values() for item in group]

def _matches(query: str, *values: Any) -> bool:
    needle = query.casefold().strip()
    return not needle or any(needle in str(value or "").casefold() for value in values)

def _print_summary(catalog: dict[str, Any]) -> None:
    stable, preview, gateway = catalog.get("stable") or {}, catalog.get("preview") or {}, catalog.get("gateway") or {}
    table = Table(box=box.SIMPLE, show_header=True, header_style="bold bright_white")
    table.add_column("API surface")
    table.add_column("Stable / current", justify="right")
    table.add_column("Preview / documented", justify="right")
    table.add_row("REST operations", str(stable.get("operation_count", 0)), str(preview.get("operation_count", "—")) if preview else "unavailable")
    table.add_row("Reusable components", str(stable.get("component_count", 0)), str(preview.get("component_count", "—")) if preview else "unavailable")
    table.add_row("Gateway receive events", str(len(gateway.get("receive_events", []))), "—")
    table.add_row("Gateway send events", str(len(gateway.get("send_events", []))), "—")
    table.add_row("Gateway intents", str(len(gateway.get("intents", []))), "—")
    table.add_row("Gateway opcodes", str(len(gateway.get("opcodes", []))), "—")
    table.add_row("Developer documentation pages", str(len(catalog.get("docs") or [])), "—")
    console.print(Panel(table, title="[bold bright_blue]DISCORD API CATALOG[/bold bright_blue]", subtitle=f"[dim]Synced {catalog.get('synced_at', 'unknown')} · stable API v{stable.get('api_version', '?')}[/dim]", border_style="bright_blue"))
    console.print("[dim]Stable and preview definitions are separate. Preview is experimental; Discord's developer docs take precedence when sources disagree.[/dim]")
    for source, error in (catalog.get("source_errors") or {}).items():
        console.print(f"[yellow]Source warning · {source}:[/yellow] {error}")
    console.print("Commands: api routes · api schemas · api gateway · api docs · api search")

def _print_routes(catalog: dict[str, Any], args: argparse.Namespace) -> None:
    spec = catalog.get("preview") if args.preview else catalog.get("stable")
    if not spec:
        raise RuntimeError("The requested preview specification is unavailable; run 'api sync' to retry.")
    rows = [item for item in spec.get("routes", []) if (not args.method or item["method"] == args.method) and _matches(args.query, item["method"], item["path"], item["operation_id"], item["summary"], item["description"], item.get("tags"))]
    table = Table(title=f"{'Preview' if args.preview else 'Stable'} REST operations ({len(rows)})", box=box.SIMPLE, expand=True)
    for name in ("METHOD", "ROUTE", "SUMMARY", "TAGS", "NOTES"):
        table.add_column(name, overflow="fold")
    for item in rows[:args.limit or None]:
        table.add_row(item["method"], item["path"], item.get("summary") or item.get("operation_id") or "—", ", ".join(item.get("tags") or []) or "—", "deprecated" if item.get("deprecated") else "")
    console.print(table)
    console.print(f"[dim]Showing {min(len(rows), args.limit) if args.limit else len(rows)} of {len(rows)} operations.[/dim]")

def _print_schemas(catalog: dict[str, Any], args: argparse.Namespace) -> None:
    source = "preview" if args.preview else "stable"
    spec = catalog.get(source)
    if not spec:
        raise RuntimeError("The requested preview specification is unavailable; run 'api sync' to retry.")
    if args.show:
        groups = [args.group] if args.group else list(spec.get("component_definitions", {}))
        for group in groups:
            definitions = spec.get("component_definitions", {}).get(group, {})
            if args.show in definitions:
                console.print_json(json.dumps(definitions[args.show], ensure_ascii=False, indent=2))
                return
        raise ValueError(f"No component named {args.show!r} exists in the {source} specification.")
    rows = [item for item in _component_rows(spec) if (not args.group or item["group"] == args.group) and _matches(args.query, item["name"], item["group"], item.get("description"), item.get("type"))]
    table = Table(title=f"{source.title()} reusable API components ({len(rows)})", box=box.SIMPLE, expand=True)
    for name in ("GROUP", "NAME", "TYPE", "PROPERTIES", "NOTES"):
        table.add_column(name, overflow="fold")
    for item in rows[:args.limit or None]:
        table.add_row(item["group"], item["name"], item.get("type") or "—", str(item.get("properties", 0)), "deprecated" if item.get("deprecated") else item.get("description", ""))
    console.print(table)
    console.print(f"[dim]Showing {min(len(rows), args.limit) if args.limit else len(rows)} of {len(rows)} components.[/dim]")

def _print_gateway(catalog: dict[str, Any], args: argparse.Namespace) -> None:
    gateway = catalog.get("gateway") or {}
    sections = []
    if args.section in ("events", "all"):
        sections.append(("receive", gateway.get("receive_events", [])))
    if args.section in ("send", "all"):
        sections.append(("send", gateway.get("send_events", [])))
    if args.section in ("intents", "all"):
        sections.append(("intents", gateway.get("intents", [])))
    if args.section in ("opcodes", "all"):
        sections.append(("opcodes", gateway.get("opcodes", [])))
    for title, items in sections:
        if title in ("receive", "send"):
            rows = [item for item in items if _matches(args.query, item.get("name"), item.get("label"), item.get("description"))]
            table = Table(title=f"Gateway {title} events ({len(rows)})", box=box.SIMPLE, expand=True)
            table.add_column("EVENT", style="bold")
            table.add_column("DESCRIPTION", overflow="fold")
            for item in rows[:args.limit or None]:
                table.add_row(item.get("name", ""), item.get("description", ""))
        elif title == "intents":
            rows = [item for item in items if _matches(args.query, item.get("name"), item.get("bit"))]
            table = Table(title=f"Gateway intents ({len(rows)})", box=box.SIMPLE, expand=True)
            for name in ("INTENT", "BIT", "VALUE", "ACCESS"):
                table.add_column(name)
            for item in rows[:args.limit or None]:
                table.add_row(item["name"], str(item["bit"]), str(item["value"]), "privileged" if item["privileged"] else "standard")
        else:
            rows = [item for item in items if _matches(args.query, item.get("code"), item.get("name"), item.get("description"))]
            table = Table(title=f"Gateway opcodes ({len(rows)})", box=box.SIMPLE, expand=True)
            for name in ("CODE", "NAME", "DIRECTION", "DESCRIPTION"):
                table.add_column(name, overflow="fold")
            for item in rows[:args.limit or None]:
                table.add_row(item.get("code", ""), item.get("name", ""), item.get("direction", ""), item.get("description", ""))
        console.print(table)

def _print_docs(catalog: dict[str, Any], args: argparse.Namespace) -> None:
    rows = [item for item in catalog.get("docs", []) if _matches(args.query, item.get("title"), item.get("category"), item.get("description"), item.get("url"))]
    table = Table(title=f"Official Discord developer documentation ({len(rows)} pages)", box=box.SIMPLE, expand=True)
    for name in ("CATEGORY", "PAGE", "DESCRIPTION", "URL"):
        table.add_column(name, overflow="fold")
    for item in rows[:args.limit or None]:
        table.add_row(item.get("category", ""), item.get("title", ""), item.get("description", ""), item.get("url", ""))
    console.print(table)
    console.print(f"[dim]Showing {min(len(rows), args.limit) if args.limit else len(rows)} of {len(rows)} documentation pages.[/dim]")

def _print_search(catalog: dict[str, Any], query: str, limit: int) -> None:
    results = []
    for version in ("stable", "preview"):
        spec = catalog.get(version) or {}
        for route in spec.get("routes", []):
            if _matches(query, route.get("method"), route.get("path"), route.get("operation_id"), route.get("summary"), route.get("description"), route.get("tags")):
                results.append((f"REST {version}", f"{route['method']} {route['path']}", route.get("summary", ""), ""))
        for component in _component_rows(spec):
            if _matches(query, component.get("name"), component.get("group"), component.get("description")):
                results.append((f"Schema {version}", component["name"], component.get("description", ""), component["group"]))
    gateway = catalog.get("gateway") or {}
    for event in gateway.get("receive_events", []) + gateway.get("send_events", []):
        if _matches(query, event.get("name"), event.get("label"), event.get("description")):
            results.append((f"Gateway {event['direction']}", event.get("name", ""), event.get("description", ""), ""))
    for intent in gateway.get("intents", []):
        if _matches(query, intent.get("name")):
            results.append(("Gateway intent", intent["name"], "Privileged" if intent["privileged"] else "Standard", f"bit {intent['bit']}"))
    for page in catalog.get("docs", []):
        if _matches(query, page.get("title"), page.get("description"), page.get("category")):
            results.append(("Documentation", page.get("title", ""), page.get("description", ""), page.get("url", "")))
    table = Table(title=f"API catalog search: {query} ({len(results)} matches)", box=box.SIMPLE, expand=True)
    for name in ("TYPE", "NAME", "DESCRIPTION", "DETAIL"):
        table.add_column(name, overflow="fold")
    for row in results[:limit or None]:
        table.add_row(*row)
    console.print(table)
    console.print(f"[dim]Showing {min(len(results), limit) if limit else len(results)} of {len(results)} matches.[/dim]")

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="discord-api-trace api", description="Browse Discord's documented public REST, Gateway and developer-platform API surface.")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--offline", action="store_true", help="Never contact Discord or GitHub; use the local catalog cache only")
    parser.add_argument("--refresh", action="store_true", help="Refresh official source documents before displaying results")
    parser.add_argument("--json", action="store_true", help="Emit the complete catalog as JSON")
    actions = parser.add_subparsers(dest="action")
    actions.add_parser("sync", help="Download and cache the latest stable/preview specs and official docs")
    actions.add_parser("summary", help="Show total REST, schema, Gateway and documentation coverage")
    routes = actions.add_parser("routes", help="Browse REST API operations")
    routes.add_argument("--query", default="")
    routes.add_argument("--method", choices=sorted(method.upper() for method in HTTP_METHODS))
    routes.add_argument("--preview", action="store_true")
    routes.add_argument("--limit", type=int, default=40)
    schemas = actions.add_parser("schemas", help="Browse reusable API components")
    schemas.add_argument("--query", default="")
    schemas.add_argument("--group", choices=sorted(COMPONENT_GROUPS))
    schemas.add_argument("--show")
    schemas.add_argument("--preview", action="store_true")
    schemas.add_argument("--limit", type=int, default=40)
    gateway = actions.add_parser("gateway", help="Browse Gateway events, send events, intents and opcodes")
    gateway.add_argument("--section", choices=("events", "send", "intents", "opcodes", "all"), default="events")
    gateway.add_argument("--query", default="")
    gateway.add_argument("--limit", type=int, default=100)
    docs = actions.add_parser("docs", help="Browse the official Discord developer documentation index")
    docs.add_argument("--query", default="")
    docs.add_argument("--limit", type=int, default=60)
    search = actions.add_parser("search", help="Search all REST, schemas, Gateway and docs entries")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=100)
    parser.set_defaults(action="summary")
    return parser

def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    data_dir = (args.data_dir or _default_data_dir()).expanduser()
    if getattr(args, "limit", 1) < 0:
        parser.error("--limit cannot be negative")
    try:
        if args.action == "sync" or args.refresh:
            catalog = sync_api_catalog(data_dir)
            console.print(f"[green]API catalog refreshed:[/green] {_cache_path(data_dir)}")
            if args.action == "sync":
                _print_summary(catalog)
                return 0
        else:
            catalog = _load_or_sync(data_dir, offline=args.offline)
        if args.json:
            print(json.dumps(catalog, ensure_ascii=False, indent=2))
            return 0
        if args.action == "summary":
            _print_summary(catalog)
        elif args.action == "routes":
            _print_routes(catalog, args)
        elif args.action == "schemas":
            _print_schemas(catalog, args)
        elif args.action == "gateway":
            _print_gateway(catalog, args)
        elif args.action == "docs":
            _print_docs(catalog, args)
        elif args.action == "search":
            _print_search(catalog, args.query, args.limit)
        else:
            parser.error(f"unknown API catalog action: {args.action}")
        return 0
    except (OSError, ValueError, RuntimeError, httpx.HTTPError, json.JSONDecodeError) as exc:
        console.print(f"[red]API catalog error:[/red] {exc}")
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
