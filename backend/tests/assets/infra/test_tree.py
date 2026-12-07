import pytest
from infra.tree import assemble_tree


def test_assemble_nests_locations_under_components_under_representations():
    rows = [
        {
            "entity_type": "asset_core",
            "asset_id": "a1",
            "title": "x",
            "status": "active",
            "asset_type": "video",
        },
        {
            "entity_type": "representation",
            "representation_id": "rep1",
            "purposes": ["master"],
            "structure": "single_file",
        },
        {
            "entity_type": "component",
            "representation_id": "rep1",
            "component_id": "c1",
            "kind": "video",
        },
        {
            "entity_type": "location",
            "representation_id": "rep1",
            "component_id": "c1",
            "location_id": "l1",
            "uri": "s3://b/k.mp4",
        },
        {"entity_type": "relationship", "edge_type": "USES", "target_asset_id": "a2"},
    ]
    tree = assemble_tree(rows)
    assert tree["asset_id"] == "a1"
    assert len(tree["representations"]) == 1
    rep = tree["representations"][0]
    assert rep["representation_id"] == "rep1"
    assert rep["components"][0]["component_id"] == "c1"
    assert rep["components"][0]["locations"][0]["uri"] == "s3://b/k.mp4"
    assert tree["relationships"][0]["target_asset_id"] == "a2"


def test_assemble_raises_when_no_core_row():
    with pytest.raises(ValueError):
        assemble_tree([{"entity_type": "representation", "representation_id": "r"}])


def test_assemble_multi_representation_no_cross_contamination():
    """Test multiple representations with separate components and locations."""
    rows = [
        {
            "entity_type": "asset_core",
            "asset_id": "a1",
            "title": "multi-rep asset",
            "status": "active",
            "asset_type": "video",
        },
        # Representation 1 with component c1
        {
            "entity_type": "representation",
            "representation_id": "rep1",
            "purposes": ["master"],
            "structure": "single_file",
        },
        {
            "entity_type": "component",
            "representation_id": "rep1",
            "component_id": "c1",
            "kind": "video",
        },
        {
            "entity_type": "location",
            "representation_id": "rep1",
            "component_id": "c1",
            "location_id": "l1",
            "uri": "s3://b/video.mp4",
        },
        # Representation 2 with component c2
        {
            "entity_type": "representation",
            "representation_id": "rep2",
            "purposes": ["proxy"],
            "structure": "single_file",
        },
        {
            "entity_type": "component",
            "representation_id": "rep2",
            "component_id": "c2",
            "kind": "video",
        },
        {
            "entity_type": "location",
            "representation_id": "rep2",
            "component_id": "c2",
            "location_id": "l2",
            "uri": "s3://b/proxy.mp4",
        },
    ]
    tree = assemble_tree(rows)
    assert len(tree["representations"]) == 2
    rep1 = next(r for r in tree["representations"] if r["representation_id"] == "rep1")
    rep2 = next(r for r in tree["representations"] if r["representation_id"] == "rep2")
    # rep1 should have only c1
    assert len(rep1["components"]) == 1
    assert rep1["components"][0]["component_id"] == "c1"
    assert len(rep1["components"][0]["locations"]) == 1
    assert rep1["components"][0]["locations"][0]["uri"] == "s3://b/video.mp4"
    # rep2 should have only c2
    assert len(rep2["components"]) == 1
    assert rep2["components"][0]["component_id"] == "c2"
    assert len(rep2["components"][0]["locations"]) == 1
    assert rep2["components"][0]["locations"][0]["uri"] == "s3://b/proxy.mp4"


def test_assemble_orphan_location_dropped():
    """Test that locations referencing non-existent components are silently dropped."""
    rows = [
        {
            "entity_type": "asset_core",
            "asset_id": "a1",
            "title": "orphan test",
            "status": "active",
            "asset_type": "video",
        },
        {
            "entity_type": "representation",
            "representation_id": "rep1",
            "purposes": ["master"],
            "structure": "single_file",
        },
        {
            "entity_type": "component",
            "representation_id": "rep1",
            "component_id": "c1",
            "kind": "video",
        },
        # Location referencing non-existent component c-missing
        {
            "entity_type": "location",
            "representation_id": "rep1",
            "component_id": "c-missing",
            "location_id": "l-orphan",
            "uri": "s3://b/orphan.mp4",
        },
    ]
    tree = assemble_tree(rows)
    rep1 = tree["representations"][0]
    # rep1 should have only c1, with empty locations
    assert len(rep1["components"]) == 1
    assert rep1["components"][0]["component_id"] == "c1"
    assert len(rep1["components"][0]["locations"]) == 0
    # Orphan location should not appear anywhere
    assert not any(
        loc.get("location_id") == "l-orphan"
        for rep in tree["representations"]
        for comp in rep["components"]
        for loc in comp["locations"]
    )


def test_assemble_raises_on_empty_input():
    """Test that assemble_tree raises ValueError when given an empty input."""
    with pytest.raises(ValueError, match="asset tree is missing the core metadata"):
        assemble_tree([])
