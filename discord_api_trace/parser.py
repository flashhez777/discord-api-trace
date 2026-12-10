"""Parsers for Discord's public changelog MDX and GitHub commit payloads."""

from __future__ import annotations

import hashlib
import html
import re
from typing import Any

from .models import ChangelogUpdate, RepositoryCommit

_UPDATE_RE = re.compile(
    r"<Update\b(?P<attributes>[^>]*)>(?P<body>.*?)</Update>", re.IGNORECASE | re.DOTALL
)
_LABEL_RE = re.compile(r'''\blabel\s*=\s*["'](?P<value>.*?)["']''', re.DOTALL)
_TAGS_RE = re.compile(r"\btags\s*=\s*\{\s*\[(?P<value>.*?)\]\s*\}", re.DOTALL)
_STRING_RE = re.compile(r'''["']((?:\\.|[^"'\\])*)["']''')
_RSS_TITLE_RE = re.compile(r'''\btitle\s*:\s*["'](?P<value>(?:\\.|[^"'\\])*)["']''', re.DOTALL)
_RSS_DESCRIPTION_RE = re.compile(
    r'''\bdescription\s*:\s*["'](?P<value>(?:\\.|[^"'\\])*)["']''', re.DOTALL
)
_HEADING_RE = re.compile(r"^\s*##\s+(.+?)\s*$", re.MULTILINE)


def _unescape_mdx_string(value: str) -> str:
    return html.unescape(value.replace(r"\n", " ").replace(r"\'", "'").replace(r'\"', '"'))


def slugify_heading(value: str) -> str:
    """Create the lowercase fragment style used by Discord's changelog links."""
    value = re.sub(r"`([^`]*)`", r"\1", value)
    value = value.strip().lower()
    value = re.sub(r"[^\w\- ]", "", value)
    return re.sub(r"[\s]+", "-", value).strip("-")


def _fallback_description(body: str) -> str:
    cleaned = re.sub(r"^\s*##\s+.+?$", "", body, count=1, flags=re.MULTILINE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    paragraphs = [re.sub(r"\s+", " ", item).strip() for item in cleaned.split("\n\n")]
    for paragraph in paragraphs:
        if paragraph and not paragraph.startswith(("import ", "####", "###", "- ", "* ")):
            return paragraph[:500]
    return ""


def parse_changelog(source: str) -> list[ChangelogUpdate]:
    """Parse `<Update>` entries from Discord's official MDX changelog."""
    updates: list[ChangelogUpdate] = []
    for match in _UPDATE_RE.finditer(source):
        attributes = match.group("attributes")
        body = match.group("body").strip()

        label_match = _LABEL_RE.search(attributes)
        date_label = _unescape_mdx_string(label_match.group("value")) if label_match else "Unknown date"

        title_match = _RSS_TITLE_RE.search(attributes)
        heading_match = _HEADING_RE.search(body)
        raw_title = title_match.group("value") if title_match else (
            heading_match.group(1).strip() if heading_match else "Untitled update"
        )
        title = _unescape_mdx_string(raw_title)

        description_match = _RSS_DESCRIPTION_RE.search(attributes)
        description = (
            _unescape_mdx_string(description_match.group("value"))
            if description_match
            else _fallback_description(body)
        )

        tags_match = _TAGS_RE.search(attributes)
        tags = tuple(_unescape_mdx_string(item) for item in _STRING_RE.findall(tags_match.group("value"))) if tags_match else ()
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
            )
        )
    return updates


def parse_commits(payload: Any, source_id: str) -> list[RepositoryCommit]:
    """Normalize the GitHub REST commits response; malformed entries are skipped."""
    if not isinstance(payload, list):
        raise ValueError(f"Expected a GitHub commit list for {source_id}")

    commits: list[RepositoryCommit] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        commit_data = item.get("commit") or {}
        author_data = commit_data.get("author") or commit_data.get("committer") or {}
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
