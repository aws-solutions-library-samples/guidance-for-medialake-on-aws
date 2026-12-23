"""A representation read declares the unit of each quantity on its ``technical`` map.

The map's keys are free: each producing node picks its own. The read returns
``technicalFormats`` (``{key: {type, unit}}``) built from one declared table, so a screen formats
a size, a duration or a bit rate by its unit and never by its name.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from domain.technical import TECHNICAL_KEY_FORMATS, technical_formats

from models import RepresentationResponse

_SPEC = Path(__file__).resolve().parents[3] / "docs" / "api" / "schema.yaml"


def _read(technical: dict) -> dict:
    rep = RepresentationResponse.model_validate(
        {"representation_id": "rep-1", "technical": technical}
    )
    return rep.model_dump(mode="json", by_alias=True)


def test_the_probe_samples_keys_get_their_declared_unit() -> None:
    wire = _read(
        {
            "size_bytes": 21353516,
            "file_size_bytes": 324868364,
            "duration_seconds": 1334.53,
            "bit_rate_kbps": 128,
            "bitrate_kbps": 8000,
            "bytes_read": 16777216,
            "interval_seconds": 1,
            "cue_count": 1335,
            "frame_count": 1335,
            "sentence_count": 294,
            "speaker_count": 6,
            "word_count": 4297,
            "sample_rate": 48000,
        }
    )
    formats = wire["technicalFormats"]
    assert formats["size_bytes"] == {"type": "integer", "unit": "bytes"}
    assert formats["file_size_bytes"]["unit"] == "bytes"
    assert formats["bytes_read"]["unit"] == "bytes"
    assert formats["duration_seconds"] == {"type": "number", "unit": "seconds"}
    assert formats["interval_seconds"]["unit"] == "seconds"
    assert formats["bit_rate_kbps"]["unit"] == "kbps"
    assert formats["bitrate_kbps"]["unit"] == "kbps"
    assert formats["sample_rate"]["unit"] == "Hz"
    for counter in ("cue_count", "frame_count", "sentence_count", "speaker_count", "word_count"):
        assert formats[counter] == {"type": "integer", "unit": "plain"}


def test_a_camel_case_stored_key_is_matched_and_keyed_as_stored() -> None:
    formats = technical_formats({"fileSizeBytes": 5, "bytesRead": 3, "durationSeconds": 2.5})
    assert formats == {
        "fileSizeBytes": {"type": "integer", "unit": "bytes"},
        "bytesRead": {"type": "integer", "unit": "bytes"},
        "durationSeconds": {"type": "number", "unit": "seconds"},
    }


def test_an_unlisted_key_and_a_nested_value_have_no_declared_format() -> None:
    formats = technical_formats(
        {"codec": "mp3", "weight": 12, "general": {"duration_seconds": 3}, "audio": []}
    )
    assert formats == {}


def test_a_name_that_only_looks_like_a_size_gets_nothing() -> None:
    """No name rule: ``weight_bytes`` is not declared, so it is not a size."""
    assert technical_formats({"weight_bytes": 10, "tempo_kbps": 3}) == {}


def test_a_representation_with_no_technical_map_has_empty_formats() -> None:
    assert _read({})["technicalFormats"] == {}


def test_every_declared_unit_is_in_the_contract_set() -> None:
    spec = yaml.safe_load(_SPEC.read_text(encoding="utf-8"))
    units = set(spec["components"]["schemas"]["FieldUnit"]["enum"])
    declared = {unit for _t, unit in TECHNICAL_KEY_FORMATS.values() if unit}
    assert declared <= units
    assert {t for t, _u in TECHNICAL_KEY_FORMATS.values()} <= {"integer", "number"}


def test_the_transcript_confidence_coverage_is_a_ratio_with_no_unit() -> None:
    """``build-diarization-output`` writes ``confidence_coverage`` in [0, 1] on the caption and
    transcript representations. It is a share, so a number with no unit: no unit in the closed
    set measures a ratio, and ``plain`` would claim digits to compare as written."""
    formats = technical_formats({"confidence_coverage": 0.97, "confidenceCoverage": 0.5})
    assert formats == {
        "confidence_coverage": {"type": "number", "unit": None},
        "confidenceCoverage": {"type": "number", "unit": None},
    }
    # A null coverage (no ASR probabilities supplied) is still declared: the key's type does
    # not depend on its value.
    assert _read({"confidence_coverage": None})["technicalFormats"] == {
        "confidence_coverage": {"type": "number", "unit": None}
    }
