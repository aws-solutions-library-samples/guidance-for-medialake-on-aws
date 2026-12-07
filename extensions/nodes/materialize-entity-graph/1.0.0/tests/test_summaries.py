"""materialize-entity-graph 1.7.0: ``summarize_interview``.

What is pinned:

* a summarized result writes the interview's ``entity.interview`` block with the
  description and ``summaryStatus: summarized``, crediting the summary's model call in
  ``contributions``; an unchanged block writes nothing; a skipped result writes the
  metadata as it stands (it records why) and touches no person;
* a person's description is written when it is empty or was written by a pipeline (the
  production version's provenance, or the mint's when there is no version), never over
  a user's edit, and the person's whole own-type value is kept;
* a person that cannot be read is reported and the action still applies; a 5xx retries.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest
from handler import handler
from node_middleware import NodeContext, NodeInput, NodeTransientError

_TENANT = "t-1"
_MINT = "live-interview:hour-1:3"
_CONTRIBUTION = {
    "role": "generation",
    "promptId": "prompt-summary",
    "promptAlias": "latest",
    "modelId": "model-sonnet",
}


def _entity_id(mint_key: str) -> str:
    return f"entity-{uuid.uuid5(uuid.NAMESPACE_URL, f'{_TENANT}:{mint_key}')}"


_INTERVIEW = _entity_id(_MINT)


class Resp:
    def __init__(self, payload: dict[str, Any] | None = None, status_code: int = 200) -> None:
        self._payload = payload or {}
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeService:
    """Entities by id, their namespace versions, and the metadata envelopes written."""

    def __init__(self) -> None:
        self.entities: dict[str, dict[str, Any]] = {
            _INTERVIEW: {"entityId": _INTERVIEW, "entityTypeId": "interview", "metadata": {}}
        }
        self.versions: dict[str, dict[str, Any]] = {}
        self.patches: list[tuple[str, dict[str, Any]]] = []
        self.gets: list[str] = []
        self.fail: dict[str, Resp] = {}

    def get(self, url: str, params: dict[str, Any] | None = None) -> Resp:
        self.gets.append(url)
        for fragment, resp in self.fail.items():
            if fragment in url:
                return resp
        if url.endswith("/versions"):
            entity_id = url.split("/entities/", 1)[1].split("/", 1)[0]
            if entity_id not in self.versions:
                return Resp({"error": {"code": "NOT_FOUND"}}, 404)
            return Resp({"data": self.versions[entity_id]})
        entity_id = url.rsplit("/", 1)[-1]
        if entity_id in self.entities:
            return Resp({"data": self.entities[entity_id]})
        return Resp({"error": {"code": "NOT_FOUND"}}, 404)

    def post(self, url: str, json: dict[str, Any] | None = None) -> Resp:  # noqa: A002
        return Resp({"data": {}}, 201)

    def patch(self, url: str, json: dict[str, Any] | None = None) -> Resp:  # noqa: A002
        body = json or {}
        self.patches.append((url, body))
        for fragment, resp in self.fail.items():
            if fragment in url:
                return resp
        entity_id = url.split("/entities/", 1)[1].split("/", 1)[0]
        row = self.entities.setdefault(entity_id, {"entityId": entity_id, "metadata": {}})
        row.setdefault("metadata", {})[body["namespace"]] = body["value"]
        return Resp({"data": {}}, 200)

    def delete(self, url: str) -> Resp:
        return Resp({}, 204)

    def person(self, person_id: str, *, block: dict | None = None, origin: str = "pipeline",
               flat: dict | None = None) -> None:  # fmt: skip
        metadata: dict[str, Any] = dict(flat or {})
        if block is not None:
            metadata["entity.person"] = block
        self.entities[person_id] = {
            "entityId": person_id,
            "entityTypeId": "person",
            "metadata": metadata,
            "provenance": {"origin": origin},
        }

    def writes_to(self, entity_id: str) -> list[dict[str, Any]]:
        return [b for u, b in self.patches if f"/entities/{entity_id}/metadata" in u]


def _ctx(http: FakeService) -> NodeContext:
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id=_TENANT,
        node_id="materialize-entity-graph",
        instance_id="inst-1",
        version="1.7.0",
        config={"mode": "actions", "itemPath": "actions", "assetId": "hour-1"},
        http=http,
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


@pytest.fixture(autouse=True)
def _service_url():
    os.environ["ENTITY_SERVICE_URL"] = "https://api.test"
    yield
    os.environ.pop("ENTITY_SERVICE_URL", None)


_DESCRIPTION = (
    "Economist Bob Guest of Example Bank told Ann Host that rates would stay high into the "
    "spring. He argued that the budget's spending plans left the central bank no room to cut."
)
_BOB = "We heard from Bob Guest, an economist at Example Bank, on why rates stay high."


def _action(**result: Any) -> dict[str, Any]:
    body = {
        "status": "summarized",
        "reason": None,
        "description": _DESCRIPTION,
        "persons": [{"personId": "p-bob", "name": "Bob Guest", "summary": _BOB}],
        "contribution": _CONTRIBUTION,
        "attempts": 1,
    }
    body.update(result)
    return {
        "id": "a4",
        "kind": "summarize_interview",
        "seq": 3,
        "entityRef": {"mintKey": _MINT},
        "metadata": {
            "analysisStatus": "final",
            "startTime": "00:16:20.000",
            "description": "The presenter turns to the guest",
            "summaryStatus": "pending",
        },
        "result": body,
    }


def _run(http: FakeService, *actions: dict[str, Any]) -> dict[str, Any]:
    return handler.__wrapped__(_ctx(http), NodeInput(data={"actions": list(actions)})).data


class TestInterviewBlock:
    def test_a_summary_is_written_to_the_interview_block_with_its_contribution(self):
        http = FakeService()
        http.person("p-bob")
        out = _run(http, _action())

        assert out["applied"] == ["a4"] and out["failed"] == []
        (body,) = http.writes_to(_INTERVIEW)
        assert body["namespace"] == "entity.interview"
        assert body["value"]["description"] == _DESCRIPTION
        assert body["value"]["summaryStatus"] == "summarized"
        assert body["value"]["analysisStatus"] == "final"
        assert body["contributions"] == [_CONTRIBUTION]
        assert out["results"]["a4"]["interview_updated"] is True

    def test_an_unchanged_block_is_not_written_again(self):
        http = FakeService()
        http.person("p-bob")
        _run(http, _action())
        before = len(http.writes_to(_INTERVIEW))
        out = _run(http, _action())

        assert len(http.writes_to(_INTERVIEW)) == before
        assert out["results"]["a4"]["interview_updated"] is False
        assert out["results"]["a4"]["persons"]["unchanged"] == ["p-bob"]

    def test_a_close_carrying_the_summary_credits_it_on_the_one_version(self):
        # The summarize node writes the summary into the same-seq close, so the close's
        # write is the version that holds it and the summarize action finds nothing new.
        http = FakeService()
        http.person("p-bob")
        summarize = _action()
        metadata = {
            **summarize["metadata"],
            "description": _DESCRIPTION,
            "summaryStatus": "summarized",
        }
        summarize["metadata"] = dict(metadata)
        close = {
            "id": "a1",
            "kind": "close_interview",
            "seq": 3,
            "entityRef": {"mintKey": _MINT},
            "metadata": dict(metadata),
            "contributions": [_CONTRIBUTION],
        }
        out = _run(http, close, summarize)

        assert out["failed"] == []
        (body,) = http.writes_to(_INTERVIEW)
        assert body["value"]["description"] == _DESCRIPTION
        assert body["contributions"] == [_CONTRIBUTION]
        assert out["results"]["a4"]["interview_updated"] is False

    def test_a_skipped_summary_records_why_and_touches_no_person(self):
        http = FakeService()
        http.person("p-bob")
        action = _action(status="skipped", reason="summary_rejected", description=None)
        action["metadata"] = {
            **action["metadata"],
            "summaryStatus": "skipped",
            "summaryReason": "summary_rejected",
        }
        out = _run(http, action)

        (body,) = http.writes_to(_INTERVIEW)
        assert body["value"]["description"] == "The presenter turns to the guest"
        assert body["value"]["summaryReason"] == "summary_rejected"
        assert "contributions" not in body
        assert http.writes_to("p-bob") == []
        assert out["results"]["a4"]["persons"]["written"] == []

    def test_a_missing_interview_fails_the_action(self):
        http = FakeService()
        http.entities.clear()
        out = _run(http, _action())
        assert out["failed"][0]["id"] == "a4" and out["failed"][0]["status"] == 404


class TestPersonDescription:
    def test_an_empty_description_is_written_keeping_the_rest_of_the_value(self):
        http = FakeService()
        http.person("p-bob", block={"role": "economist"}, origin="user")
        out = _run(http, _action())

        (body,) = http.writes_to("p-bob")
        assert body["namespace"] == "entity.person"
        assert body["value"] == {"role": "economist", "description": _BOB}
        assert body["contributions"] == [_CONTRIBUTION]
        assert out["results"]["a4"]["persons"]["written"] == ["p-bob"]

    def test_a_pipeline_written_description_is_replaced_by_the_newer_summary(self):
        http = FakeService()
        http.person("p-bob", block={"description": "An older summary."}, origin="user")
        http.versions["p-bob"] = {
            "aliases": {"production": 2},
            "versions": [
                {"version": 1, "origin": "migration"},
                {"version": 2, "origin": "write", "provenance": {"origin": "pipeline"}},
            ],
        }
        out = _run(http, _action())

        (body,) = http.writes_to("p-bob")
        assert body["value"]["description"] == _BOB
        assert out["results"]["a4"]["persons"]["written"] == ["p-bob"]

    def test_a_users_edit_is_never_overwritten(self):
        http = FakeService()
        http.person("p-bob", block={"description": "Written by an editor."})
        http.versions["p-bob"] = {
            "aliases": {"production": 1},
            "versions": [{"version": 1, "origin": "write", "created_by": "user-1"}],
        }
        out = _run(http, _action())

        assert http.writes_to("p-bob") == []
        assert out["results"]["a4"]["persons"]["human_edit"] == ["p-bob"]
        assert out["applied"] == ["a4"]

    def test_an_agents_edit_is_never_overwritten(self):
        http = FakeService()
        http.person("p-bob", block={"description": "Written by an agent."})
        http.versions["p-bob"] = {
            "aliases": {"production": 1},
            "versions": [{"version": 1, "provenance": {"origin": "agent"}}],
        }
        out = _run(http, _action())
        assert out["results"]["a4"]["persons"]["human_edit"] == ["p-bob"]

    def test_with_no_versions_the_mints_provenance_decides(self):
        http = FakeService()
        http.person("p-bob", flat={"description": "Minted by a pipeline."}, origin="pipeline")
        out = _run(http, _action())
        assert out["results"]["a4"]["persons"]["written"] == ["p-bob"]
        assert http.writes_to("p-bob")[0]["value"] == {"description": _BOB}

        http = FakeService()
        http.person("p-bob", flat={"description": "Created by hand."}, origin="user")
        out = _run(http, _action())
        assert out["results"]["a4"]["persons"]["human_edit"] == ["p-bob"]
        assert http.writes_to("p-bob") == []

    def test_a_long_sentence_is_capped(self):
        http = FakeService()
        http.person("p-bob")
        long = "Bob Guest said " + "very " * 200 + "much."
        _run(http, _action(persons=[{"personId": "p-bob", "summary": long}]))
        assert len(http.writes_to("p-bob")[0]["value"]["description"]) == 600

    def test_a_person_that_cannot_be_read_is_reported_and_the_action_applies(self):
        http = FakeService()
        out = _run(http, _action())  # p-bob does not exist: 404

        assert out["applied"] == ["a4"]
        (failure,) = out["results"]["a4"]["persons"]["failed"]
        assert failure["personId"] == "p-bob" and failure["status"] == 404
        assert http.writes_to(_INTERVIEW)

    def test_a_server_error_retries_the_step(self):
        http = FakeService()
        http.person("p-bob")
        http.fail["/entities/p-bob"] = Resp({}, 503)
        with pytest.raises(NodeTransientError):
            _run(http, _action())


class _Renaming(FakeService):
    """1.16.0: a PATCH of the entity itself (name, aliases) as well as its metadata."""

    def patch(self, url: str, json: dict[str, Any] | None = None) -> Resp:  # noqa: A002
        body = json or {}
        if "namespace" in body:
            return super().patch(url, json)
        self.patches.append((url, body))
        entity_id = url.rsplit("/", 1)[-1]
        self.entities[entity_id].update(body)
        return Resp({"data": {}}, 200)


class TestTitle:
    def _http(self, name: str) -> _Renaming:
        http = _Renaming()
        http.person("p-bob")
        http.entities[_INTERVIEW]["name"] = name
        return http

    def _titled(self, title: str = "Bob Guest on rates, the budget and the central bank"):
        action = _action(title=title)
        action["request"] = {"subject": "Rates stay high", "boundaryReason": "A turn to rates"}
        return action

    def test_a_titled_summary_renames_the_interview_the_pipeline_named(self):
        http = self._http("Rates stay high")
        out = _run(http, self._titled())
        assert out["results"]["a4"]["renamed"] == "renamed"
        row = http.entities[_INTERVIEW]
        assert row["name"] == "Bob Guest on rates, the budget and the central bank"
        assert row["aliases"] == ["Rates stay high"]

    def test_a_name_someone_edited_stays(self):
        http = self._http("Bob Guest (edited by the desk)")
        out = _run(http, self._titled())
        assert out["results"]["a4"]["renamed"] == "human_edit"
        assert http.entities[_INTERVIEW]["name"] == "Bob Guest (edited by the desk)"

    def test_an_untitled_or_skipped_summary_renames_nothing(self):
        http = self._http("Rates stay high")
        assert _run(http, _action())["results"]["a4"]["renamed"] is None
        skipped = self._titled()
        skipped["result"]["status"] = "skipped"
        assert _run(http, skipped)["results"]["a4"]["renamed"] is None
        assert http.entities[_INTERVIEW]["name"] == "Rates stay high"

    def test_a_replay_is_unchanged(self):
        http = self._http("Rates stay high")
        _run(http, self._titled())
        assert _run(http, self._titled())["results"]["a4"]["renamed"] == "unchanged"
