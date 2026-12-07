"""Companies named as people end as organisations, never as persons.

On the reference programme fixture the retype path was never exercised: Apple and Nvidia reached no slot.
This test injects them where a model might put them: "Apple" and "Nvidia" as
mentioned people of an interview, "Nvidia" as a participant voice, and "Apple" as an
on-screen speaker of a clip. It runs classify-entities-web, the collect node and
materialize-entity-graph at the versions the web-verified lower-third body pins, with the
body's configuration, against fake search, classifier and Entity Service.
"""

from __future__ import annotations

import pytest

from tests.templates import lower_third_chain as chain

_ASSET = "asset-retype"
_TABLE = {
    "Apple": ("organization", "Apple", "company"),
    "Nvidia": ("brand", "Nvidia", "brand"),
}


def _analysis() -> dict:
    return {
        "items": [
            {
                "kind": "interview",
                "start_time": "00:00:10.000",
                "end_time": "00:05:00.000",
                "subject": "Tech earnings",
                "boundary_reason": "Tech earnings",
                "participants": [
                    {"speaker_id": "SPEAKER_00", "name": "Nina Rossetti"},
                    {"speaker_id": "SPEAKER_05", "name": "Nvidia"},
                ],
                "mentioned_people": [{"name": "Apple"}, {"name": "Nvidia"}],
                "topics": [],
                "locations": [],
            },
            {
                "kind": "clip",
                "start_time": "00:05:00.000",
                "end_time": "00:05:30.000",
                "subject": "Product launch",
                "boundary_reason": "Product launch",
                "participants": [],
                "mentioned_people": [],
                "on_screen_speakers": [
                    {"speaker_id": "SPEAKER_09", "name": "Apple", "name_on_screen": "APPLE"}
                ],
                "topics": [],
                "locations": [],
            },
        ]
    }


@pytest.fixture
def run(monkeypatch):
    monkeypatch.setenv("ENTITY_SERVICE_URL", chain.ENTITY_BASE)
    pipeline = chain.body()
    service = chain.EntityService()
    classified = chain.run_classify(pipeline, _analysis(), http=service, table=_TABLE)
    chain.run_collect(pipeline, classified, asset_id=_ASSET, service=service)
    for item in classified["items"]:
        chain.run_materialize(pipeline, item, service, asset_id=_ASSET)
    return classified, service


def test_mentions_and_the_on_screen_entry_move_to_organisations(run) -> None:
    classified, _ = run
    interview, clip = classified["items"]
    assert interview["mentioned_people"] == []
    assert clip["on_screen_speakers"] == []
    moved = {
        (e["name"], e["moved_from"], e["web_org_type"])
        for item in classified["items"]
        for e in item["mentioned_organizations"]
    }
    assert moved == {
        ("Apple", "mentioned_people", "company"),
        ("Nvidia", "mentioned_people", "brand"),
        ("Apple", "on_screen_speakers", "company"),
    }
    assert classified["web_classification"]["retyped"] == 3


def test_the_company_voice_loses_its_name(run) -> None:
    classified, _ = run
    voice = classified["items"][0]["participants"][1]
    assert (voice["name"], voice["name_before_web"], voice["web_outcome"]) == (
        None,
        "Nvidia",
        "slot_not_allowed",
    )
    assert classified["web_classification"]["participants_unnamed"] == 1


def test_two_organisations_and_no_company_person(run) -> None:
    _, service = run
    orgs = {e["name"]: e for e in service.created if e["entityTypeId"] == "organization"}
    assert set(orgs) >= {"Apple", "Nvidia"}
    assert orgs["Apple"]["metadata"]["orgType"] == "company"
    assert orgs["Nvidia"]["metadata"]["orgType"] == "brand"
    people = [e for e in service.created if e["entityTypeId"] == "person"]
    assert {p["name"] for p in people} == {"Nina Rossetti"}
    for entity in service.created:
        voice = (entity.get("externalIds") or {}).get("medialake:voice")
        assert voice != f"{_ASSET}:SPEAKER_05", entity["name"]
    for name in ("Apple", "Nvidia"):
        edges = [e for e in service.asset_edges if e["targetEntityId"] == orgs[name]["entityId"]]
        assert "mentions" in {e["relationshipType"] for e in edges}, name


def test_the_interview_features_both_organisations(run) -> None:
    """A mentioned organisation is under the interview's Organizations
    (features-organization, role mentioned), and the interview mentions edge is gone."""
    _, service = run
    [interview] = [e for e in service.created if e["entityTypeId"] == "interview"]
    orgs = {
        e["entityId"]: e["name"] for e in service.created if e["entityTypeId"] == "organization"
    }
    from_interview = [
        e
        for e in service.entity_edges
        if e["sourceEntityId"] == interview["entityId"] and e["targetEntityId"] in orgs
    ]
    featured = {
        orgs[e["targetEntityId"]]
        for e in from_interview
        if e["relationshipType"] == "features-organization"
        and (e.get("metadata") or {}).get("role") == "mentioned"
    }
    assert featured == {"Apple", "Nvidia"}
    assert not [e for e in from_interview if e["relationshipType"] == "mentions"]
    # materialize reads interview items only: the clip makes no interview entity.
    assert len([e for e in service.created if e["entityTypeId"] == "interview"]) == 1
