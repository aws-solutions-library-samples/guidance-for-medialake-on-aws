"""``RepresentationRemoved`` conforms to its contract, and search is told about it.

The dataclass the route publishes is validated against ``contracts/events``; the asset
indexer's rule list names the event and the indexer rebuilds the document on it, so the
removed representation drops out of search.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from unittest.mock import patch

from domain.events import RepresentationRemoved

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"


def _validator():
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    resources = []
    for defs_path in sorted(_EVENTS.glob("*.defs.schema.json")):
        defs = json.loads(defs_path.read_text())
        for key in (defs["$id"], defs_path.name):
            resources.append((key, Resource.from_contents(defs, default_specification=DRAFT202012)))
    schema = json.loads((_EVENTS / "representation-removed.schema.json").read_text())
    return Draft202012Validator(schema, registry=Registry().with_resources(resources))


def _envelope(event) -> dict:
    detail = dataclasses.asdict(event)
    detail_type = detail.pop("detail_type")
    source = detail.pop("source")
    detail["event_id"] = "evt-1"  # minted at publish time
    return {"detail-type": detail_type, "source": source, "detail": detail}


def test_the_published_event_matches_the_schema():
    event = RepresentationRemoved(
        asset_id="a1",
        tenant_id="t1",
        representation_id="rep-1",
        purposes=["proxy/editing"],
        removed_by="u1",
        reason="superseded",
        rev=5,
    )
    assert list(_validator().iter_errors(_envelope(event))) == []


def test_the_fixture_matches_the_schema():
    fixture = json.loads((_EVENTS / "fixtures" / "representation-removed.valid.json").read_text())
    assert list(_validator().iter_errors(fixture)) == []


def test_a_removal_without_its_ids_is_invalid():
    for field in ("asset_id", "representation_id", "rev", "event_id"):
        envelope = _envelope(
            RepresentationRemoved(asset_id="a1", tenant_id="t1", representation_id="r", rev=1)
        )
        del envelope["detail"][field]
        assert list(_validator().iter_errors(envelope)), field


@patch("workers.index_assets.logic.search_gateway")
@patch("workers.index_assets.logic._repository")
def test_the_indexer_rebuilds_the_document_without_the_removed_representation(
    mock_repo, mock_gateway
):
    from workers.index_assets import logic

    core = {
        "entity_type": "asset_core",
        "asset_id": "a1",
        "tenant_id": "t1",
        "title": "Clip",
        "asset_type": "video",
        "status": "active",
        "PK": "TENANT#t1#ASSET#a1",
        "SK": "META#CORE",
    }
    source = {
        "entity_type": "representation",
        "representation_id": "rep-src",
        "purposes": ["source/original"],
        "structure": "single_file",
    }
    proxy = {**source, "representation_id": "rep-proxy", "purposes": ["proxy/editing"]}

    mock_repo.get_asset_tree.return_value = [core, source, proxy]
    logic.process_event("e1", "t1", "AssetCreated", {"asset_id": "a1"})
    before = mock_gateway.index_asset.call_args.args[0]
    assert "proxy/editing" in before["purposes"]

    mock_repo.get_asset_tree.return_value = [core, source]
    logic.process_event("e2", "t1", "RepresentationRemoved", {"asset_id": "a1"})
    after = mock_gateway.index_asset.call_args.args[0]
    assert mock_gateway.index_asset.call_count == 2
    assert "proxy/editing" not in after["purposes"]
