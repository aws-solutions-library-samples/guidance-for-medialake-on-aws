"""The seeded catalog as data, and the duplication it removes.

The catalog being **code** is what let the duplication accumulate: two lists in one 1671-line
file do not look like two definitions of one thing. `duration`/`codec`/`bitrate` were
declared in both `_VIDEO_FIELDS` and `_AUDIO_FIELDS`; `width`/`height` in both
`_IMAGE_FIELDS` and `_VIDEO_FIELDS`.

The load-bearing assertion here is that each canonical name appears **exactly once**, and
the load-bearing consequence is that `technical.audio` mounts at one path for both the
`audio` and `video` profiles — which is the whole point.
"""

from __future__ import annotations

import re
from collections import Counter

import pytest
from domain.capability import rung_for_field_type
from domain.catalog import (
    CANONICAL_FIELDS,
    CORE_BLOCK_IDS,
    PROFILES,
    SYSTEM_BLOCKS,
    CatalogField,
    block_by_id,
    block_by_namespace,
    field_by_id,
    profile_by_name,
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
                    "field_ids": ["fld-not-in-the-catalog"],
                }
            )


# --------------------------------------------------------------------------- #
# The core block set, seeded once and mounted by every profile
# --------------------------------------------------------------------------- #


class TestTheCoreBlockSet:
    def test_it_is_the_three_blocks_d22_11_names(self) -> None:
        namespaces = {block_by_id(bid).namespace for bid in CORE_BLOCK_IDS}
        assert namespaces == {"descriptive.base", "technical.general", "provenance.probe"}

    def test_every_media_profile_mounts_it(self) -> None:
        """Seeded once, mounted by every profile — the concrete form of the duplication this
        redesign exists to remove."""
        for profile in PROFILES:
            assert set(CORE_BLOCK_IDS) <= set(profile.mounted_block_ids), profile.name

    def test_only_video_audio_and_image_add_a_media_block(self) -> None:
        """11.1's scope, now that the embedded facets have landed.

        `document` appears here carrying no *media* block: its only non-core mount is
        `embedded.xmp`, because XMP rides in PDFs. So the set is filtered to asset-scope
        blocks — the media block is the asset-whole statement, and a representation-scope
        facet is a different kind of block that this assertion is not about.
        """
        with_extra = {
            p.name
            for p in PROFILES
            if {m.block_id for m in p.mounts if block_by_id(m.block_id).scope == "asset"}
            - set(CORE_BLOCK_IDS)
        }
        # timed_text mounts subtitle.summary — the asset-whole statement about a
        # subtitle FILE, the same kind of mount technical.video is for a video.
        # model mounts technical.model; project does too, for the Blender projects whose
        # pipeline measures the scene they convert to.
        assert with_extra == {"video", "audio", "image", "timed_text", "model", "project"}

    def test_only_image_audio_and_document_add_an_embedded_facet(self) -> None:
        """The complement of the above, so the two mount kinds are pinned separately.

        `video` is deliberately absent: nothing here reads EXIF out of a video container.
        """
        with_facet = {
            p.name
            for p in PROFILES
            if any(block_by_id(m.block_id).scope == "representation" for m in p.mounts)
        }
        assert with_facet == {"image", "audio", "document"}

    def test_descriptive_base_mounts_at_the_root(self) -> None:
        """Title/description/tags are what the asset IS, not a sub-object about it — and
        `path: ""` is what makes the compiler emit them via `allOf`."""
        audio = profile_by_name("audio")
        root = [m for m in audio.mounts if m.block_id == _ns("descriptive.base")]
        assert root[0].path == ""

    def test_an_unknown_profile_name_raises(self) -> None:
        """Refused rather than defaulted to `other`: a typo silently compiling the
        fallback would produce a valid artifact describing the wrong media type."""
        with pytest.raises(KeyError):
            profile_by_name("vidoe")


class TestVideoGainsReachableAudio:
    def test_video_mounts_technical_audio(self) -> None:
        """11.1's motivating AC. Today `_VIDEO_FIELDS` has no audio at all, so a video's
        sample rate is unreachable and "which assets have 48 kHz audio" cannot include
        videos."""
        assert _ns("technical.audio") in profile_by_name("video").mounted_block_ids

    def test_it_mounts_at_the_SAME_path_the_audio_profile_uses(self) -> None:
        """The whole point: one path, one term query — not an OR across two field names
        that rots the moment a third media type appears."""

        def audio_path(name: str) -> str:
            profile = profile_by_name(name)
            return next(m.path for m in profile.mounts if m.block_id == _ns("technical.audio"))

        assert audio_path("video") == audio_path("audio") == "technical.audio"

    def test_it_is_not_nested_under_the_video_block(self) -> None:
        """`technical.video.audio` would be a second place audio lives and would defeat
        the purpose."""
        path = next(
            m.path for m in profile_by_name("video").mounts if m.block_id == _ns("technical.audio")
        )
        assert not path.startswith("technical.video")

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

    def test_it_is_mounted_alongside_technical_general(self) -> None:
        audio = profile_by_name("audio")
        paths = {m.block_id: m.path for m in audio.mounts}
        assert paths[_ns("provenance.probe")] == "provenance.probe"
        assert paths[_ns("technical.general")] == "technical.general"

    def test_it_is_sealed(self) -> None:
        """Run facts are the platform's; a tenant extending them would be adding to a
        record of what a tool did."""
        assert block_by_namespace("provenance.probe").extension_slot is None


class TestExtensionSlots:
    def test_every_other_system_block_has_one(self) -> None:
        """A tenant reaches a system block through its declared slot and nowhere else,
        which is what keeps the disjoint-namespace property true and makes platform
        field additions unconditionally safe."""
        for block in SYSTEM_BLOCKS:
            if block.block_id == _ns("provenance.probe"):
                continue
            # The four embedded-standards facets are sealed for a different reason than
            # `provenance.probe`: a standard's field set is defined by the standard, so a
            # tenant-extended EXIF would carry a tag no reader outside this platform knows.
            if block.namespace.startswith("embedded."):
                assert block.extension_slot is None, block.namespace
                continue
            assert block.extension_slot == "ext", block.namespace

    def test_the_audio_block_keeps_its_shipped_major(self) -> None:
        """Renumbering it to 1 here would make the catalog disagree with every stored
        mount that pins `technical.audio@3`."""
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
                generate_namespace_mapping(declarations, extension_slot=block.extension_slot)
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


class TestProfilesAreMediaTypes:
    """A profile is selected by an asset's ``mediaType``. One whose axis value is not a media
    type is dead on arrival — it seeds, compiles and indexes, and no asset ever resolves to it.
    ``design`` and ``code`` lived that way from the media-type migration until they were
    removed; this keeps the next one from doing the same."""

    def test_every_profile_names_a_real_media_type(self) -> None:
        # The asset storage enum, which `test_axes.py` pins against `assets/domain/models.py`.
        media_type_values = {
            "video", "audio", "image", "timed_text", "document",
            "project", "model", "data", "archive", "other",
        }  # fmt: skip

        stray = {p.name for p in PROFILES if p.axis_value not in media_type_values}
        assert stray == set(), f"profiles no asset can resolve to: {sorted(stray)}"

    def test_one_profile_per_media_type_at_most(self) -> None:
        values = [p.axis_value for p in PROFILES]
        assert len(values) == len(set(values))


class TestRetiredProfiles:
    """``RETIRED_PROFILES`` is the ONE way a profile leaves the catalog. These keep it honest."""

    def test_a_retired_id_is_never_reused_by_an_active_profile(self) -> None:
        from domain.catalog import RETIRED_PROFILES

        reused = {r.profile_id for r in RETIRED_PROFILES} & {p.profile_id for p in PROFILES}
        assert reused == set(), (
            f"active profiles reuse retired ids {sorted(reused)} — a retired id is reserved "
            "forever; mint a new one"
        )

    def test_retired_ids_are_well_formed_and_unique(self) -> None:
        from domain.catalog import RETIRED_PROFILES

        ids = [r.profile_id for r in RETIRED_PROFILES]
        assert len(ids) == len(set(ids))
        for r in RETIRED_PROFILES:
            assert re.fullmatch(
                r"prf-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
                r.profile_id,
            ), r
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", r.retired_on), r
            assert r.reason.strip(), f"{r.name}: say why it was retired"

    def test_the_first_retirements_are_recorded(self) -> None:
        from domain.catalog import RETIRED_PROFILES

        assert {r.name for r in RETIRED_PROFILES} >= {"design", "code"}


class TestEveryCatalogEnumIsWritable:
    """Every enum in the V2 catalog compiled to ``enum: []`` — open ones because an absent
    value set compiled to an empty one, closed ones because their values were dropped on the
    way to the compiler. ``enum: []`` matches nothing, so each such field was unwritable the
    moment compiled validation ran. Checked over the whole compiled catalog, not a sample."""

    def _enum_schemas(self):
        from tests.schema._catalog_records import compile_catalog_composition

        found = {}
        for profile in PROFILES:
            artifact = compile_catalog_composition(profile_ids=[profile.name])
            for key, block in artifact["$defs"].items():
                for name, schema in (block.get("properties") or {}).items():
                    found[f"{key.split('@')[0]}.{name}"] = schema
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
