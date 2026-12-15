"""The integrations event source is registered and used everywhere.

The service previously hardcoded ``source="media-lake.integrations"`` in each
event dataclass while ``EventSources`` had no such member — violating the repo
rule that every publisher uses the shared constant, and leaving the source
undocumented in the event catalog. These tests pin both halves.
"""

from __future__ import annotations

import dataclasses

import pytest

from integrations.domain import events as integration_events
from shared_utilities.event_constants import EventSources

#: Every event the Integration Service publishes.
EVENT_CLASSES = [
    integration_events.IntegrationCreated,
    integration_events.IntegrationUpdated,
    integration_events.IntegrationDeleted,
    integration_events.CredentialRotated,
    integration_events.CredentialAccessed,
    integration_events.HealthStatusChanged,
    integration_events.RotationReminderDue,
]


def test_event_source_constant_is_registered() -> None:
    assert EventSources.INTEGRATIONS == "media-lake.integrations"


@pytest.mark.parametrize("event_cls", EVENT_CLASSES, ids=lambda c: c.__name__)
def test_event_uses_the_registered_constant(event_cls) -> None:
    """No dataclass may carry its own copy of the source string."""
    event = event_cls()
    assert event.source == EventSources.INTEGRATIONS


@pytest.mark.parametrize("event_cls", EVENT_CLASSES, ids=lambda c: c.__name__)
def test_source_is_not_settable_by_a_caller(event_cls) -> None:
    """``source`` is ``init=False`` so a publisher cannot spoof another domain."""
    fields = {f.name: f for f in dataclasses.fields(event_cls)}
    assert fields["source"].init is False
    assert fields["detail_type"].init is False


@pytest.mark.parametrize("event_cls", EVENT_CLASSES, ids=lambda c: c.__name__)
def test_detail_type_matches_the_class_name(event_cls) -> None:
    """The catalog documents detail-types by class name — keep them in step."""
    assert event_cls().detail_type == event_cls.__name__
