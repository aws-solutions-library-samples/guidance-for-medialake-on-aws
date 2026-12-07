"""Decision rule U: multipart-upload intake (S3 GetPart).

A connector that read the first part of an in-progress upload registers the asset
before the object exists. The rule must keep that registration and the completion
registration of the same uri from being read as two versions of the content.
"""

from domain.register_request import RegisterAssetRequest
from domain.registration import Decision, registration_decision

from tests.assets.location_helpers import wire_loc

RECEIVING = {"PK": "TENANT#t#ASSET#a1", "storage_status": "receiving", "content_hash": None}
AVAILABLE = {"PK": "TENANT#t#ASSET#a1", "storage_status": "available", "content_hash": "h1"}


def _decide(location_hit, **kwargs):
    return registration_decision(location_hit=location_hit, hash_hits=[], object_tags={}, **kwargs)


def test_first_part_of_an_unknown_uri_mints_a_new_asset():
    assert _decide(None, incoming_in_progress=True).decision == Decision.NEW_ASSET


def test_the_same_upload_announced_again_is_a_no_op():
    assert _decide(RECEIVING, incoming_in_progress=True).decision == Decision.NO_OP


def test_a_new_upload_over_an_existing_object_does_not_touch_it():
    """The existing bytes stay authoritative until the new upload completes."""
    result = _decide(AVAILABLE, incoming_in_progress=True, incoming_size=None)
    assert result.decision == Decision.NO_OP


def test_completion_of_a_receiving_location_finalizes_it():
    result = _decide(RECEIVING, incoming_hash="h-final", incoming_size=50_000_000, prior_size=None)
    assert result.decision == Decision.UPLOAD_FINALIZED
    assert result.context["location"] is RECEIVING


def test_completion_without_a_hash_still_finalizes():
    """No native CRC64NVME (the upload used another algorithm): size alone lands it."""
    assert _decide(RECEIVING, incoming_size=10).decision == Decision.UPLOAD_FINALIZED


def test_completion_over_an_available_location_keeps_the_version_rule():
    result = _decide(AVAILABLE, incoming_hash="h2", incoming_size=10)
    assert result.decision == Decision.NEW_VERSION


def test_request_carries_upload_fields_from_the_camelcase_wire():
    req = RegisterAssetRequest.model_validate(
        {
            "storageLocation": wire_loc("s3://b/k.mp4"),
            "classification": {"mediaType": "video"},
            "uploadId": "up-1",
            "uploadStatus": "in_progress",
        }
    )
    assert req.upload_id == "up-1"
    assert req.upload_status == "in_progress"
