from discord_api_trace.parser import parse_changelog, parse_commits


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
    assert updates[0].title == "AVIF Image Output on the CDN"
    assert updates[0].tags == ("HTTP API", "CDN")
    assert updates[0].description == "CDN images can now be requested as AVIF."
    assert updates[0].url.endswith("#avif-image-output-on-the-cdn")


def test_parse_changelog_falls_back_to_first_heading_and_paragraph():
    source = '''<Update label="November 1, 2026" tags={["Gateway"]}>
## Gateway Change

A new field is available.
</Update>'''

    update = parse_changelog(source)[0]

    assert update.title == "Gateway Change"
    assert update.description == "A new field is available."


def test_parse_commits_normalizes_github_commit_payload():
    payload = [{
        "sha": "abc123",
        "html_url": "https://github.com/discord/discord-api-docs/commit/abc123",
        "commit": {
            "message": "Document a new field\n\nMore details",
            "author": {"date": "2026-12-01T10:00:00Z"},
        },
    }]

    commits = parse_commits(payload, source_id="discord-api-docs")

    assert len(commits) == 1
    assert commits[0].id == "abc123"
    assert commits[0].title == "Document a new field"
    assert commits[0].published_at == "2026-12-01T10:00:00Z"
    assert commits[0].source_id == "discord-api-docs"
