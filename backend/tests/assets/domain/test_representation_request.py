import pytest
from domain.representation_request import RegisterRepresentationRequest
from pydantic import ValidationError

from tests.assets.location_helpers import wire_loc


def test_camelcase_wire_maps_nested():
    req = RegisterRepresentationRequest.model_validate(
        {
            "purposes": ["editing_proxy", "viewing_proxy"],
            "structure": "single_file",
            "technical": {"codec": "h264", "height": 720},
            "derivedFrom": {"representationId": "rep-master"},
            "producedBy": {"kind": "node_run", "nodeRunId": "nr-1", "nodeVersion": "ffmpeg@2.1"},
            "components": [
                {
                    "kind": "video",
                    "layout": "single",
                    "contentHash": "abc",
                    "locations": [wire_loc("s3://proxies/p.mp4", storageClass="STANDARD")],
                }
            ],
        }
    )
    assert req.purposes == ["editing_proxy", "viewing_proxy"]
    assert req.derived_from.stored() == {"representation_id": "rep-master"}
    assert req.produced_by.node_run_id == "nr-1"
    assert req.components[0].content_hash == "abc"
    assert req.components[0].locations[0].uri == "s3://proxies/p.mp4"


def test_purposes_required():
    with pytest.raises(ValidationError):
        RegisterRepresentationRequest.model_validate({"structure": "single_file"})
