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
    BlockArchived,
    BlockDeprecated,
    BlockPresentationUpdated,
    BlockVersionArchived,
    BlockVersionDeprecated,
    BlockVersionPublished,
)

_EVENTS = [
    BlockVersionPublished,
    BlockVersionDeprecated,
    BlockVersionArchived,
    BlockDeprecated,
    BlockArchived,
    BlockPresentationUpdated,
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

    def test_path_removal_requested_is_gone(self) -> None:
        import domain.events as events_module

        assert not hasattr(events_module, "PathRemovalRequested")


class TestSnakeCaseDetails:
    @pytest.mark.parametrize("event_cls", _EVENTS)
    def test_all_detail_keys_are_snake_case(self, event_cls) -> None:
        detail = asdict(event_cls())
        detail.pop("source")
        detail.pop("detail_type")
        for key in detail:
            assert key == key.lower(), f"Key '{key}' is not snake_case"
            assert " " not in key, f"Key '{key}' contains spaces"


class TestPublishedEventCarriesAppliesTo:
    def test_it_defaults_to_empty_meaning_the_block_defines_its_type(self) -> None:
        assert BlockVersionPublished().applies_to == []

    def test_it_carries_the_types_an_extension_names(self) -> None:
        event = BlockVersionPublished(scope="entity", applies_to=["person"])
        assert asdict(event)["applies_to"] == ["person"]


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
