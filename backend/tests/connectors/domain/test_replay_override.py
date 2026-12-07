"""Modify-replay override validation + application (pure)."""

import pytest

from connectors.domain.replay_override import (
    OVERRIDES_KEY,
    OverrideError,
    apply_overrides_to_event,
    merge_classification,
    validate_overrides,
)


class TestValidateOverrides:
    def test_valid_classification_override_normalizes(self):
        out = validate_overrides(
            classification={
                "mediaType": "video",
                "format": "mxf",
                "grouping": "standalone",
                "extra": "drop",
            }
        )
        assert out["classification"] == {
            "mediaType": "video",
            "format": "mxf",
            "grouping": "standalone",
        }

    def test_valid_dedup_override(self):
        assert validate_overrides(dedup={"strategy": "link_and_review"}) == {
            "dedup": {"strategy": "link_and_review"}
        }

    def test_invalid_media_type_raises(self):
        with pytest.raises(OverrideError, match="mediaType"):
            validate_overrides(classification={"mediaType": "hologram"})

    def test_invalid_grouping_raises(self):
        with pytest.raises(OverrideError, match="grouping"):
            validate_overrides(classification={"grouping": "blob"})

    def test_invalid_dedup_strategy_raises(self):
        with pytest.raises(OverrideError, match="dedup"):
            validate_overrides(dedup={"strategy": "yolo"})

    def test_empty_override_raises(self):
        with pytest.raises(OverrideError):
            validate_overrides()

    def test_open_format_is_accepted(self):
        out = validate_overrides(classification={"format": "some-new-format"})
        assert out["classification"] == {"format": "some-new-format"}


class TestApplyOverrides:
    def test_embeds_override_and_preserves_original(self):
        original = {"detail": {"bucket": {"name": "b"}, "object": {"key": "k"}}}
        modified = apply_overrides_to_event(original, {"dedup": {"strategy": "prevent"}})
        assert modified[OVERRIDES_KEY] == {"dedup": {"strategy": "prevent"}}
        # Original is not mutated.
        assert OVERRIDES_KEY not in original

    def test_accepts_json_string_original(self):
        modified = apply_overrides_to_event('{"detail": {}}', {"dedup": {"strategy": "merge"}})
        assert modified[OVERRIDES_KEY]["dedup"]["strategy"] == "merge"

    def test_missing_original_raises(self):
        with pytest.raises(OverrideError):
            apply_overrides_to_event(None, {"dedup": {"strategy": "merge"}})


class TestMergeClassification:
    def test_override_axes_win(self):
        base = {"mediaType": "document", "format": "pdf", "grouping": "standalone"}
        merged = merge_classification(base, {"mediaType": "image", "format": "tiff"})
        assert merged["mediaType"] == "image"
        assert merged["format"] == "tiff"
        assert merged["grouping"] == "standalone"  # untouched

    def test_no_override_returns_base(self):
        base = {"mediaType": "video"}
        assert merge_classification(base, None) == base
