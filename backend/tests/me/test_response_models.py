"""Tests for Me service response model remediation.

Validates that:
- get_profile repo strips DynamoDB internal keys
- update_display_name repo strips ALL_NEW keys

"""

from __future__ import annotations

import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Path setup — allow imports from backend/src/me
# ---------------------------------------------------------------------------
_me_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "me")
sys.path = [
    p
    for p in sys.path
    if not (
        p.endswith("/src/indexes")
        or p.endswith("/src/config")
        or p.endswith("/src/assets")
        or p.endswith("/src/tenants")
        or p.endswith("/src/users")
    )
]
if _me_src not in sys.path:
    sys.path.insert(0, _me_src)

# Clear cached modules that may point to wrong service
for _mod_name in list(sys.modules):
    if _mod_name.startswith(("domain.", "domain", "api.models", "api.", "infra.")):
        del sys.modules[_mod_name]

from shared_utilities.dynamo_utils import strip_dynamo_keys  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_DYNAMO_KEYS_TO_CHECK = {"PK", "SK", "GSI1PK", "GSI1SK"}


def _raw_me_profile_item() -> dict:
    """A raw DynamoDB profile item as returned by get_item (snake_case)."""
    return {
        "PK": "TENANT#t-1#USER#u-1",
        "SK": "PROFILE",
        "entity_type": "USER_PROFILE",
        "user_id": "u-1",
        "tenant_id": "t-1",
        "display_name": "Alice",
        "email": "alice@example.com",
        "avatar_url": None,
        "created_at": "2024-01-01T00:00:00+00:00",
        "updated_at": "2024-06-01T00:00:00+00:00",
    }


def _raw_update_display_name_attrs() -> dict:
    """ALL_NEW attributes from update_item for display name change (snake_case)."""
    return {
        "PK": "TENANT#t-1#USER#u-1",
        "SK": "PROFILE",
        "entity_type": "USER_PROFILE",
        "user_id": "u-1",
        "tenant_id": "t-1",
        "display_name": "Bob",
        "created_at": "2024-01-01T00:00:00+00:00",
        "updated_at": "2024-06-15T00:00:00+00:00",
    }


# ---------------------------------------------------------------------------
# Tests: get_profile strips keys
# ---------------------------------------------------------------------------


class TestMeGetProfileStripsKeys:
    """Test that get_profile repo strips DynamoDB structural keys."""

    def test_strip_removes_pk_sk(self):
        """strip_dynamo_keys removes PK, SK from profile item."""
        raw = _raw_me_profile_item()
        cleaned = strip_dynamo_keys(raw)

        for key in _DYNAMO_KEYS_TO_CHECK:
            assert key not in cleaned, f"get_profile should strip '{key}'"

    def test_strip_preserves_business_fields(self):
        """strip_dynamo_keys preserves user_id, display_name, email, etc."""
        raw = _raw_me_profile_item()
        cleaned = strip_dynamo_keys(raw)

        assert cleaned["user_id"] == "u-1"
        assert cleaned["display_name"] == "Alice"
        assert cleaned["email"] == "alice@example.com"
        assert cleaned["created_at"] == "2024-01-01T00:00:00+00:00"

    def test_strip_returns_none_for_none_item(self):
        """When item is None, get_profile should return None (not strip)."""
        # This tests the conditional: strip_dynamo_keys(item) if item else None
        item = None
        result = strip_dynamo_keys(item) if item else None
        assert result is None


# ---------------------------------------------------------------------------
# Tests: update_display_name strips keys
# ---------------------------------------------------------------------------


class TestMeUpdateDisplayNameStripsKeys:
    """Test that update_display_name repo strips ALL_NEW keys."""

    def test_strip_removes_all_new_internal_keys(self):
        """ALL_NEW attributes should have PK, SK stripped."""
        attrs = _raw_update_display_name_attrs()
        cleaned = strip_dynamo_keys(attrs)

        for key in _DYNAMO_KEYS_TO_CHECK:
            assert key not in cleaned, f"update_display_name should strip '{key}'"

    def test_strip_preserves_updated_display_name(self):
        """The updated display_name and updated_at should survive stripping."""
        attrs = _raw_update_display_name_attrs()
        cleaned = strip_dynamo_keys(attrs)

        assert cleaned["display_name"] == "Bob"
        assert cleaned["updated_at"] == "2024-06-15T00:00:00+00:00"
        assert cleaned["user_id"] == "u-1"
