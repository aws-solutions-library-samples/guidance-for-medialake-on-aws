"""The reference programme fixture (SampleShowEp07) on the web-verified lower-third:
organisation edges and mentions.

A recorded run's ``n_merge_onscreen`` output (``sample_show_ep07_run_1_3_0.json``,
partition data only) runs through classify-entities-web, the collect node and
materialize-entity-graph at the versions the shipped body pins, with its configuration,
against the fake web search, classifier and Entity Service of ``lower_third_chain``. The
classifier answers as the shipped Entity Web Classification prompt does (text).

Its verdicts come from the recorded classifier answers of that run
(``classify-entities-web/1.0.0/tests/fixtures/sample_show_classifier_answers.json``): the complete
answers, and replay R3 for the Valdermoor and Netflix batch. The run's placeholder answers have
no verdict to reuse, so Apple, Microsoft, Amazon, Nvidia and Broadcom get SYNTHETIC verdicts
(``_SYNTHETIC``): they prove the orgType mapping, not the model; the live re-run proves that.
Every other name is not_found, so it keeps its name. Search results are the harness's
example.com stand-ins, so no web text exists here.

Item numbers are 0-based indexes into the run's 30 items.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import pytest

from tests.templates import lower_third_chain as chain

_ASSET = "asset-sample_show"
_RUN = json.loads((chain.FIXTURES / "sample_show_ep07_run_1_3_0.json").read_text())
_ANSWERS = json.loads(
    (
        chain.REPO
        / "extensions/nodes/classify-entities-web/1.0.0/tests/fixtures/sample_show_classifier_answers.json"
    ).read_text()
)

#: Labelled synthetic: these five companies' real calls returned placeholders (Nvidia was
#: not classified at all under that run's candidate cap of 12), so no real verdict exists for
#: them.
_SYNTHETIC = {
    name: ("organization", name, "company")
    for name in ("Apple", "Microsoft", "Amazon", "Nvidia", "Broadcom")
}
_BRANDS = ("Netflix", "Apple", "Microsoft", "Amazon", "Nvidia", "Broadcom")

#: The spacing variant, known and not fixed in this round.
_KNOWN_VARIANTS = {"northwindnrg"}


def _real_table() -> dict[str, tuple[str, str, str]]:
    """Name -> (verdict, canonical, org_type) from every real non-placeholder answer."""
    table: dict[str, tuple[str, str, str]] = {}
    for call in _ANSWERS["calls"]:
        by_id = {c["id"]: c["name"] for c in call["candidates"]}
        for v in call["verdicts"]:
            if v["id"] in by_id and v["confidence"] > 0 and v["source_urls"]:
                table[by_id[v["id"]]] = (v["verdict"], v["canonical_name"], v["org_type"])
    call_2 = next(c for c in _ANSWERS["calls"] if c["call"] == 2)
    by_id = {c["id"]: c["name"] for c in call_2["candidates"]}
    for v in _ANSWERS["replays_of_call_2"]["r3"]["verdicts"]:
        table[by_id[v["id"]]] = (v["verdict"], v["canonical_name"], v["org_type"])
    return {**table, **_SYNTHETIC}


def _chain(items: list[dict[str, Any]]):
    pipeline = chain.body()
    service = chain.EntityService()
    classified = chain.run_classify(
        pipeline, {"items": items}, http=service, table=_real_table(), text=True
    )
    chain.run_collect(pipeline, classified, asset_id=_ASSET, service=service)
    materialized = [
        chain.run_materialize(pipeline, item, service, asset_id=_ASSET)
        for item in classified["items"]
    ]
    return classified, service, materialized


@pytest.fixture(scope="module")
def run():
    mp = pytest.MonkeyPatch()
    mp.setenv("ENTITY_SERVICE_URL", chain.ENTITY_BASE)
    try:
        yield _chain(json.loads(json.dumps(_RUN["items"])))
    finally:
        mp.undo()


def _interview(materialized, index: int) -> str:
    out = materialized[index]
    assert not out.get("skipped"), index
    return out["entity_id"]


def _edges_from(service, source_id: str, rel: str) -> list[dict[str, Any]]:
    return [
        e
        for e in service.entity_edges
        if e["sourceEntityId"] == source_id and e["relationshipType"] == rel
    ]


def _lookup(service, key: str, name: str) -> str:
    return service.output["lookup"][key][name.casefold()]["entity_id"]


# ---------------------------------------------------------------------------
# The fixture
# ---------------------------------------------------------------------------


def test_the_fixture_is_the_1_3_0_merge_output():
    items = _RUN["items"]
    assert len(items) == 30
    assert _RUN["source"]["node"] == "merge-onscreen-names 1.5.0"
    assert items[8]["subject"] == "Netflix second-quarter results"
    assert (items[8]["start_time"], items[8]["end_time"]) == ("00:13:03.939", "00:14:44.516")
    assert not any(k.startswith("web_") for it in items for p in it["participants"] for k in p)


def test_the_body_pins_the_fixed_chain():
    pipeline = chain.body()
    pins = {n["instanceId"]: n["version"] for n in pipeline["nodes"]}
    assert pins["n_classify_web"] == "1.0.0"
    assert pins["n_collect_entities"] == "1.0.0"  # resolve-entities
    assert pins["n_materialize_graph"] == "1.0.0"
    assert pins["n_merge_onscreen"] == "1.0.0"


# ---------------------------------------------------------------------------
# Item 1: organisations under the interview
# ---------------------------------------------------------------------------


def test_netflix_is_an_organisation_of_the_netflix_interview(run):
    _classified, service, materialized = run
    interview = _interview(materialized, 8)
    netflix = _lookup(service, "mentionedOrganization", "Netflix")
    featured = [
        e
        for e in _edges_from(service, interview, "features-organization")
        if e["targetEntityId"] == netflix
    ]
    assert len(featured) == 1
    assert featured[0]["metadata"] == {"evidenceModality": "text", "role": "mentioned"}
    assert not [
        e for e in _edges_from(service, interview, "mentions") if e["targetEntityId"] == netflix
    ]


def test_every_interview_lists_the_organisations_named_in_it(run):
    classified, service, materialized = run
    checked = 0
    for index, item in enumerate(classified["items"]):
        if item.get("kind") != "interview":
            continue
        interview = _interview(materialized, index)
        featured = {
            e["targetEntityId"]: e for e in _edges_from(service, interview, "features-organization")
        }
        orgs = set(service.output["lookup"]["organization"]) | set(
            service.output["lookup"]["mentionedOrganization"]
        )
        for entry in item["mentioned_organizations"]:
            target = _lookup(service, "mentionedOrganization", entry["name"])
            assert target in featured, (index, entry["name"])
            checked += 1
        # No interview -> organisation mentions edge is written.
        org_ids = {
            rec["entity_id"]
            for key in ("organization", "mentionedOrganization")
            for rec in service.output["lookup"][key].values()
        }
        assert orgs
        assert not [
            e for e in _edges_from(service, interview, "mentions") if e["targetEntityId"] in org_ids
        ], index
    # TSMC, The Capital Post, Netflix, Northwind Insight, NorthwindNRG, Capital Post,
    # Ipsos and Northwind (#1).
    assert checked == 8


def test_northwind_on_the_rundown_has_one_edge_with_the_anchor_s_role(run):
    classified, service, materialized = run
    interview = _interview(materialized, 1)
    northwind = _lookup(service, "organization", "Northwind")
    assert _lookup(service, "mentionedOrganization", "Northwind") == northwind
    edges = [
        e
        for e in _edges_from(service, interview, "features-organization")
        if e["targetEntityId"] == northwind
    ]
    assert len(edges) == 1
    [anchor] = classified["items"][1]["participants"]
    expected = {"evidenceModality": "text"}
    if anchor.get("role"):
        expected["role"] = anchor["role"]
    assert edges[0]["metadata"] == expected  # the affiliation edge, not role "mentioned"


# ---------------------------------------------------------------------------
# Item 2: mentions of people who speak elsewhere, and none of a participant
# ---------------------------------------------------------------------------


def test_valdermoor_is_a_mention_of_the_rundown_and_a_participant_of_the_ecb_interview(run):
    _classified, service, materialized = run
    valdermoor = _lookup(service, "persona", "Clarisse Valdermoor")
    assert _lookup(service, "mentionedPersona", "Clarisse Valdermoor") == valdermoor
    mentions = _edges_from(service, _interview(materialized, 1), "mentions")
    assert valdermoor in {e["targetEntityId"] for e in mentions}
    participants = _edges_from(service, _interview(materialized, 6), "has-participant")
    assert valdermoor in {e["targetEntityId"] for e in participants}
    assert len(service.named("Clarisse Valdermoor")) == 1


@pytest.mark.parametrize(
    ("mentioned_in", "speaks_in", "name"),
    [(1, 2, "Avril Tang"), (14, 21, "Rhona Reeder")],
)
def test_a_mention_resolves_to_the_speaker_of_another_item(run, mentioned_in, speaks_in, name):
    _classified, service, materialized = run
    person = next(
        p
        for p in _RUN["items"][speaks_in]["participants"]
        if chain.person_key(p["name"]) == chain.person_key(name)
    )
    speaker = _lookup(service, "persona", person["name"])
    mentions = _edges_from(service, _interview(materialized, mentioned_in), "mentions")
    assert speaker in {e["targetEntityId"] for e in mentions}
    participants = _edges_from(service, _interview(materialized, speaks_in), "has-participant")
    assert speaker in {e["targetEntityId"] for e in participants}


@pytest.mark.parametrize(("index", "name"), [(4, "Warren Ashby"), (6, "Clarisse Valdermoor")])
def test_a_participant_is_never_a_mention_of_the_same_interview(run, index, name):
    _classified, service, materialized = run
    person = _lookup(service, "persona", name)
    interview = _interview(materialized, index)
    assert person in {
        e["targetEntityId"] for e in _edges_from(service, interview, "has-participant")
    }
    assert person not in {e["targetEntityId"] for e in _edges_from(service, interview, "mentions")}


def test_delcua_is_not_a_mention_of_her_own_interview(run):
    classified, service, materialized = run
    [delcua] = [
        p
        for p in classified["items"][21]["participants"]
        if chain.person_key(p["name"])
        in (
            "mariannedelcua",
            "mariannedelcroix",
        )
    ]
    person = _lookup(service, "persona", delcua["name"])
    interview = _interview(materialized, 21)
    assert person not in {e["targetEntityId"] for e in _edges_from(service, interview, "mentions")}


def test_three_mentions_are_superseded(run):
    """Three people featured in their interview are not also mentioned by it. Each is
    superseded twice: the interview's mention and the asset's (the body also writes
    asset-level mentions, with the same supersededBy)."""
    _classified, _service, materialized = run
    per_item = [out.get("edges_superseded", 0) for out in materialized]
    assert sorted(x for x in per_item if x) == [2, 2, 2]


def test_no_mention_is_left_unresolved_by_the_exclusion(run):
    _classified, service, materialized = run
    unresolved = [
        u
        for out in materialized
        for u in out.get("edges_unresolved", [])
        if u["relationship_type"] in ("mentions", "features-organization")
    ]
    assert unresolved == []
    assert service.output["excluded_resolved"] >= 4  # Valdermoor, Hong, Reeder, Northwind, ...


# ---------------------------------------------------------------------------
# No duplicates, and an orgType for every brand
# ---------------------------------------------------------------------------


def test_no_duplicate_entities(run):
    _classified, service, _materialized = run
    keys = Counter(
        (e["entityTypeId"], e["name"].casefold())
        for e in service.created
        if e["entityTypeId"] in ("person", "organization")
    )
    assert [k for k, n in keys.items() if n > 1] == []
    persons = {e["name"].casefold() for e in service.created if e["entityTypeId"] == "person"}
    orgs = {e["name"].casefold() for e in service.created if e["entityTypeId"] == "organization"}
    assert persons & orgs == set()
    squashed = Counter(name.replace(" ", "") for name in orgs)
    assert {name for name, n in squashed.items() if n > 1} == _KNOWN_VARIANTS


def test_every_brand_has_an_org_type(run):
    _classified, service, _materialized = run
    for name in _BRANDS:
        [entity] = service.named(name)
        assert entity["entityTypeId"] == "organization", name
        assert entity["metadata"].get("orgType") in ("company", "brand"), name
    [netflix] = service.named("Netflix")
    assert netflix["metadata"]["orgType"] == "company"  # replay R3's real verdict


def test_every_spoken_organisation_is_searched(run):
    classified, _service, _materialized = run
    report = classified["web_classification"]
    assert report["kept_cap"] == 0
    for name in ("Nvidia", "OpenAI"):
        row = next(r for r in report["outcomes"] if r["name"] == name)
        assert row["reason"] != "over_cap", name


# ---------------------------------------------------------------------------
# Shuman and Jefferson on replay 2, the answer that extracted them
# ---------------------------------------------------------------------------


def test_shuman_and_jeffries_are_mentions_of_ground_truth_row_3(monkeypatch):
    """The recorded run's analysis never extracted them (extraction recall); replay 2
    did. Through collect and materialize both are mentions of the row 3 interview."""
    monkeypatch.setenv("ENTITY_SERVICE_URL", chain.ENTITY_BASE)
    from tests.templates import test_sample_show_baseline as baseline

    merged = baseline._replay(2)
    rows = {
        row["row"]: row for row in baseline.cib.compare(merged["items"], baseline.TRUTH)["spans"]
    }
    assert rows[3]["status"] == "matched"
    _classified, service, materialized = _chain(merged["items"])
    [index] = rows[3]["items"]
    mentions = {
        e["targetEntityId"]
        for e in _edges_from(service, _interview(materialized, index), "mentions")
    }
    for name in ("Chet Shuman", "Hakan Jefferson"):
        assert _lookup(service, "mentionedPersona", name) in mentions, name
