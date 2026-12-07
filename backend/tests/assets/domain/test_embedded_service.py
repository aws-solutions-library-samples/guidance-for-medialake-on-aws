"""Tests for embedded standards-block domain logic."""

import json

from domain.embedded_service import build_block_rows, chunk_field_index, flatten_standard

# ---------------------------------------------------------------------------
# Flattening
# ---------------------------------------------------------------------------


def test_flatten_nested_dicts_and_lists_with_dot_paths():
    payload = {
        "Image": {"Make": "Canon", "Lens": {"ID": "RF50", "FNumber": 1.8}},
        "Tracks": [{"Format": "AVC"}, {"Format": "AAC"}],
    }

    index = flatten_standard(payload)

    by_path = {f["path"]: f["value"] for f in index}
    assert by_path["Image.Make"] == "Canon"
    assert by_path["Image.Lens.ID"] == "RF50"
    assert by_path["Image.Lens.FNumber"] == "1.8"  # stringified
    assert by_path["Tracks.0.Format"] == "AVC"
    assert by_path["Tracks.1.Format"] == "AAC"


def test_flatten_stringifies_and_preserves_document_order():
    index = flatten_standard({"a": 1, "b": None, "c": True})

    assert [f["path"] for f in index] == ["a", "b", "c"]
    assert [f["value"] for f in index] == ["1", "", "True"]


def test_flatten_empty_payload_is_empty_index():
    assert flatten_standard({}) == []


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------


def test_chunks_respect_byte_budget():
    index = [{"path": f"F{i}", "value": "x" * 50} for i in range(40)]

    chunks = chunk_field_index(index, max_bytes=500)

    assert len(chunks) > 1
    for chunk in chunks:
        assert len(json.dumps(chunk)) <= 500 + 80  # budget + one-field slack
    # nothing lost, order preserved
    flat = [f for chunk in chunks for f in chunk]
    assert flat == index


def test_single_oversized_field_lands_alone_never_dropped():
    index = [{"path": "big", "value": "x" * 1000}, {"path": "small", "value": "y"}]

    chunks = chunk_field_index(index, max_bytes=100)

    assert chunks[0] == [index[0]]
    assert chunks[1] == [index[1]]


def test_empty_index_yields_no_parts():
    assert chunk_field_index([], max_bytes=100) == []


# ---------------------------------------------------------------------------
# Block rows
# ---------------------------------------------------------------------------


def test_build_block_rows_meta_and_parts():
    meta, parts = build_block_rows(
        "makernotes",
        "ver-3",
        {"Lens": {"ID": "RF50"}, "Focus": "AF"},
        run_id="exec-1",
        node_id="image-metadata-extract",
        max_part_bytes=60,
    )

    assert meta["standard"] == "makernotes"
    assert meta["version_id"] == "ver-3"
    assert "version" not in meta
    assert meta["field_count"] == 2
    assert meta["parts"] == len(parts) == 2  # tiny budget forces a split
    assert meta["created_by_run_id"] == "exec-1"
    assert meta["model_id"] == "image-metadata-extract"
    assert parts[0]["part"] == 0 and parts[1]["part"] == 1
    assert all(p["standard"] == "makernotes" for p in parts)
    assert all(p["version_id"] == "ver-3" for p in parts)


def test_build_block_rows_empty_standard_counts_zero():
    meta, parts = build_block_rows("iptc", "ver-1", {})

    assert meta["field_count"] == 0
    assert meta["parts"] == 0
    assert parts == []


# ---------------------------------------------------------------------------
# Pin-sets + summary assembly
# ---------------------------------------------------------------------------


def test_resolve_pin_set_defaults_override_and_unknown():
    from domain.embedded_pinsets import PLATFORM_PIN_SETS, resolve_pin_set

    assert resolve_pin_set("exif") == PLATFORM_PIN_SETS["exif"]
    assert resolve_pin_set("transcription") == (
        "schema",
        "document_kind",
        "language",
        "language_confidence",
        "duration_seconds",
        "cue_count",
        "sentence_count",
        "word_count",
        "speaker_count",
        "has_word_timings",
        "has_speaker_labels",
        "confidence_coverage",
        "confidence_method",
        "source_representation_id",
        "speech_representation_id",
        "sibling_representation_id",
        "sha256",
    )
    # override wins WHOLESALE (the tenant's declaration, not a merge)
    assert resolve_pin_set("exif", {"exif": ["Only.This"]}) == ("Only.This",)
    # unknown standard → no ★ row, honest
    assert resolve_pin_set("banana") == ()


def test_extract_key_fields_sparse_first_match():
    from domain.embedded_service import extract_key_fields

    fields = [
        {"path": "Image.Make", "value": "Canon"},
        {"path": "Image.Make", "value": "SecondIgnored"},
        {"path": "Noise", "value": "x"},
    ]

    found = extract_key_fields(fields, ("Image.Make", "Photo.Missing"))

    assert found == {"Image.Make": "Canon"}  # missing pin omitted, first match wins


def test_build_rep_summary_skips_block_read_for_pinless_standards():
    from domain.embedded_service import build_rep_summary

    loads: list[str] = []

    def loader(standard):
        loads.append(standard)
        return {"fields": [{"path": "Image.Make", "value": "Canon"}]}

    def pins(standard):
        return ("Image.Make",) if standard == "exif" else ()

    summary = build_rep_summary(
        {
            "representation_id": "rep1",
            "purposes": ["master"],
            "current_version_id": "ver-2",
            "size_bytes": 100,
        },
        [
            {"standard": "exif", "field_count": 40},
            {"standard": "weird", "field_count": 7},
        ],
        loader,
        pins,
    )

    assert loads == ["exif"]  # pinless standard never loads its block
    groups = {g["standard"]: g for g in summary["groups"]}
    assert groups["exif"]["key_fields"] == {"Image.Make": "Canon"}
    assert groups["exif"]["count"] == 40
    assert groups["weird"]["key_fields"] == {}
    assert summary["file"] == {"version_id": "ver-2", "size_bytes": 100, "structure": None}
    assert summary["purposes"] == ["master"]


# ---------------------------------------------------------------------------
# Registry search + paging
# ---------------------------------------------------------------------------


def _blocks():
    return [
        {
            "standard": "makernotes",
            "fields": [
                {"path": "Lens.ID", "value": "RF50"},
                {"path": "Lens.Serial", "value": "123"},
                {"path": "FocusMode", "value": "AF-C"},
            ],
        },
        {
            "standard": "exif",
            "fields": [
                {"path": "Image.Make", "value": "Canon"},
                {"path": "Photo.LensModel", "value": "RF 50mm"},
            ],
        },
    ]


def test_registry_q_matches_path_and_value_case_insensitive():
    from domain.embedded_service import search_registry

    # path hits, case-insensitive: Lens.ID + Lens.Serial + Photo.LensModel
    assert search_registry(_blocks(), q="LENS")["total"] == 3
    # value hit: "Canon" (Image.Make's value) — path contains no "canon"
    result = search_registry(_blocks(), q="canon")
    assert result["total"] == 1
    assert result["items"][0]["path"] == "Image.Make"


def test_registry_q_group_counts_are_matching_counts():
    from domain.embedded_service import search_registry

    result = search_registry(_blocks(), q="lens")

    groups = {g["standard"]: g["count"] for g in result["groups"]}
    assert groups == {"exif": 1, "makernotes": 2}
    assert result["total"] == 3
    assert all("lens" in (i["path"] + i["value"]).lower() for i in result["items"])


def test_registry_without_q_full_counts_in_standard_order():
    from domain.embedded_service import search_registry

    result = search_registry(_blocks())

    assert [g["standard"] for g in result["groups"]] == ["exif", "makernotes"]
    assert {g["standard"]: g["count"] for g in result["groups"]} == {
        "exif": 2,
        "makernotes": 3,
    }
    assert result["total"] == 5
    # stream order: exif items first (standard sort), then makernotes
    assert result["items"][0]["standard"] == "exif"


def test_registry_offset_paging():
    from domain.embedded_service import search_registry

    page1 = search_registry(_blocks(), offset=0, limit=2)
    page2 = search_registry(_blocks(), offset=page1["next_offset"], limit=2)
    page3 = search_registry(_blocks(), offset=page2["next_offset"], limit=2)

    assert [len(p["items"]) for p in (page1, page2, page3)] == [2, 2, 1]
    assert page3["next_offset"] is None
    all_paths = [i["path"] for p in (page1, page2, page3) for i in p["items"]]
    assert len(all_paths) == 5 and len(set(all_paths)) == 5


def test_registry_empty_blocks():
    from domain.embedded_service import search_registry

    result = search_registry([])

    assert result == {"groups": [], "items": [], "total": 0, "next_offset": None}
