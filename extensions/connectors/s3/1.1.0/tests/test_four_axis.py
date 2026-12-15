from src.classifier import _to_three_axis
from src.four_axis import to_classification

# ---------------------------------------------------------------------------
# classifier._to_three_axis — maps the internal detection to the three-axis shape
# (mediaType × format × grouping; no legacy major_type/is_sidecar output).
# ---------------------------------------------------------------------------


def test_video_standalone():
    c = _to_three_axis(
        {
            "major_type": "video",
            "subtype": "video/mp4",
            "container_format": "mov,mp4,m4a",
            "guessed_extension_type": "mp4",
        }
    )
    assert c["mediaType"] == "video"
    assert c["format"] == "mov,mp4,m4a"  # container_format preferred
    assert c["grouping"] == "standalone"
    assert "groupKey" not in c
    # legacy fields are never emitted
    assert "major_type" not in c
    assert "is_sidecar" not in c
    assert "is_package_root" not in c


def test_format_falls_back_to_subtype_then_extension():
    c = _to_three_axis(
        {
            "major_type": "image",
            "subtype": "image/jpeg",
            "guessed_extension_type": "jpg",
        }
    )
    assert c["format"] == "jpeg"
    c2 = _to_three_axis(
        {"major_type": "image", "subtype": "", "guessed_extension_type": "png"}
    )
    assert c2["format"] == "png"


def test_caption_sidecar_is_caption_companion():
    c = _to_three_axis(
        {
            "major_type": "metadata",
            "subtype": "captions",
            "is_sidecar": True,
            "sidecar_type": "captions",
            "primary_key_hint": "clip.mp4",
            "guessed_extension_type": "srt",
        }
    )
    assert c["mediaType"] == "timed_text"
    assert c["grouping"] == "companion"
    assert c["groupKey"] == "clip.mp4"


def test_descriptive_sidecar_is_other_companion():
    c = _to_three_axis(
        {
            "major_type": "metadata",
            "subtype": "descriptive_metadata",
            "is_sidecar": True,
            "sidecar_type": "descriptive_metadata",
            "primary_key_hint": "clip.mp4",
        }
    )
    assert c["mediaType"] == "other"
    assert c["grouping"] == "companion"


def test_package_root_is_other_package_root():
    c = _to_three_axis(
        {
            "major_type": "package",
            "subtype": "imf_cpl",
            "is_package_root": True,
            "is_multi_file": True,
            "package_key_hint": "imf/title/",
        }
    )
    assert c["mediaType"] == "other"
    assert c["grouping"] == "package_root"
    assert c["groupKey"] == "imf/title/"


def test_mxf_member_is_package_member():
    c = _to_three_axis(
        {
            "major_type": "video",
            "subtype": "video/mxf",
            "is_multi_file": True,
            "guessed_extension_type": "mxf",
        }
    )
    assert c["mediaType"] == "video"
    assert c["grouping"] == "package_member"


def test_project_passthrough():
    c = _to_three_axis({"major_type": "project", "subtype": "adobe_premiere_project"})
    assert c["mediaType"] == "project"
    assert c["format"] == "adobe_premiere_project"


def test_model_subtype_maps_to_model_media_type():
    """MIME-prefix fallback: when nothing resolved a major type, a ``model/*``
    subtype still lands mediaType "model".

    The major type is deliberately left unresolved here — an explicit one (even
    the deliberate "other" of ``.mtl``, see
    ``test_classifier.test_mtl_extension_is_not_a_document``) takes precedence
    over the prefix, so passing "other" would test the opposite path."""
    c = _to_three_axis(
        {
            "major_type": "",
            "subtype": "model/gltf-binary",
            "guessed_extension_type": "glb",
        }
    )
    assert c["mediaType"] == "model"


# ---------------------------------------------------------------------------
# four_axis.to_classification — selects the contract subset (drops diagnostics).
# ---------------------------------------------------------------------------


def test_to_classification_selects_contract_subset():
    full = {
        "mediaType": "video",
        "format": "mp4",
        "grouping": "standalone",
        "mimeType": "video/mp4",
        "confidence": "high",
        "video_codec": "h264",
    }
    out = to_classification(full)
    assert out == {"mediaType": "video", "format": "mp4", "grouping": "standalone"}
    # diagnostics are dropped
    assert "mimeType" not in out
    assert "video_codec" not in out


def test_to_classification_includes_group_key_when_present():
    out = to_classification(
        {
            "mediaType": "other",
            "format": "cpl",
            "grouping": "package_root",
            "groupKey": "imf/t/",
        }
    )
    assert out["groupKey"] == "imf/t/"


def test_to_classification_defaults_on_empty():
    out = to_classification({})
    assert out == {"mediaType": "other", "format": None, "grouping": "standalone"}
