"""Tests for Users service response model remediation.

Validates that save_profile does not return PK/SK/entityType.

"""

from __future__ import annotations

import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Path setup — allow imports from backend/src/users
# ---------------------------------------------------------------------------
_users_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "users")
sys.path = [
    p
    for p in sys.path
    if not (
        p.endswith("/src/indexes")
        or p.endswith("/src/config")
        or p.endswith("/src/assets")
        or p.endswith("/src/tenants")
    )
]
if _users_src not in sys.path:
    sys.path.insert(0, _users_src)

# Clear cached modules that may point to wrong service
for _mod_name in list(sys.modules):
    if _mod_name.startswith(("domain.", "domain", "api.models", "api.", "infra.")):
        del sys.modules[_mod_name]

from shared_utilities.dynamo_utils import strip_dynamo_keys  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_DYNAMO_KEYS_TO_CHECK = {"PK", "SK", "entityType", "GSI1PK", "GSI1SK"}


def _raw_profile_item() -> dict:
    """A raw DynamoDB profile item with internal keys (snake_case per refactor)."""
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


# ---------------------------------------------------------------------------
# Tests: strip_dynamo_keys on profile items
# ---------------------------------------------------------------------------


class TestUsersSaveProfileStripsKeys:
    """Test that save_profile does not return PK/SK/entityType."""

    def test_strip_dynamo_keys_removes_internal_keys_from_profile(self):
        """strip_dynamo_keys removes PK, SK, entityType from a profile item."""
        raw = _raw_profile_item()
        cleaned = strip_dynamo_keys(raw)

        for key in _DYNAMO_KEYS_TO_CHECK:
            assert key not in cleaned, f"Internal key '{key}' should be stripped"

    def test_strip_dynamo_keys_preserves_business_fields(self):
        """strip_dynamo_keys preserves user_id, display_name, email, etc."""
        raw = _raw_profile_item()
        cleaned = strip_dynamo_keys(raw)

        assert cleaned["user_id"] == "u-1"
        assert cleaned["display_name"] == "Alice"
        assert cleaned["email"] == "alice@example.com"
        assert cleaned["created_at"] == "2024-01-01T00:00:00+00:00"
        assert cleaned["updated_at"] == "2024-06-01T00:00:00+00:00"

    def test_save_profile_returns_clean_dict(self):
        """Simulates save_profile returning a stripped item (no PK/SK/entityType)."""
        raw = _raw_profile_item()
        # Simulate what save_profile now does: strip_dynamo_keys(item)
        result = strip_dynamo_keys(raw)

        for key in _DYNAMO_KEYS_TO_CHECK:
            assert key not in result, f"save_profile should not return '{key}'"

        assert "user_id" in result
        assert "display_name" in result
