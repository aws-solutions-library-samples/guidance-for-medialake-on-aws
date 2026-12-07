"""Resolving a component whose bytes are still being uploaded (S3 GetPart intake).

A ``receiving`` Location is not an object yet, so an ordinary resolve finds nothing.
A caller that can read the arrived parts itself asks with ``allowReceiving`` and gets
the uri and the upload id, never a signed URL.
"""

from domain.representation import RepresentationStructure
from domain.resolve_service import _describe_component

COMPONENT = {"component_id": "comp-1", "role": "primary"}
RECEIVING = {
    "component_id": "comp-1",
    "uri": "s3://b/in/feed.mp4",
    "storage_class": "STANDARD",
    "storage_status": "receiving",
    "upload_id": "up-1",
}


def _describe(locations, *, allow_receiving):
    return _describe_component(
        dict(COMPONENT),
        locations,
        structure=RepresentationStructure.SINGLE_FILE,
        purpose="source/original",
        sign=True,
        allow_receiving=allow_receiving,
    )


def test_a_receiving_location_is_absent_by_default():
    described = _describe([RECEIVING], allow_receiving=False)
    assert described["availability"] == "absent"
    assert described["location"] is None


def test_a_caller_that_asks_gets_the_uri_and_upload_id_unsigned():
    described = _describe([RECEIVING], allow_receiving=True)
    assert described["availability"] == "receiving"
    assert described["location"] == {
        "uri": "s3://b/in/feed.mp4",
        "storage_class": "STANDARD",
        "storage_status": "receiving",
        "storage_tier": "online",
        "upload_id": "up-1",
    }
    assert "signed_url" not in described["location"]


def test_an_available_copy_still_wins_over_a_receiving_one():
    available = {**RECEIVING, "storage_status": "available", "uri": "s3://b/done.mp4"}
    described = _describe([RECEIVING, available], allow_receiving=True)
    assert described["availability"] == "immediate"
    assert described["location"]["uri"] == "s3://b/done.mp4"
    assert "upload_id" not in described["location"]
