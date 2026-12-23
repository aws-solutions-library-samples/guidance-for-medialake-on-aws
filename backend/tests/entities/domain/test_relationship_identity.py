"""The derived relationship id: one link, one id."""

import pytest
from domain.relationship_identity import position_anchor, relationship_id_for, time_anchor

_BASE = {
    "tenant_id": "t-1",
    "relationship_type": "has-participant",
    "source_id": "asset-1",
    "target_id": "person-1",
}


def test_same_link_same_id() -> None:
    assert relationship_id_for(**_BASE) == relationship_id_for(**_BASE)
    assert relationship_id_for(**_BASE).startswith("rel-")


def test_descriptive_metadata_is_not_identity() -> None:
    """A replay carrying a different confidence or speaker handle is the same link."""
    a = relationship_id_for(**_BASE, metadata={"confidence": 0.9, "speakerId": "SPEAKER_00"})
    b = relationship_id_for(**_BASE, metadata={"confidence": 0.2, "speakerId": "SPEAKER_11"})
    assert a == b == relationship_id_for(**_BASE)


def test_a_replayed_window_converges_and_two_windows_stay_two() -> None:
    """A redrive re-sends the same interview window, so it must land on the same row;
    two interviews are two windows, so the earliest-appearance cue keeps working."""
    first = {"startTime": "00:01:14.492", "endTime": "00:02:00.552", "speakerId": "S0"}
    replay = {"startTime": "00:01:14.492 ", "endTime": "00:02:00.552", "speakerId": "S11"}
    second = {"startTime": "00:05:33.682", "endTime": "00:07:31.000"}
    assert relationship_id_for(**_BASE, metadata=first) == relationship_id_for(
        **_BASE, metadata=replay
    )
    assert relationship_id_for(**_BASE, metadata=first) != relationship_id_for(
        **_BASE, metadata=second
    )


def test_numeric_positions_are_canonical() -> None:
    from decimal import Decimal

    assert relationship_id_for(**_BASE, metadata={"startTime": 12.5}) == relationship_id_for(
        **_BASE, metadata={"startTime": Decimal("12.50")}
    )
    assert relationship_id_for(**_BASE, metadata={"startTime": True}) == relationship_id_for(
        **_BASE
    )


@pytest.mark.parametrize(
    "change",
    [
        {"tenant_id": "t-2"},
        {"relationship_type": "mentions"},
        {"source_id": "asset-2"},
        {"target_id": "person-2"},
    ],
)
def test_each_identity_field_changes_the_id(change: dict) -> None:
    assert relationship_id_for(**{**_BASE, **change}) != relationship_id_for(**_BASE)


def test_direction_matters() -> None:
    swapped = {**_BASE, "source_id": "person-1", "target_id": "asset-1"}
    assert relationship_id_for(**swapped) != relationship_id_for(**_BASE)


def test_time_anchor_distinguishes_two_stints() -> None:
    first = relationship_id_for(
        **_BASE, metadata={"startDate": "2019-01-01", "endDate": "2020-06-30"}
    )
    second = relationship_id_for(**_BASE, metadata={"startDate": "2023-02-01"})
    assert first != second
    # Surrounding whitespace does not change the anchor.
    assert first == relationship_id_for(
        **_BASE, metadata={"startDate": " 2019-01-01 ", "endDate": "2020-06-30"}
    )


def test_a_snake_case_twin_is_not_an_anchor() -> None:
    """One spelling per key: ``start_date`` is neither read nor part of the identity."""
    twin = {
        "start_date": "2019-01-01",
        "end_date": "2020-06-30",
        "start_time": "1",
        "end_time": "2",
    }
    assert time_anchor(twin) == (None, None)
    assert position_anchor(twin) == (None, None)
    assert relationship_id_for(**_BASE, metadata=twin) == relationship_id_for(**_BASE)


def test_field_boundaries_cannot_collide() -> None:
    a = relationship_id_for(**{**_BASE, "source_id": "a#b", "target_id": "c"})
    b = relationship_id_for(**{**_BASE, "source_id": "a", "target_id": "b#c"})
    assert a != b


@pytest.mark.parametrize("field", ["tenant_id", "relationship_type", "source_id", "target_id"])
def test_missing_identity_field_is_refused(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        relationship_id_for(**{**_BASE, field: ""})


def test_time_anchor_ignores_non_strings_and_blanks() -> None:
    assert time_anchor({"startDate": 2019, "endDate": "  "}) == (None, None)
    assert time_anchor(None) == (None, None)


# ---------------------------------------------------------------------------
# Open position identity
# ---------------------------------------------------------------------------

_OPEN = {
    "positionIdentity": "open",
    "startTime": "00:16:20.000",
    "sourceAssetId": "01a1d51f5cab_9b7c045a44bd",
    "hourAssetId": "01a1d51f5cab_hour_09",
}


def test_open_identity_ignores_the_end_and_liveness() -> None:
    """A live link's end moves every run; its id must not."""
    from domain.relationship_identity import relationship_id_for

    first = relationship_id_for(**_BASE, metadata={**_OPEN, "live": True})
    later = relationship_id_for(
        **_BASE, metadata={**_OPEN, "endTime": "00:20:50.500", "live": False, "confidence": 0.4}
    )
    assert first == later


def test_open_identity_keys_on_start_source_and_hour() -> None:
    from domain.relationship_identity import relationship_id_for

    base = relationship_id_for(**_BASE, metadata=_OPEN)
    for change in (
        {"startTime": "00:16:21.000"},
        {"sourceAssetId": "other-source"},
        {"hourAssetId": "other-hour"},
    ):
        assert relationship_id_for(**_BASE, metadata={**_OPEN, **change}) != base


def test_open_and_closed_identity_never_collide() -> None:
    """Same pair, same start: the open material carries its own marker."""
    from domain.relationship_identity import relationship_id_for

    closed = {k: v for k, v in _OPEN.items() if k != "positionIdentity"}
    assert relationship_id_for(**_BASE, metadata=_OPEN) != relationship_id_for(
        **_BASE, metadata=closed
    )


@pytest.mark.parametrize("missing", ["startTime", "sourceAssetId", "hourAssetId"])
def test_open_identity_missing_a_field_is_refused(missing: str) -> None:
    from domain.relationship_identity import open_identity_missing, relationship_id_for

    metadata = {k: v for k, v in _OPEN.items() if k != missing}
    assert open_identity_missing(metadata) == [missing]
    with pytest.raises(ValueError, match=missing):
        relationship_id_for(**_BASE, metadata=metadata)


def test_unknown_position_identity_value_is_reported() -> None:
    from domain.relationship_identity import open_identity_missing

    assert open_identity_missing({**_OPEN, "positionIdentity": "opne"}) == ["positionIdentity"]
    assert open_identity_missing({"startTime": "1"}) == []


# ---------------------------------------------------------------------------
# every existing producer's link ids are unchanged
# ---------------------------------------------------------------------------
#
# One payload per producer shape (and the routes' manual links). The
# expected ids were computed with the identity module as it stood before the open
# identity was added (commit d6e5267bbb), so a change to the closed material fails
# here by name.

_PRODUCER_LINKS = {
    "materialize-entity-graph 1.3.1 asset->participant": (
        {
            "tenant_id": "default",
            "relationship_type": "has-participant",
            "source_id": "01a0df59eef2_bb44a9ac10f0",
            "target_id": "entity-02cff130-5427-4e5b-97e3-271937c68496",
            "metadata": {
                "evidenceModality": "voice",
                "speakerId": "spk_3",
                "nameSource": "own_turn",
                "startTime": "00:01:14.492",
                "endTime": "00:02:00.552",
            },
        },
        "rel-144919baaed5cb55d274152120ba59a4",
    ),
    "materialize-entity-graph 1.3.1 contains-interview": (
        {
            "tenant_id": "default",
            "relationship_type": "contains-interview",
            "source_id": "01a0df59eef2_bb44a9ac10f0",
            "target_id": "entity-7c1e2d3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
            "metadata": {},
        },
        "rel-14bd241d0b3caa36d321e8e64ccd3240",
    ),
    "materialize-entity-graph 1.0.0 about-topic": (
        {
            "tenant_id": "default",
            "relationship_type": "about-topic",
            "source_id": "entity-7c1e2d3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
            "target_id": "entity-topic-politics",
            "metadata": {"note": "Election coverage"},
        },
        "rel-2bc499b06356a9a776da53f174be06c9",
    ),
    "build-asset-relationship 1.0.0 configured anchors": (
        {
            "tenant_id": "default",
            "relationship_type": "features",
            "source_id": "01a170d2c29c_969b46229897",
            "target_id": "entity-person-1",
            "metadata": {"startTime": 12.5, "endTime": 40, "confidence": 0.8},
        },
        "rel-945c081eccc3261f105250f9e7536306",
    ),
    "build-entity-relationship 1.0.0 calendar anchor": (
        {
            "tenant_id": "default",
            "relationship_type": "affiliated-with",
            "source_id": "entity-person-1",
            "target_id": "entity-org-1",
            "metadata": {"startDate": "2019-01-01", "endDate": "2021-06-30", "role": "Minister"},
        },
        "rel-43db7f6c35b43a96a7bb6e2876e40ffb",
    ),
    "collect-entities 1.2.0 affiliated-with": (
        {
            "tenant_id": "default",
            "relationship_type": "affiliated-with",
            "source_id": "entity-person-1",
            "target_id": "entity-org-1",
            "metadata": {"evidenceModality": "text"},
        },
        "rel-232946b5e26b1c3738e6b63dc32377c3",
    ),
    "live-source-timeline 1.0.2": (
        {
            "tenant_id": "default",
            "relationship_type": "derived-from",
            "source_id": "01a1d51f5cab_9b7c045a44bd",
            "target_id": "entity-live-1",
            "metadata": {},
        },
        "rel-310f1eba40ad6f6b3501b0b23fee4f6f",
    ),
    "register-renditions 1.0.1": (
        {
            "tenant_id": "default",
            "relationship_type": "rendition-of",
            "source_id": "01a170d2c29c_969b46229897",
            "target_id": "entity-work-1",
            "metadata": {"profile": "hls-1080"},
        },
        "rel-0b34db3dfa4a98db853089bcfa2fb02c",
    ),
    "manual link with calendar anchors": (
        {
            "tenant_id": "t-1",
            "relationship_type": "memberOf",
            "source_id": "entity-a",
            "target_id": "entity-b",
            "metadata": {"startDate": "2020-02-01", "notes": "from the UI"},
        },
        "rel-4c9dd09a4d48387e596ab69748bbde5f",
    ),
}


@pytest.mark.parametrize("producer", sorted(_PRODUCER_LINKS))
def test_existing_producer_link_ids_are_unchanged(producer: str) -> None:
    from domain.relationship_identity import relationship_id_for

    kwargs, expected = _PRODUCER_LINKS[producer]
    assert relationship_id_for(**kwargs) == expected
