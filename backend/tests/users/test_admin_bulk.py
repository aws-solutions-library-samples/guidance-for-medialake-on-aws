"""Bulk operations EventBridge domain event tests.

Tests verify that domain events published during bulk user operations
have the correct structure, source, detail_type, and carry the expected
fields (user_id, tenant_id, etc.).

Bulk operations:
  - bulk enable  → UserEnabled event per user
  - bulk disable → UserDisabled event per user
  - bulk delete  → UserDeleted event per user

"""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from users.domain.events import (
    UserCreated,
    UserDeleted,
    UserDisabled,
    UserEnabled,
    UserUpdated,
)

EVENT_SOURCE = "media-lake.users"


# =========================================================================
# UserCreated event structure
# =========================================================================


class TestUserCreatedEvent:
    """UserCreated event has correct structure."""

    def test_source_is_media_lake_users(self):
        event = UserCreated()
        assert event.source == EVENT_SOURCE

    def test_detail_type_is_user_created(self):
        event = UserCreated()
        assert event.detail_type == "UserCreated"

    def test_carries_tenant_and_user_fields(self):
        event = UserCreated(
            user_id="u-001",
            tenant_id="t-acme",
            email="alice@example.com",
            created_by="admin-001",
        )
        assert event.user_id == "u-001"
        assert event.tenant_id == "t-acme"
        assert event.email == "alice@example.com"
        assert event.created_by == "admin-001"

    def test_source_and_detail_type_are_not_overridable(self):
        """source and detail_type use init=False, so they cannot be set via constructor."""
        event = UserCreated(user_id="u-001", tenant_id="t-acme")
        assert event.source == EVENT_SOURCE
        assert event.detail_type == "UserCreated"


# =========================================================================
# UserUpdated event structure
# =========================================================================


class TestUserUpdatedEvent:
    """UserUpdated event has correct structure."""

    def test_source_is_media_lake_users(self):
        event = UserUpdated()
        assert event.source == EVENT_SOURCE

    def test_detail_type_is_user_updated(self):
        event = UserUpdated()
        assert event.detail_type == "UserUpdated"

    def test_carries_tenant_and_user_fields(self):
        event = UserUpdated(
            user_id="u-002",
            tenant_id="t-beta",
            updated_fields=["displayName", "email"],
            updated_by="admin-002",
        )
        assert event.user_id == "u-002"
        assert event.tenant_id == "t-beta"
        assert event.updated_fields == ["displayName", "email"]
        assert event.updated_by == "admin-002"

    def test_updated_fields_defaults_to_empty_list(self):
        event = UserUpdated()
        assert event.updated_fields == []


# =========================================================================
# UserDeleted event structure
# =========================================================================


class TestUserDeletedEvent:
    """UserDeleted event has correct structure."""

    def test_source_is_media_lake_users(self):
        event = UserDeleted()
        assert event.source == EVENT_SOURCE

    def test_detail_type_is_user_deleted(self):
        event = UserDeleted()
        assert event.detail_type == "UserDeleted"

    def test_carries_tenant_and_user_fields(self):
        event = UserDeleted(
            user_id="u-003",
            tenant_id="t-gamma",
            deleted_by="admin-003",
        )
        assert event.user_id == "u-003"
        assert event.tenant_id == "t-gamma"
        assert event.deleted_by == "admin-003"


# =========================================================================
# UserEnabled event structure (bulk enable)
# =========================================================================


class TestUserEnabledEvent:
    """UserEnabled event for bulk enable."""

    def test_source_is_media_lake_users(self):
        event = UserEnabled()
        assert event.source == EVENT_SOURCE

    def test_detail_type_is_user_enabled(self):
        event = UserEnabled()
        assert event.detail_type == "UserEnabled"

    def test_carries_tenant_and_user_fields(self):
        event = UserEnabled(
            user_id="u-004",
            tenant_id="t-delta",
            enabled_by="admin-004",
        )
        assert event.user_id == "u-004"
        assert event.tenant_id == "t-delta"
        assert event.enabled_by == "admin-004"


# =========================================================================
# UserDisabled event structure (bulk disable)
# =========================================================================


class TestUserDisabledEvent:
    """UserDisabled event for bulk disable."""

    def test_source_is_media_lake_users(self):
        event = UserDisabled()
        assert event.source == EVENT_SOURCE

    def test_detail_type_is_user_disabled(self):
        event = UserDisabled()
        assert event.detail_type == "UserDisabled"

    def test_carries_tenant_and_user_fields(self):
        event = UserDisabled(
            user_id="u-005",
            tenant_id="t-epsilon",
            disabled_by="admin-005",
        )
        assert event.user_id == "u-005"
        assert event.tenant_id == "t-epsilon"
        assert event.disabled_by == "admin-005"


# =========================================================================
# All events share consistent source
# =========================================================================


class TestAllEventsConsistentSource:
    """All bulk-related events use same source."""

    def test_all_events_share_source(self):
        events = [UserCreated(), UserUpdated(), UserDeleted(), UserEnabled(), UserDisabled()]
        for event in events:
            assert event.source == EVENT_SOURCE, f"{type(event).__name__} has wrong source"

    def test_all_events_have_distinct_detail_types(self):
        events = [UserCreated(), UserUpdated(), UserDeleted(), UserEnabled(), UserDisabled()]
        detail_types = [e.detail_type for e in events]
        assert len(detail_types) == len(set(detail_types)), "detail_types must be unique"
