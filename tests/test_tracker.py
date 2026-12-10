from discord_api_trace.client import SourceError
from discord_api_trace.models import FetchResult
from discord_api_trace.state import StateStore
from discord_api_trace.tracker import (
    CHANGELOG_URL,
    DOCS_COMMITS_URL,
    DOCS_COMPARE_URL,
    OPENAPI_SOURCES,
    SPEC_COMMITS_URL,
    scan,
)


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


def openapi_spec(with_new_route=False):
    paths = {
        "/channels/{channel_id}": {
            "get": {
                "operationId": "getChannel",
                "responses": {"200": {"description": "ok"}},
            }
        }
    }
    schemas = {"Channel": {"type": "object", "properties": {"id": {"type": "string"}}}}
    if with_new_route:
        paths["/guilds/{guild_id}"] = {
            "get": {"operationId": "getGuild", "responses": {"200": {"description": "ok"}}}
        }
        schemas["Guild"] = {"type": "object"}
        del schemas["Channel"]
    return {
        "openapi": "3.1.0",
        "info": {"version": "10.0"},
        "paths": paths,
        "components": {"schemas": schemas},
    }


class FakeClient:
    def __init__(self):
        self.changelog = CHANGELOG_OLD
        self.docs = [commit("docs-1", "First docs commit", "2026-12-01T00:00:00Z")]
        self.spec = [commit("spec-1", "First spec commit", "2026-12-01T00:00:00Z")]
        self.stable = openapi_spec()
        self.preview = openapi_spec()
        self.fail_compare = False

    def get_text(self, url, etag=None, last_modified=None):
        assert url == CHANGELOG_URL
        return self.changelog, FetchResult(self.changelog.encode(), '"a"', None)

    def get_json(self, url, etag=None, last_modified=None):
        if url == DOCS_COMMITS_URL:
            data = self.docs
        elif url == SPEC_COMMITS_URL:
            data = self.spec
        elif url == DOCS_COMPARE_URL.format(base="docs-1", head="docs-2"):
            if self.fail_compare:
                raise SourceError("temporary compare outage")
            data = {
                "files": [
                    {
                        "filename": "developers/resources/channel.mdx",
                        "status": "modified",
                        "additions": 5,
                        "deletions": 1,
                        "changes": 6,
                        "blob_url": "https://github.com/discord/discord-api-docs/blob/main/developers/resources/channel.mdx",
                    }
                ]
            }
        elif url == OPENAPI_SOURCES[0][1]:
            data = self.stable
        elif url == OPENAPI_SOURCES[1][1]:
            data = self.preview
        else:
            raise AssertionError(url)
        return data, FetchResult(b"{}", '"b"', None)


class OfflineClient:
    def get_text(self, *_args, **_kwargs):
        raise SourceError("changelog unavailable")

    def get_json(self, *_args, **_kwargs):
        raise SourceError("source unavailable")


def test_first_scan_seeds_changelog_commit_and_openapi_baselines_without_false_positives(tmp_path):
    result = scan(tmp_path, client=FakeClient())

    assert result["initial_baseline"] is True
    assert result["new_events"] == []
    assert result["sources_checked"] == 5
    assert result["spec_snapshots"]["discord-api-spec-stable"]["operations"] == 1
    assert result["spec_snapshots"]["discord-api-spec-preview"]["components"] == 1


def test_later_scan_reports_changelog_docs_files_and_structural_api_changes(tmp_path):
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
    client.stable = openapi_spec(with_new_route=True)

    result = scan(tmp_path, client=client)

    event_types = {event["type"] for event in result["new_events"]}
    assert "changelog_update" in event_types
    assert "repository_commit" in event_types
    assert "documentation_file_change" in event_types
    assert "openapi_change" in event_types

    file_event = next(event for event in result["new_events"] if event["type"] == "documentation_file_change")
    assert file_event["published_at"] == "2026-12-06T00:00:00Z"
    assert file_event["category"] == "rest-resources"
    openapi_events = [event for event in result["new_events"] if event["type"] == "openapi_change"]
    assert any(event["change"] == "added" and event["name"] == "GET /guilds/{guild_id}" for event in openapi_events)
    assert any(event["change"] == "removed" and event["name"] == "Channel" for event in openapi_events)
    assert result["sources_checked"] == 5


def test_all_source_failures_still_persist_last_attempt_and_health(tmp_path):
    result = scan(tmp_path, client=OfflineClient())

    state = StateStore(tmp_path / "state.json").load()
    assert result["sources_checked"] == 0
    assert result["initial_baseline"] is False
    assert result["last_attempt_at"]
    assert state["last_attempt_at"] == result["last_attempt_at"]
    assert state["last_scan_at"] is None
    assert state["initialized"] is False
    assert len(state["source_health"]) == 5
    assert all(item["status"] == "error" for item in state["source_health"].values())


def test_failed_source_keeps_its_previous_success_time(tmp_path):
    client = FakeClient()
    scan(tmp_path, client=client)
    previous = StateStore(tmp_path / "state.json").load()["source_health"]["discord-changelog"]["last_success_at"]

    class PartiallyOfflineClient(FakeClient):
        def get_text(self, *_args, **_kwargs):
            raise SourceError("changelog unavailable")

    scan(tmp_path, client=PartiallyOfflineClient())
    health = StateStore(tmp_path / "state.json").load()["source_health"]["discord-changelog"]

    assert health["status"] == "error"
    assert health["last_success_at"] == previous


def test_failed_docs_comparison_keeps_head_pending_until_retry_succeeds(tmp_path):
    client = FakeClient()
    scan(tmp_path, client=client)
    client.docs = [
        commit("docs-2", "Add updated permission docs", "2026-12-06T00:00:00Z"),
        *client.docs,
    ]
    client.fail_compare = True

    failed_result = scan(tmp_path, client=client)
    failed_state = StateStore(tmp_path / "state.json").load()

    assert any("temporary compare outage" in error for error in failed_result["errors"])
    assert failed_state["heads"]["discord-api-docs"] == "docs-1"
    assert failed_state["source_health"]["discord-api-docs"]["status"] == "degraded"

    client.fail_compare = False
    retry_result = scan(tmp_path, client=client)
    retry_state = StateStore(tmp_path / "state.json").load()

    assert retry_state["heads"]["discord-api-docs"] == "docs-2"
    assert any(event["type"] == "documentation_file_change" for event in retry_result["new_events"])
