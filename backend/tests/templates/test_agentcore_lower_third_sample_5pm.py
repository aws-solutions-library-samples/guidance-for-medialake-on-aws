"""Sample_5pm_ep02 through the web-verified lower-third, offline.

The web-verified lower-third is news-interview-lower-third-routed-pipeline (it began as the
lower-third branch's agentcore pipeline).

The RV run's normalize-partition items, cues and name-card frames
(``merge-onscreen-names/1.0.0/tests/fixtures/closing_thanks_cases.json``, case ``sample-1.5.0``) run
through merge-onscreen-names, classify-entities-web (fake web search and a classifier that
answers not_found, so every name stays as merged), the collect node and
materialize-entity-graph on every item, each as the shipped body configures it, against a
fake Entity Service.
"""

from __future__ import annotations

import json

import pytest

from tests.templates import lower_third_chain as chain

_FIXTURE = (
    chain.REPO
    / "extensions/nodes/merge-onscreen-names/1.0.0/tests/fixtures/closing_thanks_cases.json"
)
_ASSET = "0000000000a2_0000000000a2"


def _case(name: str) -> dict:
    [case] = [c for c in json.loads(_FIXTURE.read_text())["cases"] if c["name"] == name]
    return case


def _run():
    case = _case("sample-1.5.0")
    pipeline = chain.body()
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("ENTITY_SERVICE_URL", chain.ENTITY_BASE)
        merged = chain.run_merge(
            pipeline, {"items": case["items"]}, case["frames"], json.dumps(case["cues"])
        )
        service = chain.EntityService()
        classified = chain.run_classify(pipeline, merged, http=service)
        chain.run_collect(pipeline, classified, asset_id=_ASSET, service=service)
        collect_edges = list(service.asset_edges)
        chain.run_materialize_all(pipeline, classified, service, asset_id=_ASSET)
    return merged, service, collect_edges


@pytest.fixture(scope="module")
def shipped_run():
    return _run()


def _people(service: chain.EntityService) -> dict[str, list[str]]:
    return {
        e["name"]: list(e.get("aliases") or [])
        for e in service.created
        if e["entityTypeId"] == "person"
    }


def _organizations(service: chain.EntityService) -> dict[str, list[str]]:
    return {
        e["name"]: list(e.get("aliases") or [])
        for e in service.created
        if e["entityTypeId"] == "organization"
    }


def _edges_to(service: chain.EntityService, name: str) -> list[dict]:
    [entity] = service.named(name)
    return [e for e in service.asset_edges if e["targetEntityId"] == entity["entityId"]]


def test_orla_university_keeps_its_spoken_alias(shipped_run):
    """1a: the panellist is a participant of the panel only, whose record carries the alias."""
    _, service, _ = shipped_run
    assert "Orlia University" in _organizations(service)["Orla University"]


def test_the_handle_fills_are_no_participants(shipped_run):
    merged, _, _ = shipped_run
    assert [(r["item"], r["speaker_id"]) for r in merged["backchannel_participants"]] == [
        (4, "SPEAKER_12"),
        (7, "SPEAKER_06"),
    ]


def test_no_party_line_becomes_an_organisation(shipped_run):
    """1b: "(R) OREGON" stays Brand's party."""
    merged, service, _ = shipped_run
    assert "(R) Oregon" not in _organizations(service)
    [guest] = [p for p in merged["items"][4]["participants"] if p["speaker_id"] == "SPEAKER_06"]
    assert guest["party"] == "(R) Oregon"


def test_lora_ashby_is_one_person_with_the_spoken_alias(shipped_run):
    """1c: the opening's "Loura Bexley" is the card's Lora Bexley."""
    _, service, _ = shipped_run
    people = _people(service)
    assert "Loura Bexley" not in people
    assert "Loura Bexley" in people["Lora Bexley"]
    kinds = sorted(
        (e["relationshipType"], e["metadata"].get("itemKind") or "")
        for e in _edges_to(service, "Lora Bexley")
    )
    assert kinds == [("has-participant", ""), ("mentions", "programme_frame")]


def test_ty_sutton_and_glenn_yorkin_each_have_their_card_time(shipped_run):
    """1e: diarization put both on SPEAKER_10 in the night-one clip."""
    _, service, _ = shipped_run
    for name, at in (("Ty Sutton", 1387.021), ("Glenn Yorkin", 1412.225)):
        [edge] = _edges_to(service, name)
        meta = edge["metadata"]
        assert (edge["relationshipType"], meta["itemKind"]) == ("mentions", "clip"), name
        assert meta["firstMentionAt"] == at, name


def test_the_closing_thanks_close_the_floor_report(shipped_run):
    """1d: the thanks at 03:16.7, 4.41 s after the report, now close it."""
    merged, _, _ = shipped_run
    assert merged["refined"] == [
        {"rule": "closing_thanks", "from": "00:03:12.341", "to": "00:03:25.431"}
    ]


def test_every_organisation_and_topic_lists_the_asset(shipped_run):
    """One untimed asset edge per affiliation organisation and topic."""
    _, service, collect_edges = shipped_run
    assert sorted(
        (service.by_id(e["targetEntityId"])["name"], e["metadata"]["via"]) for e in collect_edges
    ) == [
        ("Ashcourt Capital", "affiliation"),
        ("Economy, business and finance", "topic"),
        ("National Unity Committee", "affiliation"),
        ("Northwind", "affiliation"),
        ("Northwind Weekly", "affiliation"),
        ("Orla University", "affiliation"),
        ("Politics", "topic"),
    ]
    assert all(
        e["relationshipType"] == "mentions" and e["metadata"]["evidenceModality"] == "text"
        for e in collect_edges
    )
    linked = {e["targetEntityId"] for e in service.asset_edges}
    for entity in service.created:
        if entity["entityTypeId"] in ("organization", "topic"):
            assert entity["entityId"] in linked, entity["name"]
    [northwind] = [e for e in _edges_to(service, "Northwind") if e in collect_edges]
    assert "startTime" not in northwind["metadata"]


def test_the_rest_of_the_programme_is_a_lane(shipped_run):
    merged, _, _ = shipped_run
    rows = merged["programme_segment_items"]
    assert [r["payload"]["label"] for r in rows] == [
        "Opening and preview of NUC night two",
        "Night one convention soundbites",
    ]
    assert "Ty Sutton" in rows[1]["payload"]["people"]
    assert merged["segment_item_count"] == 8
