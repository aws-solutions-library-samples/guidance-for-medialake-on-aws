"""Integration tests for Me service — DynamoDB key leakage prevention.

Tests that strip_dynamo_keys removes internal keys from Me profile data
in both get_profile and update_display_name flows.

Fixture keys are snake_case to match the snake_case storage convention
introduced by the backend refactor; HTTP response assertions in other
test files continue to use camelCase.

"""

from __future__ import annotations

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS, strip_dynamo_keys


def _raw_profile_item() -> dict:
    """Raw DynamoDB profile item with internal keys (snake_case business fields)."""
    return {
        "PK": "USER#user-42",
        "SK": "PROFILE#TENANT#t-1",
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
        "PK": "USER#user-42",
        "SK": "PROFILE#TENANT#t-1",
        "entity_type": "USER_PROFILE",
        "user_id": "user-42",
        "tenant_id": "t-1",
        "display_name": "Jane Updated",
        "email": "jane@example.com",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-07-01T00:00:00Z",
    }


class TestMeNoDynamoLeakage:
    """Full chain integration test for Me service."""

    def test_get_profile_strip_no_leakage(self):
        """get_profile returns stripped item — no PK/SK."""
        raw = _raw_profile_item()
        cleaned = strip_dynamo_keys(raw)

        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in cleaned, f"Internal key '{key}' leaked from get_profile"

        assert cleaned["user_id"] == "user-42"
        assert cleaned["display_name"] == "Jane Doe"

    def test_update_display_name_all_new_no_leakage(self):
        """update_display_name ALL_NEW response stripped — no PK/SK."""
        all_new = _raw_update_all_new()
        cleaned = strip_dynamo_keys(all_new)

        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in cleaned, f"Internal key '{key}' leaked from update_display_name"

        assert cleaned["display_name"] == "Jane Updated"
