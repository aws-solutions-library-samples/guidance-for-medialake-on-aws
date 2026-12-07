"""Tests for the resolve request models — accepts[], components mode, lazy signing."""

import pytest
from domain.resolve_request import ComponentsMode, ResolveFrameRequest, ResolveRequest
from pydantic import ValidationError


def test_minimal_request_defaults_to_primary_and_signed():
    req = ResolveRequest.model_validate({"accepts": ["proxy/viewing"]})
    assert req.accepts == ["proxy/viewing"]
    assert req.constraints == {}
    assert req.components is ComponentsMode.PRIMARY
    assert req.sign is True


def test_full_request_in_camel_case():
    req = ResolveRequest.model_validate(
        {
            "accepts": ["proxy/editing", "master/mezzanine"],
            "constraints": {"maxHeight": 1080, "container": "mp4"},
            "components": "all",
            "sign": False,
        }
    )
    assert req.accepts == ["proxy/editing", "master/mezzanine"]
    assert req.constraints["maxHeight"] == 1080
    assert req.components is ComponentsMode.ALL
    assert req.sign is False


def test_a_bare_type_is_accepted_as_a_wildcard():
    assert ResolveRequest.model_validate({"accepts": ["proxy"]}).accepts == ["proxy"]


def test_an_unregistered_purpose_is_a_validation_error_not_a_no_match():
    # Refused at the boundary: a typo that resolved to no_match would send the caller
    # looking at their asset instead of at their request.
    with pytest.raises(ValidationError, match="unknown purpose"):
        ResolveRequest.model_validate({"accepts": ["viewing_proxy"]})


def test_empty_accepts_is_a_validation_error():
    with pytest.raises(ValidationError):
        ResolveRequest.model_validate({"accepts": []})


def test_accepts_is_required():
    with pytest.raises(ValidationError):
        ResolveRequest.model_validate({})


def test_an_unknown_components_mode_is_rejected():
    with pytest.raises(ValidationError):
        ResolveRequest.model_validate({"accepts": ["proxy/viewing"], "components": "some"})


# ---------------------------------------------------------------------------
# Frame requests
# ---------------------------------------------------------------------------


def test_frame_request_by_number():
    req = ResolveFrameRequest.model_validate({"accepts": ["still/filmstrip"], "frameNumber": 240})
    assert req.frame_number == 240
    assert req.timecode is None


def test_frame_request_by_timecode():
    req = ResolveFrameRequest.model_validate({"accepts": ["still/filmstrip"], "timecode": 10.0})
    assert req.timecode == 10.0


def test_frame_request_requires_one_of_number_or_timecode():
    with pytest.raises(ValidationError, match="frameNumber or timecode"):
        ResolveFrameRequest.model_validate({"accepts": ["still/filmstrip"]})


def test_frame_request_rejects_an_unregistered_purpose():
    with pytest.raises(ValidationError, match="unknown purpose"):
        ResolveFrameRequest.model_validate({"accepts": ["scrub_filmstrip"], "frameNumber": 1})
