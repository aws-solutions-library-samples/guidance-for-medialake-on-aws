"""
Key Generation Property Tests

Property-based tests for DynamoDB key generation functions.
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from ..utils.dynamodb import (
    generate_notification_keys,
    generate_preferences_keys,
)

# Strategies for generating test data
user_id_strategy = st.text(
    min_size=1, max_size=100, alphabet=st.characters(whitelist_categories=("L", "N", "P"))
)
tenant_id_strategy = st.text(
    min_size=1, max_size=40, alphabet=st.characters(whitelist_categories=("L", "N"))
)
notification_id_strategy = st.uuids().map(str)
connection_id_strategy = st.text(
    min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=("L", "N"))
)
timestamp_strategy = st.datetimes().map(lambda d: d.isoformat())


class TestNotificationKeyGeneration:
    """Tests for notification key generation.

    **Notification Key Generation**
    """

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        user_id=user_id_strategy,
        timestamp=timestamp_strategy,
        notification_id=notification_id_strategy,
    )
    def test_notification_key_format(
        self, tenant_id: str, user_id: str, timestamp: str, notification_id: str
    ):
        """For any tenant, user, timestamp and id, the keys SHALL be
        PK=TENANT#{tenant}#USER#{user} and SK=NOTIF#{timestamp}#{notificationId}.
        """
        pk, sk = generate_notification_keys(tenant_id, user_id, timestamp, notification_id)

        assert pk == f"TENANT#{tenant_id}#USER#{user_id}"
        assert sk == f"NOTIF#{timestamp}#{notification_id}"

    @settings(max_examples=100)
    @given(
        tenant_id=tenant_id_strategy,
        user_id=user_id_strategy,
        timestamp=timestamp_strategy,
        notification_id=notification_id_strategy,
    )
    def test_notification_key_deterministic(
        self, tenant_id: str, user_id: str, timestamp: str, notification_id: str
    ):
        """Key generation SHALL be deterministic."""
        pk1, sk1 = generate_notification_keys(tenant_id, user_id, timestamp, notification_id)
        pk2, sk2 = generate_notification_keys(tenant_id, user_id, timestamp, notification_id)

        assert pk1 == pk2
        assert sk1 == sk2


class TestPreferencesKeyGeneration:
    """Tests for preferences key generation.

    **Preferences Key Generation**
    """

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    def test_preferences_key_format(self, tenant_id: str, user_id: str):
        """For any tenant+user, the keys SHALL be
        PK=TENANT#{tenant}#USER#{user} and SK=PREF#notifications.
        """
        pk, sk = generate_preferences_keys(tenant_id, user_id)

        assert pk == f"TENANT#{tenant_id}#USER#{user_id}"
        assert sk == "PREF#notifications"

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    def test_preferences_key_deterministic(self, tenant_id: str, user_id: str):
        """Key generation SHALL be deterministic."""
        pk1, sk1 = generate_preferences_keys(tenant_id, user_id)
        pk2, sk2 = generate_preferences_keys(tenant_id, user_id)

        assert pk1 == pk2
        assert sk1 == sk2


class TestTenantIsolation:
    """ML-001: the tenant must scope the partition so one user id cannot
    address another tenant's rows."""

    @settings(max_examples=100)
    @given(
        tenant_a=tenant_id_strategy,
        tenant_b=tenant_id_strategy,
        user_id=user_id_strategy,
        timestamp=timestamp_strategy,
        notification_id=notification_id_strategy,
    )
    def test_same_user_in_two_tenants_has_disjoint_partitions(
        self, tenant_a: str, tenant_b: str, user_id: str, timestamp: str, notification_id: str
    ):
        pk_a, _ = generate_notification_keys(tenant_a, user_id, timestamp, notification_id)
        pk_b, _ = generate_notification_keys(tenant_b, user_id, timestamp, notification_id)
        assert (pk_a == pk_b) == (tenant_a == tenant_b)

    def test_missing_tenant_fails_closed(self):
        import pytest

        for empty in ("", None):
            with pytest.raises(ValueError):
                generate_notification_keys(empty, "u", "2026-01-01T00:00:00Z", "n1")
            with pytest.raises(ValueError):
                generate_preferences_keys(empty, "u")
