"""The four seeded segment lanes as segment-plane blocks.

`audio.transcript`, `audio.speaker-turns`, `appearances.people` and `video.shots` become
`plane="segment"` catalog blocks, each carrying its `GranularityPolicy` on the version
record.

Two ACs, and both are about a *restriction* rather than a capability:

**One policy per block, no mount override.** Two mounts of one lane chunked differently
would emit **incomparable** units — different stride, different boundary snapping,
different aggregation — and cross-mount comparability is precisely what makes an ASR lane
and a human-corrected lane rankable against each other. So the policy sits on the block and
`CatalogMount` has no policy field at all: an override is *unrepresentable*, not merely
discouraged. A test that only checked "no mount currently sets one" would pass against a
schema that permits it.

**`video.shots` keeps its `enabled=False` policy and its no-`text_fields` mechanism.** Both
halves are load-bearing and for different reasons. `enabled=False` is not the same statement
as `None`: it says this lane's source grain *is* its retrieval grain and the question was
considered, where `None` says nobody ever authored a policy. And nominating no `text_fields`
is what actually keeps the lane out of the search index — `label` and `notes` arrive
searchable on every segment lane, so a searchable-derived gate could never withhold them.
Naming one text field is all it would take to make the lane searchable, with no code change
and no mapping change, which is why the emptiness is asserted rather than assumed.

The policies used to be **mirrored** from the legacy type seeder and held equal by a
field-by-field parity test. That seeder is gone, so the
catalog holds the only copy and the parity tests went with it.

"""

from __future__ import annotations

import dataclasses
import re

import pytest
from domain.catalog import (
    ONTOLOGY_BLOCK_IDS,
    SEGMENT_BLOCK_IDS,
    SEGMENT_LANE_MOUNTS,
    SYSTEM_BLOCKS,
    CatalogBlock,
    CatalogMount,
    block_by_id,
    block_by_namespace,
    field_by_id,
    profile_by_name,
    segment_lanes_for_profile,
)
from domain.granularity_policy import GranularityPolicy

_LANES = (
    "audio.transcript",
    "audio.speaker-turns",
    "appearances.people",
    "video.shots",
    "text.subtitles",
)

#: The seeded reframe crop lanes (social reframe phase 2), video only. Their namespace is
#: three levels deep and carries a ratio, so they are kept apart from `_LANES`, whose
#: `{group}.{name}` shape test does not apply to them.
_CROP_LANES = tuple(
    f"reframe.crop.{k}" for k in ("9x16", "4x5", "3x4", "1x1", "2x3", "16x9", "1_91x1")
)


# ---------------------------------------------------------------------------
# The lanes exist, on the right plane, with a policy each
# ---------------------------------------------------------------------------


class TestTheFourLanesAreSegmentPlaneBlocks:
    @pytest.mark.parametrize("namespace", _LANES + _CROP_LANES)
    def test_the_lane_is_a_block(self, namespace):
        block = block_by_namespace(namespace)
        assert block.plane == "segment"
        assert block.block_id in SEGMENT_BLOCK_IDS

    def test_the_lane_name_is_the_namespace(self):
        """`{group}.{name}`, and the group is the dotted prefix. The namespace seeder
        derives a lane's display group from that prefix, so a bare `shots` would be the one
        lane whose group had to be invented out of band — which defeats the convention and
        leaves no room for the siblings video will grow (`video.scenes`, `video.cuts`)."""
        for namespace in _LANES:
            assert re.fullmatch(r"[a-z]+\.[a-z-]+", namespace), namespace
            assert block_by_namespace(namespace).namespace == namespace

    def test_segment_block_ids_is_exactly_the_segment_plane_blocks(self):
        """Derived and declared must agree, or one of them is a stale list."""
        derived = tuple(b.block_id for b in SYSTEM_BLOCKS if b.plane == "segment")
        assert derived == SEGMENT_BLOCK_IDS

    def test_no_asset_plane_block_became_a_segment_lane(self):
        """The asset blocks from 11.1 keep their plane. A block's plane is INTRINSIC
        — it describes what the block is *about* — so a change here is a change of meaning,
        not of placement.

        The ontology blocks (entity and relationship types) are asset-plane too, by their own
        invariant, but they are not media blocks and are pinned by `test_ontology_blocks.py`;
        excluding them keeps this oracle about the media catalog it was written for."""
        asset = {
            b.namespace
            for b in SYSTEM_BLOCKS
            if b.plane == "asset" and b.block_id not in ONTOLOGY_BLOCK_IDS
        }
        assert asset == {
            "descriptive.base",
            "technical.general",
            "provenance.probe",
            "technical.audio",
            "technical.video",
            "technical.image",
            # What subtitle-parse concluded about a subtitle file (status, counts, findings).
            "subtitle.summary",
            # Measured scene facts of a 3D model (model-proxy).
            "technical.model",
            # What Segment Anything found on the whole asset (segment-image). Asset plane: the
            # result spans sampled frames and is not a timeline lane.
            "segmentation.objects",
            "segmentation.concepts",
            # The embedded-standards facets are asset-plane, not segment-plane, even though they
            # mount at `representation`: plane says what the block is *about* (this whole asset's
            # embedded tags) while position says which representation the fact came from. A facet
            # on the segment plane would claim EXIF describes a time span.
            "embedded.exif",
            "embedded.iptc",
            "embedded.xmp",
            "embedded.id3",
            # The routed interview pipeline's completion marker, written once per asset
            # after its interviews (person faces): a fact about the whole asset, not a
            # time span, and the signal that starts the person faces pipeline.
            "editorial.interviews-committed",
        }


class TestPlaneAndPolicyAreEnforcedNotConventional:
    """The constructor refuses the three states that would read as working."""

    def test_a_segment_block_without_a_policy_is_refused(self):
        """`None` on a seeded lane means nobody authored a policy, and a lane whose
        retrieval grain is left to inference is the failure the explicit grain exists to prevent."""
        with pytest.raises(ValueError, match="declares no GranularityPolicy"):
            CatalogBlock(
                block_id="blk-00000000-0000-4000-8000-000000000001",
                namespace="audio.nothing",
                major=1,
                plane="segment",
                field_ids=(),
            )

    def test_an_asset_block_with_a_policy_is_refused(self):
        """Coalescing is a segment-plane concept — an asset has no source facts to turn
        into units, so a policy there would be configuration nothing reads."""
        with pytest.raises(ValueError, match="carries a GranularityPolicy"):
            CatalogBlock(
                block_id="blk-00000000-0000-4000-8000-000000000002",
                namespace="technical.nothing",
                major=1,
                plane="asset",
                field_ids=(),
                granularity_policy=GranularityPolicy(enabled=False, policy_version=1),
            )

    @pytest.mark.parametrize("bad_plane", ["whole", "representation", "moment", ""])
    def test_a_mount_position_is_not_a_plane(self, bad_plane):
        """The split of the old single `grain` enum in two, and `segment` was never a peer of
        `whole`/`representation` — it is a PLANE and they are asset-plane mount POSITIONS.
        Accepting one as a plane would recreate the conflation the split removed."""
        with pytest.raises(ValueError, match="the plane vocabulary is"):
            CatalogBlock(
                block_id="blk-00000000-0000-4000-8000-000000000003",
                namespace="x.y",
                major=1,
                plane=bad_plane,
                field_ids=(),
            )


# ---------------------------------------------------------------------------
# AC 1 — one policy per block, no mount override
# ---------------------------------------------------------------------------


class TestOnePolicyPerBlockWithNoMountOverride:
    def test_the_policy_lives_on_the_block(self):
        for namespace in _LANES:
            assert isinstance(block_by_namespace(namespace).granularity_policy, GranularityPolicy)

    def test_a_mount_cannot_carry_a_policy_at_all(self):
        """The structural form of the AC. Asserting that no mount *currently* sets a policy
        would pass against a dataclass that allows one — the guarantee has to be that the
        field does not exist, so an override is unrepresentable."""
        names = {f.name for f in dataclasses.fields(CatalogMount)}
        assert "granularity_policy" not in names
        assert not any("granular" in n or "policy" in n for n in names), (
            f"CatalogMount grew a policy-ish field {sorted(names)}; two mounts of one lane "
            "chunked differently emit incomparable units, which is what makes an ASR lane "
            "and a human-corrected lane rankable against each other in the first place"
        )
        with pytest.raises(TypeError):
            CatalogMount(  # type: ignore[call-arg]
                mount_id="mnt-x",
                block_id="blk-x",
                path="",
                granularity_policy=GranularityPolicy(enabled=False, policy_version=1),
            )

    def test_a_lane_mounted_twice_is_mounted_with_one_policy(self):
        """`audio.transcript` is carried by BOTH `audio` and `video`. That is the case the
        restriction exists for: the same policy object serves both, so a transcript hit on a
        video is comparable with one on an audio file."""
        assert SEGMENT_LANE_MOUNTS["audio.transcript"] == ("audio", "video")
        assert "audio.transcript" in segment_lanes_for_profile("audio")
        assert "audio.transcript" in segment_lanes_for_profile("video")
        policy = block_by_namespace("audio.transcript").granularity_policy
        assert policy is not None
        assert policy.target_duration_ms == 20_000

    def test_audio_lanes_reach_video_and_visual_lanes_do_not_reach_audio(self):
        """Mapped, not derived from the group prefix. A video HAS audio — the same fact the catalog
        makes about `technical.audio` — so deriving `audio.*` lanes from the prefix would
        silently give video none of them. The converse is a real exclusion: an audio file
        has nothing on screen, and a governed lane nothing can write is an empty promise."""
        assert segment_lanes_for_profile("audio") == ("audio.transcript", "audio.speaker-turns")
        assert segment_lanes_for_profile("video") == _LANES + _CROP_LANES
        assert segment_lanes_for_profile("image") == ()

    def test_a_non_media_profile_carries_no_lanes(self):
        for name in ("document", "archive", "data", "other"):
            assert segment_lanes_for_profile(name) == ()

    def test_an_unknown_profile_is_refused_rather_than_answered_empty(self):
        """`()` and "no such profile" are different answers and only one of them is a fact.
        Returning `()` for a typo would read as "this profile has no lanes"."""
        with pytest.raises(KeyError):
            segment_lanes_for_profile("vidoe")

    def test_every_mounted_profile_exists(self):
        for namespace, profiles in SEGMENT_LANE_MOUNTS.items():
            for name in profiles:
                profile_by_name(name)  # KeyError if the table names a profile that is gone
            assert block_by_namespace(namespace)


# ---------------------------------------------------------------------------
# AC 2 — video.shots stays disabled and stays out of the index
# ---------------------------------------------------------------------------


class TestVideoShotsStaysOutOfTheIndex:
    def test_the_policy_is_disabled_but_declared(self):
        """Both halves. `enabled=False` says the question was considered; `None` would say
        nobody asked. Only one of those is a decision."""
        policy = block_by_namespace("video.shots").granularity_policy
        assert policy is not None, "a disabled policy is a decision; None is an omission"
        assert policy.enabled is False
        assert policy.policy_version == 1

    def test_it_nominates_no_text_fields(self):
        """The actual mechanism, and the reason it has to be asserted: `label` and `notes`
        are declared on the lane AND are searchable, so any gate derived from field
        searchability would let the lane in. Emptiness here is the whole of the exclusion —
        naming one text field would make the lane searchable with no code change and no
        mapping change."""
        policy = block_by_namespace("video.shots").granularity_policy
        assert policy is not None
        assert list(policy.text_fields or []) == []

    def test_the_searchable_fields_it_declines_to_nominate_really_are_searchable(self):
        """Confirms the premise. If `label`/`notes` were not searchable the empty
        `text_fields` would be trivially satisfied and would prove nothing."""
        block = block_by_namespace("video.shots")
        by_name = {field_by_id(fid).name: field_by_id(fid) for fid in block.field_ids}
        assert by_name["label"].searchable is True
        assert by_name["notes"].searchable is True

    def test_the_other_three_lanes_do_nominate_text_fields(self):
        """The contrast is what makes the shots lane's emptiness a choice."""
        for namespace in ("audio.transcript", "audio.speaker-turns", "appearances.people"):
            policy = block_by_namespace(namespace).granularity_policy
            assert policy is not None
            assert policy.text_fields, namespace
            assert "label" in policy.text_fields

    def test_the_embedding_is_not_on_the_lane(self):
        """A segment row is not a vector store. 384 floats on every shot of every asset
        would make the lane unreadable in a timeline and unusable as a facet; the centroid
        goes to a vector index instead."""
        names = {field_by_id(fid).name for fid in block_by_namespace("video.shots").field_ids}
        assert not {n for n in names if "embed" in n.lower() or "vector" in n.lower()}


# ---------------------------------------------------------------------------
# Field reuse across lanes — the thing the seeder can only promise in a comment
# ---------------------------------------------------------------------------


class TestTheSharedFieldsAreOneFieldNotTwo:
    def test_speaker_is_one_field_on_both_audio_lanes(self):
        """The seeder declares `speaker` twice and its comment has to *promise* the two are
        "named identically so an interval join over the shared OTIO timebase compares like
        with like". Sharing the id makes that structural rather than aspirational."""
        transcript = set(block_by_namespace("audio.transcript").field_ids)
        turns = set(block_by_namespace("audio.speaker-turns").field_ids)
        shared = transcript & turns
        assert {field_by_id(fid).name for fid in shared} >= {"speaker", "label", "confidence"}

    def test_the_identity_binding_is_one_field_pair_across_two_lanes(self):
        """`nameSource`'s vocabulary is lane-AGNOSTIC by design — `transcript_inference`
        means the same thing on either lane — which is only true if it is one field."""
        turns = set(block_by_namespace("audio.speaker-turns").field_ids)
        people = set(block_by_namespace("appearances.people").field_ids)
        names = {field_by_id(fid).name for fid in turns & people}
        assert {"personId", "nameSource"} <= names

    def test_the_closed_enums_refuse_to_be_empty(self):
        """An empty `allowed_values` compiles to `enum: []`, which matches no value and
        rejects any payload that sets the field. That is strictly worse than an open enum,
        so it is refused at construction."""
        from domain.catalog import CatalogField

        with pytest.raises(ValueError, match="empty allowed_values"):
            CatalogField(
                field_id="fld-00000000-0000-4000-8000-000000000004",
                name="x",
                display_name="X",
                field_type="enum",
                allowed_values=(),
            )

    def test_allowed_values_only_go_on_enums(self):
        from domain.catalog import CatalogField

        with pytest.raises(ValueError, match="only `enum` compiles them"):
            CatalogField(
                field_id="fld-00000000-0000-4000-8000-000000000005",
                name="x",
                display_name="X",
                field_type="string",
                allowed_values=("a",),
            )

    def test_name_source_carries_machine_recurrence(self):
        """The value that was missing once, and whose absence had nowhere honest to go:
        `none` says no identity was bound (contradicted by the `personId` beside it) and
        `collection_match` claims a match that never happened. Because the compiler turns
        the vocabulary into a hard enum, the missing value was not merely undocumented — it
        was unwritable."""
        from domain.catalog import field_by_name

        assert "machine_recurrence" in (field_by_name("nameSource").allowed_values or ())

    def test_name_source_carries_the_d17_values(self):
        """A turn named by the speaker's own card or by voice must be writable."""
        from domain.catalog import field_by_name

        allowed = field_by_name("nameSource").allowed_values or ()
        assert {"name_card", "voice_match"} <= set(allowed)

    def test_speaker_turns_carry_the_live_speaker_fields(self):
        turns = {
            field_by_id(fid).name for fid in block_by_namespace("audio.speaker-turns").field_ids
        }
        assert {"speakerName", "globalSpeakerId", "speakerAssignmentId"} <= turns


def test_the_block_ids_are_opaque():
    """The 13.2 rule, applied to the records this story adds rather than left to the earlier
    guard — segment blocks were added after it, and a new readable id is exactly how the
    prohibition degrades from structural to advisory."""
    for block_id in SEGMENT_BLOCK_IDS:
        assert re.fullmatch(r"blk-[0-9a-f-]{36}", block_id), block_id
        assert block_by_id(block_id).namespace.replace(".", "-") not in block_id
