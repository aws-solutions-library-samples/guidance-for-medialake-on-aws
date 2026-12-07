"""The provider-facts registry and ``tams.flow/1``."""

from __future__ import annotations

import pytest
from domain.provider_facts import (
    PROVIDERS,
    REGISTRY,
    FactsLevel,
    ProviderDefinition,
    ProviderFactsInvalid,
    ProviderFactsSchema,
    build_registry,
)
from pydantic import BaseModel, ConfigDict

FLOW = "087bd52b-0000-4000-8000-000000000001"
OTHER = "1dad986b-0000-4000-8000-000000000002"


class _StubFacts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    variant: str


#: A provider without a playback descriptor: its renditions resolve but play the
#: source URL (used again by the renditions route tests, AC 19).
STUB = ProviderDefinition(
    name="stub",
    schemas=(ProviderFactsSchema("stub.variant/1", frozenset({FactsLevel.RENDITION}), _StubFacts),),
    playback=None,
)


def _tams(**data) -> dict:
    return {"provider": "tams", "schema": "tams.flow/1", "data": {"flow_id": FLOW, **data}}


def test_the_shipped_registry_holds_tams_with_a_flow_descriptor():
    assert [p.name for p in PROVIDERS] == ["tams"]
    assert REGISTRY.providers() == frozenset({"tams"})
    assert REGISTRY.playback("tams") == "tams_flow"
    assert REGISTRY.playback("unknown") is None
    assert REGISTRY.playback(None) is None


def test_a_stub_provider_plugs_in_with_no_playback():
    registry = build_registry((*PROVIDERS, STUB))
    assert registry.providers() == frozenset({"tams", "stub"})
    assert registry.playback("stub") is None
    out = registry.validate(
        {"provider": "stub", "schema": "stub.variant/1", "data": {"variant": "v1"}},
        FactsLevel.RENDITION,
    )
    assert out == {"provider": "stub", "schema": "stub.variant/1", "data": {"variant": "v1"}}


def test_a_duplicate_provider_fails_loudly():
    with pytest.raises(ValueError, match="twice"):
        build_registry((STUB, STUB))


def test_a_duplicate_schema_fails_loudly():
    schema = STUB.schemas[0]
    with pytest.raises(ValueError, match="twice"):
        build_registry((ProviderDefinition("stub", (schema, schema)),))


def test_a_schema_is_named_after_its_provider():
    with pytest.raises(ValueError, match="named after"):
        build_registry((ProviderDefinition("other", STUB.schemas),))


def test_an_unregistered_pair_is_refused():
    with pytest.raises(ProviderFactsInvalid, match="not registered"):
        REGISTRY.validate(
            {"provider": "tams", "schema": "tams.flow/2", "data": {}}, FactsLevel.TRACK
        )


def test_a_level_the_schema_does_not_allow_is_refused():
    registry = build_registry((STUB,))
    with pytest.raises(ProviderFactsInvalid, match="level"):
        registry.validate(
            {"provider": "stub", "schema": "stub.variant/1", "data": {"variant": "v"}},
            FactsLevel.TRACK,
        )


def test_tams_flow_facts_normalise_and_drop_nulls():
    out = REGISTRY.validate(
        _tams(scope="source", generation=0, read_only=None), FactsLevel.RENDITION
    )
    assert out == {
        "provider": "tams",
        "schema": "tams.flow/1",
        "data": {"flow_id": FLOW, "scope": "source", "generation": 0},
    }


@pytest.mark.parametrize(
    "data",
    (
        {"flow_id": "NOT-A-UUID"},
        {"flow_id": FLOW, "unknown_key": 1},
        {"flow_id": FLOW, "scope": "elsewhere"},
        {"flow_id": FLOW, "depth": 4},
        {"flow_id": FLOW, "tags": {"medialake.derived_from": "x"}},
        {"flow_id": FLOW, "tags": {f"k{i}": "v" for i in range(17)}},
        {"flow_id": FLOW, "tags": {"k": "v" * 257}},
        {"flow_id": FLOW, "tags": {"k": ["v"] * 9}},
        {"flow_id": FLOW, "medialake_tags": {"store_tag": "v"}},
        {"flow_id": FLOW, "collection_member_ids": [OTHER] * 25},
        {"flow_id": FLOW, "segments_updated": "yesterday"},
    ),
)
def test_tams_flow_facts_refuse_bad_data(data):
    with pytest.raises(ProviderFactsInvalid):
        REGISTRY.validate(
            {"provider": "tams", "schema": "tams.flow/1", "data": data}, FactsLevel.RENDITION
        )


def test_derived_source_facts_describe_media_lake_s_own_flow():
    facts = _tams(
        medialake_tags={"medialake.derived_asset_id": "01a1_x", "medialake.role": "derived"},
        origin_flow_id=OTHER,
    )
    out = REGISTRY.validate(facts, FactsLevel.RENDITION)
    assert out["data"]["origin_flow_id"] == OTHER


@pytest.mark.parametrize("key", ("origin_flow_id", "ladder_video_flow_id"))
@pytest.mark.parametrize("level", (FactsLevel.COMPONENT, FactsLevel.TRACK))
def test_rendition_only_keys_are_refused_below_the_rendition(key, level):
    with pytest.raises(ProviderFactsInvalid, match="rendition only"):
        REGISTRY.validate(_tams(**{key: OTHER}), level)


def test_over_2048_bytes_is_refused():
    tags = {f"key{i:02d}": "v" * 250 for i in range(16)}
    with pytest.raises(ProviderFactsInvalid, match="bytes"):
        REGISTRY.validate(_tams(tags=tags), FactsLevel.RENDITION)


def test_the_wire_key_is_schema():
    with pytest.raises(ProviderFactsInvalid):
        REGISTRY.validate(
            {"provider": "tams", "schemaId": "tams.flow/1", "data": {"flow_id": FLOW}},
            FactsLevel.TRACK,
        )
