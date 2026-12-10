from discord_api_trace.models import FetchResult
from discord_api_trace.parser import parse_changelog
from discord_api_trace.tracker import CHANGELOG_URL, DOCS_COMMITS_URL, SPEC_COMMITS_URL, scan


CHANGELOG_OLD = '''<Update label="December 4, 2026" tags={["HTTP API"]} rss={{
 title: "First API change",
 description: "Original behavior."
}}>
## First API change

Original behavior.
</Update>'''
CHANGELOG_NEW = '''<Update label="December 5, 2026" tags={["HTTP API"]} rss={{
 title: "Second API change",
 description: "New behavior."
}}>
## Second API change

New behavior.
</Update>
''' + CHANGELOG_OLD


def commit(sha, title, date):
    return {
        "sha": sha,
        "html_url": f"https://github.com/discord/discord-api-docs/commit/{sha}",
        "commit": {"message": title, "author": {"date": date}},
    }


class FakeClient:
    def __init__(self):
        self.changelog = CHANGELOG_OLD
        self.docs = [commit("docs-1", "First docs commit", "2026-12-01T00:00:00Z")]
        self.spec = [commit("spec-1", "First spec commit", "2026-12-01T00:00:00Z")]

    def get_text(self, url, etag=None, last_modified=None):
        assert url == CHANGELOG_URL
        return self.changelog, FetchResult(self.changelog.encode(), '"a"', None)

    def get_json(self, url, etag=None, last_modified=None):
        if url == DOCS_COMMITS_URL:
            data = self.docs
        elif url == SPEC_COMMITS_URL:
            data = self.spec
        else:
            raise AssertionError(url)
        return data, FetchResult(b"[]", '"b"', None)


def test_first_scan_seeds_baseline_without_false_positive_events(tmp_path):
    result = scan(tmp_path, client=FakeClient())

    assert result["initial_baseline"] is True
    assert result["new_events"] == []
    assert result["sources_checked"] == 3


def test_later_scan_reports_new_changelog_and_repository_commits(tmp_path):
    client = FakeClient()
    scan(tmp_path, client=client)
    client.changelog = CHANGELOG_NEW
    client.docs = [
        commit("docs-2", "Add updated permission docs", "2026-12-06T00:00:00Z"),
        *client.docs,
    ]
    client.spec = [
        commit("spec-2", "Refresh API specification", "2026-12-06T01:00:00Z"),
        *client.spec,
    ]

    result = scan(tmp_path, client=client)

    assert len(result["new_events"]) == 3
    assert {event["id"] for event in result["new_events"]} == {
        "docs-2", "spec-2", parse_changelog(CHANGELOG_NEW)[0].id,
    }
