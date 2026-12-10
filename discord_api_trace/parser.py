"""Parsers for Discord changelog MDX and GitHub change metadata."""

from __future__ import annotations

import ast
import hashlib
import html
import re
from datetime import datetime, timezone
from typing import Any

from .models import ChangelogUpdate, RepositoryCommit

_IDENTIFIER_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$-]*")
_UPDATE_OPEN_RE = re.compile(r"<Update\b", re.IGNORECASE)
_UPDATE_CLOSE_RE = re.compile(r"</Update\s*>", re.IGNORECASE)
_HEADING_RE = re.compile(r"^\s*##\s+(.+?)\s*$", re.MULTILINE)
_STRING_LITERAL_RE = re.compile(r"""(['"])((?:\\.|(?!\1).)*)\1""", re.DOTALL)


def _read_quoted(source: str, start: int) -> tuple[str, int]:
    quote = source[start]
    index = start + 1
    escaped = False
    while index < len(source):
        char = source[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == quote:
            return source[start + 1:index], index + 1
        index += 1
    raise ValueError("Unterminated quoted JSX attribute")


def _read_balanced(source: str, start: int) -> tuple[str, int]:
    """Read a balanced JSX expression while respecting strings and comments."""
    if source[start] != "{":
        raise ValueError("Expected an opening brace")
    depth = 1
    index = start + 1
    quote: str | None = None
    escaped = False
    line_comment = False
    block_comment = False
    while index < len(source):
        char = source[index]
        nxt = source[index + 1] if index + 1 < len(source) else ""
        if line_comment:
            if char in "\r\n":
                line_comment = False
        elif block_comment:
            if char == "*" and nxt == "/":
                block_comment = False
                index += 1
        elif quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in ("'", '"', chr(96)):
            quote = char
        elif char == "/" and nxt == "/":
            line_comment = True
            index += 1
        elif char == "/" and nxt == "*":
            block_comment = True
            index += 1
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[start + 1:index], index + 1
        index += 1
    raise ValueError("Unterminated JSX expression")


def _parse_attributes(source: str) -> dict[str, str]:
    attributes: dict[str, str] = {}
    index = 0
    while index < len(source):
        while index < len(source) and (source[index].isspace() or source[index] == "/"):
            index += 1
        if index >= len(source):
            break
        match = _IDENTIFIER_RE.match(source, index)
        if not match:
            index += 1
            continue
        name = match.group(0)
        index = match.end()
        while index < len(source) and source[index].isspace():
            index += 1
        if index >= len(source) or source[index] != "=":
            continue
        index += 1
        while index < len(source) and source[index].isspace():
            index += 1
        if index >= len(source):
            break
        if source[index] in ("'", '"'):
            value, index = _read_quoted(source, index)
            attributes[name] = value
        elif source[index] == "{":
            value, index = _read_balanced(source, index)
            attributes[name] = value.strip()
        else:
            end = index
            while end < len(source) and not source[end].isspace():
                end += 1
            attributes[name] = source[index:end]
            index = end
    return attributes


def _decode_js_string(value: str) -> str:
    try:
        decoded = ast.literal_eval(value)
        if isinstance(decoded, str):
            return html.unescape(decoded)
    except (SyntaxError, ValueError):
        pass
    replacements = {
        r"\n": " ",
        r"\r": " ",
        r"\t": " ",
        r"\'": "'",
        r'\"': '"',
        r"\\": "\\",
    }
    for source, target in replacements.items():
        value = value.replace(source, target)
    return html.unescape(value)


def _object_string(value: str, key: str) -> str | None:
    match = re.search(rf"(?:^|[{{,\s])(?:['\"]?{re.escape(key)}['\"]?)\s*:\s*", value)
    if not match:
        return None
    index = match.end()
    while index < len(value) and value[index].isspace():
        index += 1
    if index >= len(value) or value[index] not in ("'", '"'):
        return None
    raw, _ = _read_quoted(value, index)
    return _decode_js_string(value[index] + raw + value[index])


def _find_tag_end(source: str, start: int) -> int:
    index = start
    quote: str | None = None
    escaped = False
    brace_depth = 0
    while index < len(source):
        char = source[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in ("'", '"', chr(96)):
            quote = char
        elif char == "{":
            brace_depth += 1
        elif char == "}" and brace_depth:
            brace_depth -= 1
        elif char == ">" and brace_depth == 0:
            return index
        index += 1
    raise ValueError("Unterminated Update opening tag")


def _find_update_blocks(source: str) -> list[tuple[str, str]]:
    blocks: list[tuple[str, str]] = []
    position = 0
    while match := _UPDATE_OPEN_RE.search(source, position):
        tag_end = _find_tag_end(source, match.end())
        attributes = source[match.end():tag_end]
        body_start = tag_end + 1
        fence: str | None = None
        fence_length = 0
        close_match = None
        absolute_start = -1
        absolute_end = -1
        for line_match in re.finditer(r".*?(?:\r?\n|$)", source[body_start:], re.DOTALL):
            line = line_match.group(0)
            fence_match = re.match(r"\s*(\x60{3,}|~{3,})", line)
            if fence_match:
                marker = fence_match.group(1)
                if fence is None:
                    fence = marker[0]
                    fence_length = len(marker)
                elif marker[0] == fence and len(marker) >= fence_length:
                    fence = None
                    fence_length = 0
            if fence is None:
                close_match = _UPDATE_CLOSE_RE.search(line)
                if close_match:
                    absolute_start = body_start + line_match.start() + close_match.start()
                    absolute_end = body_start + line_match.start() + close_match.end()
                    break
            if not line:
                break
        if close_match is None:
            raise ValueError("An Update entry is missing its closing tag")
        blocks.append((attributes, source[body_start:absolute_start]))
        position = absolute_end
    return blocks


def _clean_markdown(text: str) -> str:
    fence = chr(96) * 3
    text = re.sub(re.escape(fence) + r".*?" + re.escape(fence), " ", text, flags=re.DOTALL)
    text = re.sub(r"^\s*import\s+.+?$", " ", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*##\s+.+?$", " ", text, count=1, flags=re.MULTILINE)
    text = re.sub(r"<(?:[A-Za-z][A-Za-z0-9.-]*)(?:\s+[^>]*)?/?>", " ", text)
    text = re.sub(r"</[A-Za-z][A-Za-z0-9.-]*\s*>", " ", text)
    text = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(chr(96) + r"([^" + chr(96) + r"]*)" + chr(96), r"\1", text)
    text = re.sub(r"[*_~]{1,3}", "", text)
    return html.unescape(text)


def _fallback_description(body: str) -> str:
    cleaned = _clean_markdown(body)
    paragraphs = [re.sub(r"\s+", " ", item).strip() for item in cleaned.split("\n\n")]
    for paragraph in paragraphs:
        if paragraph and not paragraph.startswith(("-", "*", "#", "|")):
            return paragraph[:800]
    return ""


def _parse_date(value: str) -> str | None:
    for pattern in ("%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y"):
        try:
            parsed = datetime.strptime(value.strip(), pattern).replace(tzinfo=timezone.utc)
            return parsed.isoformat(timespec="seconds")
        except ValueError:
            continue
    return None


def slugify_heading(value: str) -> str:
    value = re.sub(chr(96) + r"([^" + chr(96) + r"]*)" + chr(96), r"\1", value)
    value = value.strip().lower()
    value = re.sub(r"[^\w\- ]", "", value)
    return re.sub(r"\s+", "-", value).strip("-")


def parse_changelog(source: str) -> list[ChangelogUpdate]:
    """Parse Update blocks from Discord's public changelog MDX source."""
    updates: list[ChangelogUpdate] = []
    for attributes_source, body in _find_update_blocks(source):
        attributes = _parse_attributes(attributes_source)
        date_label = _decode_js_string(attributes.get("label", "")) or "Unknown date"
        rss = attributes.get("rss", "")
        title = _object_string(rss, "title")
        description = _object_string(rss, "description")
        heading_match = _HEADING_RE.search(body)
        if not title:
            title = heading_match.group(1).strip() if heading_match else "Untitled update"
        title = html.unescape(title)
        if not description:
            description = _fallback_description(body)

        tags_value = attributes.get("tags", "")
        tags = tuple(
            _decode_js_string(match.group(1) + match.group(2) + match.group(1))
            for match in _STRING_LITERAL_RE.finditer(tags_value)
        )

        slug = slugify_heading(title)
        identity = "|".join((date_label, title, description, ",".join(tags)))
        update_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        updates.append(
            ChangelogUpdate(
                id=update_id,
                date_label=date_label,
                title=title,
                description=description,
                tags=tags,
                url=f"https://docs.discord.com/developers/change-log#{slug}",
                published_at=_parse_date(date_label),
            )
        )
    if "<Update" in source and not updates:
        raise ValueError("The changelog contains Update components, but none could be parsed")
    return updates


def parse_commits(payload: Any, source_id: str) -> list[RepositoryCommit]:
    """Normalize GitHub's REST commit-list response; malformed entries are skipped."""
    if not isinstance(payload, list):
        raise ValueError(f"Expected a GitHub commit list for {source_id}")
    commits: list[RepositoryCommit] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        commit_data = item.get("commit")
        if not isinstance(commit_data, dict):
            continue
        author_data = commit_data.get("author")
        if not isinstance(author_data, dict) or not author_data.get("date"):
            author_data = commit_data.get("committer")
        if not isinstance(author_data, dict):
            author_data = {}
        sha = str(item.get("sha") or "").strip()
        message = str(commit_data.get("message") or "").strip()
        if not sha or not message:
            continue
        commits.append(
            RepositoryCommit(
                id=sha,
                source_id=source_id,
                title=message.splitlines()[0][:240],
                published_at=str(author_data.get("date") or ""),
                url=str(item.get("html_url") or ""),
            )
        )
    return commits


def _document_category(filename: str) -> str:
    path = filename.replace("\\", "/").lower()
    if "gateway" in path or "/events/" in path:
        return "gateway"
    if "permission" in path:
        return "permissions"
    if "oauth" in path:
        return "oauth2"
    if "interaction" in path or "webhook" in path:
        return "interactions"
    if "/components/" in path or "component" in path:
        return "components"
    if "discord-social-sdk" in path or "social-sdk" in path:
        return "social-sdk"
    if "/resources/" in path or "endpoint" in path:
        return "rest-resources"
    if "change-log" in path or "changelog" in path:
        return "changelog"
    if "/reference" in path:
        return "reference"
    return "documentation"


def _int_or_zero(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def parse_commit_file_changes(
    payload: Any,
    source_id: str,
    revision: str,
    published_at: str | None = None,
) -> list[dict[str, Any]]:
    """Turn a GitHub compare response into stable per-file documentation events."""
    if not isinstance(payload, dict):
        raise ValueError(f"Expected a GitHub compare response for {source_id}")
    files = payload.get("files", [])
    if not isinstance(files, list):
        raise ValueError(f"GitHub compare response for {source_id} has invalid files")
    events: list[dict[str, Any]] = []
    for item in files[:300]:
        if not isinstance(item, dict):
            continue
        filename = str(item.get("filename") or "").strip()
        if not filename:
            continue
        status = str(item.get("status") or "modified")
        identity = f"{source_id}|{revision}|{filename}|{status}"
        event_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        event: dict[str, Any] = {
            "type": "documentation_file_change",
            "source_id": source_id,
            "source_label": "Discord Developer Documentation",
            "id": event_id,
            "title": f"{status.capitalize()}: {filename}",
            "path": filename,
            "category": _document_category(filename),
            "status": status,
            "additions": _int_or_zero(item.get("additions")),
            "deletions": _int_or_zero(item.get("deletions")),
            "changes": _int_or_zero(item.get("changes")),
            "revision": revision,
            "url": str(item.get("html_url") or item.get("blob_url") or ""),
        }
        if published_at:
            event["published_at"] = published_at
        if item.get("previous_filename"):
            event["previous_filename"] = str(item["previous_filename"])
        events.append(event)
    return events
