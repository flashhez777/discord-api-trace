from discord_api_trace.parser import parse_changelog, parse_commit_file_changes, parse_commits


def test_parse_changelog_extracts_update_metadata():
    source = '''
<Update label="December 4, 2026" tags={["HTTP API", "CDN"]} rss={{
  title: "AVIF Image Output on the CDN",
  description: "CDN images can now be requested as AVIF."
}}>
## AVIF Image Output on the CDN

CDN images now support AVIF output.
</Update>
'''

    updates = parse_changelog(source)

    assert len(updates) == 1
    assert updates[0].date_label == "December 4, 2026"
    assert updates[0].published_at == "2026-12-04T00:00:00+00:00"
    assert updates[0].title == "AVIF Image Output on the CDN"
    assert updates[0].tags == ("HTTP API", "CDN")
    assert updates[0].description == "CDN images can now be requested as AVIF."
    assert updates[0].url.endswith("#avif-image-output-on-the-cdn")


def test_parser_handles_multiline_attributes_nested_expressions_and_gt_in_strings():
    source = r'''
<Update
  label="December > 4, 2026"
  tags={["HTTP API", "Gateway"]}
  rss={{
    title: "A \"quoted\" update",
    description: "Fields support <tag> text &amp; entities."
  }}
>
## Ignored heading

The body is still parsed.
</Update>
'''
    update = parse_changelog(source)[0]

    assert update.date_label == "December > 4, 2026"
    assert update.published_at is None
    assert update.title == 'A "quoted" update'
    assert update.tags == ("HTTP API", "Gateway")
    assert update.description == "Fields support <tag> text & entities."


def test_parse_changelog_falls_back_to_first_heading_and_paragraph():
    source = '''<Update label="November 1, 2026" tags={["Gateway"]}>
## Gateway Change

A new field is available.
</Update>'''

    update = parse_changelog(source)[0]

    assert update.title == "Gateway Change"
    assert update.description == "A new field is available."
    assert update.published_at == "2026-11-01T00:00:00+00:00"


def test_update_close_tag_inside_fenced_code_is_not_treated_as_component_end():
    fence = chr(96) * 3
    source = (
        '<Update label="Test">\n## Example\n\n'
        + fence + 'mdx\n</Update>\n' + fence
        + '\n\nActual update body.\n</Update>'
    )

    update = parse_changelog(source)[0]
    assert update.description == "Actual update body."


def test_parse_commits_normalizes_github_commit_payload_and_skips_malformed_items():
    payload = [
        {
            "sha": "abc123",
            "html_url": "https://github.com/discord/discord-api-docs/commit/abc123",
            "commit": {
                "message": "Document a new field\n\nMore details",
                "author": {},
                "committer": {"date": "2026-12-01T10:00:00Z"},
            },
        },
        {"sha": "missing-commit"},
        None,
    ]

    commits = parse_commits(payload, source_id="discord-api-docs")

    assert len(commits) == 1
    assert commits[0].id == "abc123"
    assert commits[0].title == "Document a new field"
    assert commits[0].published_at == "2026-12-01T10:00:00Z"
    assert commits[0].source_id == "discord-api-docs"


def test_parse_commit_file_changes_surfaces_paths_counts_and_api_category():
    payload = {
        "files": [
            {
                "filename": "developers/resources/channel.mdx",
                "status": "modified",
                "additions": "4",
                "deletions": 2,
                "changes": 6,
                "blob_url": "https://github.com/discord/discord-api-docs/blob/main/developers/resources/channel.mdx",
            }
        ]
    }

    events = parse_commit_file_changes(payload, "discord-api-docs", "head-sha")

    assert len(events) == 1
    assert events[0]["type"] == "documentation_file_change"
    assert events[0]["path"] == "developers/resources/channel.mdx"
    assert events[0]["category"] == "rest-resources"
    assert events[0]["additions"] == 4
