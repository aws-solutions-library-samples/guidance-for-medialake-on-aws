"""Named fields drawn from a standard's raw tags (MediaInfo and EXIF fixtures)."""

from unittest.mock import MagicMock

from domain.embedded_named_fields import (
    block_from_artifact,
    coerce_value,
    exposure_text,
    named_for_standard,
    read_path,
)
from domain.schema_validator import CompiledArtifact
from infra.schema_validator_adapter import CompiledSchemaValidator


def _artifact(block_id, properties, tags, *, version="1.0.0", open_=True):
    capabilities = {
        f"{block_id}:fld-{name}": {
            "name": name,
            **({"sourceTag": tags[name]} if name in tags else {}),
        }
        for name in properties
    }
    schema = {
        "type": "object",
        "properties": {name: {"type": kind} for name, kind in properties.items()},
        "x-medialake-capabilities": capabilities,
    }
    if not open_:
        schema["unevaluatedProperties"] = False
    return CompiledArtifact(
        schema_id=block_id,
        major=1,
        resolved_version=version,
        content_hash=f"h-{block_id}",
        compiled_schema=schema,
    )


_VALIDATOR = CompiledSchemaValidator(schema_client=MagicMock())


def _validate(artifact, namespace, payload):
    return _VALIDATOR.validate_payload_against_artifact(artifact, namespace, payload)


_GENERAL = block_from_artifact(
    "technical.general",
    _artifact(
        "blk-general",
        {"fileSize": "integer", "container": "string", "duration": "number"},
        {
            "fileSize": "mediainfo:general.file_size_bytes",
            "container": "mediainfo:general.format",
            "duration": "mediainfo:general.duration_seconds",
        },
    ),
)
_VIDEO = block_from_artifact(
    "technical.video",
    _artifact(
        "blk-video",
        {"width": "integer", "height": "integer", "codec": "string", "frameRate": "number"},
        {
            "width": "mediainfo:video.width",
            "height": "mediainfo:video.height",
            "codec": "mediainfo:video.format",
            "frameRate": "mediainfo:video.frame_rate",
        },
        version="1.2.0",
    ),
)
_AUDIO = block_from_artifact(
    "technical.audio",
    _artifact(
        "blk-audio",
        {"channels": "integer", "sampleRate": "integer", "loudnessLufs": "number"},
        {"channels": "mediainfo:audio.0.channels", "sampleRate": "mediainfo:audio.0.sampling_rate"},
    ),
)
_EXIF = block_from_artifact(
    "embedded.exif",
    _artifact(
        "blk-exif",
        {
            "make": "string",
            "fNumber": "number",
            "isoSpeedRatings": "integer",
            "dateTimeOriginal": "string",
        },
        {
            "make": "exif:exif-ifd0-Make",
            "fNumber": "exif:exif-ifd2-FNumber",
            "isoSpeedRatings": "exif:exif-ifd2-ISOSpeedRatings",
            "dateTimeOriginal": "exif:exif-ifd2-DateTimeOriginal",
        },
    ),
)
_BLOCKS = [_GENERAL, _VIDEO, _AUDIO, _EXIF]

_MEDIAINFO = {
    "general": {"format": "MPEG-4", "file_size_bytes": 1048576, "duration_seconds": 12.5},
    "video": {"width": 1920, "height": 1080, "format": "AVC", "frame_rate": 29.97},
    "audio": [{"channels": 2, "sampling_rate": 48000}, {"channels": 6, "sampling_rate": 44100}],
}


def test_a_mediainfo_event_fills_the_three_technical_blocks_on_one_row():
    named, versions = named_for_standard("mediainfo", _MEDIAINFO, _BLOCKS, _validate)

    assert named["technical.general"] == {
        "fileSize": 1048576,
        "container": "MPEG-4",
        "duration": 12.5,
    }
    assert named["technical.video"] == {
        "width": 1920,
        "height": 1080,
        "codec": "AVC",
        "frameRate": 29.97,
    }
    assert named["technical.audio"] == {"channels": 2, "sampleRate": 48000}  # first audio stream
    assert "embedded.exif" not in named
    assert versions["technical.video"] == "1.2.0"
    assert versions["technical.general"] == "1.0.0"


def test_numbers_stay_numbers():
    named, _ = named_for_standard("mediainfo", _MEDIAINFO, _BLOCKS, _validate)

    assert isinstance(named["technical.video"]["width"], int)
    assert isinstance(named["technical.video"]["frameRate"], float)


def test_a_bad_value_drops_one_key_only():
    payload = {"video": {"width": "wide", "height": 1080, "format": "AVC"}}

    named, _ = named_for_standard("mediainfo", payload, _BLOCKS, _validate)

    assert named["technical.video"] == {"height": 1080, "codec": "AVC"}


def test_a_block_with_nothing_to_keep_is_absent():
    named, versions = named_for_standard(
        "mediainfo", {"video": {"width": "wide"}}, _BLOCKS, _validate
    )

    assert "technical.video" not in named
    assert "technical.video" not in versions


def test_a_missing_path_leaves_the_field_empty():
    named, _ = named_for_standard("mediainfo", {"general": {"format": "MXF"}}, _BLOCKS, _validate)

    assert named == {"technical.general": {"container": "MXF"}}


def test_a_standard_no_block_names_fills_nothing():
    assert named_for_standard("iptc", {"Caption": "x"}, _BLOCKS, _validate) == ({}, {})


def test_exif_strings_become_typed_values():
    payload = {
        "exif-ifd0-Make": "Canon",
        "exif-ifd2-FNumber": "28/10",
        "exif-ifd2-ISOSpeedRatings": "400",
        "exif-ifd2-DateTimeOriginal": "2024:05:01 10:20:30",
    }

    named, versions = named_for_standard("exif", payload, _BLOCKS, _validate)

    assert named == {
        "embedded.exif": {
            "make": "Canon",
            "fNumber": 2.8,
            "isoSpeedRatings": 400,
            "dateTimeOriginal": "2024-05-01T10:20:30",
        }
    }
    assert versions == {"embedded.exif": "1.0.0"}


def test_a_closed_block_never_keeps_an_unnamed_key():
    closed = block_from_artifact(
        "technical.x",
        _artifact("blk-x", {"a": "integer"}, {"a": "mediainfo:a"}, open_=False),
    )

    named, _ = named_for_standard("mediainfo", {"a": 1, "b": 2}, [closed], _validate)

    assert named == {"technical.x": {"a": 1}}


def test_the_tags_come_off_the_capability_entries():
    assert dict(_VIDEO.tags)["width"] == "mediainfo:video.width"
    assert "loudnessLufs" not in _AUDIO.tags


def test_read_path_walks_dicts_and_list_positions():
    payload = {"audio": [{"format": "AAC"}, {"format": "MP3"}], "a": {"b": 1}}

    assert read_path(payload, "audio.1.format") == "MP3"
    assert read_path(payload, "a.b") == 1
    assert read_path(payload, "audio.5.format") is None
    assert read_path(payload, "audio.x") is None
    assert read_path(payload, "a.b.c") is None
    assert read_path(payload, "nope") is None


def test_coerce_value_only_touches_what_it_can_read():
    assert coerce_value("400", "integer") == 400
    assert coerce_value("1/200", "number") == 0.005
    assert coerce_value("f/2.8", "number") == 2.8
    # libvips prints an EXIF rational as "numerator denominator" with a space (seen on a
    # deployed stack: FNumber "28 10", ExposureTime "1 250"), and the node strips its
    # trailing type annotation.
    assert coerce_value("28 10", "number") == 2.8
    assert coerce_value("1 250", "number") == 0.004
    assert coerce_value("1 0", "number") == "1 0"
    assert coerce_value("1 250", "integer") == "1 250"
    assert coerce_value("1 250", "string") == "1 250"
    assert coerce_value("2.5", "integer") == "2.5"
    assert coerce_value("n/a", "number") == "n/a"
    assert coerce_value(3.0, "integer") == 3
    assert coerce_value("Canon", "string") == "Canon"


_EXPOSURE_BLOCK = block_from_artifact(
    "embedded.exif",
    _artifact(
        "blk-exposure",
        {"exposureTime": "string"},
        {"exposureTime": "exif:exif-ifd2-ExposureTime"},
    ),
)


def _stored_exposure(raw):
    named, _ = named_for_standard(
        "exif", {"exif-ifd2-ExposureTime": raw}, [_EXPOSURE_BLOCK], _validate
    )
    return named.get("embedded.exif", {}).get("exposureTime")


def test_an_exposure_with_a_space_and_with_a_slash_store_the_same_text():
    assert _stored_exposure("1 250") == "1/250"
    assert _stored_exposure("1/250") == "1/250"
    assert _stored_exposure("1 250") == _stored_exposure("1/250")


def test_an_exposure_is_stored_in_lowest_terms_and_a_whole_second_has_no_fraction():
    assert _stored_exposure("10 4") == "5/2"
    assert _stored_exposure("2 1") == "2"
    assert _stored_exposure("30/1") == "30"
    assert _stored_exposure("0.5") == "0.5"


def test_an_unreadable_exposure_is_left_out_not_stored_wrong():
    for bad in ("1 0", "1/0", "0 250", "fast", "-1 250", "1.5/250"):
        assert _stored_exposure(bad) is None, bad
    assert exposure_text(250) is None


def test_an_exposure_field_typed_number_keeps_seconds():
    block = block_from_artifact(
        "embedded.exif",
        _artifact(
            "blk-e2", {"exposureTime": "number"}, {"exposureTime": "exif:exif-ifd2-ExposureTime"}
        ),
    )
    named, _ = named_for_standard("exif", {"exif-ifd2-ExposureTime": "1 250"}, [block], _validate)
    assert named["embedded.exif"]["exposureTime"] == 0.004
