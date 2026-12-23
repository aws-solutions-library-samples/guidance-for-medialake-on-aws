"""The grammar of a field's ``source_tag``: ``<standard>:<path>``."""

from __future__ import annotations

import pytest
from domain.errors import SourceTagError
from domain.source_tag import parse_source_tag, validate_source_tag


@pytest.mark.parametrize(
    ("tag", "standard", "path"),
    [
        ("mediainfo:general.file_size_bytes", "mediainfo", "general.file_size_bytes"),
        ("mediainfo:audio.0.sampling_rate", "mediainfo", "audio.0.sampling_rate"),
        ("exif:exif-ifd0-Make", "exif", "exif-ifd0-Make"),
        ("a_b-c:x", "a_b-c", "x"),
    ],
)
def test_a_well_formed_tag_splits_into_standard_and_path(tag, standard, path) -> None:
    assert parse_source_tag(tag) == (standard, path)


@pytest.mark.parametrize(
    "tag",
    [
        "",
        "mediainfo",
        "mediainfo:",
        ":general.x",
        "MediaInfo:general.x",
        "1exif:x",
        "exif:a b",
        "exif:" + "a" * 257,
        "x" * 33 + ":a",
        "exif:a..b",
        "exif:.a",
        "exif:a.",
    ],
)
def test_a_malformed_tag_is_refused_with_schema_076(tag) -> None:
    with pytest.raises(SourceTagError) as caught:
        validate_source_tag(tag, scope="representation")
    assert caught.value.error_code == "SCHEMA-076"
    assert caught.value.status_code == 422


def test_the_longest_path_is_accepted() -> None:
    assert parse_source_tag("exif:" + "a" * 256)[1] == "a" * 256


@pytest.mark.parametrize("scope", ["asset", "entity", "collection", "relationship"])
def test_a_tag_on_a_block_that_is_not_per_file_is_refused(scope) -> None:
    with pytest.raises(SourceTagError) as caught:
        validate_source_tag("exif:exif-ifd0-Make", scope=scope)
    assert caught.value.error_code == "SCHEMA-076"
    assert "representation" in str(caught.value)


def test_none_is_always_fine() -> None:
    validate_source_tag(None, scope="asset")


# --- The shipped catalog: which blocks are per-file and which tags they carry ------------------


def test_the_per_file_blocks_are_the_embedded_facets_and_three_technical_blocks() -> None:
    from domain.catalog import EMBEDDED_BLOCK_IDS, REPRESENTATION_BLOCK_IDS, block_by_namespace

    per_file = {
        block_by_namespace(n).block_id
        for n in (
            "embedded.exif",
            "embedded.iptc",
            "embedded.xmp",
            "embedded.id3",
            "technical.general",
            "technical.video",
            "technical.audio",
        )
    }
    assert set(REPRESENTATION_BLOCK_IDS) == per_file
    assert len(EMBEDDED_BLOCK_IDS) == 4
    for namespace in ("technical.general", "technical.video", "technical.audio"):
        block = block_by_namespace(namespace)
        assert block.scope == "representation"
        assert block.instance_versioned is False
        assert block.presentation_group == "technical"
    assert block_by_namespace("technical.model").scope == "asset"
    assert block_by_namespace("technical.image").scope == "asset"


def _tags(namespace: str) -> dict[str, str]:
    from domain.catalog import block_by_namespace, field_by_id

    return {
        field_by_id(ref.field_id).name: ref.source_tag
        for ref in block_by_namespace(namespace).field_refs
        if ref.source_tag
    }


def test_technical_general_is_filled_from_mediainfo_general() -> None:
    assert _tags("technical.general") == {
        "fileSize": "mediainfo:general.file_size_bytes",
        "container": "mediainfo:general.format",
        "duration": "mediainfo:general.duration_seconds",
    }


def test_technical_video_and_audio_read_the_first_stream() -> None:
    video = _tags("technical.video")
    assert video["width"] == "mediainfo:video.width"
    assert video["aspectRatio"] == "mediainfo:video.display_aspect_ratio"
    assert len(video) == 9
    audio = _tags("technical.audio")
    assert audio["sampleRate"] == "mediainfo:audio.0.sampling_rate"
    assert all(tag.startswith("mediainfo:audio.0.") for tag in audio.values())


def test_exif_names_the_libvips_tags() -> None:
    tags = _tags("embedded.exif")
    assert tags["make"] == "exif:exif-ifd0-Make"
    assert len(tags) == 6


def test_blocks_without_an_extractor_carry_no_tag() -> None:
    for namespace in ("embedded.iptc", "embedded.xmp", "embedded.id3", "technical.image"):
        assert _tags(namespace) == {}, namespace


def test_the_compiled_artifact_carries_the_tag_on_capability_entries_and_fields() -> None:
    from domain.block_compiler import describe_block_fields, resolve_block_major

    from tests.schema._catalog_records import block_records_for, compile_catalog_block

    compiled = compile_catalog_block("technical.video")
    entries = {e["name"]: e for e in compiled["x-medialake-capabilities"].values()}
    assert entries["width"]["sourceTag"] == "mediainfo:video.width"
    assert "sourceTag" not in entries["timecodeStart"]
    block, version = block_records_for("technical.video")
    described = {f["name"]: f for f in describe_block_fields(resolve_block_major(block, version))}
    assert described["width"]["sourceTag"] == "mediainfo:video.width"
    assert "sourceTag" not in described["timecodeStart"]


def test_the_technical_blocks_map_their_named_fields_onto_the_asset_document() -> None:
    """The reconcile generates ``metadata.technical.*`` from the blocks: a per-file block maps
    onto the asset document, and each named field with an index flag gets a typed path. A named
    field with no flag (``timecodeStart``) is stored only, so it has no path."""
    from domain.content_mappings import document_kind, mapping_item
    from domain.indexing import effective_flags

    from tests.schema._catalog_records import block_records_for

    for namespace in ("technical.general", "technical.video", "technical.audio"):
        block, version = block_records_for(namespace)
        assert document_kind(block) == "asset"
        item = mapping_item(block, "asset", [version])
        floors = {field.field_id: field.capability_floor for field in version.field_snapshot}
        flagged = {
            ref.name
            for ref in version.fields
            if any(effective_flags(floors[ref.field_id], None).values())
        }
        assert flagged, namespace
        assert flagged == set(item["mapping"]["properties"]), namespace
        assert {f"{namespace}.{name}" for name in flagged} == set(item["flaggedPaths"])
    _, video_version = block_records_for("technical.video")
    assert "timecodeStart" in {ref.name for ref in video_version.fields}
    assert (
        "timecodeStart"
        not in mapping_item(*_block_and_versions("technical.video"))["mapping"]["properties"]
    )
    video = mapping_item(*_block_and_versions("technical.video"))
    assert video["mapping"]["properties"]["width"]["type"] == "long"
    assert video["flaggedPaths"]["technical.video.width"]["filterable"] is True


def _block_and_versions(namespace: str):
    from tests.schema._catalog_records import block_records_for

    block, version = block_records_for(namespace)
    return block, "asset", [version]
