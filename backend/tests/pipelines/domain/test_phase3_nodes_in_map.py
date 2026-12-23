"""The pipeline service nodes that act per item can be a map-items processor.

Each declares a Map-safe ``write_scope`` in its manifest; an undeclared one reads as
``shared_resource`` and the deploy refuses the Map (``PIPE_MAP_VALIDATION``).
``start-connector-sync`` starts one connector-wide job, so it stays ``shared_resource``
and is refused on purpose.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.map_config import MapConfigError, validate_processor_eligibility

NODES = Path(__file__).resolve().parents[4] / "extensions" / "nodes"

PER_ITEM = (
    "place-asset-hold",
    "remove-asset-relationship",
    "set-share-link",
    "set-entity-state",
    "remove-entity-relationship",
    "resolve-team-members",
    "detect-objects",
    "generate-audio",
    "generate-video",
)


def _manifest(node: str) -> dict:
    return json.loads((NODES / node / "1.0.0" / "node-manifest.json").read_text())


@pytest.mark.parametrize("node", PER_ITEM)
def test_each_per_item_node_is_an_eligible_map_processor(node: str) -> None:
    validate_processor_eligibility(_manifest(node), node_type=node)


def test_a_connector_sync_is_not_a_map_processor() -> None:
    with pytest.raises(MapConfigError, match="shared_resource"):
        validate_processor_eligibility(
            _manifest("start-connector-sync"), node_type="start-connector-sync"
        )
