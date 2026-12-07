def test_entity_and_relationship_reads_keep_stamp_numbers_numeric():
    """DynamoDB returns Decimal; `hops` must read back as a number (a plural label uses it)."""
    from decimal import Decimal

    from api.models import EntityDetailResponse, RelationshipResponse

    stamp = {
        "origin": "pipeline",
        "contributions": [{"hops": Decimal(3), "prompt": {"version": Decimal(1)}}],
    }
    entity = EntityDetailResponse.from_item({"entity_id": "e1", "provenance": stamp}).model_dump(
        mode="json"
    )
    rel = RelationshipResponse.from_item(
        {
            "relationship_id": "r",
            "relationship_type": "t",
            "source_id": "a",
            "target_id": "b",
            "provenance": stamp,
        }
    ).model_dump(mode="json")
    for payload in (entity, rel):
        c = payload["provenance"]["contributions"][0]
        assert c["hops"] == 3 and isinstance(c["hops"], int)
        assert c["prompt"]["version"] == 1


def test_primary_asset_edge_serialises_the_guest_start_and_parts_in_camel_case():
    """The client reads ``guestStartTime`` and ``parts[].startTime`` off the wire."""
    from api.models import PrimaryAssetEdge

    edge = PrimaryAssetEdge(
        relationship_id="r-1",
        relationship_type="contains-interview",
        start_time="00:02:42.000",
        end_time="00:05:51.000",
        guest_start_time="00:03:05.120",
        parts=[{"startTime": "00:02:42.000", "endTime": "00:04:00.000"}],
    )

    assert edge.model_dump(mode="json", by_alias=True, exclude_none=True) == {
        "relationshipId": "r-1",
        "relationshipType": "contains-interview",
        "startTime": "00:02:42.000",
        "endTime": "00:05:51.000",
        "guestStartTime": "00:03:05.120",
        "parts": [{"startTime": "00:02:42.000", "endTime": "00:04:00.000"}],
    }


def test_primary_asset_edge_without_the_new_fields_reads_as_before():
    from api.models import PrimaryAssetEdge

    edge = PrimaryAssetEdge(relationship_id="r-1", relationship_type="contains-interview")

    dumped = edge.model_dump(mode="json", by_alias=True)
    assert dumped["guestStartTime"] is None
    assert dumped["parts"] is None


def test_primary_asset_edge_refuses_more_than_sixteen_parts():
    import pytest
    from api.models import PrimaryAssetEdge
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        PrimaryAssetEdge(
            relationship_id="r-1",
            relationship_type="contains-interview",
            parts=[{"startTime": i, "endTime": i + 1} for i in range(17)],
        )
