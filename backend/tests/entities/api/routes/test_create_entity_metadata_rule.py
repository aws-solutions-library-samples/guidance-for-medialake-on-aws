"""POST /entities — the namespace rule for the metadata a create carries.

Every top-level key of ``metadata`` is a namespace and needs a schema block with a usable
major before the entity is written: 422 with no block or no usable major, 503 when the Schema
service cannot answer, and the entity row is never created.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest

from tests._support.activity import committing
from tests.entities.domain.metadata_fakes import (
    BindingResolver,
    no_block,
    no_usable_major,
    unavailable,
)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


def _post(body: dict) -> tuple[int, dict]:
    from api.handler import handler

    event = {
        "httpMethod": "POST",
        "path": "/entities",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }
    lambda_ctx = MagicMock()
    lambda_ctx.function_name = "test"
    lambda_ctx.memory_limit_in_mb = 128
    lambda_ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:test"
    lambda_ctx.aws_request_id = "req"
    result = handler(event, lambda_ctx)
    return result["statusCode"], json.loads(result.get("body") or "{}")


_BODY = {
    "entityTypeId": "person",
    "name": "Jane Doe",
    # FLAT entity fields, as the create-entity and face-resolve nodes send them.
    "metadata": {"sortName": "Doe, Jane", "clusterId": "c1", "trackCount": 3},
}


@pytest.fixture(autouse=True)
def _no_projection_row(monkeypatch):
    """The type is not in the entities domain's ENTITYTYPE# projection unless a test says so."""
    monkeypatch.setattr(
        "routes.create_entity._repository.get_entity_type_by_slug",
        lambda *_a, **_k: None,
        raising=False,
    )


@pytest.mark.parametrize(
    ("make", "status", "code"),
    [
        (no_block, 422, "METADATA_NAMESPACE_NOT_GOVERNED"),
        (no_usable_major, 422, "METADATA_NAMESPACE_NO_USABLE_MAJOR"),
        (unavailable, 503, "SCHEMA_UNAVAILABLE"),
    ],
    ids=["no-block", "no-major", "unavailable"],
)
@patch("routes.create_entity.publish_event", create=True)
@patch("routes.create_entity._repository")
@patch("routes.create_entity.get_current_context")
def test_a_create_of_an_ungoverned_type_writes_nothing(
    mock_ctx, mock_repo, mock_publish, monkeypatch, make, status, code
):
    mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1", principal_type="user")
    mock_repo.get_entity_type_by_slug.return_value = None
    resolver = make()
    monkeypatch.setattr("routes.create_entity._write_mode_resolver", resolver)

    got_status, body = _post(_BODY)

    assert got_status == status
    assert body["error"]["code"] == code
    if status == 422:
        assert body["error"]["field"] == "entity.person"
    assert resolver.asked == ["entity.person"]
    mock_repo.create.assert_not_called()
    mock_publish.assert_not_called()


@patch("routes.create_entity.publish_event", create=True)
@patch("routes.create_entity._repository")
@patch("routes.create_entity.get_current_context")
def test_a_projected_type_is_governed_without_asking_the_schema_service(
    mock_ctx, mock_repo, mock_publish, monkeypatch
):
    mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1", principal_type="user")
    mock_repo.get_entity_type_by_slug.return_value = {
        "entity_type_id": "person",
        "status": "active",
    }
    mock_repo.create.side_effect = committing(mock_publish, lambda item, **_: item)
    resolver = unavailable()
    monkeypatch.setattr("routes.create_entity._write_mode_resolver", resolver)

    status, _ = _post(_BODY)

    assert status == 201
    assert resolver.asked == []


@patch("routes.create_entity.publish_event", create=True)
@patch("routes.create_entity._repository")
@patch("routes.create_entity.get_current_context")
def test_a_deprecated_projected_type_is_asked_about_again(
    mock_ctx, mock_repo, mock_publish, monkeypatch
):
    mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1", principal_type="user")
    mock_repo.get_entity_type_by_slug.return_value = {
        "entity_type_id": "person",
        "status": "deprecated",
    }
    resolver = no_usable_major()
    monkeypatch.setattr("routes.create_entity._write_mode_resolver", resolver)

    status, body = _post(_BODY)

    assert status == 422
    assert body["error"]["code"] == "METADATA_NAMESPACE_NO_USABLE_MAJOR"
    mock_repo.create.assert_not_called()


@patch("routes.create_entity.publish_event", create=True)
@patch("routes.create_entity._repository")
@patch("routes.create_entity.get_current_context")
def test_flat_metadata_keys_of_a_governed_type_are_written_unchanged(
    mock_ctx, mock_repo, mock_publish, monkeypatch
):
    mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1", principal_type="user")
    mock_repo.get_entity_type_by_slug.return_value = None  # projection miss: the service answers
    mock_repo.create.side_effect = committing(mock_publish, lambda item, **_: item)
    resolver = BindingResolver()
    monkeypatch.setattr("routes.create_entity._write_mode_resolver", resolver)

    status, _ = _post(_BODY)

    assert status == 201
    assert mock_repo.create.call_args.args[0]["metadata"] == _BODY["metadata"]


@patch("routes.create_entity.publish_event", create=True)
@patch("routes.create_entity._repository")
@patch("routes.create_entity.get_current_context")
def test_a_request_shape_error_is_a_400_before_the_type_is_asked_about(
    mock_ctx, mock_repo, mock_publish, monkeypatch
):
    mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1", principal_type="user")
    resolver = unavailable()
    monkeypatch.setattr("routes.create_entity._write_mode_resolver", resolver)

    status, _ = _post({**_BODY, "identityKind": "persona"})

    assert status == 400
    assert resolver.asked == []
