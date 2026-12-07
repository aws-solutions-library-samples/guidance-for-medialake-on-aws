"""Tests for string_utils module — sanitize_filename, slugify, truncate, mask_sensitive, etc."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.string_utils import (
    case_insensitive_get,
    extract_file_extension,
    human_readable_size,
    mask_sensitive,
    mime_type_to_media_type,
    normalize_tags,
    safe_json_serialize,
    sanitize_filename,
    slugify,
    truncate,
)


class TestSanitizeFilename:
    """Test filename sanitization."""

    def test_normal_filename(self):
        assert sanitize_filename("photo.jpg") == "photo.jpg"

    def test_removes_path_separators(self):
        result = sanitize_filename("path/to\\file.txt")
        assert "/" not in result
        assert "\\" not in result

    def test_removes_dangerous_chars(self):
        result = sanitize_filename('file:*?"<>|.txt')
        assert all(c not in result for c in ':*?"<>|')

    def test_collapses_dots(self):
        result = sanitize_filename("file...txt")
        assert ".." not in result

    def test_empty_returns_unnamed(self):
        assert sanitize_filename("") == "unnamed"

    def test_dots_only_returns_unnamed(self):
        assert sanitize_filename("...") == "unnamed"

    def test_long_filename_truncated(self):
        long_name = "a" * 300 + ".jpg"
        result = sanitize_filename(long_name)
        assert len(result) <= 255

    def test_preserves_extension_on_truncation(self):
        long_name = "a" * 300 + ".jpg"
        result = sanitize_filename(long_name)
        assert result.endswith(".jpg")

    def test_collapses_underscores(self):
        result = sanitize_filename("file___name.txt")
        assert "___" not in result


class TestNormalizeTags:
    """Test tag normalization."""

    def test_lowercases_and_deduplicates(self):
        result = normalize_tags(["Photo", "photo", "VIDEO"])
        assert result == ["photo", "video"]

    def test_strips_whitespace(self):
        result = normalize_tags(["  tag1  ", "tag2"])
        assert result == ["tag1", "tag2"]

    def test_removes_empty(self):
        result = normalize_tags(["", "  ", "valid"])
        assert result == ["valid"]

    def test_sorted(self):
        result = normalize_tags(["zebra", "apple"])
        assert result == ["apple", "zebra"]


class TestTruncate:
    """Test string truncation."""

    def test_short_string_unchanged(self):
        assert truncate("hello", 10) == "hello"

    def test_truncates_with_suffix(self):
        assert truncate("hello world", 8) == "hello..."

    def test_custom_suffix(self):
        assert truncate("hello world", 8, suffix="~") == "hello w~"


class TestMaskSensitive:
    """Test sensitive string masking."""

    def test_masks_long_string(self):
        result = mask_sensitive("my-secret-key-1234")
        assert result.endswith("1234")
        assert result.startswith("****")

    def test_short_string_fully_masked(self):
        assert mask_sensitive("abc") == "***"

    def test_empty_string(self):
        assert mask_sensitive("") == ""

    def test_custom_visible_chars(self):
        result = mask_sensitive("abcdefgh", visible_chars=2)
        assert result == "******gh"


class TestSlugify:
    """Test URL slug generation."""

    def test_basic(self):
        assert slugify("Hello World") == "hello-world"

    def test_special_chars(self):
        assert slugify("My Collection! #1") == "my-collection-1"

    def test_unicode(self):
        result = slugify("Café Résumé")
        assert result == "cafe-resume"


class TestSafeJsonSerialize:
    """Test JSON serialization with special types."""

    def test_datetime(self):
        dt = datetime(2025, 1, 15, 10, 30, tzinfo=UTC)
        result = json.loads(safe_json_serialize({"ts": dt}))
        assert result["ts"].endswith("Z")

    def test_uuid(self):
        uid = UUID("12345678-1234-5678-1234-567812345678")
        result = json.loads(safe_json_serialize({"id": uid}))
        assert result["id"] == str(uid)

    def test_decimal(self):
        result = json.loads(safe_json_serialize({"val": Decimal("3.14")}))
        assert result["val"] == 3.14

    def test_decimal_int(self):
        result = json.loads(safe_json_serialize({"val": Decimal("42")}))
        assert result["val"] == 42

    def test_set(self):
        result = json.loads(safe_json_serialize({"tags": {"b", "a"}}))
        assert result["tags"] == ["a", "b"]


class TestExtractFileExtension:
    """Test file extension extraction."""

    def test_normal(self):
        assert extract_file_extension("photo.jpg") == "jpg"

    def test_uppercase(self):
        assert extract_file_extension("FILE.PNG") == "png"

    def test_no_extension(self):
        assert extract_file_extension("README") == ""

    def test_empty(self):
        assert extract_file_extension("") == ""


class TestHumanReadableSize:
    """Test human-readable size formatting."""

    def test_bytes(self):
        assert human_readable_size(500) == "500 B"

    def test_kilobytes(self):
        assert human_readable_size(1536) == "1.5 KB"

    def test_megabytes(self):
        assert human_readable_size(4_400_000) == "4.2 MB"

    def test_negative(self):
        assert human_readable_size(-1) == "0 B"


class TestMimeTypeToMediaType:
    """Test MIME type categorization."""

    def test_image(self):
        assert mime_type_to_media_type("image/jpeg") == "image"

    def test_video(self):
        assert mime_type_to_media_type("video/mp4") == "video"

    def test_audio(self):
        assert mime_type_to_media_type("audio/mpeg") == "audio"

    def test_document(self):
        assert mime_type_to_media_type("application/pdf") == "document"

    def test_3d(self):
        assert mime_type_to_media_type("model/gltf-binary") == "3d"

    def test_unknown(self):
        assert mime_type_to_media_type("application/octet-stream") == "other"

    def test_empty(self):
        assert mime_type_to_media_type("") == "other"


class TestCaseInsensitiveGet:
    """Test case-insensitive dict lookup."""

    def test_exact_match(self):
        assert case_insensitive_get({"Key": "val"}, "Key") == "val"

    def test_case_mismatch(self):
        assert case_insensitive_get({"Content-Type": "json"}, "content-type") == "json"

    def test_missing_returns_default(self):
        assert case_insensitive_get({}, "key", "default") == "default"


# ---------------------------------------------------------------------------
# Property-Based Tests
# ---------------------------------------------------------------------------


class TestStringUtilsProperties:
    """Property-based tests for string utilities."""

    @settings(max_examples=200)
    @given(name=st.text(min_size=0, max_size=300))
    def test_sanitize_filename_never_empty(self, name: str):
        """sanitize_filename always returns a non-empty string."""
        result = sanitize_filename(name)
        assert len(result) > 0

    @settings(max_examples=200)
    @given(name=st.text(min_size=0, max_size=300))
    def test_sanitize_filename_max_length(self, name: str):
        """sanitize_filename never exceeds 255 chars."""
        result = sanitize_filename(name)
        assert len(result) <= 255

    @settings(max_examples=200)
    @given(name=st.text(min_size=0, max_size=300))
    def test_sanitize_filename_no_path_separators(self, name: str):
        """sanitize_filename never contains path separators."""
        result = sanitize_filename(name)
        assert "/" not in result
        assert "\\" not in result

    @settings(max_examples=100)
    @given(
        s=st.text(min_size=0, max_size=100),
        max_len=st.integers(min_value=3, max_value=100),
    )
    def test_truncate_respects_max_length(self, s: str, max_len: int):
        """truncate output never exceeds max_length."""
        result = truncate(s, max_len)
        assert len(result) <= max_len

    @settings(max_examples=100)
    @given(s=st.text(min_size=0, max_size=50))
    def test_slugify_is_lowercase(self, s: str):
        """slugify always returns lowercase."""
        result = slugify(s)
        assert result == result.lower()

    @settings(max_examples=100)
    @given(s=st.text(min_size=5, max_size=50), visible=st.integers(min_value=1, max_value=4))
    def test_mask_preserves_length(self, s: str, visible: int):
        """mask_sensitive output has same length as input."""
        result = mask_sensitive(s, visible_chars=visible)
        assert len(result) == len(s)
