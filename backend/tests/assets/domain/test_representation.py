import pytest
from domain.representation import Location, Representation, RepresentationStructure
from pydantic import ValidationError


def test_representation_defaults_and_purposes_set():
    rep = Representation(
        representation_id="rep-master",
        asset_id="asset-1",
        purposes={"master", "viewing_proxy"},
        structure=RepresentationStructure.SINGLE_FILE,
        technical={"codec": "h264", "height": 1080},
    )
    assert rep.purposes == {"master", "viewing_proxy"}
    assert rep.structure == "single_file"
    assert rep.version == 1
    assert rep.derived_from is None


def test_location_is_one_physical_copy():
    loc = Location(
        location_id="loc-use1",
        component_id="comp-v",
        provider="s3",
        uri="s3://bucket/key.mp4",
        locator={"region": "us-east-1", "bucket": "bucket", "key": "key.mp4"},
        storage_class="STANDARD",
        storage_status="available",
    )
    assert loc.uri == "s3://bucket/key.mp4"
    assert loc.replica_of is None


def test_representation_rejects_invalid_structure():
    with pytest.raises(ValidationError):
        Representation(
            representation_id="r",
            asset_id="a",
            structure="not_a_structure",
        )


def test_representation_requires_identifiers():
    with pytest.raises(ValidationError):
        Representation(
            structure=RepresentationStructure.SINGLE_FILE,
        )
