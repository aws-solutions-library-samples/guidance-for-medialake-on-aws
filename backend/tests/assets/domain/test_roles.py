"""Tests for domain.roles — the per-structure slot vocabulary and derived identity."""

import pytest
from domain.representation import RepresentationStructure
from domain.roles import (
    ComponentSlot,
    Role,
    RoleError,
    assert_role_allowed,
    component_id_for,
    legal_slots,
    location_id_for,
    primary_role,
)

# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_a_bare_slot_parses_with_no_discriminator():
    assert Role.parse("primary") == Role(ComponentSlot.PRIMARY)


def test_a_slot_with_a_discriminator_parses():
    assert Role.parse("audio.dialogue") == Role(ComponentSlot.AUDIO, "dialogue")


def test_round_trips_through_str():
    for spelling in ("manifest", "audio.dialogue", "subtitle.en-GB", "variant.1080p"):
        assert str(Role.parse(spelling)) == spelling


def test_unknown_slot_is_rejected():
    with pytest.raises(RoleError, match="unknown component slot"):
        Role.parse("thumbnails")


def test_a_two_part_discriminator_is_rejected():
    # The discriminator is ONE opaque token. Accepting "audio.dialogue.alt" would make
    # role comparison depend on how many dots a producer felt like using.
    with pytest.raises(RoleError, match="discriminator"):
        Role.parse("audio.dialogue.alt")


def test_an_empty_discriminator_is_rejected():
    with pytest.raises(RoleError, match="discriminator"):
        Role.parse("audio.")


def test_a_discriminator_may_not_start_with_punctuation():
    with pytest.raises(RoleError, match="discriminator"):
        Role.parse("audio.-dialogue")


def test_empty_role_is_rejected():
    with pytest.raises(RoleError):
        Role.parse("")


# ---------------------------------------------------------------------------
# Slots are legal per STRUCTURE, not globally
# ---------------------------------------------------------------------------


def test_single_file_carries_only_primary():
    assert legal_slots(RepresentationStructure.SINGLE_FILE) == frozenset({ComponentSlot.PRIMARY})


def test_a_track_slot_is_illegal_on_a_single_file():
    # The whole reason slots are keyed by structure: "video" on a single file is
    # meaningless, and storing it would make a later reader guess what it meant.
    with pytest.raises(RoleError, match="not legal"):
        assert_role_allowed("video", RepresentationStructure.SINGLE_FILE)


def test_a_track_slot_is_legal_on_a_package():
    role = assert_role_allowed("audio.dialogue", RepresentationStructure.MULTI_TRACK_PACKAGE)
    assert role == Role(ComponentSlot.AUDIO, "dialogue")


def test_the_refusal_names_the_legal_slots():
    with pytest.raises(RoleError, match="primary"):
        assert_role_allowed("manifest", RepresentationStructure.SINGLE_FILE)


def test_structure_may_be_given_as_a_string():
    assert assert_role_allowed("manifest", "segmented_stream") == Role(ComponentSlot.MANIFEST)


def test_frame_sequence_carries_index_and_frames():
    assert legal_slots(RepresentationStructure.FRAME_SEQUENCE) == frozenset(
        {ComponentSlot.INDEX, ComponentSlot.FRAMES}
    )


# ---------------------------------------------------------------------------
# primary_role — the entry point, or an honest None
# ---------------------------------------------------------------------------


def test_single_file_primary_is_its_only_component():
    assert primary_role(RepresentationStructure.SINGLE_FILE, ["primary"]) == Role(
        ComponentSlot.PRIMARY
    )


def test_a_package_resolves_to_its_manifest():
    roles = ["audio.dialogue", "manifest", "video"]
    assert primary_role(RepresentationStructure.MULTI_TRACK_PACKAGE, roles) == Role(
        ComponentSlot.MANIFEST
    )


def test_a_package_with_no_manifest_has_no_entry_point():
    # None, not components[0]. Returning an arbitrary track is how a multi-track
    # package came back as "the audio" on one call and "the video" on the next.
    assert primary_role(RepresentationStructure.MULTI_TRACK_PACKAGE, ["audio", "video"]) is None


def test_a_frame_sequence_resolves_to_its_index_not_its_frames():
    # A filmstrip's consumable entry point is the cue->frame track; handing back one
    # frame out of forty thousand answers a question nobody asked.
    roles = ["frames", "index"]
    assert primary_role(RepresentationStructure.FRAME_SEQUENCE, roles) == Role(ComponentSlot.INDEX)


def test_a_frame_sequence_with_no_index_has_no_entry_point():
    assert primary_role(RepresentationStructure.FRAME_SEQUENCE, ["frames"]) is None


def test_no_components_has_no_entry_point():
    assert primary_role(RepresentationStructure.SINGLE_FILE, []) is None


# ---------------------------------------------------------------------------
# Derived identity — the reason a retry is a no-op
# ---------------------------------------------------------------------------


def test_the_same_role_derives_the_same_component_id():
    assert component_id_for("rep-abc", "audio.dialogue") == component_id_for(
        "rep-abc", "audio.dialogue"
    )


def test_a_different_role_derives_a_different_component_id():
    assert component_id_for("rep-abc", "audio.dialogue") != component_id_for(
        "rep-abc", "audio.music"
    )


def test_the_same_role_under_a_different_representation_differs():
    assert component_id_for("rep-abc", "primary") != component_id_for("rep-xyz", "primary")


def test_a_parsed_role_and_its_spelling_derive_the_same_id():
    assert component_id_for("rep-abc", Role(ComponentSlot.AUDIO, "dialogue")) == component_id_for(
        "rep-abc", "audio.dialogue"
    )


def test_component_id_is_stable_across_processes():
    # Hardcoded rather than recomputed: a keyed digest is the point, and PYTHONHASHSEED
    # randomisation would make a hash()-derived id differ on every Lambda cold start —
    # which would silently duplicate a component on the next invocation.
    assert component_id_for("rep-abc", "primary") == "comp-970a7bed"


def test_component_id_shape_matches_the_ids_it_replaces():
    comp_id = component_id_for("rep-abc", "primary")
    assert comp_id.startswith("comp-")
    assert len(comp_id) == len("comp-") + 8


def test_component_id_requires_a_representation():
    with pytest.raises(RoleError):
        component_id_for("", "primary")


def test_component_id_rejects_an_illegal_role_spelling():
    with pytest.raises(RoleError):
        component_id_for("rep-abc", "thumbnails")


def test_the_same_uri_derives_the_same_location_id():
    assert location_id_for("comp-1", "s3", "s3://b/k") == location_id_for(
        "comp-1", "s3", "s3://b/k"
    )


def test_a_different_uri_derives_a_different_location_id():
    assert location_id_for("comp-1", "s3", "s3://b/k") != location_id_for(
        "comp-1", "s3", "s3://b/other"
    )


def test_the_same_uri_under_a_different_component_differs():
    assert location_id_for("comp-1", "s3", "s3://b/k") != location_id_for(
        "comp-2", "s3", "s3://b/k"
    )


def test_location_id_requires_a_component():
    with pytest.raises(RoleError):
        location_id_for("", "s3", "s3://b/k")
