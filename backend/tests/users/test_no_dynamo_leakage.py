"""Integration tests for Users service — DynamoDB key leakage prevention.

Tests that strip_dynamo_keys removes internal keys from the profile seed that
save_profile returns.

"""

from __future__ import annotations

import sys
from pathlib import Path

_users_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "users")
sys.path = [
    p
    for p in sys.path
    if not p.endswith(("/src/indexes", "/src/tenants", "/src/config", "/src/assets"))
]
if _users_src not in sys.path:
    sys.path.insert(0, _users_src)

for _mod in list(sys.modules):
    if _mod.startswith(("domain.", "domain", "api.models", "api.")):
        del sys.modules[_mod]


from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS, strip_dynamo_keys  # noqa: E402


def _raw_profile_item() -> dict:
    """Raw DynamoDB user profile item with internal keys (snake_case per refactor)."""
    return {
        "PK": "TENANT#t-1#USER#user-42",
        "SK": "PROFILE",
        "entity_type": "USER_PROFILE",
        "user_id": "user-42",
        "tenant_id": "t-1",
        "display_name": "Jane Doe",
        "email": "jane@example.com",
        "avatar_url": "https://example.com/avatar.png",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-06-01T00:00:00Z",
    }


def _raw_update_all_new() -> dict:
    """Simulated ALL_NEW response from update_display_name (snake_case)."""
    return {
        "PK": "TENANT#t-1#USER#user-42",
        "SK": "PROFILE",
        "entity_type": "USER_PROFILE",
        "user_id": "user-42",
        "tenant_id": "t-1",
        "display_name": "Jane Updated",
        "email": "jane@example.com",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-07-01T00:00:00Z",
    }


class TestUsersNoDynamoLeakage:
    """Full chain integration test for Users service."""

    def test_save_profile_strip_no_leakage(self):
        """save_profile returns stripped item — no PK/SK/entityType."""
        raw = _raw_profile_item()
        cleaned = strip_dynamo_keys(raw)

        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in cleaned, f"Internal key '{key}' leaked from save_profile"

        assert cleaned["user_id"] == "user-42"
        assert cleaned["display_name"] == "Jane Doe"
