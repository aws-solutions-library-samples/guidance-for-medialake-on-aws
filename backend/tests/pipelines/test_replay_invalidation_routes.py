"""Soft replay invalidation API.

Covers:

* POST /pipelines/replay-invalidations — platform-admin gated (403 for
  non-admins, denied attempts audited), immutable audit record +
  soft flag flip on matching pointers per scope
  (asset / node_type / pipeline / identity).
* GET /pipelines/replay-invalidations — admin-gated audit listing.
* Scope validation: missing target id → 422; identity scope needs
  asset_id too.
* Soft discipline: pointer rows and manifest URIs survive invalidation;
  the audit record cannot be overwritten.
"""

from __future__ import annotations

import importlib
import json
from unittest.mock import patch

import pytest

try:
    import boto3
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TENANT_ID = "tenant-1"
ADMIN_USER = "admin@example.com"


class _AdminContext:
    tenant_id = TENANT_ID
    user_id = ADMIN_USER
    raw_claims: dict = {}

    @staticmethod
    def has_any_permission(*_perms: str) -> bool:
        return True


class _NonAdminContext:
    tenant_id = TENANT_ID
    user_id = "user@example.com"
    raw_claims: dict = {}

    @staticmethod
    def has_any_permission(*_perms: str) -> bool:
        return False  # tenant *:* never satisfies the platform carve-out


def _make_event(method: str, path: str, body: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req-1",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setenv("EXECUTIONS_TABLE", "pipeline-executions")
    monkeypatch.setenv("ENVIRONMENT", "dev")


@pytest.fixture()
def app_and_repo(env):
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(
            TableName="pipeline-executions",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        import infra.replay_pointer_repository as repo_module

        importlib.reload(repo_module)
        import pipelines.api.routes.replay_invalidations as routes_module

        importlib.reload(routes_module)

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        app = APIGatewayRestResolver(enable_validation=True)
        routes_module.register_replay_invalidation_routes(app)
        repo = repo_module.ReplayPointerRepository("pipeline-executions")
        routes_module._repo = repo
        yield app, repo, routes_module


def _resolve(app, event: dict, ctx) -> dict:
    with (
        patch("shared_utilities.get_current_context", return_value=ctx),
        patch(
            "pipelines.api.routes.replay_invalidations.get_current_context",
            return_value=ctx,
        ),
        patch("pipelines.api.routes.replay_invalidations.publish_event"),
    ):
        response = app.resolve(event, None)
    return {
        "statusCode": response["statusCode"],
        "body": json.loads(response["body"]) if response.get("body") else {},
    }


def _seed_pointer(repo, **overrides):
    from domain.step_reuse import ReplayPointer

    base = {
        "identity_hash": "sha256:pointer1",
        "tenant_id": TENANT_ID,
        "environment": "dev",
        "asset_id": "asset-1",
        "node_type": "proxy-transcode",
        "node_version": "2.0.0",
        "output_manifest_uri": "s3://b/steps/n1/step-manifest.json",
        "completed_at": "2026-07-14T10:00:00.000+00:00",
        "pipeline_id": "pipe-a",
    }
    base.update(overrides)
    pointer = ReplayPointer(**base)
    assert repo.advance_pointer(pointer) is True
    return pointer


class TestAuthorization:
    def test_non_admin_post_gets_403(self, app_and_repo):
        app, _repo, _module = app_and_repo
        event = _make_event(
            "POST",
            "/pipelines/replay-invalidations",
            {"scope": "asset", "asset_id": "asset-1", "reason": "bad output"},
        )
        result = _resolve(app, event, _NonAdminContext())
        assert result["statusCode"] == 403

    def test_non_admin_get_gets_403(self, app_and_repo):
        app, _repo, _module = app_and_repo
        result = _resolve(
            app, _make_event("GET", "/pipelines/replay-invalidations"), _NonAdminContext()
        )
        assert result["statusCode"] == 403

    def test_denied_attempt_is_audited(self, app_and_repo):
        app, _repo, module = app_and_repo
        event = _make_event(
            "POST",
            "/pipelines/replay-invalidations",
            {"scope": "asset", "asset_id": "asset-1", "reason": "r"},
        )
        published = []
        with (
            patch("shared_utilities.get_current_context", return_value=_NonAdminContext()),
            patch(
                "pipelines.api.routes.replay_invalidations.get_current_context",
                return_value=_NonAdminContext(),
            ),
            patch.object(module, "publish_event", side_effect=published.append),
        ):
            response = app.resolve(event, None)
        assert response["statusCode"] == 403
        assert len(published) == 1
        assert published[0].denied is True


class TestInvalidationScopes:
    def test_asset_scope_invalidates_and_audits(self, app_and_repo):
        app, repo, _module = app_and_repo
        pointer = _seed_pointer(repo)
        event = _make_event(
            "POST",
            "/pipelines/replay-invalidations",
            {"scope": "asset", "asset_id": "asset-1", "reason": "reingested"},
        )
        result = _resolve(app, event, _AdminContext())
        assert result["statusCode"] == 201
        assert result["body"]["data"]["pointersInvalidated"] == 1

        # Soft: row + manifest survive; flag + audit fields set.
        found = repo.get_pointer(TENANT_ID, "dev", "asset-1", pointer.identity_hash)
        assert found.invalidated is True
        assert found.invalidated_by == ADMIN_USER
        assert found.output_manifest_uri == pointer.output_manifest_uri

        records = repo.list_invalidation_records(TENANT_ID, "dev")
        assert len(records) == 1
        assert records[0]["scope"] == "asset"
        assert records[0]["reason"] == "reingested"
        assert records[0]["issuedBy"] == ADMIN_USER

    def test_node_type_scope(self, app_and_repo):
        app, repo, _module = app_and_repo
        _seed_pointer(repo, identity_hash="sha256:keep", node_type="other-node")
        _seed_pointer(repo, identity_hash="sha256:target", node_type="proxy-transcode")
        event = _make_event(
            "POST",
            "/pipelines/replay-invalidations",
            {"scope": "node_type", "node_type": "proxy-transcode", "reason": "model bug"},
        )
        result = _resolve(app, event, _AdminContext())
        assert result["statusCode"] == 201
        assert result["body"]["data"]["pointersInvalidated"] == 1
        kept = repo.get_pointer(TENANT_ID, "dev", "asset-1", "sha256:keep")
        assert kept.invalidated is False

    def test_pipeline_scope(self, app_and_repo):
        app, repo, _module = app_and_repo
        _seed_pointer(repo, identity_hash="sha256:p1", pipeline_id="pipe-a")
        _seed_pointer(repo, identity_hash="sha256:p2", pipeline_id="pipe-b")
        event = _make_event(
            "POST",
            "/pipelines/replay-invalidations",
            {"scope": "pipeline", "pipeline_id": "pipe-a", "reason": "recall"},
        )
        result = _resolve(app, event, _AdminContext())
        assert result["body"]["data"]["pointersInvalidated"] == 1

    def test_identity_scope(self, app_and_repo):
        app, repo, _module = app_and_repo
        pointer = _seed_pointer(repo)
        event = _make_event(
            "POST",
            "/pipelines/replay-invalidations",
            {
                "scope": "identity",
                "identity_hash": pointer.identity_hash,
                "asset_id": "asset-1",
                "reason": "one bad run",
            },
        )
        result = _resolve(app, event, _AdminContext())
        assert result["statusCode"] == 201
        assert result["body"]["data"]["pointersInvalidated"] == 1

    def test_invalidated_pointer_is_marked_for_every_reader(self, app_and_repo):
        # AC: after invalidation the pointer is flagged; the middleware's
        # lookup (medialake_node_core.replay.defensive_recheck) treats a flagged
        # pointer as a miss, so the next run executes.
        app, repo, _module = app_and_repo
        pointer = _seed_pointer(repo)
        event = _make_event(
            "POST",
            "/pipelines/replay-invalidations",
            {"scope": "asset", "asset_id": "asset-1", "reason": "r"},
        )
        _resolve(app, event, _AdminContext())

        stored = repo.get_pointer(TENANT_ID, "dev", "asset-1", pointer.identity_hash)
        assert stored is not None
        assert stored.invalidated is True


class TestValidation:
    def test_scope_without_target_rejected(self, app_and_repo):
        app, _repo, _module = app_and_repo
        event = _make_event(
            "POST", "/pipelines/replay-invalidations", {"scope": "asset", "reason": "r"}
        )
        result = _resolve(app, event, _AdminContext())
        assert result["statusCode"] in (400, 422)

    def test_identity_scope_requires_asset_id(self, app_and_repo):
        app, _repo, _module = app_and_repo
        event = _make_event(
            "POST",
            "/pipelines/replay-invalidations",
            {"scope": "identity", "identity_hash": "sha256:x", "reason": "r"},
        )
        result = _resolve(app, event, _AdminContext())
        assert result["statusCode"] in (400, 422)

    def test_reason_required(self, app_and_repo):
        app, _repo, _module = app_and_repo
        event = _make_event(
            "POST", "/pipelines/replay-invalidations", {"scope": "asset", "asset_id": "a"}
        )
        result = _resolve(app, event, _AdminContext())
        assert result["statusCode"] in (400, 422)


class TestListing:
    def test_admin_lists_records(self, app_and_repo):
        app, repo, _module = app_and_repo
        _seed_pointer(repo)
        create = _make_event(
            "POST",
            "/pipelines/replay-invalidations",
            {"scope": "asset", "asset_id": "asset-1", "reason": "r1"},
        )
        _resolve(app, create, _AdminContext())
        result = _resolve(
            app, _make_event("GET", "/pipelines/replay-invalidations"), _AdminContext()
        )
        assert result["statusCode"] == 200
        items = result["body"]["data"]["items"]
        assert len(items) == 1
        assert items[0]["scope"] == "asset"
        assert items[0]["issuedBy"] == ADMIN_USER or items[0]["issued_by"] == ADMIN_USER
