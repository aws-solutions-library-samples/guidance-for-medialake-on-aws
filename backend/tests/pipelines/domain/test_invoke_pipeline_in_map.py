"""invoke-pipeline may be a map-items processor because it declares its write scope."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.map_config import MapConfigError, is_blocking_processor, validate_processor_eligibility

NODES = Path(__file__).resolve().parents[4] / "extensions" / "nodes" / "invoke-pipeline"


def _manifest(version: str) -> dict:
    return json.loads((NODES / version / "node-manifest.json").read_text())


def test_it_is_an_eligible_blocking_processor() -> None:
    manifest = _manifest("1.0.0")
    validate_processor_eligibility(manifest, node_type="invoke-pipeline")
    assert is_blocking_processor(manifest)  # charged its real history cost per item


def test_without_its_map_declarations_it_is_ineligible() -> None:
    """Eligibility comes from the manifest's declarations, not from the node type: the same
    body without ``write_scope`` / ``map_compatible`` is refused."""
    manifest = _manifest("1.0.0")
    manifest.pop("write_scope")
    manifest.pop("map_compatible")
    with pytest.raises(MapConfigError, match="write_scope"):
        validate_processor_eligibility(manifest, node_type="invoke-pipeline")
