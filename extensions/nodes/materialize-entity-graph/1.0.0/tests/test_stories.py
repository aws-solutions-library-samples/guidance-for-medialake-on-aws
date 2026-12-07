"""materialize-entity-graph 1.8.0: the generic action kinds of live stories.

What is pinned:

* ``upsert_entity`` / ``update_entity_metadata`` / ``set_links`` / ``delete_links`` apply
  as the interview kinds, and the old names still apply as before;
* a generic metadata write without ``metadataNamespace`` fails ``MISSING_NAMESPACE`` and
  never writes the default ``entity.interview``;
* ``summarize_story`` writes ``{**metadata, summary, description, summaryStatus}`` with the
  summary's contribution, or ``summaryStatus: skipped`` with the reason;
* a story block whose stored ``lastAnalysedAt`` is newer is not overwritten (finding 7);
* ``skipIfEitherDirection`` reads the source's list once, filters by type, and skips a
  pair linked either way (finding 5);
* ``delete_links`` reads the SOURCE's relationship list (finding 6);
* a failed story-entity action reports the service's code (finding 1).
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest
from handler import handler
from node_middleware import NodeContext, NodeInput

_TENANT = "t-1"
_STORY_MINT = "live-story:src-1:hour-1:4"
_OLDER_MINT = "live-story:src-2:hour-9:2"
_CONTRIBUTION = {"role": "generation", "promptId": "prompt-story", "promptAlias": "latest"}
_SUMMARY = (
    "Northwind's board reinstated Daniel Okafor as chief executive after a week of turmoil. "
    "Analysts interviewed across the hour said investors had pressed for his return."
)


def _entity_id(mint_key: str) -> str:
    return f"entity-{uuid.uuid5(uuid.NAMESPACE_URL, f'{_TENANT}:{mint_key}')}"


_STORY = _entity_id(_STORY_MINT)
_OLDER = _entity_id(_OLDER_MINT)


class Resp:
    def __init__(self, payload: dict[str, Any] | None = None, status_code: int = 200) -> None:
        self._payload = payload or {}
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeService:
    """Entities by id, relationship rows by entity, and every write made."""

    def __init__(self) -> None:
        self.entities: dict[str, dict[str, Any]] = {}
        self.relationships: dict[str, list[dict[str, Any]]] = {}
        self.patches: list[tuple[str, dict[str, Any]]] = []
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.deletes: list[str] = []
        self.gets: list[str] = []
        self.fail_patch: Resp | None = None

    def get(self, url: str, params: dict[str, Any] | None = None) -> Resp:
        self.gets.append(url)
        if url.endswith("/relationships"):
            entity_id = url.split("/entities/", 1)[1].split("/", 1)[0]
            return Resp({"data": {"items": list(self.relationships.get(entity_id, []))}})
        entity_id = url.rsplit("/", 1)[-1]
        if entity_id in self.entities:
            return Resp({"data": self.entities[entity_id]})
        return Resp({"error": {"code": "NOT_FOUND"}}, 404)

    def post(self, url: str, json: dict[str, Any] | None = None) -> Resp:  # noqa: A002
        body = json or {}
        self.posts.append((url, body))
        if url.endswith("/v1/entities"):
            entity_id = _entity_id(body["mintKey"])
            if entity_id in self.entities:
                return Resp({"data": self.entities[entity_id]}, 200)
            self.entities[entity_id] = {
                "entityId": entity_id,
                "entityTypeId": body["entityTypeId"],
                "metadata": dict(body.get("metadata") or {}),
            }
            return Resp({"data": self.entities[entity_id]}, 201)
        return Resp({"data": {}}, 201)

    def patch(self, url: str, json: dict[str, Any] | None = None) -> Resp:  # noqa: A002
        body = json or {}
        self.patches.append((url, body))
        if self.fail_patch is not None:
            return self.fail_patch
        entity_id = url.split("/entities/", 1)[1].split("/", 1)[0]
        row = self.entities.setdefault(entity_id, {"entityId": entity_id, "metadata": {}})
        row.setdefault("metadata", {})[body["namespace"]] = body["value"]
        return Resp({"data": {}}, 200)

    def delete(self, url: str) -> Resp:
        self.deletes.append(url)
        return Resp({}, 204)

    def story(self, entity_id: str, block: dict[str, Any] | None = None) -> None:
        metadata = {"entity.story": block} if block is not None else {}
        self.entities[entity_id] = {"entityId": entity_id, "entityTypeId": "story",
                                    "metadata": metadata}  # fmt: skip

    def writes_to(self, entity_id: str) -> list[dict[str, Any]]:
        return [b for u, b in self.patches if f"/entities/{entity_id}/metadata" in u]


def _ctx(http: FakeService, asset_id: Any = None) -> NodeContext:
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id=_TENANT,
        node_id="materialize-entity-graph",
        instance_id="n_story_materialize",
        version="1.13.0",
        config={"mode": "actions", "itemPath": "actions", "assetId": asset_id},
        http=http,
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


@pytest.fixture(autouse=True)
def _service_url():
    os.environ["ENTITY_SERVICE_URL"] = "https://api.test"
    yield
    os.environ.pop("ENTITY_SERVICE_URL", None)


def _run(http: FakeService, *actions: dict[str, Any], asset_id: Any = None) -> dict[str, Any]:
    ctx = _ctx(http, asset_id)
    return handler.__wrapped__(ctx, NodeInput(data={"actions": list(actions)})).data


def _block(**overrides: Any) -> dict[str, Any]:
    block = {
        "name": "Northwind reinstates Daniel Okafor",
        "summaryStatus": "pending",
        "analysisStatus": "live",
        "startAt": "2026-11-23T18:02:42Z",
        "endAt": "2026-11-23T18:40:00Z",
        "partCount": 3,
        "sourceAssetId": "src-1",
        "lastAnalysedAt": "2026-11-23T18:45:00Z",
    }
    block.update(overrides)
    return block


def _update(**overrides: Any) -> dict[str, Any]:
    action = {
        "id": "s7",
        "kind": "update_entity_metadata",
        "storyKey": "S1",
        "entityRef": {"mintKey": _STORY_MINT},
        "metadata": _block(),
        "metadataNamespace": "entity.story",
        "storyMintKey": _STORY_MINT,
        "storyEntity": True,
    }
    action.update(overrides)
    return action


def _summarize(result: dict[str, Any] | None, **overrides: Any) -> dict[str, Any]:
    action = {
        "id": "s8",
        "kind": "summarize_story",
        "storyKey": "S1",
        "entityRef": {"mintKey": _STORY_MINT},
        "storyMintKey": _STORY_MINT,
        "metadataNamespace": "entity.story",
        "metadata": _block(),
        "storyEntity": True,
    }
    if result is not None:
        action["result"] = result
    action.update(overrides)
    return action


class TestGenericKinds:
    def test_upsert_entity_mints_the_story_with_its_block(self):
        http = FakeService()
        out = _run(
            http,
            {
                "id": "s1",
                "kind": "upsert_entity",
                "storyKey": "S1",
                "entity": {
                    "mintKey": _STORY_MINT,
                    "entityTypeId": "story",
                    "name": "Northwind reinstates Daniel Okafor",
                    "metadataNamespace": "entity.story",
                    "metadata": _block(),
                },
                "metadataNamespace": "entity.story",
                "storyEntity": True,
            },
        )
        assert out["applied"] == ["s1"] and out["failed"] == []
        assert out["results"]["s1"]["created"] is True
        (url, body) = next((u, b) for u, b in http.posts if u.endswith("/v1/entities"))
        assert body["entityTypeId"] == "story" and body["mintKey"] == _STORY_MINT

    def test_update_entity_metadata_writes_the_named_namespace(self):
        http = FakeService()
        http.story(_STORY, _block(partCount=2, lastAnalysedAt="2026-11-23T18:30:00Z"))
        out = _run(http, _update())
        assert out["applied"] == ["s7"]
        (body,) = http.writes_to(_STORY)
        assert body["namespace"] == "entity.story"
        assert body["value"]["partCount"] == 3

    @pytest.mark.parametrize("kind", ["update_entity_metadata", "summarize_story"])
    def test_a_generic_write_without_a_namespace_fails_and_writes_nothing(self, kind):
        http = FakeService()
        http.story(_STORY, _block(partCount=2))
        action = _update(kind=kind)
        action.pop("metadataNamespace")
        out = _run(http, action)
        assert out["applied"] == []
        (failure,) = out["failed"]
        assert failure["code"] == "MISSING_NAMESPACE" and failure["status"] == 400
        assert http.patches == []

    def test_an_upsert_entity_without_a_namespace_fails_before_minting(self):
        http = FakeService()
        out = _run(
            http,
            {
                "id": "s1",
                "kind": "upsert_entity",
                "entity": {
                    "mintKey": _STORY_MINT,
                    "entityTypeId": "story",
                    "name": "S",
                    "metadata": _block(),
                },  # fmt: skip
            },
        )
        assert out["failed"][0]["code"] == "MISSING_NAMESPACE"
        assert http.posts == []

    def test_the_interview_kinds_still_fall_back_to_the_default_namespace(self):
        http = FakeService()
        interview = _entity_id("live-interview:hour-1:3")
        http.entities[interview] = {"entityId": interview, "metadata": {}}
        out = _run(
            http,
            {
                "id": "a1",
                "kind": "close_interview",
                "entityRef": {"mintKey": "live-interview:hour-1:3"},
                "metadata": {"analysisStatus": "final"},
            },
        )
        assert out["applied"] == ["a1"]
        (body,) = http.writes_to(interview)
        assert body["namespace"] == "entity.interview"


class TestStaleBlock:
    def test_an_older_block_does_not_overwrite_a_newer_one(self):
        http = FakeService()
        http.story(_STORY, _block(partCount=5, lastAnalysedAt="2026-11-23T19:10:00Z"))
        out = _run(http, _update())
        assert out["applied"] == ["s7"]
        assert out["results"]["s7"]["skipped"] == "stale"
        assert http.writes_to(_STORY) == []

    def test_an_equal_timestamp_is_written(self):
        # The metadata and summary writes of one run carry the same lastAnalysedAt.
        http = FakeService()
        http.story(_STORY, _block(partCount=2))
        _run(http, _update())
        assert len(http.writes_to(_STORY)) == 1

    def test_a_stale_summary_is_not_written(self):
        http = FakeService()
        http.story(_STORY, _block(lastAnalysedAt="2026-11-23T20:00:00Z"))
        out = _run(http, _summarize({"status": "summarized", "summary": _SUMMARY}))
        assert out["results"]["s8"]["skipped"] == "stale"
        assert http.writes_to(_STORY) == []


class TestSummarizeStory:
    def test_a_summary_is_written_with_its_contribution(self):
        http = FakeService()
        http.story(_STORY, _block())
        out = _run(
            http,
            _summarize(
                {"status": "summarized", "summary": _SUMMARY, "contribution": _CONTRIBUTION}
            ),
        )
        assert out["applied"] == ["s8"] and out["failed"] == []
        (body,) = http.writes_to(_STORY)
        assert body["namespace"] == "entity.story"
        assert body["value"]["summary"] == _SUMMARY
        assert body["value"]["description"] == _SUMMARY
        assert body["value"]["summaryStatus"] == "summarized"
        assert "summaryReason" not in body["value"]
        assert body["value"]["partCount"] == 3
        assert body["contributions"] == [_CONTRIBUTION]

    def test_a_skipped_summary_records_why_and_keeps_the_previous_summary(self):
        http = FakeService()
        http.story(_STORY, _block())
        previous = "An earlier summary of the story that stays as it was written before."
        out = _run(
            http,
            _summarize(
                {"status": "skipped", "reason": "summary_rejected"},
                metadata=_block(summary=previous, description=previous),
            ),
        )
        assert out["applied"] == ["s8"]
        (body,) = http.writes_to(_STORY)
        assert body["value"]["summaryStatus"] == "skipped"
        assert body["value"]["summaryReason"] == "summary_rejected"
        assert body["value"]["summary"] == previous
        assert "contributions" not in body

    def test_an_unchanged_block_is_not_written_again(self):
        http = FakeService()
        http.story(_STORY, _block())
        result = {"status": "summarized", "summary": _SUMMARY}
        _run(http, _summarize(result))
        out = _run(http, _summarize(result))
        assert len(http.writes_to(_STORY)) == 1
        assert out["results"]["s8"]["story_updated"] is False


class TestLinks:
    def _proposal(self) -> dict[str, Any]:
        return {
            "id": "p-1a2b3c4d-5e6f7a8b",
            "kind": "set_links",
            "links": [
                {
                    "relationshipType": "possibly-same-story",
                    "from": {"mintKey": _STORY_MINT},
                    "to": {"mintKey": _OLDER_MINT},
                    "metadata": {"reason": "cross_source", "score": 0.93},
                }
            ],
            "skipIfEitherDirection": True,
        }

    def test_a_pair_linked_the_other_way_is_skipped(self):
        http = FakeService()
        http.relationships[_STORY] = [
            {"relationshipType": "possibly-same-story", "sourceId": _OLDER, "targetId": _STORY}
        ]
        out = _run(http, self._proposal())
        assert out["applied"] == ["p-1a2b3c4d-5e6f7a8b"]
        assert out["results"]["p-1a2b3c4d-5e6f7a8b"]["links_skipped"] == 1
        assert [u for u, _ in http.posts if "/relationships" in u] == []
        assert http.gets == [f"https://api.test/v1/entities/{_STORY}/relationships"]

    def test_another_type_between_the_pair_does_not_skip(self):
        http = FakeService()
        http.relationships[_STORY] = [
            {"relationshipType": "mentions", "sourceId": _STORY, "targetId": _OLDER}
        ]
        out = _run(http, self._proposal())
        assert out["results"]["p-1a2b3c4d-5e6f7a8b"]["links_skipped"] == 0
        assert (
            len([u for u, _ in http.posts if u.endswith(f"/entities/{_STORY}/relationships")]) == 1
        )

    def test_set_links_without_the_option_reads_nothing(self):
        http = FakeService()
        action = self._proposal()
        action.pop("skipIfEitherDirection")
        out = _run(http, action)
        assert out["results"][action["id"]] == {"links_created": 1, "links_existing": 0}
        assert http.gets == []

    def test_a_link_from_an_explicit_asset_needs_no_asset_id(self):
        http = FakeService()
        out = _run(
            http,
            {
                "id": "s3",
                "kind": "set_links",
                "links": [
                    {
                        "relationshipType": "contains-story",
                        "from": {"assetId": "hour-1"},
                        "to": {"mintKey": _STORY_MINT},
                        "metadata": {"startTime": "00:02:42.000"},
                    }
                ],
            },
            asset_id=None,
        )
        assert out["applied"] == ["s3"]
        assert http.posts[0][0] == "https://api.test/v1/entities/assets/hour-1/relationships"

    def test_delete_links_reads_the_source_list(self):
        http = FakeService()
        person = "entity-person-1"
        http.relationships[_STORY] = [
            {"relationshipId": "rel-1", "relationshipType": "has-key-entity",
             "sourceId": _STORY, "targetId": person, "metadata": {}}
        ]  # fmt: skip
        out = _run(
            http,
            {
                "id": "s9",
                "kind": "delete_links",
                "links": [
                    {
                        "relationshipType": "has-key-entity",
                        "from": {"mintKey": _STORY_MINT},
                        "to": {"entityId": person},
                        "metadata": {},
                    }
                ],
            },
        )
        assert out["applied"] == ["s9"]
        assert http.gets == [f"https://api.test/v1/entities/{_STORY}/relationships"]
        assert http.deletes == [f"https://api.test/v1/entities/{_STORY}/relationships/rel-1"]


class TestFailures:
    @pytest.mark.parametrize(
        ("status", "code"),
        [
            (409, "ENTITY_MERGED"),
            (409, "ENTITY_TRASHED"),
            (409, "ENTITY_PURGING"),
            (404, "NOT_FOUND"),
        ],  # fmt: skip
    )
    def test_a_failed_story_write_reports_the_service_code(self, status, code):
        http = FakeService()
        http.story(_STORY, _block(partCount=2))
        http.fail_patch = Resp({"error": {"code": code, "message": "gone"}}, status)
        out = _run(http, _update())
        assert out["applied"] == []
        (failure,) = out["failed"]
        assert failure["id"] == "s7" and failure["code"] == code and failure["status"] == status

    def test_a_missing_story_fails_not_found(self):
        http = FakeService()
        out = _run(http, _summarize({"status": "summarized", "summary": _SUMMARY}))
        assert out["failed"][0]["code"] == "NOT_FOUND"
