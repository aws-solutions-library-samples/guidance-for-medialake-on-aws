"""The CDK-side event mirrors must equal the Lambda layer's canonical registry.

CDK cannot import the Lambda layer, so `constants._services.schema.SchemaService.EventTypes`
and `constants._services.search.SearchService.EventTypes` are second copies of names the layer
owns. A drift produces an EventBridge rule whose pattern **matches nothing** — no error, no
alarm, and the only symptom is that a published block's fields stay unqueryable.

So the copies are asserted equal rather than trusted, which is the same arrangement Config
already has and the reason it has it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_LAYER = Path(__file__).resolve().parents[2] / "layers" / "shared-utilities" / "python"


@pytest.fixture(scope="module")
def layer_event_types():
    """The canonical registry, imported from the layer source by path."""
    sys.path.insert(0, str(_LAYER))
    try:
        from shared_utilities.event_constants import EventTypes

        return EventTypes
    finally:  # pragma: no cover - path hygiene
        with pytest.MonkeyPatch.context():
            pass


def test_the_layer_path_resolves() -> None:
    """Guards the guard: a wrong path would make every comparison below vacuous."""
    assert (_LAYER / "shared_utilities" / "event_constants.py").is_file(), _LAYER


def test_block_version_published_mirror_matches(layer_event_types) -> None:
    from constants import SchemaService

    assert (
        SchemaService.EventTypes.BLOCK_VERSION_PUBLISHED
        == layer_event_types.BLOCK_VERSION_PUBLISHED
    )


def test_content_index_reconciled_mirror_matches(layer_event_types) -> None:
    """Search's derive-bindings rule is keyed on this name."""
    from constants import ContentIndex

    assert ContentIndex.RECONCILED_DETAIL_TYPE == layer_event_types.CONTENT_INDEX_RECONCILED
    assert ContentIndex.EVENT_SOURCE == "media-lake.indexes"


def test_projection_revision_activated_mirror_matches(layer_event_types) -> None:
    from constants import SearchService

    assert (
        SearchService.EventTypes.PROJECTION_REVISION_ACTIVATED
        == layer_event_types.PROJECTION_REVISION_ACTIVATED
    )


def test_the_block_lifecycle_mirrors_match(layer_event_types) -> None:
    """The retire halves, mirrored for the same reason the publish half is.

    A drift here is the same silent shape: a consumer rule subscribed to a name the emitter
    does not use matches nothing, so a withdrawn block keeps being served by whatever
    projection was supposed to drop it.
    """
    from constants import SchemaService

    assert SchemaService.EventTypes.BLOCK_DEPRECATED == layer_event_types.BLOCK_DEPRECATED
    assert SchemaService.EventTypes.BLOCK_ARCHIVED == layer_event_types.BLOCK_ARCHIVED


def test_the_presentation_update_mirror_matches(layer_event_types) -> None:
    """The presentation-PATCH signal, mirrored like the lifecycle halves.

    A drift here means an author's presentation edit reaches no entity surface
    until the next major publish — silently, because an unmatched pattern is
    silent.
    """
    from constants import SchemaService

    assert (
        SchemaService.EventTypes.BLOCK_PRESENTATION_UPDATED
        == layer_event_types.BLOCK_PRESENTATION_UPDATED
    )


def test_the_settings_update_mirror_matches(layer_event_types) -> None:
    """The settings signal the content-index reconcile and the entity read plane subscribe to."""
    from constants import SchemaService

    assert (
        SchemaService.EventTypes.BLOCK_SETTINGS_UPDATED == layer_event_types.BLOCK_SETTINGS_UPDATED
    )


def test_the_mapping_rollout_event_is_gone(layer_event_types) -> None:
    """The indexes service maps content indexes; nothing reports a search fan-out now."""
    assert not hasattr(layer_event_types, "BLOCK_MAPPING_ROLLOUT")


def test_the_v1_schema_event_is_gone(layer_event_types) -> None:
    """The V1 signal was retired with the legacy schema model; only the block one is
    left, so a consumer cannot subscribe to the wrong one."""
    assert not hasattr(layer_event_types, "SCHEMA_VERSION_PUBLISHED")


def test_the_sources_are_the_emitting_services(layer_event_types) -> None:
    """A rule keyed on the wrong source matches nothing."""
    from constants import SchemaService, SearchService

    assert SchemaService.EVENT_SOURCE == "media-lake.schema"
    assert SearchService.EVENT_SOURCE == "media-lake.search"


def test_the_search_provider_lifecycle_mirrors_match(layer_event_types) -> None:
    """The KB provisioning worker's SQS rule is keyed on these three names.

    Same silent failure shape as the block mirrors: a drift leaves a tenant's provider
    stuck in ``provisioning`` forever, with the API having published an event nothing
    routes and the worker having received nothing to fail on.
    """
    from constants import SearchService

    assert (
        SearchService.EventTypes.SEARCH_PROVIDER_REQUESTED
        == layer_event_types.SEARCH_PROVIDER_REQUESTED
    )
    assert (
        SearchService.EventTypes.SEARCH_PROVIDER_DELETION_REQUESTED
        == layer_event_types.SEARCH_PROVIDER_DELETION_REQUESTED
    )
    assert (
        SearchService.EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED
        == layer_event_types.SEARCH_PROVIDER_SYNC_REQUESTED
    )
