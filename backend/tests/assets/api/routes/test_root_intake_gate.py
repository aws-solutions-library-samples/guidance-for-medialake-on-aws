"""POST /assets refuses connector intake its storage root does not allow."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest
from domain.storage_roots import (
    LOCATION_OUTSIDE_ROOT,
    ROOT_DELETED,
    ROOT_NOT_ACCEPTING,
    IngestState,
    Locator,
    StorageRoot,
    intake_refusal,
)

pytestmark = pytest.mark.root_gate


def _root(state=IngestState.ENABLED, prefix="in/") -> StorageRoot:
    return StorageRoot(
        root_id="conn-1",
        tenant_id="tenant-1",
        locator=Locator(provider="s3", bucket="acme", region="eu-west-1", prefix=prefix),
        config_rev=1,
        ingest_state=state,
    )


def _refusal(root, key="in/a.mov", *, new=True, root_id="conn-1"):
    return intake_refusal(root, connector_id="conn-1", root_id=root_id, key=key, new_location=new)


class TestDecision:
    def test_an_enabled_root_accepts_its_own_objects(self):
        assert _refusal(_root()) is None

    def test_no_root_yet_is_retryable(self):
        refusal = _refusal(None)
        assert (refusal.code, refusal.status, refusal.retryable) == (ROOT_NOT_ACCEPTING, 409, True)

    def test_a_paused_root_refuses_new_objects_retryably(self):
        refusal = _refusal(_root(IngestState.PAUSED))
        assert (refusal.code, refusal.retryable) == (ROOT_NOT_ACCEPTING, True)

    def test_a_deleted_root_refuses_new_objects_permanently(self):
        refusal = _refusal(_root(IngestState.DELETED))
        assert (refusal.code, refusal.status, refusal.retryable) == (ROOT_DELETED, 410, False)

    @pytest.mark.parametrize("state", [IngestState.PAUSED, IngestState.DELETED])
    def test_an_existing_location_may_still_be_reconciled(self, state):
        assert _refusal(_root(state), new=False) is None

    @pytest.mark.parametrize(
        ("key", "root_id"),
        [
            ("out/a.mov", "conn-1"),
            ("i", "conn-1"),
            ("in/a.mov", "other-connector"),
            ("in/a.mov", "managed:media-assets"),
        ],
    )
    def test_objects_outside_the_root_are_refused_in_any_state(self, key, root_id):
        for root in (_root(), _root(IngestState.PAUSED), None):
            for new in (True, False):
                if root is None and root_id == "conn-1":
                    continue  # no root yet: retryable, covered above
                refusal = _refusal(root, key, new=new, root_id=root_id)
                assert (refusal.code, refusal.status) == (LOCATION_OUTSIDE_ROOT, 422)

    def test_keys_keep_their_exact_identity(self):
        assert _refusal(_root(), "in/../x//y+z.mov") is None


def _event(body):
    return {
        "httpMethod": "POST",
        "path": "/assets",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {},
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-123"}},
            "requestId": "r",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


_BODY = {
    "source": "connector",
    "storageLocation": {"rootId": "conn-1", "key": "in/video.mp4"},
    "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
    "connectorId": "conn-1",
}


@pytest.fixture
def route():
    ctx = MagicMock(tenant_id="tenant-1", user_id="svc", correlation_id="c", is_admin=True)
    with (
        patch("api.routes.create_asset.get_current_context", return_value=ctx),
        patch("api.routes.create_asset._repository") as repo,
        patch("api.routes.create_asset._roots") as roots,
        patch("api.routes.create_asset.publish_event"),
    ):
        repo.find_by_location.return_value = None
        repo.find_components_by_hash.return_value = []
        yield repo, roots


def _post(lambda_context, body=_BODY):
    from api.handler import handler

    response = handler(_event(body), lambda_context)
    return response, json.loads(response["body"])


class TestRoute:
    def test_a_paused_connector_is_told_to_retry_and_nothing_is_written(
        self, route, lambda_context
    ):
        repo, roots = route
        roots.get.return_value = _root(IngestState.PAUSED)
        response, body = _post(lambda_context)
        assert response["statusCode"] == 409
        assert body["error"]["code"] == ROOT_NOT_ACCEPTING
        headers = {**(response.get("headers") or {}), **(response.get("multiValueHeaders") or {})}
        assert headers["Retry-After"] in ("30", ["30"])
        roots.get.assert_called_once_with("tenant-1", "conn-1")
        repo.mint_asset_atomic.assert_not_called()

    def test_an_object_outside_the_root_is_refused(self, route, lambda_context):
        repo, roots = route
        roots.get.return_value = _root()
        body = {**_BODY, "storageLocation": {"rootId": "conn-1", "key": "elsewhere/x.mp4"}}
        response, answer = _post(lambda_context, body)
        assert response["statusCode"] == 422
        assert answer["error"]["code"] == LOCATION_OUTSIDE_ROOT
        repo.mint_asset_atomic.assert_not_called()

    def test_an_enabled_root_registers(self, route, lambda_context):
        _repo, roots = route
        roots.get.return_value = _root()
        response, body = _post(lambda_context)
        assert response["statusCode"] == 201
        assert body["data"]["decision"] == "new_asset"

    def test_registration_without_a_connector_skips_the_gate(self, route, lambda_context):
        _repo, roots = route
        roots.get.return_value = _root(IngestState.PAUSED)
        body = {**_BODY, "source": "upload"}
        body.pop("connectorId")
        response, _ = _post(lambda_context, body)
        # The root still has to exist and cover the key, but its intake state is a
        # connector's concern, not an upload's.
        assert response["statusCode"] == 201

    def test_a_root_the_tenant_does_not_have_is_refused(self, route, lambda_context):
        repo, roots = route
        roots.get.return_value = None
        body = {**_BODY, "source": "upload"}
        body.pop("connectorId")
        response, answer = _post(lambda_context, body)
        assert response["statusCode"] == 422
        assert answer["error"]["code"] == "ROOT_NOT_FOUND"
        repo.find_by_location.assert_not_called()
        repo.mint_asset_atomic.assert_not_called()

    def test_the_stored_location_carries_the_root_key_and_derived_uri(self, route, lambda_context):
        repo, roots = route
        roots.get.return_value = _root()
        body = {
            **_BODY,
            "storageLocation": {"rootId": "conn-1", "key": "in/video.mp4", "objectVersionId": "v7"},
        }
        response, _ = _post(lambda_context, body)
        assert response["statusCode"] == 201
        location = repo.mint_asset_atomic.call_args.kwargs["location"]
        assert (location["root_id"], location["key"], location["object_version_id"]) == (
            "conn-1",
            "in/video.mp4",
            "v7",
        )
        assert location["uri"] == "s3://acme/in/video.mp4"
        assert location["origin"] == "connector"
        repo.find_by_location.assert_called_once_with("tenant-1", "s3", "s3://acme/in/video.mp4")
