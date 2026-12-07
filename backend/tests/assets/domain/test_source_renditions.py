"""Rendition helpers: ids, roles, tokens, purposes, identity and entry component."""

from __future__ import annotations

import hashlib

import pytest
from domain.roles import Role, component_id_for
from domain.source_renditions import (
    SOURCE_RENDITION_REP_PREFIX,
    RenditionPurposesInvalid,
    check_rendition_purposes,
    entry_component,
    identity_rendition,
    is_rendition,
    is_rendition_id,
    rendition_component_id,
    rendition_representation_id,
    rendition_role,
    rendition_token,
)
from infra import keys

PLAYING = "087bd52b-0000-4000-8000-000000000001"
STOPPED = "1dad986b-0000-4000-8000-000000000002"
WEB = "2b2b2b2b-0000-4000-8000-000000000003"


def _r(external_id, purposes, state="growing", end=None):
    rendition = {"external_id": external_id, "purposes": purposes, "state": state}
    if end is not None:
        rendition["timerange"] = {"start": "0", "end": str(end)}
    return rendition


def test_representation_id_is_deterministic_and_prefixed():
    rep_id = rendition_representation_id("default", "a1", PLAYING)
    digest = hashlib.sha256(f"default\na1\n{PLAYING}".encode()).hexdigest()[:20]
    assert rep_id == f"rep-rend-{digest}"
    assert rep_id == rendition_representation_id("default", "a1", PLAYING)
    assert rep_id != rendition_representation_id("default", "a2", PLAYING)
    assert is_rendition_id(rep_id) and not is_rendition_id("rep-poster-1")


def test_keys_give_renditions_their_own_range():
    assert keys.SOURCE_RENDITION_REP_PREFIX == SOURCE_RENDITION_REP_PREFIX == "rep-rend-"
    assert keys.sk_source_rendition_range_prefix() == "REP#rep-rend-"
    rep_id = rendition_representation_id("t", "a", PLAYING)
    assert keys.sk_representation(rep_id).startswith(keys.sk_source_rendition_range_prefix())


def test_role_uses_the_external_id_when_it_fits_the_role_rule():
    assert rendition_role("video", PLAYING) == f"video.{PLAYING}"
    Role.parse(rendition_role("audio", PLAYING))


@pytest.mark.parametrize("external_id", ("a b", "x" * 65, "-leading", "variant/1"))
def test_role_hashes_an_external_id_outside_the_role_rule(external_id):
    digest = hashlib.sha256(external_id.encode()).hexdigest()[:16]
    assert rendition_role("subtitle", external_id) == f"subtitle.x{digest}"


def test_role_kind_is_closed():
    with pytest.raises(ValueError):
        rendition_role("manifest", PLAYING)


def test_component_id_comes_from_the_rendition_role():
    rep_id = rendition_representation_id("t", "a", PLAYING)
    assert rendition_component_id(rep_id, "video", PLAYING) == component_id_for(
        rep_id, f"video.{PLAYING}"
    )


def test_token_keeps_a_conforming_id_and_hashes_others():
    assert rendition_token(PLAYING) == PLAYING
    other = "Upper/Case"
    assert rendition_token(other) == "x-" + hashlib.sha256(other.encode()).hexdigest()[:32]


def test_is_rendition():
    assert is_rendition({"source_rendition": {"external_id": PLAYING}})
    assert is_rendition({"sourceRendition": {"externalId": PLAYING}})
    assert not is_rendition({"purposes": ["source/original"]})
    assert not is_rendition(None)


def test_the_mapping_rule_on_the_user_s_store_is_valid():
    check_rendition_purposes(
        [
            _r(PLAYING, ["source/original", "proxy/viewing"]),
            _r(STOPPED, ["source/original"], state="stopped"),
            _r(WEB, ["source/original", "proxy/web"]),
            _r("descr", [], state="descriptive"),
        ],
        PLAYING,
    )


def test_an_audio_only_playing_rendition_carries_proxy_audio():
    check_rendition_purposes([_r(PLAYING, ["source/original", "proxy/audio"])], PLAYING)


@pytest.mark.parametrize(
    ("renditions", "playing", "match"),
    (
        ([_r(PLAYING, ["source/original", "master/mezzanine"])], None, "may not carry"),
        ([_r(PLAYING, ["still/poster"])], None, "may not carry"),
        (
            [_r(PLAYING, ["proxy/viewing"]), _r(STOPPED, ["proxy/viewing"])],
            PLAYING,
            "not the playing",
        ),
        (
            [_r(PLAYING, ["proxy/viewing"]), _r(STOPPED, ["proxy/web"]), _r(WEB, ["proxy/web"])],
            PLAYING,
            "more than one",
        ),
        ([_r(PLAYING, ["source/original", "proxy/viewing"])], None, "not the playing"),
        ([_r(PLAYING, ["source/original"])], PLAYING, "is the playing"),
        ([_r("d", ["source/original"], state="descriptive")], None, "descriptive"),
        ([_r(PLAYING, ["bogus/purpose"])], None, "unknown"),
        ([_r(PLAYING, ["source/original", "source/original", "proxy/viewing"])], PLAYING, "twice"),
    ),
)
def test_rendition_invariants(renditions, playing, match):
    with pytest.raises(RenditionPurposesInvalid, match=match):
        check_rendition_purposes(renditions, playing)


def test_identity_is_the_playing_rendition():
    renditions = [_r(STOPPED, [], state="stopped", end=9), _r(PLAYING, [], end=5)]
    assert identity_rendition(renditions, PLAYING)["external_id"] == PLAYING


def test_identity_without_a_playing_rendition_prefers_growing_then_latest_end():
    renditions = [
        _r("d", [], state="descriptive"),
        _r("s-late", [], state="stopped", end=900),
        _r("g-early", [], state="growing", end=100),
        _r("g-late", [], state="growing", end=200),
    ]
    assert identity_rendition(renditions, None)["external_id"] == "g-late"
    assert identity_rendition(renditions[:2], None)["external_id"] == "s-late"
    assert identity_rendition(renditions[:1], None)["external_id"] == "d"
    assert identity_rendition([], None) is None


def test_identity_ties_break_on_external_id_and_skip_removed():
    renditions = [
        _r("b", [], end=1),
        _r("a", [], end=1),
        {**_r("0", [], end=5), "status": "removed"},
    ]
    assert identity_rendition(renditions, None)["external_id"] == "a"


def test_entry_component_is_the_one_named_like_the_rendition():
    components = [
        {"external_id": "audio-1", "kind": "audio"},
        {"external_id": PLAYING, "kind": "video"},
    ]
    assert entry_component(PLAYING, components)["external_id"] == PLAYING


def test_entry_component_falls_back_to_the_first_video_in_role_order():
    components = [
        {"external_id": "bbb", "kind": "video"},
        {"external_id": "aaa-audio", "kind": "audio"},
        {"external_id": "aaa", "kind": "video"},
    ]
    assert entry_component("collector", components)["external_id"] == "aaa"


def test_entry_component_reads_stored_rows():
    rows = [
        {"role": "audio.a1", "kind": "audio", "source_rendition": {"external_id": "a1"}},
        {"role": "data.d1", "kind": "data", "source_rendition": {"external_id": "d1"}},
    ]
    assert entry_component("collector", rows)["role"] == "audio.a1"
    assert entry_component("d1", rows)["role"] == "data.d1"
    assert entry_component("x", []) is None
