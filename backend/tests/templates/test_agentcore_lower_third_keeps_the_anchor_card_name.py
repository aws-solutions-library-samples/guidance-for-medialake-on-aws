"""The web-verified lower-third stores the RV anchor once, under her card's spelling.

On ``Sample_5pm_ep02.mp4`` (asset ``0000000000a2_0000000000a2``) the anchor on SPEAKER_00 kept
the ASR's "Haylee Ryons" and her card "HAILEY REINZ" was placed as a second, voiceless person.
The shipped body's merge-onscreen-names names the voice from its card, and the
``onScreenSpeaker`` spec has an asset ``mentions`` edge (fix 4). This test runs the
merge with the body's configuration on the sample run's input, then the collect version and the
``persona`` and ``onScreenSpeaker`` specs the body ships, against a fake Entity Service.
"""

from __future__ import annotations

import json

import pytest

from tests.templates import lower_third_chain as chain

_FIXTURE = (
    chain.REPO / "extensions/nodes/merge-onscreen-names/1.0.0/tests/fixtures/sample_5pm_ep02.json"
)
_ASSET = "0000000000a2_0000000000a2"
_KEYS = ("persona", "onScreenSpeaker")


def _fixture() -> dict:
    return json.loads(_FIXTURE.read_text())


def _merged() -> dict:
    fx = _fixture()
    return chain.run_merge(
        chain.body(),
        {"items": fx["analysis"]["items"]},
        fx["frames"],
        json.dumps(fx["cues"]),
    )


@pytest.fixture(autouse=True)
def _entity_service(monkeypatch):
    monkeypatch.setenv("ENTITY_SERVICE_URL", chain.ENTITY_BASE)


@pytest.fixture
def service() -> chain.EntityService:
    return chain.run_collect(chain.body(), _merged(), keys=_KEYS, asset_id=_ASSET)


def _kaileys(service: chain.EntityService) -> list[dict]:
    return [
        e
        for e in service.created
        if e.get("entityTypeId") == "person"
        and any(
            chain.person_key(n) == "haileyreinz" for n in [e.get("name"), *(e.get("aliases") or [])]
        )
    ]


def test_the_body_pins_the_anchor_card_chain() -> None:
    """The web-verified lower-third pins the chain that keeps the anchor's card name:
    merge-onscreen-names, classify-entities-web, Resolve Entities and
    materialize-entity-graph, which writes the clip speakers' timed asset mentions."""
    pipeline = chain.body()
    pins = {n["instanceId"]: (n["nodeType"], n["version"]) for n in pipeline["nodes"]}
    assert pins["n_merge_onscreen"] == ("merge-onscreen-names", "1.0.0")
    assert pins["n_classify_web"] == ("classify-entities-web", "1.0.0")
    assert pins["n_collect_entities"] == ("resolve-entities", "1.0.0")
    assert pins["n_materialize_graph"] == ("materialize-entity-graph", "1.0.0")
    edges = chain.node(pipeline, "n_materialize_graph")["configuration"]["edges"]
    assert any(
        e.get("from") == {"asset": True}
        and (e.get("to") or {}).get("lookupKey") == "onScreenSpeaker"
        for e in edges
    )


def test_one_anchor_named_from_her_card_with_the_asr_spelling_as_alias(service) -> None:
    [hailey] = _kaileys(service)
    assert hailey["name"] == "Hailey Reinz"
    assert "Haylee Ryons" in hailey["aliases"]
    assert hailey["externalIds"] == {"medialake:voice": f"{_ASSET}:SPEAKER_00"}
    assert service.named("Haylee Ryons") == []


def test_kacie_brill_has_no_title_in_her_name(service) -> None:
    [britt] = service.named("Kacie Brand")
    assert "Sen. Kacie Brand" in britt["aliases"]
    assert not service.named("Sen. Kacie Brand")


def test_each_clip_speaker_gets_a_timed_asset_mention() -> None:
    """Fix 4 on the shipped body: collect-entities writes no asset edge, and
    materialize-entity-graph gives each clip speaker one timed ``mentions`` row on the
    22:48 montage. The RV items predate ``subject`` and ``boundary_reason``, which the
    interview root renders, so each item gets one here. The body also places Ty Sutton on
    SPEAKER_10 (test_agentcore_lower_third_sample_5pm)."""
    pipeline = chain.body()
    merged = _merged()
    service = chain.run_collect(pipeline, merged, asset_id=_ASSET)
    people = {e["entityId"] for e in service.created if e.get("entityTypeId") == "person"}
    # Resolve Entities writes no asset edge to a person; organisations' are its own.
    assert [e for e in service.asset_edges if e["targetEntityId"] in people] == []
    items = [
        {"subject": f"{it['kind']} {it['start_time']}", "boundary_reason": it["kind"], **it}
        for it in merged["items"]
    ]
    chain.run_materialize_all(pipeline, {"items": items}, service, asset_id=_ASSET)
    for name in ("Margery Tyler Greer", "Glenn Yorkin", "Kirsty Nolan"):
        [person] = service.named(name)
        edges = [e for e in service.asset_edges if e["targetEntityId"] == person["entityId"]]
        assert [e["relationshipType"] for e in edges] == ["mentions"], name
        [meta] = [e["metadata"] for e in edges]
        assert meta["evidenceModality"] == "image", name
        assert (meta["itemKind"], meta["startTime"], meta["endTime"]) == (
            "clip",
            "00:22:48.641",
            "00:23:38.389",
        ), name
        assert 1368.641 <= meta["firstMentionAt"] <= 1418.389, name
