"""Tests for origin and type-key validation."""

from __future__ import annotations

import pytest
from domain.errors import InvalidOriginTypeKeyError
from domain.origin import format_type_key, validate_name, validate_origin, validate_type_key


class TestValidateTypeKey:
    """Tests for validate_type_key — parsing '{origin}.{name}'."""

    def test_system_video(self):
        """System origin with simple name."""
        origin, name = validate_type_key("system.video")
        assert origin == "system"
        assert name == "video"

    def test_tenant_with_hyphens(self):
        """Tenant-style origin with hyphenated name."""
        origin, name = validate_type_key("tenant-001.custom-schema")
        assert origin == "tenant-001"
        assert name == "custom-schema"

    def test_no_dot_raises_schema_025(self):
        """Missing dot separator → SCHEMA-025."""
        with pytest.raises(InvalidOriginTypeKeyError) as exc_info:
            validate_type_key("invalid")
        assert exc_info.value.error_code == "SCHEMA-025"

    def test_empty_origin_raises_schema_025(self):
        """Empty origin (leading dot) → SCHEMA-025."""
        with pytest.raises(InvalidOriginTypeKeyError) as exc_info:
            validate_type_key(".name")
        assert exc_info.value.error_code == "SCHEMA-025"

    def test_empty_name_raises_schema_025(self):
        """Empty name (trailing dot) → SCHEMA-025."""
        with pytest.raises(InvalidOriginTypeKeyError) as exc_info:
            validate_type_key("origin.")
        assert exc_info.value.error_code == "SCHEMA-025"

    def test_uppercase_origin_raises_schema_025(self):
        """Uppercase in origin → SCHEMA-025."""
        with pytest.raises(InvalidOriginTypeKeyError) as exc_info:
            validate_type_key("UPPER.case")
        assert exc_info.value.error_code == "SCHEMA-025"

    def test_uppercase_name_raises_schema_025(self):
        """Uppercase in name → SCHEMA-025."""
        with pytest.raises(InvalidOriginTypeKeyError) as exc_info:
            validate_type_key("origin.Case")
        assert exc_info.value.error_code == "SCHEMA-025"

    def test_multiple_dots_raises_schema_025(self):
        """More than one dot → SCHEMA-025."""
        with pytest.raises(InvalidOriginTypeKeyError) as exc_info:
            validate_type_key("a.b.c")
        assert exc_info.value.error_code == "SCHEMA-025"

    def test_origin_starting_with_digit_raises_schema_025(self):
        """Origin starting with a digit → SCHEMA-025."""
        with pytest.raises(InvalidOriginTypeKeyError) as exc_info:
            validate_type_key("1tenant.name")
        assert exc_info.value.error_code == "SCHEMA-025"

    def test_name_starting_with_digit_raises_schema_025(self):
        """Name starting with a digit → SCHEMA-025."""
        with pytest.raises(InvalidOriginTypeKeyError) as exc_info:
            validate_type_key("origin.1name")
        assert exc_info.value.error_code == "SCHEMA-025"


class TestFormatTypeKey:
    """Tests for format_type_key — combining origin + name."""

    def test_format_basic(self):
        """Formats origin and name into a type key."""
        assert format_type_key("system", "video") == "system.video"

    def test_format_with_hyphens(self):
        """Formats hyphenated components."""
        assert format_type_key("tenant-abc", "my-schema") == "tenant-abc.my-schema"

    def test_format_validates_origin(self):
        """Invalid origin raises SCHEMA-025."""
        with pytest.raises(InvalidOriginTypeKeyError):
            format_type_key("INVALID", "name")

    def test_format_validates_name(self):
        """Invalid name raises SCHEMA-025."""
        with pytest.raises(InvalidOriginTypeKeyError):
            format_type_key("origin", "INVALID")


class TestValidateOrigin:
    """Tests for validate_origin — standalone origin validation."""

    def test_valid_simple(self):
        """Simple lowercase origin passes."""
        validate_origin("system")

    def test_valid_with_hyphen(self):
        """Hyphenated origin passes."""
        validate_origin("tenant-001")

    def test_empty_raises(self):
        """Empty string raises."""
        with pytest.raises(InvalidOriginTypeKeyError):
            validate_origin("")

    def test_uppercase_raises(self):
        """Uppercase raises."""
        with pytest.raises(InvalidOriginTypeKeyError):
            validate_origin("System")

    def test_underscore_raises(self):
        """Underscore is not allowed in kebab-case."""
        with pytest.raises(InvalidOriginTypeKeyError):
            validate_origin("my_tenant")

    def test_dot_raises(self):
        """Dot is not allowed in origin."""
        with pytest.raises(InvalidOriginTypeKeyError):
            validate_origin("my.tenant")


class TestValidateName:
    """Tests for validate_name — standalone name validation."""

    def test_valid_simple(self):
        """Simple lowercase name passes."""
        validate_name("video")

    def test_valid_with_hyphen(self):
        """Hyphenated name passes."""
        validate_name("custom-schema")

    def test_empty_raises(self):
        """Empty string raises."""
        with pytest.raises(InvalidOriginTypeKeyError):
            validate_name("")

    def test_uppercase_raises(self):
        """Uppercase raises."""
        with pytest.raises(InvalidOriginTypeKeyError):
            validate_name("Video")


class TestOriginCoexistence:
    """Tests that type-key collisions across origins coexist.

    Two origins with the same name produce different type keys.
    """

    def test_same_name_different_origins_coexist(self):
        """system.video and tenant.video are distinct type keys."""
        origin1, name1 = validate_type_key("system.video")
        origin2, name2 = validate_type_key("tenant.video")

        # Same name
        assert name1 == name2 == "video"
        # Different origins
        assert origin1 != origin2
        # Different formatted keys
        assert format_type_key(origin1, name1) != format_type_key(origin2, name2)
        assert format_type_key(origin1, name1) == "system.video"
        assert format_type_key(origin2, name2) == "tenant.video"

    def test_multiple_tenants_same_name(self):
        """Different tenants can have the same schema name."""
        key1 = format_type_key("tenant-a", "my-schema")
        key2 = format_type_key("tenant-b", "my-schema")
        assert key1 == "tenant-a.my-schema"
        assert key2 == "tenant-b.my-schema"
        assert key1 != key2
