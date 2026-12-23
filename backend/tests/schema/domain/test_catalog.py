"""The seeded catalog as data, and the duplication it removes.

The catalog being **code** is what let the duplication accumulate: two lists in one 1671-line
file do not look like two definitions of one thing. `duration`/`codec`/`bitrate` were
declared in both `_VIDEO_FIELDS` and `_AUDIO_FIELDS`; `width`/`height` in both
`_IMAGE_FIELDS` and `_VIDEO_FIELDS`.

The load-bearing assertion here is that each canonical name appears **exactly once**, and
the load-bearing consequence is that `technical.audio` applies to both `audio` and `video`
through one `applies_to` list — which is the whole point.
"""

from __future__ import annotations

from collections import Counter

import pytest
from domain.capability import rung_for_field_type
from domain.catalog import (
    CANONICAL_FIELDS,
    SYSTEM_BLOCKS,
    CatalogField,
    block_by_namespace,
    field_by_id,
)
from domain.mapping_generator import FieldSearchDeclaration, generate_namespace_mapping


def _ns(namespace: str) -> str:
    """The opaque block id for a namespace.

    The catalog's readable ids were replaced (``blk-technical-audio``) with frozen
    UUID literals, because the opacity validator that exists to forbid readable ids was
    rejecting all 44 of the catalog's own. This test module addressed blocks by those
    readable ids in 19 places. They are resolved through the catalog rather than
    re-pasted as UUIDs — a hardcoded ``blk-1775336d-…`` would be just as coupled and
    considerably harder to review.
    """
    return block_by_namespace(namespace).block_id


# --------------------------------------------------------------------------- #
# The field registry
# --------------------------------------------------------------------------- #


class TestEachFieldIsDeclaredOnce:
    def test_no_canonical_name_repeats(self) -> None:
        """The whole reason the registry exists. A copy-paste addition would quietly
        restore the old shape, and nothing else in the codebase would notice."""
        counts = Counter(f.name for f in CANONICAL_FIELDS)
        repeated = {name: n for name, n in counts.items() if n > 1}
        assert not repeated, f"declared more than once: {repeated}"

    def test_no_field_id_repeats(self) -> None:
        counts = Counter(f.field_id for f in CANONICAL_FIELDS)
        assert not [fid for fid, n in counts.items() if n > 1]

    @pytest.mark.parametrize("name", ["duration", "codec", "bitrate"])
    def test_the_video_audio_duplicates_are_now_one_field(self, name: str) -> None:
        """Declared in `_VIDEO_FIELDS` AND `_AUDIO_FIELDS` today."""
        declared = [f for f in CANONICAL_FIELDS if f.name == name]
        assert len(declared) == 1
        field_id = declared[0].field_id
        video = set(block_by_namespace("technical.video").field_ids)
        audio = set(block_by_namespace("technical.audio").field_ids)
        assert field_id in video
        assert field_id in audio

    @pytest.mark.parametrize("name", ["width", "height"])
    def test_the_video_image_duplicates_are_now_one_field(self, name: str) -> None:
        """Declared in `_IMAGE_FIELDS` AND `_VIDEO_FIELDS` today."""
        declared = [f for f in CANONICAL_FIELDS if f.name == name]
        assert len(declared) == 1
        field_id = declared[0].field_id
        assert field_id in set(block_by_namespace("technical.video").field_ids)
        assert field_id in set(block_by_namespace("technical.image").field_ids)


class TestFieldsAreReferencedNotCopied:
    def test_a_block_stores_ids_not_field_bodies(self) -> None:
        """A copy insulates a block from upstream edits and GUARANTEES drift — the
        platform corrects a display name and half the blocks keep the old one, with
        nothing recording that they diverged."""
        for block in SYSTEM_BLOCKS:
            for field_id in block.field_ids:
                assert isinstance(field_id, str)
                assert field_id.startswith("fld-")

    def test_a_reference_carries_no_major(self) -> None:
        """The reference is a bare `fieldId`. A referenced field is immutable, so
        there is no version to pin and no drift to reconcile."""
        for block in SYSTEM_BLOCKS:
            for field_id in block.field_ids:
                assert "@" not in field_id

    def test_two_blocks_referencing_one_field_see_the_same_record(self) -> None:
        """Which is what "semantic consistency" means concretely: `duration` means one
        thing platform-wide, so a query written against it is portable."""
        duration = next(f for f in CANONICAL_FIELDS if f.name == "duration")
        assert field_by_id(duration.field_id) is duration

    def test_a_reference_to_an_unknown_field_fails_at_load(self) -> None:
        """A manifest typo is refused when the catalog loads, rather than becoming a block
        that silently declares one fewer field than intended."""
        from domain.catalog import _load_block

        with pytest.raises(ValueError, match="unknown fields"):
            _load_block(
                {
                    "block_id": "blk-x",
                    "namespace": "x.y",
                    "major": 1,
                    "plane": "asset",
                    "field_refs": [{"field_id": "fld-not-in-the-catalog"}],
                }
            )


# --------------------------------------------------------------------------- #
# What each block applies to
# --------------------------------------------------------------------------- #

ALL_MEDIA_TYPES = {
    "video", "audio", "image", "timed_text", "document",
    "project", "model", "data", "archive", "other",
}  # fmt: skip

#: The media types each asset-plane block showed for when media-type profiles mounted them,
#: written out here so the move into ``applies_to`` is checked against what shipped. A block
#: absent from this map applied to every media type (mounted by every profile) or to none
#: (mounted by no profile) and is checked separately.
OLD_PROFILE_MEMBERSHIP: dict[str, set[str]] = {
    "technical.audio": {"audio", "video"},
    "technical.video": {"video"},
    "technical.image": {"image"},
    "technical.model": {"model", "project"},
    "subtitle.summary": {"timed_text"},
    "segmentation.objects": {"audio", "image"},
    "segmentation.concepts": {"audio", "image"},
    "embedded.id3": {"audio"},
    "embedded.exif": {"image"},
    "embedded.iptc": {"image"},
    "embedded.xmp": {"image", "document"},
    # The segment lanes the old profile table placed on media types.
    "audio.transcript": {"audio", "video"},
    "audio.speaker-turns": {"audio", "video"},
    "appearances.people": {"video"},
    "video.shots": {"video"},
    "text.subtitles": {"timed_text", "video"},
    **{
        f"reframe.crop.{ratio}": {"video"}
        for ratio in ("9x16", "4x5", "3x4", "1x1", "2x3", "16x9", "1_91x1")
    },
}


def _applies(namespace: str) -> set[str]:
    """The media types a catalog block shows for: empty ``applies_to`` means every one."""
    declared = set(block_by_namespace(namespace).applies_to)
    return declared or set(ALL_MEDIA_TYPES)


class TestTheCoreBlockSet:
    def test_the_core_blocks_apply_to_every_media_type(self) -> None:
        """Seeded once, shown for every media type: the concrete form of the duplication this
        redesign exists to remove."""
        for namespace in ("descriptive.base", "technical.general", "provenance.probe"):
            assert block_by_namespace(namespace).applies_to == (), namespace

    def test_each_block_shows_for_the_media_types_its_profiles_mounted_it_on(self) -> None:
        for namespace, expected in OLD_PROFILE_MEMBERSHIP.items():
            assert _applies(namespace) == expected, namespace

    def test_the_capability_keys_per_media_type_match_the_old_profile_mounts(self) -> None:
        """The seeded catalog yields the same field names per media type as before, plus the
        blocks no profile mounted."""
        core = {"descriptive.base", "technical.general", "provenance.probe"}
        unmounted_before = {
            b.namespace
            for b in SYSTEM_BLOCKS
            if b.scope in ("asset", "representation")
            and b.namespace not in core
            and b.namespace not in OLD_PROFILE_MEMBERSHIP
            and b.plane == "asset"
        }
        # Only editorial.interviews-committed was never mounted by a profile.
        assert unmounted_before == {"editorial.interviews-committed"}
        for media_type in sorted(ALL_MEDIA_TYPES):
            old = {
                ns
                for ns, types in OLD_PROFILE_MEMBERSHIP.items()
                if media_type in types and block_by_namespace(ns).plane == "asset"
            } | core
            new = {
                b.namespace
                for b in SYSTEM_BLOCKS
                if b.scope in ("asset", "representation")
                and b.plane == "asset"
                and media_type in _applies(b.namespace)
            }
            assert old <= new, (media_type, old - new)
            assert new - old <= unmounted_before, (media_type, new - old - unmounted_before)

    def test_descriptive_base_is_the_value_of_its_own_namespace(self) -> None:
        """No block sits at the asset root: ``descriptive.base`` is an ordinary block whose
        value lives at ``metadata.descriptive.base``."""
        block = block_by_namespace("descriptive.base")
        assert block.scope == "asset" and block.plane == "asset"

    def test_applies_to_only_names_media_types(self) -> None:
        for block in SYSTEM_BLOCKS:
            stray = set(block.applies_to) - ALL_MEDIA_TYPES
            assert not stray, (block.namespace, sorted(stray))

    def test_an_ontology_block_defines_its_type(self) -> None:
        for block in SYSTEM_BLOCKS:
            if block.scope in ("entity", "relationship"):
                assert block.applies_to == (), block.namespace


#: Catalog blocks that are open besides ``embedded.*`` and ``technical.*``, each with its reason.
_OPEN_LANES = {
    # The face nodes write a cluster's detail beside the named fields (`clusterId`,
    # `trackCount`, `screenTimeMs`, `recurring`, `celebrityVote`, `presenceIntervals`).
    # `presenceIntervals` is a list of [start, end] number pairs, which no catalog field
    # type can name, and a closed block refused every face row on a deployed stack.
    "appearances.people",
}


class TestClosedAndOpenBlocks:
    def test_embedded_and_technical_blocks_are_open(self) -> None:
        """A file's own facts carry keys nobody can list ahead of time."""
        for block in SYSTEM_BLOCKS:
            if block.namespace.startswith(("embedded.", "technical.")):
                assert block.open is True, block.namespace

    def test_a_lane_whose_writers_carry_untyped_detail_is_open(self) -> None:
        for namespace in sorted(_OPEN_LANES):
            assert block_by_namespace(namespace).open is True, namespace

    def test_every_other_catalog_block_is_closed(self) -> None:
        for block in SYSTEM_BLOCKS:
            if block.namespace in _OPEN_LANES:
                continue
            if not block.namespace.startswith(("embedded.", "technical.")):
                assert block.open is False, block.namespace


class TestVideoGainsReachableAudio:
    def test_video_shows_technical_audio(self) -> None:
        """11.1's motivating AC. A video's sample rate must be reachable, so "which assets
        have 48 kHz audio" can include videos."""
        assert "video" in _applies("technical.audio")

    def test_it_is_one_block_for_audio_and_video(self) -> None:
        """One path, one term query: not an OR across two field names that rots the moment a
        third media type appears."""
        assert _applies("technical.audio") == {"audio", "video"}

    def test_sample_rate_is_therefore_reachable_from_a_video(self) -> None:
        audio_block = block_by_namespace("technical.audio")
        names = {field_by_id(fid).name for fid in audio_block.field_ids}
        assert "sampleRate" in names


# --------------------------------------------------------------------------- #
# Provenance.probe
# --------------------------------------------------------------------------- #


class TestProvenanceProbe:
    def test_it_carries_the_six_run_facts(self) -> None:
        block = block_by_namespace("provenance.probe")
        names = {field_by_id(fid).name for fid in block.field_ids}
        assert names == {
            "sourceUri",
            "analyzedAt",
            "mediainfoVersion",
            "partialRead",
            "s3RangeRequests",
            "bytesRead",
        }

    def test_none_of_them_live_in_technical_general(self) -> None:
        """Found in live test-deployment data mixed into `metadata.technical`. Left there,
        re-probing unchanged essence mints a new MetaVersion recording no change in the
        content — a version history of tool runs."""
        general = block_by_namespace("technical.general")
        general_names = {field_by_id(fid).name for fid in general.field_ids}
        probe_names = {
            field_by_id(fid).name for fid in block_by_namespace("provenance.probe").field_ids
        }
        assert not (general_names & probe_names)

    def test_it_is_unversioned(self) -> None:
        """The same reasoning applied to run facts."""
        assert block_by_namespace("provenance.probe").instance_versioned is False

    def test_it_is_closed(self) -> None:
        """Run facts are the platform's; a key it does not name is a mistake, not data."""
        assert block_by_namespace("provenance.probe").open is False


class TestTheCatalogBlocks:
    def test_the_audio_block_keeps_its_shipped_major(self) -> None:
        """Renumbering it to 1 here would make the catalog disagree with every stored
        record that names `technical.audio@3`."""
        assert block_by_namespace("technical.audio").major == 3
        assert block_by_namespace("technical.audio").token == "technical.audio@3"


# ---------------------------------------------------------------------------
# Every catalog field must be MAPPABLE, or it is silently unqueryable
# ---------------------------------------------------------------------------


class TestTheWholeCatalogGeneratesAMapping:
    """A declaration the mapping generator refuses is not a broken field — it is an INVISIBLE one.

    Nothing ever asked the catalog for a mapping until the seeder started announcing its majors, and
    the first time anything did, two of the fourteen blocks failed: ``tags`` and ``keywords`` were
    declared as ``array`` with no item type. Arrays are implicit in OpenSearch, so an array's mapping
    IS its item's mapping and there is nothing to generate without one. Both fields had been
    declared, stored, mounted on profiles and permanently unqueryable.
    """

    def test_every_block_generates_a_mapping(self):
        by_id = {f.field_id: f for f in CANONICAL_FIELDS}
        unmappable: list[str] = []
        for block in SYSTEM_BLOCKS:
            declarations = []
            for field_id in block.field_ids:
                field = by_id.get(field_id)
                if field is None:
                    continue
                declarations.append(
                    FieldSearchDeclaration.from_capability(
                        name=field.name,
                        field_type=field.field_type,
                        capability={
                            "searchable": field.searchable,
                            "filterable": field.filterable,
                            "sortable": field.sortable,
                            "matchStrategies": list(field.match or ()),
                        },
                        rung=rung_for_field_type(field.field_type),
                        item_type=field.constraints.get("items"),
                    )
                )
            try:
                generate_namespace_mapping(declarations)
            except ValueError as exc:
                unmappable.append(f"{block.namespace}: {exc}")
        assert not unmappable, (
            "these seeded namespaces cannot be mapped, so every field in them is accepted, "
            f"stored and never indexed: {unmappable}"
        )

    def test_an_array_field_must_declare_its_item_type(self):
        """Enforced at declaration so the next array field cannot repeat it."""
        with pytest.raises(ValueError, match="item_type"):
            CatalogField(field_id="fld-x", name="things", display_name="Things", field_type="array")

    def test_item_type_belongs_only_to_an_array(self):
        with pytest.raises(ValueError, match="only"):
            CatalogField(
                field_id="fld-x",
                name="thing",
                display_name="Thing",
                field_type="string",
                item_type="string",
            )

    def test_every_declared_array_actually_declares_one(self):
        arrays = [f for f in CANONICAL_FIELDS if f.field_type == "array"]
        assert arrays, "no array fields in the catalog; this test proves nothing"
        for field in arrays:
            assert field.item_type, f"{field.name} is an array with no item_type"
            assert field.constraints.get("items") == field.item_type


# ---------------------------------------------------------------------------
# A shipped granularity policy must be one the unit builder can actually drive
# ---------------------------------------------------------------------------

#: The builder's acceptance rules, restated as the three questions a policy must answer.
#:
#: A restatement rather than an import: ``domain.segment_units`` lives in the ASSETS package and the
#: backend suites run one process per domain, so this test cannot call the real gate. That makes this
#: a mirror, and a mirror can drift — so it is deliberately tiny, and the assets-side
#: ``TestTheShippedTranscriptPolicyCoalesces`` runs the real builder over the same literal values.
#:
#: The class of bug this guards is specific and cost a silent outage: the platform shipped a
#: transcript policy the builder REFUSED (``minimum_duration_ms`` and ``boundary_snap_tolerance_ms``
#: were unimplemented), so `GranularityPolicyUnusable` was raised on every index, the indexer fell
#: back to source grain, and coalescing never ran once. Nothing failed — the lane was simply never
#: chunked, and the policy reported itself as configured the whole time.
_SNAP_SENSITIVE_STRATEGIES = frozenset({"fixed"})


def _policy_objections(policy) -> list[str]:
    """Why the unit builder would refuse this policy, or an empty list."""
    if not policy or not policy.enabled:
        return []
    objections: list[str] = []
    if policy.target_duration_ms <= 0:
        objections.append("target_duration_ms must be > 0 to coalesce")
    if policy.minimum_duration_ms > 0 and policy.maximum_duration_ms <= 0:
        objections.append(
            "minimum_duration_ms needs a maximum_duration_ms above the target to merge into"
        )
    if policy.boundary_strategy in _SNAP_SENSITIVE_STRATEGIES and policy.boundary_snap_tolerance_ms:
        objections.append(
            f"boundary_snap_tolerance_ms is not implemented under {policy.boundary_strategy!r}"
        )
    if not policy.emit_partial_final_unit:
        objections.append("emit_partial_final_unit=False would drop every short tail")
    return objections


class TestEveryShippedPolicyIsUsable:
    def test_no_catalog_policy_would_be_refused(self):
        refused = {
            block.namespace: _policy_objections(block.granularity_policy)
            for block in SYSTEM_BLOCKS
            if _policy_objections(block.granularity_policy)
        }
        assert not refused, (
            "these seeded lanes ship a policy the unit builder refuses, so they index at SOURCE "
            f"grain with coalescing silently off: {refused}"
        )

    def test_every_segment_lane_declares_a_policy(self):
        """A segment block without one cannot coalesce at all, and `CatalogBlock.__post_init__`
        already requires it — asserted here so the requirement is visible where the policies are."""
        missing = [
            b.namespace
            for b in SYSTEM_BLOCKS
            if str(b.plane) == "segment" and b.granularity_policy is None
        ]
        assert not missing, missing

    def test_a_disabled_policy_is_a_declared_outcome_not_an_omission(self):
        """`video.shots` ships disabled on purpose — its rows ARE the retrieval unit. Pinned so a
        future edit that enables it has to justify the volume (~1440 documents for a two-hour
        broadcast at ~5 s shots, against ~240 transcript units)."""
        shots = next(b for b in SYSTEM_BLOCKS if b.namespace == "video.shots")
        assert shots.granularity_policy is not None
        assert shots.granularity_policy.enabled is False

    def test_an_enabled_policy_nominates_text_fields(self):
        """Without them the builder concatenates nothing and every unit is searchably inert — the
        defect that made `text_fields` exist."""
        inert = [
            b.namespace
            for b in SYSTEM_BLOCKS
            if b.granularity_policy
            and b.granularity_policy.enabled
            and not b.granularity_policy.text_fields
        ]
        assert not inert, inert


class TestEveryCatalogEnumIsWritable:
    """Every enum in the V2 catalog compiled to ``enum: []`` — open ones because an absent
    value set compiled to an empty one, closed ones because their values were dropped on the
    way to the compiler. ``enum: []`` matches nothing, so each such field was unwritable the
    moment compiled validation ran. Checked over the whole compiled catalog, not a sample."""

    def _enum_schemas(self):
        from tests.schema._catalog_records import compile_catalog_block

        found = {}
        for block in SYSTEM_BLOCKS:
            artifact = compile_catalog_block(block.namespace)
            for name, schema in (artifact.get("properties") or {}).items():
                found[f"{block.namespace}.{name}"] = schema
        by_name = {f.name: f for f in CANONICAL_FIELDS}
        return {
            k: v
            for k, v in found.items()
            if getattr(by_name.get(k.rsplit(".", 1)[1]), "field_type", "") == "enum"
        }

    def test_no_enum_compiles_to_an_empty_set(self) -> None:
        empty = sorted(k for k, s in self._enum_schemas().items() if s.get("enum") == [])
        assert empty == [], f"unwritable enum fields: {empty}"

    def test_a_closed_enum_keeps_its_values(self) -> None:
        schemas = self._enum_schemas()
        assert schemas["subtitle.summary.validationStatus"]["enum"] == ["errors", "ok", "warnings"]

    def test_an_open_enum_accepts_any_string(self) -> None:
        assert self._enum_schemas()["technical.video.codec"] == {"type": "string"}
