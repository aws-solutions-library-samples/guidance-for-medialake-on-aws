"""Locations are named by storage root and key, never by URI.

Covers the request model, the resolution rules, and every route that accepts a Location:
``POST /assets/{id}/representations`` and ``POST /assets/{id}/representations/{rep}/components``
(registration and by-location have their own suites).
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.register_request import StorageLocationIn
from domain.representation_request import LocationIn, LocationNotResolved
from domain.storage_roots import (
    LOCATION_OUTSIDE_ROOT,
    MANAGED_DERIVED,
    MANAGED_MEDIA_ASSETS,
    MANAGED_PIPELINE_DATA,
    ROOT_NOT_FOUND,
    ROOT_NOT_READABLE,
    LocationRefused,
    Locator,
    ReadState,
    StorageRoot,
    managed_root,
    resolve_location,
)
from pydantic import ValidationError

TENANT = "t1"


def _connector_root(**overrides) -> StorageRoot:
    fields = {
        "root_id": "conn-1",
        "tenant_id": TENANT,
        "locator": Locator(provider="s3", bucket="acme", region="eu-west-1", prefix="in/"),
        "config_rev": 1,
    }
    fields.update(overrides)
    return StorageRoot(**fields)


class TestRequestModel:
    def test_the_wire_shape_is_root_key_version_and_class(self):
        location = LocationIn.model_validate(
            {
                "rootId": "conn-1",
                "key": "in/a.mov",
                "objectVersionId": "v1",
                "storageClass": "GLACIER",
            }
        )
        assert (
            location.root_id,
            location.key,
            location.object_version_id,
            location.storage_class,
        ) == (
            "conn-1",
            "in/a.mov",
            "v1",
            "GLACIER",
        )

    @pytest.mark.parametrize("field", ["uri", "provider", "locator", "origin", "bucket"])
    def test_callers_cannot_name_a_uri_bucket_or_origin(self, field):
        with pytest.raises(ValidationError):
            LocationIn.model_validate({"rootId": "conn-1", "key": "in/a.mov", field: "x"})
        with pytest.raises(ValidationError):
            StorageLocationIn.model_validate({"rootId": "conn-1", "key": "in/a.mov", field: "x"})

    def test_keys_keep_surrounding_whitespace(self):
        assert LocationIn.model_validate({"rootId": "r", "key": " in/a .mov "}).key == " in/a .mov "

    def test_keys_over_1024_bytes_are_refused(self):
        LocationIn.model_validate({"rootId": "r", "key": "k" * 1024})
        with pytest.raises(ValidationError):
            LocationIn.model_validate({"rootId": "r", "key": "é" * 513})
        with pytest.raises(ValidationError):
            LocationIn.model_validate({"rootId": "r", "key": ""})

    def test_an_unresolved_location_cannot_be_used(self):
        location = LocationIn.model_validate({"rootId": "conn-1", "key": "in/a.mov"})
        with pytest.raises(LocationNotResolved):
            _ = location.uri

    def test_a_resolution_must_match_the_request(self):
        location = LocationIn.model_validate({"rootId": "conn-1", "key": "in/a.mov"})
        other = resolve_location(_connector_root(), root_id="conn-1", key="in/b.mov")
        with pytest.raises(ValueError):
            location.bind(other)


class TestResolution:
    def test_derives_the_uri_and_origin_from_the_root(self):
        resolved = resolve_location(
            _connector_root(), root_id="conn-1", key="in/a b+c.mov", object_version_id="v1"
        )
        assert resolved.uri == "s3://acme/in/a b+c.mov"
        assert (resolved.bucket, resolved.provider, resolved.origin) == ("acme", "s3", "connector")
        assert resolved.object_version_id == "v1"

    def test_only_the_derived_bucket_is_managed_delivery(self):
        for root_id, key, origin in (
            (MANAGED_DERIVED, "tenant/t1/a/p.mp4", "managed"),
            (MANAGED_MEDIA_ASSETS, "assets/t1/u/x.mov", "connector"),
            (MANAGED_PIPELINE_DATA, "executions/t1/p/e/out.mp4", "connector"),
        ):
            root = managed_root(root_id, TENANT, bucket="bkt", region="us-east-1")
            assert resolve_location(root, root_id=root_id, key=key).origin == origin

    @pytest.mark.parametrize(
        ("root", "root_id", "key", "code"),
        [
            (None, "conn-1", "in/a.mov", ROOT_NOT_FOUND),
            (_connector_root(), "conn-2", "in/a.mov", ROOT_NOT_FOUND),
            (
                _connector_root(read_state=ReadState.REVOKED),
                "conn-1",
                "in/a.mov",
                ROOT_NOT_READABLE,
            ),
            (_connector_root(), "conn-1", "out/a.mov", LOCATION_OUTSIDE_ROOT),
            (
                managed_root(MANAGED_DERIVED, TENANT, bucket="d", region="r"),
                MANAGED_DERIVED,
                "tenant/t2/a.mp4",
                LOCATION_OUTSIDE_ROOT,
            ),
            (
                managed_root(MANAGED_PIPELINE_DATA, TENANT, bucket="d", region="r"),
                MANAGED_PIPELINE_DATA,
                "executions/t2/p/e/out.mp4",
                LOCATION_OUTSIDE_ROOT,
            ),
        ],
    )
    def test_refusals(self, root, root_id, key, code):
        with pytest.raises(LocationRefused) as exc:
            resolve_location(root, root_id=root_id, key=key)
        assert (exc.value.code, exc.value.status) == (code, 422)


def _event(path, body, resource):
    return {
        "httpMethod": "POST",
        "path": path,
        "resource": resource,
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": TENANT, "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _rep_body(*locations):
    return {
        "purposes": ["proxy/viewing"],
        "structure": "single_file",
        "components": [{"kind": "video", "contentHash": "h1", "locations": list(locations)}],
    }


@pytest.fixture
def rep_route():
    ctx = MagicMock(tenant_id=TENANT, user_id="u1", correlation_id="req-1")
    with (
        patch("api.routes.register_representation.get_current_context", return_value=ctx),
        patch("api.routes.register_representation._repository") as repo,
        patch("api.routes.register_representation.publish_event"),
    ):
        repo.find_meta_core.return_value = {"asset_id": "a1"}
        repo.get_representation.return_value = None
        yield repo


def _post_rep(lambda_context, body):
    from api.handler import handler

    response = handler(
        _event("/assets/a1/representations", body, "/assets/{asset_id}/representations"),
        lambda_context,
    )
    return response, json.loads(response["body"])


class TestRegisterRepresentation:
    def test_a_derived_proxy_is_stored_by_root_and_key_and_served_as_managed(
        self, rep_route, lambda_context
    ):
        body = _rep_body({"rootId": MANAGED_DERIVED, "key": "tenant/t1/a1/rep-1/proxy.mp4"})
        response, _ = _post_rep(lambda_context, body)
        assert response["statusCode"] == 201
        location = rep_route.put_location.call_args.args[4]
        assert location["root_id"] == MANAGED_DERIVED
        assert location["key"] == "tenant/t1/a1/rep-1/proxy.mp4"
        assert location["uri"] == "s3://derived-bucket/tenant/t1/a1/rep-1/proxy.mp4"
        assert location["origin"] == "managed"

    def test_another_tenants_derived_key_is_refused_before_anything_is_written(
        self, rep_route, lambda_context
    ):
        body = _rep_body({"rootId": MANAGED_DERIVED, "key": "tenant/t2/a1/proxy.mp4"})
        response, answer = _post_rep(lambda_context, body)
        assert response["statusCode"] == 422
        assert answer["error"]["code"] == LOCATION_OUTSIDE_ROOT
        rep_route.find_meta_core.assert_not_called()
        rep_route.put_representation.assert_not_called()
        rep_route.put_location.assert_not_called()

    def test_an_unknown_root_is_refused(self, rep_route, lambda_context):
        with patch("infra.storage_root_repository.StorageRootRepository.get", return_value=None):
            response, answer = _post_rep(lambda_context, _rep_body({"rootId": "x", "key": "k"}))
        assert response["statusCode"] == 422
        assert answer["error"]["code"] == ROOT_NOT_FOUND
        rep_route.put_location.assert_not_called()

    def test_a_uri_is_not_accepted(self, rep_route, lambda_context):
        response, _ = _post_rep(
            lambda_context, _rep_body({"provider": "s3", "uri": "s3://anything/at/all.mp4"})
        )
        assert response["statusCode"] in (400, 422)
        rep_route.put_location.assert_not_called()


@pytest.fixture
def comp_route():
    ctx = MagicMock(tenant_id=TENANT, user_id="u1", correlation_id="req-1")
    with (
        patch("api.routes.manage_components.get_current_context", return_value=ctx),
        patch("api.routes.manage_components._repository") as repo,
        patch("api.routes.manage_components.publish_event") as publish,
    ):
        repo.get_representation.return_value = {"structure": "single_file"}
        repo.get_components.return_value = []
        yield repo, publish


def _post_comp(lambda_context, body):
    from api.handler import handler

    response = handler(
        _event(
            "/assets/a1/representations/rep-1/components",
            body,
            "/assets/{asset_id}/representations/{rep_id}/components",
        ),
        lambda_context,
    )
    return response, json.loads(response["body"])


class TestAddComponent:
    def test_a_component_location_is_resolved_and_announced_with_root_and_key(
        self, comp_route, lambda_context
    ):
        repo, publish = comp_route
        body = {
            "kind": "video",
            "role": "primary",
            "locations": [{"rootId": MANAGED_PIPELINE_DATA, "key": "executions/t1/p/e/o.mp4"}],
        }
        response, _ = _post_comp(lambda_context, body)
        assert response["statusCode"] in (200, 201), response["body"]
        event = publish.call_args.args[0]
        assert (event.root_id, event.key) == (MANAGED_PIPELINE_DATA, "executions/t1/p/e/o.mp4")
        assert event.uri == "s3://pipeline-data-bucket/executions/t1/p/e/o.mp4"

    def test_an_out_of_scope_component_location_is_refused(self, comp_route, lambda_context):
        repo, publish = comp_route
        body = {
            "kind": "video",
            "role": "primary",
            "locations": [{"rootId": MANAGED_PIPELINE_DATA, "key": "executions/t2/p/e/o.mp4"}],
        }
        response, answer = _post_comp(lambda_context, body)
        assert response["statusCode"] == 422
        assert answer["error"]["code"] == LOCATION_OUTSIDE_ROOT
        publish.assert_not_called()
