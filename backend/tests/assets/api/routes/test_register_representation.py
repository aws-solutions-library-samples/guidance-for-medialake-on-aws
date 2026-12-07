import json
from unittest.mock import MagicMock, patch

from domain.events import RepresentationRegistered, RepresentationSuperseded

from tests.assets.location_helpers import wire_loc

_BODY = {
    "purposes": ["proxy/editing"],
    "structure": "single_file",
    "technical": {"codec": "h264", "height": 720},
    "components": [
        {
            "kind": "video",
            "contentHash": "h1",
            "locations": [wire_loc("s3://p/720.mp4")],
        }
    ],
}


def _event(asset_id, body):
    return {
        "httpMethod": "POST",
        "path": f"/assets/{asset_id}/representations",
        "resource": "/assets/{asset_id}/representations",
        "pathParameters": {"asset_id": asset_id},
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_register_representation_201(mock_ctx, mock_repo, mock_publish, lambda_context):
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1")
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    # No prior representation: these register a new one. A bare mock would answer the
    # create-vs-version read with a truthy mock and take the content-changed branch.
    mock_repo.get_representation.return_value = None
    resp = h.handler(_event("a1", _BODY), lambda_context)
    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["assetId"] == "a1"
    assert data["representationId"]
    # Components are self-describing records, so a caller can label them without
    # a second read; kind comes straight from the registration request.
    assert isinstance(data["components"], list)
    assert data["components"][0]["componentId"]
    assert data["components"][0]["kind"] == "video"
    assert json.loads(resp["body"])["meta"]["requestId"] == "req-1"
    mock_publish.assert_called_once()
    ev = mock_publish.call_args[0][0]
    assert isinstance(ev, RepresentationRegistered)
    assert ev.asset_id == "a1"
    assert ev.representation_id
    assert ev.purposes == ["proxy/editing"]
    assert ev.origin == "manual"
    assert ev.produced_by == {}


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_register_representation_404_when_asset_missing(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1")
    mock_repo.find_meta_core.return_value = None
    resp = h.handler(_event("missing", _BODY), lambda_context)
    assert resp["statusCode"] == 404
    mock_publish.assert_not_called()


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_register_representation_master_allowed_for_derived(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    """purposes=["master/preservation"] on a fresh (non-source) rep is allowed (Fix #3).

    assert_reclassify_allowed(current=[], add=["master/preservation"]) is valid: no source_original
    in current, so the forbidden-combo guard does not trigger.
    """
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1")
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    # No prior representation: these register a new one. A bare mock would answer the
    # create-vs-version read with a truthy mock and take the content-changed branch.
    mock_repo.get_representation.return_value = None
    body = dict(_BODY, purposes=["master/preservation"])
    resp = h.handler(_event("a1", body), lambda_context)
    assert resp["statusCode"] == 201, resp["body"]
    mock_publish.assert_called_once()


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_register_representation_source_original_and_master_rejected_422(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    """purposes=["source/original","master/preservation"] is the forbidden combo → 422 (Fix #3).

    The source_original invariant prohibits master on a rep that is also source_original.
    assert_reclassify_allowed raises PurposeForbiddenError which the route must surface as 422.
    """
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1")
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    # No prior representation: these register a new one. A bare mock would answer the
    # create-vs-version read with a truthy mock and take the content-changed branch.
    mock_repo.get_representation.return_value = None
    body = dict(_BODY, purposes=["source/original", "master/preservation"])
    resp = h.handler(_event("a1", body), lambda_context)
    assert resp["statusCode"] == 422, resp["body"]
    payload = json.loads(resp["body"])
    assert payload["error"]["code"] == "REPRESENTATION_PURPOSE_FORBIDDEN"
    mock_publish.assert_not_called()


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_a_changed_re_registration_announces_a_supersede_not_a_registration(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    """The Entity projector derives the SUPERSEDES edge from this event.

    Announcing a version bump as RepresentationRegistered would tell consumers a new
    representation had appeared when an existing one moved forward, and would leave the
    version chain without a graph edge.
    """
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1")
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-fixed123",
        "current_version_id": "ver-1",
        "purposes": ["proxy/editing"],
        "structure": "single_file",
        "freshness": {"source_content_hash": "a-hash-of-the-previous-render"},
    }
    mock_repo.get_representation_subtree.return_value = []
    mock_repo.get_representation_version.return_value = {
        "version_id": "ver-1",
        "order_key": "2026-01-01T00:00:00Z#",
    }
    body = {
        "representationId": "rep-fixed123",
        "purposes": ["proxy/editing"],
        "structure": "single_file",
        "components": [
            {
                "kind": "video",
                "contentHash": "brand-new-bytes",
                "locations": [wire_loc("s3://p/v2.mp4")],
            }
        ],
    }

    resp = h.handler(_event("a1", body), lambda_context)

    assert resp["statusCode"] == 201
    ev = mock_publish.call_args[0][0]
    assert isinstance(ev, RepresentationSuperseded)
    assert ev.previous_version_id == "ver-1"
    assert ev.version_id and ev.version_id != "ver-1"


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_an_unchanged_re_registration_announces_a_reaffirmation_not_a_registration(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    """Same identity, same bytes: nothing appeared, nothing moved (story A2-5).

    Until this, an unchanged re-registration published RepresentationRegistered, so
    every pipeline triggered on Registered re-ran whenever an upstream re-run
    re-registered an identical proxy — and a producer/consumer pair on one purpose
    could fan out indefinitely.
    """
    import api.handler as h
    from domain.events import RepresentationReaffirmed
    from domain.representation_request import RegisterRepresentationRequest
    from domain.representation_service import _representation_content_hash

    body = {
        "representationId": "rep-fixed123",
        "purposes": ["proxy/editing"],
        "structure": "single_file",
        "components": [
            {
                "kind": "video",
                "contentHash": "same-bytes",
                "locations": [wire_loc("s3://p/v3.mp4")],
            }
        ],
    }
    # The stored hash is the service's digest over the component set, so derive it
    # with the same helper the route uses — "same bytes" must mean the same digest.
    stored_hash = _representation_content_hash(
        RegisterRepresentationRequest.model_validate(body).components
    )

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1")
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-fixed123",
        "current_version_id": "ver-3",
        "purposes": ["proxy/editing"],
        "structure": "single_file",
        "content_hash": stored_hash,
    }
    mock_repo.get_representation_subtree.return_value = []

    resp = h.handler(_event("a1", body), lambda_context)

    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["created"] is False
    assert data["supersededFrom"] is None
    mock_publish.assert_called_once()
    ev = mock_publish.call_args[0][0]
    assert isinstance(ev, RepresentationReaffirmed)
    assert ev.representation_id == "rep-fixed123"
    assert ev.version_id == "ver-3"
    assert ev.purposes == ["proxy/editing"]
    assert not isinstance(ev, RepresentationRegistered)


@patch("api.routes.register_representation._execution_verifier")
@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_a_node_run_registration_is_stamped_with_the_verified_writer_run(
    mock_ctx, mock_repo, mock_publish, mock_verifier, lambda_context
):
    """The representation and the event carry ONE provenance stamp: origin pipeline,
    the Pipelines service's writer run snapshot, the body's contributions."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1",
        user_id="svc",
        correlation_id="req-1",
        principal_type="service",
        principal_id="svc",
    )
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_representation.return_value = None
    mock_verifier.verify.return_value = MagicMock(
        verified=True,
        writer_run={
            "executionId": "exec-1",
            "pipeline": {
                "kind": "pipeline",
                "id": "pipe-1",
                "nameAtWrite": "Proxies",
                "version": 2,
            },
            "node": {
                "kind": "node",
                "id": "mediaconvert-submit",
                "nameAtWrite": "mediaconvert-submit",
            },
        },
    )
    contribution = {
        "role": "render",
        "invocationId": "inv-1",
        "model": {"kind": "model", "id": "m", "coordinate": "prov/m", "nameAtWrite": "M"},
    }
    body = {
        **_BODY,
        "producedBy": {
            "kind": "node_run",
            "pipelineRunId": "exec-1",
            "nodeRunId": "nr-1",
            "contributions": [contribution],
        },
        "derivedFrom": {"representation_id": "rep-src"},
    }
    resp = h.handler(_event("a1", body), lambda_context)
    assert resp["statusCode"] == 201, resp["body"]
    mock_verifier.verify.assert_called_once_with("t1", "nr-1")
    stored = mock_repo.put_representation.call_args[0][2]
    stamp = stored["provenance"]
    assert stamp["origin"] == "pipeline" and stamp["actor"] == {"kind": "pipeline", "id": "pipe-1"}
    assert stamp["writerRun"]["nodeRunId"] == "nr-1"
    assert stamp["writerRun"]["pipeline"]["nameAtWrite"] == "Proxies"
    assert stamp["contributions"][0]["invocationId"] == "inv-1"
    assert stamp["derivedFrom"] == [{"kind": "representation", "id": "rep-src"}]
    ev = mock_publish.call_args[0][0]
    assert isinstance(ev, RepresentationRegistered)
    assert ev.provenance == stamp


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_a_manual_registration_is_stamped_with_the_person(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1",
        user_id="u1",
        correlation_id="req-1",
        principal_type="user",
        principal_id="u1",
    )
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_representation.return_value = None
    resp = h.handler(_event("a1", _BODY), lambda_context)
    assert resp["statusCode"] == 201
    stamp = mock_repo.put_representation.call_args[0][2]["provenance"]
    assert stamp["origin"] == "user" and stamp["actor"] == {"kind": "user", "id": "u1"}
    assert stamp["contributions"] == [] and "writerRun" not in stamp


_SOURCE_BODY = {
    "purposes": ["source/original"],
    "structure": "single_file",
    "technical": {"media_type": "video", "format": "mp4"},
    "sizeBytes": 4096,
    "components": [
        {
            "kind": "video",
            "format": "mp4",
            "contentHash": "h-range",
            "locations": [wire_loc("s3://managed/range.mp4")],
        }
    ],
}


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_first_source_original_after_the_mint_announces_the_file_entering_the_catalog(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    """A derived asset gains its file when a pipeline registers its range as source/original;
    the connector-ingest announcement the default pipelines start on is released then."""
    import api.handler as h
    from domain.events import ObjectIngested

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1")
    mock_repo.find_meta_core.return_value = {
        "asset_id": "a-derived",
        "asset_type": "video",
        "connector_id": "c1",
        "source_asset_id": "a-source",
    }
    mock_repo.list_representations.return_value = []
    mock_repo.get_representation.return_value = None
    resp = h.handler(_event("a-derived", _SOURCE_BODY), lambda_context)
    assert resp["statusCode"] == 201, resp["body"]
    events = [call.args[0] for call in mock_publish.call_args_list]
    assert isinstance(events[0], RepresentationRegistered)
    ingested = events[1]
    assert isinstance(ingested, ObjectIngested)
    assert ingested.asset_id == "a-derived"
    assert ingested.connector_id == "c1"
    assert ingested.asset_type == "video"
    assert ingested.asset_sub_type == "mp4"
    assert ingested.mime_type == "video/mp4"
    assert ingested.size == 4096
    assert ingested.storage_location == {"provider": "s3", "uri": "s3://managed/range.mp4"}
    assert ingested.ingest_origin == "source_representation_registered"


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_a_second_source_original_announces_nothing(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1")
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "asset_type": "video"}
    mock_repo.list_representations.return_value = [
        {"representation_id": "rep-original", "purposes": ["source/original"]}
    ]
    mock_repo.get_representation.return_value = None
    resp = h.handler(_event("a1", _SOURCE_BODY), lambda_context)
    assert resp["statusCode"] == 201, resp["body"]
    assert [type(c.args[0]).__name__ for c in mock_publish.call_args_list] == [
        "RepresentationRegistered"
    ]


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_a_proxy_registration_never_announces_an_ingest(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1")
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "asset_type": "video"}
    mock_repo.get_representation.return_value = None
    resp = h.handler(_event("a1", _BODY), lambda_context)
    assert resp["statusCode"] == 201
    mock_repo.list_representations.assert_not_called()
    assert [type(c.args[0]).__name__ for c in mock_publish.call_args_list] == [
        "RepresentationRegistered"
    ]


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_register_representation_400_on_a_bad_technical_entry(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    """The technical shape is checked before anything is written."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1")
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_representation.return_value = None
    body = {**_BODY, "technical": {"video": [{"width": 1920}]}}
    resp = h.handler(_event("a1", body), lambda_context)
    assert resp["statusCode"] == 400
    error = json.loads(resp["body"])["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert "video is one object" in error["message"]
    mock_repo.put_representation.assert_not_called()
    mock_publish.assert_not_called()


@patch("api.routes.register_representation.publish_event")
@patch("api.routes.register_representation._repository")
@patch("api.routes.register_representation.get_current_context")
def test_register_representation_keeps_unknown_technical_keys(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1")
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_representation.return_value = None
    technical = {"x_tool": {"a": 1}, "video": {"width": 1280, "format_profile": "Main"}}
    resp = h.handler(_event("a1", {**_BODY, "technical": technical}), lambda_context)
    assert resp["statusCode"] == 201, resp["body"]
    rep = mock_repo.put_representation.call_args[0][2]
    assert rep["technical"] == technical
