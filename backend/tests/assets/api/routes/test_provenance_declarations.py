"""PUT /assets/provenance-declarations — service-only, validated, tenant-checked."""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _event(body: dict) -> dict:
    return {
        "httpMethod": "PUT",
        "path": "/assets/provenance-declarations",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {},
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "svc"}},
            "requestId": "r",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


BODY = {
    "storageUri": "s3://intake/shared/t1/job-1/0-image-0.png",
    "producedBy": {
        "savedBy": "u-1",
        "contributions": [
            {
                "role": "generation",
                "invocationId": "job-1",
                "assurance": "asserted",
                "model": {
                    "kind": "model",
                    "id": "m",
                    "coordinate": "higgsfield/m",
                    "nameAtWrite": "Higgsfield SOUL V2",
                },
                "inlinePrompt": {"id": "sha256:" + "a" * 64, "text": "a lighthouse", "length": 12},
            }
        ],
        "derivedFrom": [{"kind": "asset", "id": "a-mine"}, {"kind": "asset", "id": "a-foreign"}],
    },
}


def _ctx(principal_type="service", principal_id="models-api"):
    return MagicMock(
        tenant_id="t1", user_id="svc", principal_type=principal_type, principal_id=principal_id
    )


@patch("api.routes.provenance_declarations._repository")
@patch("api.routes.provenance_declarations.get_current_context")
def test_models_service_declares_and_foreign_sources_are_dropped(
    mock_ctx, mock_repo, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.side_effect = lambda tenant, asset: (
        {"asset_id": asset} if asset == "a-mine" else None
    )
    response = handler(_event(BODY), lambda_context)
    assert response["statusCode"] == 201, response["body"]
    kwargs = mock_repo.put_provenance_declaration.call_args.kwargs
    args = mock_repo.put_provenance_declaration.call_args.args
    assert args == ("t1", BODY["storageUri"])
    assert kwargs["stamp"]["origin"] == "model"
    assert kwargs["stamp"]["derivedFrom"] == [{"kind": "asset", "id": "a-mine"}]
    # Every source was checked in the DECLARING tenant.
    assert {c.args[0] for c in mock_repo.find_meta_core.call_args_list} == {"t1"}


@pytest.mark.parametrize(
    ("ctx", "status"),
    [
        (_ctx(principal_type="user", principal_id="u-1"), 403),
        (_ctx(principal_id="agents-runtime"), 403),
    ],
)
@patch("api.routes.provenance_declarations._repository")
@patch("api.routes.provenance_declarations.get_current_context")
def test_a_person_or_another_service_cannot_declare(
    mock_ctx, mock_repo, ctx, status, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = ctx
    response = handler(_event(BODY), lambda_context)
    assert response["statusCode"] == status
    mock_repo.put_provenance_declaration.assert_not_called()


@patch("api.routes.provenance_declarations._repository")
@patch("api.routes.provenance_declarations.get_current_context")
def test_a_non_s3_uri_is_rejected(mock_ctx, mock_repo, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    response = handler(_event({**BODY, "storageUri": "https://example/x.png"}), lambda_context)
    assert response["statusCode"] == 400
    mock_repo.put_provenance_declaration.assert_not_called()
