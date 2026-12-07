"""Tests for domain.purposes — the global type/subtype registry + source invariants."""

import pytest
from domain.purposes import (
    DEFAULT_INGEST_PURPOSES,
    SOURCE_ORIGINAL,
    TYPES_INCOMPATIBLE_WITH_SOURCE,
    Purpose,
    PurposeForbiddenError,
    PurposeType,
    UnknownPurposeError,
    all_purposes,
    assert_reclassify_allowed,
    describe,
    expand_accepts,
    order_purposes,
    parse_purposes,
    subtypes_of,
)

# ---------------------------------------------------------------------------
# Spelling and constants
# ---------------------------------------------------------------------------


def test_a_purpose_is_spelled_type_slash_subtype():
    assert str(Purpose(PurposeType.PROXY, "viewing")) == "proxy/viewing"


def test_source_original_constant_is_the_registry_spelling():
    assert SOURCE_ORIGINAL == "source/original"


def test_default_ingest_purposes_is_source_original():
    assert DEFAULT_INGEST_PURPOSES == ["source/original"]


def test_every_registered_purpose_has_a_description():
    assert all(describe(p) for p in all_purposes())


# ---------------------------------------------------------------------------
# Parsing — a closed vocabulary must reject, not absorb
# ---------------------------------------------------------------------------


def test_parse_accepts_a_registered_pair():
    assert Purpose.parse("proxy/viewing") == Purpose(PurposeType.PROXY, "viewing")


def test_parse_rejects_the_flat_spelling_this_replaces():
    # The point of the closed registry: a legacy name fails at the boundary instead of
    # becoming a representation nothing will ever resolve.
    with pytest.raises(UnknownPurposeError):
        Purpose.parse("viewing_proxy")


def test_parse_rejects_an_unregistered_subtype_of_a_known_type():
    with pytest.raises(UnknownPurposeError):
        Purpose.parse("proxy/holographic")


def test_parse_rejects_an_unknown_type():
    with pytest.raises(UnknownPurposeError):
        Purpose.parse("sound/loud")


def test_parse_rejects_a_bare_type():
    # A bare type is only meaningful inside accepts[], where it means "any subtype".
    # As a stored purpose it is ambiguous, so parsing refuses it.
    with pytest.raises(UnknownPurposeError):
        Purpose.parse("proxy")


def test_parse_purposes_rejects_the_whole_list_on_one_bad_entry():
    with pytest.raises(UnknownPurposeError):
        parse_purposes(["proxy/viewing", "nonsense/nope"])


# ---------------------------------------------------------------------------
# expand_accepts — the ordered preference list
# ---------------------------------------------------------------------------


def test_exact_entries_keep_caller_order():
    assert expand_accepts(["source/original", "proxy/viewing"]) == (
        Purpose(PurposeType.SOURCE, "original"),
        Purpose(PurposeType.PROXY, "viewing"),
    )


def test_a_bare_type_expands_to_its_subtypes_in_registry_order():
    assert expand_accepts(["proxy"]) == subtypes_of(PurposeType.PROXY)


def test_wildcard_expansion_is_the_registry_declaration_order():
    # Declaration order IS the preference order, so "any proxy" is deterministic
    # rather than dependent on dict iteration luck.
    assert expand_accepts(["proxy"]) == (
        Purpose(PurposeType.PROXY, "viewing"),
        Purpose(PurposeType.PROXY, "editing"),
        Purpose(PurposeType.PROXY, "web"),
        Purpose(PurposeType.PROXY, "audio"),
        Purpose(PurposeType.PROXY, "reframe"),
    )


def test_audio_subtypes_never_outrank_the_existing_ones_of_their_type():
    # Appended last on purpose: a caller asking for "any proxy" on a video must still
    # get the copy with picture, and "any master" the full essence before an audio-only
    # master. The audio-only purposes are reached only by name or after the others.
    assert subtypes_of(PurposeType.PROXY)[0] == Purpose(PurposeType.PROXY, "viewing")
    # ``proxy/reframe`` (a cropped copy at another ratio) was appended after audio for
    # the same reason: "any proxy" must never prefer a 9:16 crop over the viewing proxy.
    assert subtypes_of(PurposeType.PROXY)[-2:] == (
        Purpose(PurposeType.PROXY, "audio"),
        Purpose(PurposeType.PROXY, "reframe"),
    )
    assert subtypes_of(PurposeType.MASTER) == (
        Purpose(PurposeType.MASTER, "preservation"),
        Purpose(PurposeType.MASTER, "mezzanine"),
        Purpose(PurposeType.MASTER, "audio"),
    )
    assert subtypes_of(PurposeType.ANALYSIS) == (
        Purpose(PurposeType.ANALYSIS, "speech"),
        Purpose(PurposeType.ANALYSIS, "audio"),
    )


def test_master_audio_obeys_the_source_invariant():
    # A delivered audio master is still a master: the ingested bytes cannot also be
    # one, so the pair is refused like every other master/* purpose.
    with pytest.raises(PurposeForbiddenError):
        assert_reclassify_allowed(current=["source/original"], add=["master/audio"])
    # The analysis and listening copies are derived, not masters, and may be added to
    # any representation the invariants allow.
    assert_reclassify_allowed(current=["stem/audio"], add=["proxy/audio"], remove=["stem/audio"])
    assert_reclassify_allowed(
        current=["master/mezzanine"], add=["analysis/audio"], remove=["master/mezzanine"]
    )


def test_a_purpose_reached_twice_keeps_its_strongest_position():
    # "web first, then any proxy" must not demote web to third.
    assert expand_accepts(["proxy/web", "proxy"]) == (
        Purpose(PurposeType.PROXY, "web"),
        Purpose(PurposeType.PROXY, "viewing"),
        Purpose(PurposeType.PROXY, "editing"),
        Purpose(PurposeType.PROXY, "audio"),
        Purpose(PurposeType.PROXY, "reframe"),
    )


def test_empty_accepts_is_rejected():
    with pytest.raises(UnknownPurposeError):
        expand_accepts([])


def test_a_single_string_is_rejected_rather_than_iterated_as_characters():
    # "proxy/viewing" iterated as a sequence yields 13 one-character entries; catching
    # this at the boundary keeps the error about the caller's mistake.
    with pytest.raises(UnknownPurposeError):
        expand_accepts("proxy/viewing")


def test_unregistered_entry_in_accepts_is_rejected():
    with pytest.raises(UnknownPurposeError):
        expand_accepts(["proxy/viewing", "viewing_proxy"])


# ---------------------------------------------------------------------------
# The source-is-not-delivery invariant is now STRUCTURAL, not a special case
# ---------------------------------------------------------------------------


def test_a_proxy_request_never_expands_to_include_a_source_purpose():
    # This is the whole reason for the type axis: the flat vocabulary needed a guard
    # that stripped source_original out of the eligible set. Types make it impossible
    # to reach in the first place, so there is no guard to get wrong.
    assert not any(p.type is PurposeType.SOURCE for p in expand_accepts(["proxy"]))


def test_source_purposes_are_reachable_only_by_naming_the_source_type():
    assert Purpose(PurposeType.SOURCE, "original") in expand_accepts(["source"])


# ---------------------------------------------------------------------------
# order_purposes
# ---------------------------------------------------------------------------


def test_order_purposes_is_registry_order_not_alphabetical():
    ordered = order_purposes(["proxy/viewing", "source/original", "still/thumbnail"])
    assert ordered == ["source/original", "proxy/viewing", "still/thumbnail"]


def test_order_purposes_deduplicates():
    assert order_purposes(["proxy/web", "proxy/web"]) == ["proxy/web"]


def test_order_purposes_rejects_an_unregistered_purpose():
    with pytest.raises(UnknownPurposeError):
        order_purposes(["proxy/viewing", "master"])


# ---------------------------------------------------------------------------
# assert_reclassify_allowed
# ---------------------------------------------------------------------------


def test_master_is_the_type_incompatible_with_source():
    assert PurposeType.MASTER in TYPES_INCOMPATIBLE_WITH_SOURCE


def test_noop_reclassify_is_allowed():
    assert_reclassify_allowed(current=["source/original"])


def test_adding_a_proxy_to_a_source_rep_is_allowed():
    # A source rep may also be servable as a proxy; only mastering is forbidden.
    assert_reclassify_allowed(current=["source/original"], add=["proxy/viewing"])


def test_adding_a_proxy_to_a_derived_rep_is_allowed():
    assert_reclassify_allowed(current=["master/preservation"], add=["proxy/viewing"])


def test_removing_a_purpose_from_a_non_source_rep_is_allowed():
    assert_reclassify_allowed(
        current=["master/preservation", "proxy/viewing"], remove=["proxy/viewing"]
    )


def test_cannot_add_a_master_purpose_to_a_source_rep():
    with pytest.raises(PurposeForbiddenError):
        assert_reclassify_allowed(current=["source/original"], add=["master/preservation"])


def test_cannot_add_mezzanine_to_a_source_rep():
    with pytest.raises(PurposeForbiddenError):
        assert_reclassify_allowed(current=["source/original"], add=["master/mezzanine"])


def test_cannot_add_a_master_purpose_even_when_the_rep_has_others():
    with pytest.raises(PurposeForbiddenError):
        assert_reclassify_allowed(
            current=["source/original", "proxy/viewing"], add=["master/preservation"]
        )


def test_cannot_un_source_a_source_rep():
    with pytest.raises(PurposeForbiddenError):
        assert_reclassify_allowed(current=["source/original"], remove=["source/original"])


def test_cannot_produce_an_empty_purposes_set():
    with pytest.raises(PurposeForbiddenError):
        assert_reclassify_allowed(current=["master/preservation"], remove=["master/preservation"])


def test_reclassify_rejects_an_unregistered_purpose():
    with pytest.raises(UnknownPurposeError):
        assert_reclassify_allowed(current=["source/original"], add=["viewing_proxy"])


def test_purpose_forbidden_error_is_value_error():
    assert issubclass(PurposeForbiddenError, ValueError)


def test_unknown_purpose_error_is_value_error():
    assert issubclass(UnknownPurposeError, ValueError)


# ---------------------------------------------------------------------------
# The source/master incompatibility is a property of the RESULT, not of `add`
# ---------------------------------------------------------------------------


class TestSourceMasterIncompatibilityIsSymmetric:
    """The guard must refuse the illegal PAIR, whichever side introduces it.

    It inspected only ``add``, so it caught "add master/* to a source representation"
    and missed "add source/original to an existing master/*" — the same final pair,
    reached from the other direction, written to the store unchallenged. A guard on an
    invariant has to read the state the invariant is about.
    """

    def test_adding_master_to_a_source_is_refused(self) -> None:
        with pytest.raises(PurposeForbiddenError):
            assert_reclassify_allowed(current=["source/original"], add=["master/preservation"])

    def test_adding_source_to_a_master_is_refused_too(self) -> None:
        with pytest.raises(PurposeForbiddenError) as exc:
            assert_reclassify_allowed(current=["master/preservation"], add=["source/original"])
        # Both offending purposes are named, since either side may be the surprise.
        message = str(exc.value)
        assert "source/original" in message
        assert "master/preservation" in message

    def test_adding_source_to_a_mezzanine_is_refused(self) -> None:
        """Covered at the TYPE level, so every master subtype is included."""
        with pytest.raises(PurposeForbiddenError):
            assert_reclassify_allowed(current=["master/mezzanine"], add=["source/original"])

    def test_a_master_pair_without_source_is_still_allowed(self) -> None:
        assert_reclassify_allowed(current=["master/preservation"], add=["master/mezzanine"])

    def test_a_delivery_purpose_on_a_source_is_still_allowed(self) -> None:
        """The rule is about master/*, not about every additional purpose."""
        assert_reclassify_allowed(current=["source/original"], add=["proxy/viewing"])

    def test_removing_the_master_resolves_the_conflict(self) -> None:
        """The check reads the result, so a removal in the same call clears it."""
        assert_reclassify_allowed(
            current=["source/original", "master/preservation"],
            add=None,
            remove=["master/preservation"],
        )
