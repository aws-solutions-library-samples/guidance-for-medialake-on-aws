"""``rep_reuse`` — the shared "does this derivative already exist" decision."""

from __future__ import annotations

from node_middleware.rep_reuse import (
    match_existing_representation,
    primary_s3_location,
    rep_field,
)

REP_ID = "rep-asr"


def _rep(**over):
    rep = {
        "representationId": REP_ID,
        "purposes": ["analysis/speech"],
        "technical": {"profile": "wav-16000-1ch"},
        "derivedFrom": {"representationId": "rep-src"},
        "components": [{"locations": [{"uri": "s3://b/k.wav"}]}],
    }
    rep.update(over)
    return rep


def _match(reps, **kw):
    params = {
        "representation_id": REP_ID,
        "purpose": "analysis/speech",
        "profile": "wav-16000-1ch",
        "source_representation_id": "rep-src",
    }
    params.update(kw)
    return match_existing_representation(reps, **params)


def test_hit_returns_the_row_and_no_reason() -> None:
    rep = _rep()
    assert _match([{"representationId": "other"}, rep]) == (rep, "")


def test_each_check_names_itself() -> None:
    assert "no representation" in _match([])[1]
    assert "lacks purpose" in _match([_rep(purposes=["stem/audio"])])[1]
    assert (
        "declares profile 'wav-44100-2ch'"
        in _match([_rep(technical={"profile": "wav-44100-2ch"})])[1]
    )
    assert (
        "derives from 'rep-old'" in _match([_rep(derivedFrom={"representationId": "rep-old"})])[1]
    )
    assert "no s3 location" in _match([_rep(components=[])])[1]


def test_unpinned_source_accepts_any_lineage() -> None:
    rep = _rep(derivedFrom=None)
    assert _match([rep], source_representation_id="")[0] is rep


def test_stored_snake_case_shape_is_read_too() -> None:
    rep = {
        "representation_id": REP_ID,
        "purposes": ["analysis/speech"],
        "technical": {"profile": "wav-16000-1ch"},
        "derived_from": {"representation_id": "rep-src"},
        "components": [{"locations": [{"uri": "s3://b/k.wav"}]}],
    }
    assert _match([rep])[0] is rep


def test_primary_s3_location_skips_non_s3_and_returns_component() -> None:
    rep = _rep(
        components=[
            {"componentId": "a", "locations": [{"uri": "https://cdn/x"}]},
            {"componentId": "b", "locations": [{"uri": "s3://b/y.wav"}]},
        ]
    )
    uri, component, location = primary_s3_location(rep)
    assert uri == "s3://b/y.wav" and component["componentId"] == "b" and location["uri"] == uri
    assert primary_s3_location({"components": []}) == ("", {}, {})


def test_rep_field_prefers_camel_then_snake() -> None:
    assert rep_field({"sizeBytes": 1, "size_bytes": 2}, "sizeBytes", "size_bytes") == 1
    assert rep_field({"size_bytes": 2}, "sizeBytes", "size_bytes") == 2
    assert rep_field({"sizeBytes": ""}, "sizeBytes", "size_bytes") is None
