"""collect-entities 1.5.0: ``requireSameName``.

On a test deployment the VoD pipeline's ``names`` document remembered a guest's name and voice
handle on the anchor's entity (an earlier run had given the anchor the guest's card), and
every later run followed that entry, so the guest and the anchor were one person. With
the setting on, an entry or an in-run name match whose entity is another person is
refused and the candidate is resolved on its own. Off, the resolution is 1.4.0's.
"""

from __future__ import annotations

import logging
from typing import Any

import handler as h
import pytest
from medialake_node_core.state import NO_CHANGE, StateDocument
from node_middleware import NodeContext, NodeInput

ASSET = "asset-1"


class Resp:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeHttp:
    """Entity search answered from ``search``; batch creates mint ``ent-<n>``."""

    def __init__(self, search: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.search = search or {}
        self.creates: list[dict[str, Any]] = []

    def get(self, url: str, params: dict[str, Any] | None = None) -> Resp:
        if "/v1/entities/asset/" in url:
            return Resp({"data": {"groups": [], "pagination": {}}})
        if url.endswith("/relationships"):
            return Resp({"data": {"items": []}})
        return Resp({"data": {"items": self.search.get((params or {}).get("q", ""), [])}})

    def post(self, url: str, json: dict[str, Any] | None = None) -> Resp:  # noqa: A002
        body = json or {}
        results = []
        for op in body["operations"]:
            result: dict[str, Any] = {"relationshipId": f"rel-{len(results)}"}
            if op["type"] == "create":
                self.creates.append(op["payload"])
                result = {"entityId": f"ent-{len(self.creates)}", "existed": False}
            results.append(
                {"ref": op["ref"], "type": op["type"], "status": "applied", "result": result}
            )
        return Resp({"data": {"batchId": body["batchId"], "results": results}})


class FakeScope:
    def __init__(self, entries: dict[str, Any]) -> None:
        self.value: dict[str, Any] = {"schema": "entity-names/1", "entries": entries}

    def get(self, name: str) -> StateDocument:
        return StateDocument(name=name, value=self.value, revision=1)

    def update(self, name: str, fn: Any, max_attempts: int = 5) -> Any:
        result = fn(self.value)
        if result is not NO_CHANGE:
            self.value = result
        return None


class FakeState:
    enabled = True

    def __init__(self, scope: FakeScope) -> None:
        self.scope = scope

    def pipeline(self, group: str | None = None) -> FakeScope:
        return self.scope


@pytest.fixture(autouse=True)
def _service_url(monkeypatch):
    monkeypatch.setenv("ENTITY_SERVICE_URL", "https://api.test")


_SPEC = {
    "key": "persona",
    "entityTypeId": "person",
    "itemsPath": "participants",
    "namePath": "name",
    "aliasPaths": ["name_as_spoken"],
    "externalIdKey": "medialake:voice",
    "externalIdTemplate": "{assetId}:{speaker_id}",
}

ANCHOR = {"entity_id": "p-anchor", "entity_type_id": "person", "name": "Scarlett Foo"}


def _run(http: FakeHttp, scope: FakeScope, participants: list[dict[str, Any]], **config: Any):
    ctx = NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="collect-entities",
        instance_id="inst-1",
        version="1.5.0",
        config={"collect": [dict(_SPEC)], "listPath": "segments", "assetId": ASSET, **config},
        http=http,
        logger=logging.getLogger("test-collect-same-name"),
        state=FakeState(scope),
    )
    data = {"segments": [{"participants": participants}]}
    return h.handler.__wrapped__(ctx, NodeInput(data=data)).data


def _stale_scope() -> FakeScope:
    # What the earlier run left: the guest's handle and name on the anchor's entity.
    return FakeScope(
        {
            f"person|{ASSET}:SPEAKER_00": dict(ANCHOR),
            f"person|{ASSET}:SPEAKER_06": dict(ANCHOR),
            "person|mandeep singh": dict(ANCHOR),
        }
    )


GUEST = {"entityId": "p-guest", "entityTypeId": "person", "name": "Mandeep Singh", "aliases": []}
PEOPLE = [
    {"name": "Scarlett Foo", "speaker_id": "SPEAKER_00"},
    {"name": "Mandeep Singh", "speaker_id": "SPEAKER_06"},
]


def test_a_stale_entry_naming_another_person_is_refused() -> None:
    scope = _stale_scope()
    out = _run(FakeHttp({"Mandeep Singh": [GUEST]}), scope, PEOPLE, requireSameName=True)

    persona = out["lookup"]["persona"]
    assert persona[f"{ASSET}:SPEAKER_00"]["entity_id"] == "p-anchor"
    assert persona[f"{ASSET}:SPEAKER_06"]["entity_id"] == "p-guest"
    assert persona["mandeep singh"]["entity_id"] == "p-guest"
    assert out["names_state_rejected"] == 2
    # The run's own resolution replaces the stale entries.
    entries = scope.value["entries"]
    assert entries[f"person|{ASSET}:SPEAKER_06"]["entity_id"] == "p-guest"
    assert entries["person|mandeep singh"]["entity_id"] == "p-guest"


def test_another_handles_name_match_on_someone_else_is_not_reused() -> None:
    # The service holds SPEAKER_00's handle on the presenter, Francine Lacqua, while this
    # run names that voice "John Taylor"; the guest SPEAKER_02 also says "John Taylor"
    # and must not land on the presenter by that name.
    presenter = {
        "entityId": "p-francine",
        "entityTypeId": "person",
        "name": "Francine Lacqua",
        "aliases": [],
        "externalIds": {"medialake:voice": f"{ASSET}:SPEAKER_00"},
    }
    scope = FakeScope({})
    people = [
        {"name": "John Taylor", "speaker_id": "SPEAKER_00"},
        {"name": "John Taylor", "speaker_id": "SPEAKER_02"},
    ]
    http = FakeHttp({f"{ASSET}:SPEAKER_00": [presenter]})
    out = _run(http, scope, people, requireSameName=True)

    persona = out["lookup"]["persona"]
    assert persona[f"{ASSET}:SPEAKER_00"]["entity_id"] == "p-francine"
    assert persona[f"{ASSET}:SPEAKER_02"]["entity_id"] != "p-francine"
    assert out["names_state_rejected"] == 1
    # The presenter's entity is remembered under the handle, never under the name.
    entries = scope.value["entries"]
    assert entries[f"person|{ASSET}:SPEAKER_00"]["entity_id"] == "p-francine"
    assert entries["person|john taylor"]["entity_id"] != "p-francine"


def test_a_spelling_the_card_promoted_still_agrees() -> None:
    scope = FakeScope(
        {
            f"person|{ASSET}:SPEAKER_01": {
                "entity_id": "p-joe",
                "entity_type_id": "person",
                "name": "Joe Matthew",
            }
        }
    )
    people = [{"name": "Joe Mathieu", "name_as_spoken": "Joe Matthew", "speaker_id": "SPEAKER_01"}]
    out = _run(FakeHttp(), scope, people, requireSameName=True)

    assert out["lookup"]["persona"][f"{ASSET}:SPEAKER_01"]["entity_id"] == "p-joe"
    assert out["names_state_rejected"] == 0


def test_one_voice_split_across_two_handles_is_still_one_person() -> None:
    people = [
        {"name": "Jamie Dimon", "speaker_id": "SPEAKER_00"},
        {"name": "Jamie Dimon", "speaker_id": "SPEAKER_01"},
    ]
    http = FakeHttp()
    out = _run(http, FakeScope({}), people, requireSameName=True)

    persona = out["lookup"]["persona"]
    assert (
        persona[f"{ASSET}:SPEAKER_00"]["entity_id"] == persona[f"{ASSET}:SPEAKER_01"]["entity_id"]
    )
    assert len(http.creates) == 1


def test_off_follows_the_stale_entry() -> None:
    out = _run(FakeHttp({"Mandeep Singh": [GUEST]}), _stale_scope(), PEOPLE)

    assert out["lookup"]["persona"][f"{ASSET}:SPEAKER_06"]["entity_id"] == "p-anchor"
    assert out["names_state_rejected"] == 0
