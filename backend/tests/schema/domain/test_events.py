"""Unit tests for the Schema Service domain events.

every event rides ``media-lake.schema`` with a
PascalCase detail-type and snake_case detail keys, and the prohibited and retired
names stay absent. The legacy ``Schema*`` and ``NamespaceConfigUpdated`` events were
deleted with the legacy schema model.
"""

from __future__ import annotations

from dataclasses import asdict

import pytest
from domain.events import (
    EVENT_SOURCE,
    PATH_REMOVAL_REQUESTED,
    BlockArchived,
    BlockDeprecated,
    BlockPresentationUpdated,
    BlockVersionArchived,
    BlockVersionDeprecated,
    BlockVersionPublished,
    PathRemovalRequested,
)

_EVENTS = [
    BlockVersionPublished,
    BlockVersionDeprecated,
    BlockVersionArchived,
    BlockDeprecated,
    BlockArchived,
    BlockPresentationUpdated,
    PathRemovalRequested,
]


class TestEventSource:
    def test_event_source_constant(self) -> None:
        assert EVENT_SOURCE == "media-lake.schema"

    @pytest.mark.parametrize("event_cls", _EVENTS)
    def test_all_events_use_correct_source(self, event_cls) -> None:
        assert event_cls().source == "media-lake.schema"


class TestDetailTypes:
    @pytest.mark.parametrize("event_cls", _EVENTS)
    def test_the_detail_type_is_the_class_name(self, event_cls) -> None:
        assert event_cls().detail_type == event_cls.__name__

    def test_path_removal_requested_detail_type(self) -> None:
        assert PATH_REMOVAL_REQUESTED == "PathRemovalRequested"


class TestSnakeCaseDetails:
    @pytest.mark.parametrize("event_cls", _EVENTS)
    def test_all_detail_keys_are_snake_case(self, event_cls) -> None:
        detail = asdict(event_cls())
        detail.pop("source")
        detail.pop("detail_type")
        for key in detail:
            assert key == key.lower(), f"Key '{key}' is not snake_case"
            assert " " not in key, f"Key '{key}' contains spaces"


class TestPathRemovalRequestedShape:
    def test_it_carries_the_plan_and_the_idempotency_key(self) -> None:
        event = PathRemovalRequested(
            tenant_id="t-1",
            profile_id="prf-1",
            mount_id="mnt-1",
            block_id="blk-1",
            major=2,
            profile_revision=7,
            removed_paths=[{"path": "editorial.dateline", "disposition": "removed"}],
            reindex_required=False,
        )
        detail = asdict(event)
        assert detail["profile_revision"] == 7
        assert detail["removed_paths"] == [{"path": "editorial.dateline", "disposition": "removed"}]
        assert detail["reindex_required"] is False

    def test_it_is_ordered_per_profile(self) -> None:
        assert PathRemovalRequested.event_group_by == "profile_id"


class TestProhibitedEvents:
    @pytest.mark.parametrize(
        "name",
        [
            "SchemaValidationCompleted",
            "SchemaDeleted",
            "SchemaUpdated",
            # Retired with the legacy schema model.
            "SchemaCreated",
            "SchemaDefinitionUpdated",
            "SchemaVersionPublished",
            "SchemaDeprecated",
            "SchemaArchived",
            "NamespaceConfigUpdated",
        ],
    )
    def test_the_name_is_absent(self, name: str) -> None:
        import domain.events as events_module

        assert not hasattr(events_module, name)
