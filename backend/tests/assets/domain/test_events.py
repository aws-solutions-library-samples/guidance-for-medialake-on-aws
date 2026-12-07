"""Tests for asset domain events — shape and serialization."""

from dataclasses import asdict

from domain.events import RepresentationReclassified


def test_representation_reclassified_detail_type():
    evt = RepresentationReclassified(
        asset_id="asset-1",
        tenant_id="tenant-1",
        representation_id="rep-1",
        added_purposes=["proxy/viewing"],
        removed_purposes=[],
        purposes=["source/original", "proxy/viewing"],
        technical_changed=False,
        version_id="ver-1",
        produced_by={"pipeline_id": "pipe-1"},
    )
    assert evt.detail_type == "RepresentationReclassified"


def test_representation_reclassified_source():
    evt = RepresentationReclassified()
    assert evt.source == "media-lake.assets"


def test_representation_reclassified_serialization_carries_purposes():
    evt = RepresentationReclassified(
        asset_id="asset-2",
        tenant_id="tenant-2",
        representation_id="rep-2",
        added_purposes=["proxy/viewing"],
        removed_purposes=["source/original"],
        purposes=["proxy/viewing"],
        technical_changed=True,
        version_id="ver-3",
        produced_by={"pipeline_id": "pipe-2"},
    )
    detail = asdict(evt)
    assert detail["added_purposes"] == ["proxy/viewing"]
    assert detail["removed_purposes"] == ["source/original"]
    assert detail["purposes"] == ["proxy/viewing"]
    assert detail["technical_changed"] is True
    assert detail["version_id"] == "ver-3"
    assert detail["asset_id"] == "asset-2"
    assert detail["representation_id"] == "rep-2"
    assert detail["produced_by"] == {"pipeline_id": "pipe-2"}


def test_representation_reclassified_source_and_detail_type_are_not_init_args():
    """source and detail_type must be fixed (init=False), not overridable."""
    import dataclasses

    fields_by_name = {f.name: f for f in dataclasses.fields(RepresentationReclassified)}
    assert fields_by_name["source"].init is False
    assert fields_by_name["detail_type"].init is False
