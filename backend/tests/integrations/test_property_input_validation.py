"""Property-based tests for input validation boundaries.

**Input Validation Boundaries** — Names outside 1-100 chars
rejected, tags > 20 items rejected, intervalDays outside 1-365 rejected,
reminderDaysBefore > 10 values rejected.

"""

from datetime import UTC, datetime

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from integrations.domain.models import (
    AuthMethod,
    CreateIntegrationRequest,
    Integration,
    IntegrationType,
    RotationConfig,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# Name length boundaries
valid_name_strategy = st.text(
    min_size=1,
    max_size=100,
    alphabet=st.characters(whitelist_categories=("L", "N", "P", "Z")),
).filter(lambda s: len(s.strip()) > 0)

empty_name_strategy = st.just("")

too_long_name_strategy = st.text(
    min_size=101,
    max_size=200,
    alphabet=st.characters(whitelist_categories=("L", "N")),
)

# Tags strategies
valid_tag_strategy = st.text(min_size=1, max_size=30, alphabet="abcdefghijklmnopqrstuvwxyz")
valid_tags_strategy = st.lists(valid_tag_strategy, min_size=0, max_size=20)
too_many_tags_strategy = st.lists(valid_tag_strategy, min_size=21, max_size=30)

# intervalDays strategies
valid_interval_strategy = st.integers(min_value=1, max_value=365)
too_low_interval_strategy = st.integers(min_value=-1000, max_value=0)
too_high_interval_strategy = st.integers(min_value=366, max_value=10000)

# reminderDaysBefore strategies
reminder_value_strategy = st.integers(min_value=1, max_value=30)
valid_reminders_strategy = st.lists(reminder_value_strategy, min_size=0, max_size=10)
too_many_reminders_strategy = st.lists(reminder_value_strategy, min_size=11, max_size=20)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _base_integration_kwargs(name: str = "test", tags: list[str] | None = None) -> dict:
    """Return minimal kwargs for constructing an Integration."""
    return {
        "tenant_id": "t-001",
        "integration_id": "i-001",
        "name": name,
        "type": IntegrationType.INFERENCE_PROVIDER,
        "auth_method": AuthMethod.API_KEY,
        "secret_arn": "arn:aws:secretsmanager:us-east-1:123456789012:secret:test",
        "tags": tags if tags is not None else [],
        "owner": "user-1",
        "created_by": "user-1",
        "created_at": _now(),
        "updated_at": _now(),
    }


def _base_create_request_kwargs(name: str = "test", tags: list[str] | None = None) -> dict:
    """Return minimal kwargs for constructing a CreateIntegrationRequest."""
    return {
        "name": name,
        "type": IntegrationType.INFERENCE_PROVIDER,
        "auth_method": AuthMethod.API_KEY,
        "credentials": {"apiKey": "sk-test-key-12345678"},
        "tags": tags if tags is not None else [],
    }


# ---------------------------------------------------------------------------
# Property Tests — Name Validation
# ---------------------------------------------------------------------------


class TestNameValidation:
    """Name length boundaries on Integration and
    CreateIntegrationRequest models.

    """

    @settings(max_examples=100)
    @given(name=empty_name_strategy)
    def test_empty_name_rejected(self, name: str) -> None:
        """Names with length 0 (empty) are rejected by Pydantic validation."""
        with pytest.raises(ValidationError):
            CreateIntegrationRequest(**_base_create_request_kwargs(name=name))

    @settings(max_examples=100)
    @given(name=too_long_name_strategy)
    def test_name_over_100_rejected_create_request(self, name: str) -> None:
        """Names with length > 100 are rejected on CreateIntegrationRequest."""
        with pytest.raises(ValidationError):
            CreateIntegrationRequest(**_base_create_request_kwargs(name=name))

    @settings(max_examples=100)
    @given(name=too_long_name_strategy)
    def test_name_over_100_rejected_integration(self, name: str) -> None:
        """Names with length > 100 are rejected on Integration model."""
        with pytest.raises(ValidationError):
            Integration(**_base_integration_kwargs(name=name))

    @settings(max_examples=100)
    @given(name=valid_name_strategy)
    def test_valid_name_accepted_create_request(self, name: str) -> None:
        """Names with length 1-100 are accepted on CreateIntegrationRequest.

        ``BaseRequest`` sets ``str_strip_whitespace``, so surrounding
        whitespace is normalised away on the request boundary; the accepted
        value is the stripped name.

        """
        req = CreateIntegrationRequest(**_base_create_request_kwargs(name=name))
        assert req.name == name.strip()

    @settings(max_examples=100)
    @given(name=valid_name_strategy)
    def test_valid_name_accepted_integration(self, name: str) -> None:
        """Names with length 1-100 are accepted on Integration model."""
        integration = Integration(**_base_integration_kwargs(name=name))
        assert integration.name == name


# ---------------------------------------------------------------------------
# Property Tests — Tags Validation
# ---------------------------------------------------------------------------


class TestTagsValidation:
    """Tags list length boundaries."""

    @settings(max_examples=100)
    @given(tags=too_many_tags_strategy)
    def test_tags_over_20_rejected_create_request(self, tags: list[str]) -> None:
        """Tags lists with > 20 items are rejected on CreateIntegrationRequest."""
        with pytest.raises(ValidationError):
            CreateIntegrationRequest(**_base_create_request_kwargs(tags=tags))

    @settings(max_examples=100)
    @given(tags=too_many_tags_strategy)
    def test_tags_over_20_rejected_integration(self, tags: list[str]) -> None:
        """Tags lists with > 20 items are rejected on Integration model."""
        with pytest.raises(ValidationError):
            Integration(**_base_integration_kwargs(tags=tags))

    @settings(max_examples=100)
    @given(tags=valid_tags_strategy)
    def test_valid_tags_accepted_create_request(self, tags: list[str]) -> None:
        """Tags lists with 0-20 items are accepted on CreateIntegrationRequest."""
        req = CreateIntegrationRequest(**_base_create_request_kwargs(tags=tags))
        assert req.tags == tags

    @settings(max_examples=100)
    @given(tags=valid_tags_strategy)
    def test_valid_tags_accepted_integration(self, tags: list[str]) -> None:
        """Tags lists with 0-20 items are accepted on Integration model."""
        integration = Integration(**_base_integration_kwargs(tags=tags))
        assert integration.tags == tags


# ---------------------------------------------------------------------------
# Property Tests — intervalDays Validation
# ---------------------------------------------------------------------------


class TestIntervalDaysValidation:
    """RotationConfig.interval_days boundaries (1-365)."""

    @settings(max_examples=100)
    @given(interval=too_low_interval_strategy)
    def test_interval_below_1_rejected(self, interval: int) -> None:
        """intervalDays < 1 are rejected by Pydantic validation."""
        with pytest.raises(ValidationError):
            RotationConfig(enabled=True, interval_days=interval)

    @settings(max_examples=100)
    @given(interval=too_high_interval_strategy)
    def test_interval_above_365_rejected(self, interval: int) -> None:
        """intervalDays > 365 are rejected by Pydantic validation."""
        with pytest.raises(ValidationError):
            RotationConfig(enabled=True, interval_days=interval)

    @settings(max_examples=100)
    @given(interval=valid_interval_strategy)
    def test_valid_interval_accepted(self, interval: int) -> None:
        """intervalDays 1-365 are accepted by Pydantic validation."""
        config = RotationConfig(enabled=True, interval_days=interval)
        assert config.interval_days == interval


# ---------------------------------------------------------------------------
# Property Tests — reminderDaysBefore Validation
# ---------------------------------------------------------------------------


class TestReminderDaysBeforeValidation:
    """RotationConfig.reminder_days_before max 10 items."""

    @settings(max_examples=100)
    @given(reminders=too_many_reminders_strategy)
    def test_reminders_over_10_rejected(self, reminders: list[int]) -> None:
        """reminderDaysBefore with > 10 items are rejected."""
        with pytest.raises(ValidationError):
            RotationConfig(enabled=True, reminder_days_before=reminders)

    @settings(max_examples=100)
    @given(reminders=valid_reminders_strategy)
    def test_valid_reminders_accepted(self, reminders: list[int]) -> None:
        """reminderDaysBefore with 0-10 items are accepted."""
        config = RotationConfig(enabled=True, reminder_days_before=reminders)
        assert config.reminder_days_before == reminders
