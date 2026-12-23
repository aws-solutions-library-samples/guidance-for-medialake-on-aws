"""Tests for :meth:`AssetAccessor.resolve_subject` — the resolver integration.

``resolve_subject`` calls ``POST /v1/assets/{asset_id}/resolve`` and either returns a
:class:`ResolvedSubject` or RAISES a typed failure. There is deliberately no
success-shaped failure: the previous implementation collapsed 404, 403 and every other
status into ``availability="pending"``, which told a caller to wait for two things that
were never going to arrive and hid the third completely.

The fake responses mirror the real wire contract in
``backend/src/assets/api/routes/resolve_asset.py``: a ``data`` envelope whose
``components`` subtree keeps its producer-declared snake_case keys.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core.service_errors import ServiceRefusedError
from node_middleware.assets import (
    AssetAccessor,
    ResolvedSubject,
    SubjectAmbiguousError,
    SubjectArchivedError,
    SubjectDeniedError,
    SubjectServiceError,
    SubjectUnavailableError,
    SubjectUnresolvedError,
)

_ENDPOINT = "https://asset-service.internal/v1/assets/asset-001/resolve"


def _make_response(status_code: int, json_body: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_body
    resp.raise_for_status.return_value = None
    return resp


def _accessor(fake_http: MagicMock) -> AssetAccessor:
    return AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=fake_http,
        asset_service_url="https://asset-service.internal",
    )


def _component(component_id="comp-1", role="primary", uri="s3://b/k.mp4", signed=None):
    location = {"uri": uri, "storage_class": "STANDARD", "storage_status": "available"}
    if signed is not None:
        location["signed_url"] = signed
        location["delivery"] = "presigned"
    return {
        "component_id": component_id,
        "role": role,
        "kind": "video",
        "format": "mp4",
        "location": location,
    }


def _ok(components=None, primary="comp-1", structure="single_file") -> dict:
    return {
        "data": {
            "representationId": "rep-abc",
            "purpose": "proxy/viewing",
            "purposeRequested": ["proxy/viewing"],
            "structure": structure,
            "primaryComponentId": primary,
            "componentCount": len(components or [_component()]),
            "components": components or [_component()],
            "availability": "immediate",
        },
        "meta": {"requestId": "req-1"},
    }


# ---------------------------------------------------------------------------
# The request the accessor makes
# ---------------------------------------------------------------------------


def test_the_inventory_call_is_unsigned() -> None:
    # Signing is deferred so a node touching one of forty components does not pay to
    # mint forty URLs, and a long node does not hold URLs minted before it started.
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(200, _ok())

    _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])

    fake_http.post.assert_called_once_with(
        _ENDPOINT,
        json={"accepts": ["proxy/viewing"], "components": "primary", "sign": False},
    )


def test_components_and_constraints_are_forwarded() -> None:
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(200, _ok())

    _accessor(fake_http).resolve_subject(
        "asset-001",
        accepts=["proxy/viewing", "source/original"],
        components="all",
        constraints={"maxHeight": 720},
    )

    fake_http.post.assert_called_once_with(
        _ENDPOINT,
        json={
            "accepts": ["proxy/viewing", "source/original"],
            "components": "all",
            "sign": False,
            "constraints": {"maxHeight": 720},
        },
    )


# ---------------------------------------------------------------------------
# The resolved subject
# ---------------------------------------------------------------------------


def test_list_representations_returns_the_tree_rows_verbatim() -> None:
    """One read answers id / purpose / profile / lineage questions together."""
    fake_http = MagicMock()
    reps = [
        {"representationId": "rep-a", "purposes": ["source/original"], "version": 3},
        {"representationId": "rep-b", "purposes": ["analysis/speech"], "derivedFrom": {"x": 1}},
    ]
    fake_http.get.return_value = _make_response(200, {"data": {"representations": reps}})

    out = _accessor(fake_http).list_representations("asset-001")

    fake_http.get.assert_called_once_with("https://asset-service.internal/v1/assets/asset-001")
    assert out == reps


def test_list_representations_surfaces_a_lookup_failure() -> None:
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(404, {"data": None})
    with pytest.raises(ServiceRefusedError) as excinfo:
        _accessor(fake_http).list_representations("asset-001")
    assert excinfo.value.status_code == 404


def test_identity_fields_are_read_when_the_resolver_reports_them() -> None:
    """versionId / sourceVersionId / contentHash / derivedFrom (additive on the resolve route) land on the
    subject so a node can pin what it read; derivedFrom's subtree is passed verbatim."""
    fake_http = MagicMock()
    body = _ok()
    body["data"].update(
        {
            "versionId": "v4",
            "sourceVersionId": "v2",
            "contentHash": "crc64-v4",
            "derivedFrom": {"representation_id": "rep-src", "asset_id": "asset-001"},
        }
    )
    fake_http.post.return_value = _make_response(200, body)

    subject = _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])

    assert subject.version_id == "v4"
    assert subject.source_version_id == "v2"
    assert subject.content_hash == "crc64-v4"
    assert subject.derived_from == {"representation_id": "rep-src", "asset_id": "asset-001"}


def test_identity_fields_default_to_none_against_an_older_resolver() -> None:
    """The layer and the Asset Service deploy independently."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(200, _ok())

    subject = _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])

    assert subject.version_id is None
    assert subject.source_version_id is None
    assert subject.content_hash is None
    assert subject.derived_from is None


def test_a_hit_returns_a_typed_subject_with_a_component_list() -> None:
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(200, _ok())

    subject = _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])

    assert isinstance(subject, ResolvedSubject)
    assert subject.asset_id == "asset-001"
    assert subject.representation_id == "rep-abc"
    assert subject.purpose == "proxy/viewing"
    assert subject.purpose_requested == ["proxy/viewing"]
    # ALWAYS a list, length 1 for a single file.
    assert [c.component_id for c in subject.components] == ["comp-1"]
    assert subject.primary().uri == "s3://b/k.mp4"


def test_the_matched_purpose_is_reported_so_a_second_choice_is_visible() -> None:
    fake_http = MagicMock()
    body = _ok()
    body["data"]["purpose"] = "source/original"
    body["data"]["purposeRequested"] = ["proxy/viewing", "source/original"]
    fake_http.post.return_value = _make_response(200, body)

    subject = _accessor(fake_http).resolve_subject(
        "asset-001", accepts=["proxy/viewing", "source/original"]
    )

    assert subject.purpose == "source/original"


def test_components_are_addressable_by_role() -> None:
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(
        200,
        _ok(
            components=[
                _component("comp-m", "manifest", "s3://b/i.m3u8"),
                _component("comp-a", "audio.dialogue", "s3://b/d.wav"),
                _component("comp-b", "audio.music", "s3://b/m.wav"),
            ],
            primary="comp-m",
            structure="multi_track_package",
        ),
    )

    subject = _accessor(fake_http).resolve_subject(
        "asset-001", accepts=["master/mezzanine"], components="all"
    )

    # A bare slot picks up its discriminators, so a caller asking for "the audio
    # tracks" does not need to know which names a producer chose.
    assert {c.component_id for c in subject.by_role("audio")} == {"comp-a", "comp-b"}
    assert subject.primary().component_id == "comp-m"


def test_a_sequence_descriptor_survives_onto_the_component() -> None:
    fake_http = MagicMock()
    row = _component("comp-f", "frames", "s3://b/frames/")
    row["sequence"] = {"prefix": "s3://b/frames/", "template": "%06d.jpg", "start": 1, "end": 40000}
    fake_http.post.return_value = _make_response(200, _ok(components=[row], primary="comp-f"))

    subject = _accessor(fake_http).resolve_subject("asset-001", accepts=["still/filmstrip"])

    # The descriptor is why forty thousand frames are one component.
    assert subject.components[0].sequence["end"] == 40000


# ---------------------------------------------------------------------------
# Lazy signing
# ---------------------------------------------------------------------------


def test_url_triggers_exactly_one_signed_reresolve_and_memoizes() -> None:
    fake_http = MagicMock()
    unsigned = _make_response(200, _ok())
    signed = _make_response(200, _ok(components=[_component(signed="https://signed/k.mp4")]))
    fake_http.post.side_effect = [unsigned, signed]

    subject = _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])
    assert fake_http.post.call_count == 1
    assert subject.primary().signed_url is None

    assert subject.url() == "https://signed/k.mp4"
    assert fake_http.post.call_count == 2
    # Second read must not re-sign — one round trip covers every component.
    assert subject.url() == "https://signed/k.mp4"
    assert fake_http.post.call_count == 2

    assert fake_http.post.call_args_list[1].kwargs["json"]["sign"] is True


def test_the_uri_is_available_without_signing_anything() -> None:
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(200, _ok())

    subject = _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])

    assert subject.primary().uri == "s3://b/k.mp4"
    assert fake_http.post.call_count == 1


# ---------------------------------------------------------------------------
# Every refusal is typed, and none of them look like success
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (404, "REPRESENTATION_UNAVAILABLE", SubjectUnresolvedError),
        (409, "ASSET_RESOLVE_ARCHIVED", SubjectArchivedError),
        (409, "ASSET_RESOLVE_AMBIGUOUS", SubjectAmbiguousError),
        (403, "FORBIDDEN", SubjectDeniedError),
    ],
)
def test_each_refusal_maps_to_its_own_error(status, code, expected) -> None:
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(
        status, {"data": None, "error": {"code": code, "message": "nope"}}
    )

    with pytest.raises(expected) as raised:
        _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])

    # The failure carries what a handler needs to report it without re-deriving.
    assert raised.value.asset_id == "asset-001"
    assert raised.value.accepts == ["proxy/viewing"]


def test_a_5xx_is_a_service_failure_not_an_absent_representation() -> None:
    """A 5xx says nothing about the asset, so it must not claim the asset is absent.

    This asserted ``SubjectUnresolvedError`` — "no representation satisfies your
    accepts" — for an empty error body behind an HTTP 500. That conflated a service
    outage with a definitive statement about the asset, and it mattered once the
    middleware started classifying refusals: ``SubjectUnresolvedError`` maps to
    ``NodePermanentError``, so a transient Asset Service blip would have failed the
    run outright with no Step Functions retry.
    """
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(500, {"data": None, "error": {}})

    with pytest.raises(SubjectServiceError) as raised:
        _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])

    # Still a HARD failure — resolution never degrades to an empty result.
    assert isinstance(raised.value, SubjectUnavailableError)
    # And explicitly NOT the "nothing matched" answer.
    assert not isinstance(raised.value, SubjectUnresolvedError)
    assert raised.value.asset_id == "asset-001"
    assert raised.value.accepts == ["proxy/viewing"]


def test_a_malformed_error_body_does_not_mask_the_failure() -> None:
    """An unparseable body must not swallow the status that explains the failure."""
    fake_http = MagicMock()
    resp = MagicMock()
    resp.status_code = 502
    resp.json.side_effect = ValueError("not json")
    fake_http.post.return_value = resp

    with pytest.raises(SubjectServiceError, match="502"):
        _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])


def test_a_4xx_with_an_unrecognised_code_is_still_unresolved() -> None:
    """Only 5xx is reclassified. A 4xx the service did not label stays 'unresolved'.

    Guards the boundary of the fix above: it must not turn every unlabelled failure
    into a retryable service error, which would reintroduce retry amplification on
    genuinely permanent refusals from the other side.
    """
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(404, {"data": None, "error": {}})

    with pytest.raises(SubjectUnresolvedError):
        _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])


def test_a_package_with_no_entry_point_refuses_primary_locally() -> None:
    # The service answers `all` happily; asking for THE component is what has no answer.
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(
        200,
        _ok(
            components=[
                _component("comp-a", "audio.dialogue", "s3://b/d.wav"),
                _component("comp-v", "video", "s3://b/v.mp4"),
            ],
            primary=None,
            structure="multi_track_package",
        ),
    )

    subject = _accessor(fake_http).resolve_subject(
        "asset-001", accepts=["master/mezzanine"], components="all"
    )

    with pytest.raises(SubjectAmbiguousError):
        subject.primary()
    # ...but the components themselves are readable, which is the point of asking
    # for all of them.
    assert len(subject.components) == 2


# ---------------------------------------------------------------------------
# Configuration failures
# ---------------------------------------------------------------------------


def test_resolve_without_http_client_raises_runtime_error() -> None:
    accessor = AssetAccessor(content_bucket="content-bucket", tenant_id="tenant-1")
    with pytest.raises(RuntimeError, match="http_client"):
        accessor.resolve_subject("asset-999", accepts=["proxy/viewing"])


def test_resolve_without_asset_service_url_raises_runtime_error(monkeypatch) -> None:
    monkeypatch.delenv("ASSET_SERVICE_URL", raising=False)
    accessor = AssetAccessor(
        content_bucket="content-bucket", tenant_id="tenant-1", http_client=MagicMock()
    )
    with pytest.raises(RuntimeError, match="asset_service_url"):
        accessor.resolve_subject("asset-999", accepts=["proxy/viewing"])


# ---------------------------------------------------------------------------
# Regression
# ---------------------------------------------------------------------------


def test_existing_asset_uri_unaffected() -> None:
    accessor = AssetAccessor(content_bucket="my-bucket", tenant_id="t1")
    assert accessor.asset_uri("a1") == "s3://my-bucket/tenants/t1/assets/a1"


def test_a_403_is_denied_even_with_no_error_code() -> None:
    """Permission failures are decided by STATUS, not by an optional error code.

    A 403 whose body carries no recognisable code fell through to the
    ``SubjectUnresolvedError`` default — "no representation satisfies your accepts" —
    which sends an operator to produce a representation when the real answer is an
    entitlement. Same class of mislabelling as the 5xx case, and worse, because the
    suggested action is wrong rather than merely unsupported.
    """
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(403, {"data": None, "error": {}})

    with pytest.raises(SubjectDeniedError) as raised:
        _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])

    assert not isinstance(raised.value, SubjectUnresolvedError)
    assert raised.value.asset_id == "asset-001"


def test_a_401_is_denied_too() -> None:
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(401, {"data": None, "error": {}})

    with pytest.raises(SubjectDeniedError):
        _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])


def test_a_403_with_a_malformed_body_is_still_denied() -> None:
    fake_http = MagicMock()
    resp = MagicMock()
    resp.status_code = 403
    resp.json.side_effect = ValueError("not json")
    fake_http.post.return_value = resp

    with pytest.raises(SubjectDeniedError, match="403"):
        _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])


def test_an_explicit_forbidden_code_still_maps_to_denied() -> None:
    """The code-based path must keep working for a service that does send one."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(
        404, {"data": None, "error": {"code": "FORBIDDEN", "message": "nope"}}
    )

    with pytest.raises(SubjectDeniedError):
        _accessor(fake_http).resolve_subject("asset-001", accepts=["proxy/viewing"])
