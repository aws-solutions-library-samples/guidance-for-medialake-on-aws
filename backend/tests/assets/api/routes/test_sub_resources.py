"""Tests for the new four-axis sub-resource routes.

locations (per-Location storage rollup), per-representation versions, editions,
cross-asset relationships, tags, trash restore, and metadata.
"""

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


class _BindingResolver:
    """Legacy resolver stub: reads write_mode off the asset's pinned bindings.

    These sub-resource tests pre-date namespace write modes; they encode write_mode on the
    schema binding rather than the Schema Service NAMESPACE record. This stub
    preserves that intent so they keep exercising the gate branches. Ungoverned
    (no matching binding) → direct.
    """

    def resolve(self, applied_schemas, namespace):
        for binding in applied_schemas or []:
            if isinstance(binding, dict) and binding.get("schema_id") == namespace:
                return {
                    "write_mode": binding.get("write_mode", "direct"),
                    "confidence_threshold": binding.get("confidence_threshold"),
                    "require_compliant": binding.get("require_compliant", True),
                    "versioning_enabled": binding.get("versioning_enabled", True),
                }
        return {"write_mode": "direct", "versioning_enabled": True}


@pytest.fixture(autouse=True)
def _metadata_enforcement(monkeypatch):
    """Wire a binding-reading resolver + wildcard write grants for the metadata tests.

    Metadata enforcement added grant enforcement + the HTTP config resolver; these legacy
    tests supply a permissive grant and the binding resolver so they still assert
    the gate/write behavior they were written for. (Grant/editability rejection
    is exercised by the dedicated B3.4 tests.)
    """
    from shared_utilities.metadata_grants import MetadataGrant
    from tests.assets.domain.metadata_fakes import AcceptingValidator

    monkeypatch.setattr("routes.manage_metadata._write_mode_resolver", _BindingResolver())
    monkeypatch.setattr("routes.manage_metadata._validator", AcceptingValidator())
    monkeypatch.setattr(
        "routes.manage_metadata.resolve_effective_grants",
        lambda ctx, **_: [
            MetadataGrant(actions=["write", "promote", "rollback"], namespaces=["*"])
        ],
    )


def _event(method, path, body=None, query_params=None, path_params=None):
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params or {},
        "queryStringParameters": query_params or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _ctx():
    return MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1", is_admin=True)


# --------------------------------------------------------------------------
# Per-Location storage state + effective_storage_class rollup
# --------------------------------------------------------------------------


@patch("api.routes.update_location.publish_event")
@patch("api.routes.update_location._repository")
@patch("api.routes.update_location.get_current_context")
def test_patch_location_storage_class_rolls_up(mock_ctx, mock_repo, mock_publish, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_location_in_asset.return_value = {
        "location_id": "loc-1",
        "representation_id": "rep-1",
        "component_id": "comp-1",
        "storage_class": "STANDARD",
    }
    # After update, the rollup reads all locations.
    mock_repo.list_locations.return_value = [
        {"representation_id": "rep-1", "storage_class": "GLACIER", "storage_status": "available"}
    ]

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/locations/loc-1",
            body={"change": "storage-class", "storageClass": "GLACIER"},
            path_params={"asset_id": "a1", "location_id": "loc-1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["assetEffectiveStorageClass"] == "GLACIER"
    mock_repo.update_location.assert_called_once()
    # EffectiveStorageClassChanged emitted.
    assert any(
        type(c.args[0]).__name__ == "EffectiveStorageClassChanged"
        for c in mock_publish.call_args_list
    )


@patch("api.routes.update_location.publish_event")
@patch("api.routes.update_location._repository")
@patch("api.routes.update_location.get_current_context")
def test_patch_location_404_when_missing(mock_ctx, mock_repo, mock_publish, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_location_in_asset.return_value = None

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/locations/loc-x",
            body={"change": "storage-status", "status": "available"},
            path_params={"asset_id": "a1", "location_id": "loc-x"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 404


# --------------------------------------------------------------------------
# Per-representation versions
# --------------------------------------------------------------------------


@patch("api.routes.manage_versions._repository")
@patch("api.routes.manage_versions.get_current_context")
def test_one_version_carries_its_label_from_storage_order(mock_ctx, mock_repo, lambda_context):
    """The label is a position in storage order, so a single read matches the listing."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.get_representation.return_value = {"current_version_id": "ver-b"}
    mock_repo.list_representation_versions.return_value = [
        {"version_id": "ver-b", "order_key": "2026-02-01T00:00:00Z#"},
        {"version_id": "ver-a", "order_key": "2026-01-01T00:00:00Z#"},
    ]
    resp = handler(
        _event(
            "GET",
            "/assets/a1/representations/rep-1/versions/ver-b",
            path_params={"asset_id": "a1", "rep_id": "rep-1", "version_id": "ver-b"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert (data["versionId"], data["label"], data["current"]) == ("ver-b", "v2", True)


@patch("api.routes.manage_versions._repository")
@patch("api.routes.manage_versions.get_current_context")
def test_an_unknown_version_is_404(mock_ctx, mock_repo, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.list_representation_versions.return_value = [{"version_id": "ver-a"}]
    resp = handler(
        _event(
            "GET",
            "/assets/a1/representations/rep-1/versions/ver-x",
            path_params={"asset_id": "a1", "rep_id": "rep-1", "version_id": "ver-x"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 404


@patch("api.routes.manage_versions._request_restore_copy")
@patch("api.routes.manage_versions._repository")
@patch("api.routes.manage_versions.get_current_context")
def test_restore_asks_the_connector_to_copy_the_version_back(
    mock_ctx, mock_repo, mock_request, lambda_context
):
    """Restore is a copy in storage by the owning connector, not a catalog
    repoint; the storage event the copy produces registers the new version."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-1",
        "current_version_id": "ver-3",
        "purposes": ["source/original"],
    }
    rows = {
        "ver-1": {
            "representation_id": "rep-1",
            "version_id": "ver-1",
            "order_key": "2026-01-01T00:00:00Z#",
            "restorable": True,
            "content_hash": "h-1",
            "component_locations": [
                {
                    "component_id": "c1",
                    "root_id": "conn-1",
                    "key": "a/b.mov",
                    "object_version_id": "o-1",
                }
            ],
        },
        # The current version holds different bytes, so there is something to restore.
        "ver-3": {"representation_id": "rep-1", "version_id": "ver-3", "content_hash": "h-3"},
    }
    mock_repo.get_representation_version.side_effect = lambda _t, _a, _r, vid: rows.get(vid)
    mock_repo.claim_restore_request.return_value = True
    mock_request.return_value = (202, {"data": {"status": "queued"}})

    resp = handler(
        _event(
            "POST",
            "/assets/a1/representations/rep-1/versions/ver-1/restore",
            path_params={"asset_id": "a1", "rep_id": "rep-1", "version_id": "ver-1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 202
    data = json.loads(resp["body"])["data"]
    assert (data["connectorId"], data["objectVersionId"], data["status"]) == (
        "conn-1",
        "o-1",
        "requested",
    )
    kwargs = mock_request.call_args.kwargs
    assert (kwargs["connector_id"], kwargs["key"], kwargs["object_version_id"]) == (
        "conn-1",
        "a/b.mov",
        "o-1",
    )
    mock_repo.supersede_representation.assert_not_called()


@patch("api.routes.manage_versions._request_restore_copy")
@patch("api.routes.manage_versions._repository")
@patch("api.routes.manage_versions.get_current_context")
def test_restore_refuses_a_version_whose_bytes_are_gone(
    mock_ctx, mock_repo, mock_request, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.get_representation.return_value = {"representation_id": "rep-1"}
    mock_repo.get_representation_version.return_value = {
        "version_id": "ver-1",
        "order_key": "x#",
        "restorable": False,
    }
    resp = handler(
        _event(
            "POST",
            "/assets/a1/representations/rep-1/versions/ver-1/restore",
            path_params={"asset_id": "a1", "rep_id": "rep-1", "version_id": "ver-1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 409
    mock_request.assert_not_called()


# --------------------------------------------------------------------------
# Editions
# --------------------------------------------------------------------------


@patch("api.routes.manage_editions.publish_event")
@patch("api.routes.manage_editions._repository")
@patch("api.routes.manage_editions.get_current_context")
def test_create_edition_pins_versions(mock_ctx, mock_repo, mock_publish, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_representation.side_effect = lambda t, a, r: {
        "representation_id": r,
        "current_version_id": "ver-5",
    }
    mock_repo.get_representation_version.return_value = {"version_id": "ver-2"}
    mock_repo.next_edition_number.return_value = 1

    resp = handler(
        _event(
            "POST",
            "/assets/a1/editions",
            body={"label": "Final Cut", "representationVersions": {"rep-master": "ver-2"}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["editionNumber"] == 1
    assert data["representationVersions"] == {"rep-master": "ver-2"}
    mock_repo.put_edition.assert_called_once()


@patch("api.routes.manage_editions.publish_event")
@patch("api.routes.manage_editions._repository")
@patch("api.routes.manage_editions.get_current_context")
def test_create_edition_rejects_unknown_version(mock_ctx, mock_repo, mock_publish, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-master",
        "current_version_id": "ver-1",
    }
    mock_repo.get_representation_version.return_value = None

    resp = handler(
        _event(
            "POST",
            "/assets/a1/editions",
            body={"representationVersions": {"rep-master": "ver-9"}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 400


# --------------------------------------------------------------------------
# Cross-asset relationships
# --------------------------------------------------------------------------


@patch("api.routes.manage_relationships.publish_event")
@patch("api.routes.manage_relationships._repository")
@patch("api.routes.manage_relationships.get_current_context")
def test_add_relationship_201(mock_ctx, mock_repo, mock_publish, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "exists"}  # source + target both exist

    resp = handler(
        _event(
            "POST",
            "/assets/a1/relationships",
            body={"targetAssetId": "a2", "type": "GROUPED_WITH"},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["type"] == "GROUPED_WITH"
    assert data["targetAssetId"] == "a2"
    mock_repo.put_relationship.assert_called_once()


@patch("api.routes.manage_relationships.publish_event")
@patch("api.routes.manage_relationships._repository")
@patch("api.routes.manage_relationships.get_current_context")
def test_add_relationship_rejects_self_reference(mock_ctx, mock_repo, mock_publish, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}

    resp = handler(
        _event(
            "POST",
            "/assets/a1/relationships",
            body={"targetAssetId": "a1", "type": "GROUPED_WITH"},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 400


# --------------------------------------------------------------------------
# Tags (set / add / remove)
# --------------------------------------------------------------------------


def _base_core(tags=None, description=None):
    value = {}
    if tags is not None:
        value["tags"] = tags
    if description is not None:
        value["description"] = description
    return {
        "asset_id": "a1",
        "status": "active",
        "schemas": [],
        "metadata": {"descriptive.base": value} if value else {},
        "compliance_status": "unvalidated",
    }


class _Direct:
    """descriptive.base at its catalog default: direct, versioned."""

    def resolve(self, _schemas, _namespace):
        return {"write_mode": "direct", "require_compliant": False}


@patch("api.routes.manage_base._write_mode_resolver", _Direct())
@patch("api.routes.manage_base.publish_event")
@patch("api.routes.manage_base._repository")
@patch("api.routes.manage_base.get_current_context")
def test_base_add_tags_applies_to_the_read_version(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = _base_core(tags=["alpha"])
    mock_repo.get_meta_alias.return_value = {
        "namespace": "descriptive.base",
        "production": 3,
        "latest": 3,
    }
    mock_repo.advance_meta_alias.return_value = "advanced"

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/base",
            body={"addTags": ["Beta "], "expectedVersion": 3},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200, resp["body"]
    written = mock_repo.put_meta_version.call_args[0][3]
    assert written["value"] == {"tags": ["alpha", "beta"]}
    kwargs = mock_repo.advance_meta_alias.call_args.kwargs
    assert kwargs["expected_production"] == 3  # conditioned on the version read
    assert kwargs["mirror_value"] == {"tags": ["alpha", "beta"]}
    kinds = [c[0][0].detail_type for c in mock_publish.call_args_list]
    assert kinds == ["AssetMetadataUpdated", "MetadataAliasUpdated"]
    alias_event = mock_publish.call_args_list[1][0][0]
    assert (alias_event.from_version, alias_event.to_version) == (3, 4)


@patch("api.routes.manage_base._write_mode_resolver", _Direct())
@patch("api.routes.manage_base.publish_event")
@patch("api.routes.manage_base._repository")
@patch("api.routes.manage_base.get_current_context")
def test_base_stale_version_is_a_conflict_and_writes_nothing(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = _base_core(description="old")
    mock_repo.get_meta_alias.return_value = {
        "namespace": "descriptive.base",
        "production": 5,
        "latest": 5,
    }

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/base",
            body={"description": "new", "expectedVersion": 4},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 409
    error = json.loads(resp["body"])["error"]
    assert error["code"] == "VERSION_CONFLICT"
    assert error["details"]["currentVersion"] == 5
    mock_repo.put_meta_version.assert_not_called()
    mock_publish.assert_not_called()


@patch("api.routes.manage_base.publish_event")
@patch("api.routes.manage_base._repository")
@patch("api.routes.manage_base.get_current_context")
def test_base_refuses_a_title_and_invalid_tags(mock_ctx, mock_repo, mock_publish, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = _base_core()
    mock_repo.get_meta_alias.return_value = None

    too_many = handler(
        _event(
            "PATCH",
            "/assets/a1/base",
            body={"tags": [f"t{i}" for i in range(101)], "expectedVersion": 0},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    both = handler(
        _event(
            "PATCH",
            "/assets/a1/base",
            body={"tags": ["a"], "addTags": ["b"], "expectedVersion": 0},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )

    assert too_many["statusCode"] == 422
    assert json.loads(too_many["body"])["error"]["validationErrors"][0]["rule"] == "max_items"
    assert both["statusCode"] == 400
    mock_repo.put_meta_version.assert_not_called()
    mock_publish.assert_not_called()


@patch("api.routes.manage_metadata.publish_event")
@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_metadata_patch_checks_descriptive_base_against_its_block(
    mock_ctx, mock_repo, mock_publish, lambda_context, monkeypatch
):
    """The generic metadata route can write descriptive.base too; title is an unknown key."""
    from api.handler import handler

    from tests.assets.domain.metadata_fakes import BindingResolver, ClosedBlockValidator

    monkeypatch.setattr(
        "routes.manage_metadata._write_mode_resolver",
        BindingResolver([{"schema_id": "descriptive.base"}]),
    )
    monkeypatch.setattr(
        "routes.manage_metadata._validator",
        ClosedBlockValidator({"description": {"type": "string"}, "tags": {}}),
    )

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = _base_core()
    mock_repo.get_meta_alias.return_value = None

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"descriptive.base": {"title": "second title"}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 422
    errors = json.loads(resp["body"])["error"]["validationErrors"]
    assert errors[0]["field"] == "title" and errors[0]["rule"] == "unevaluatedProperties"
    mock_publish.assert_not_called()


# --------------------------------------------------------------------------
# Trash restore
# --------------------------------------------------------------------------


@patch("api.routes.manage_lifecycle.publish_committed")
@patch("api.routes.manage_lifecycle._repository")
@patch("api.routes.manage_lifecycle.get_current_context")
def test_restore_from_trash(mock_ctx, mock_repo, mock_committed, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    core = {
        "asset_id": "a1",
        "status": "trashed",
        "rev": 7,
        "lifecycle": {"from": "archived", "cause": "user", "purge_after": 1},
        "purge_at": 1,
    }
    mock_repo.find_meta_core.return_value = core
    mock_repo.apply_lifecycle.side_effect = lambda _t, _a, **kw: {
        **core,
        **kw["updates"],
        "rev": kw["expected_rev"] + 1,
    }

    resp = handler(
        _event(
            "POST", "/assets/a1/restore", body={"expectedRev": 7}, path_params={"asset_id": "a1"}
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    # Restored to the state it was trashed from, with the purge TTL cleared.
    assert data["lifecycle"]["state"] == "archived"
    assert data["rev"] == 8
    assert mock_repo.apply_lifecycle.call_args.kwargs["updates"]["purge_at"] is None
    (result,) = (c.args[0] for c in mock_committed.call_args_list)
    assert [type(e).__name__ for e in result.events] == ["AssetRestoredFromTrash"]
    assert result.events[0].rev == 8  # built before the write, from the core it produces


# --------------------------------------------------------------------------
# Metadata (schema-scoped) — 200 path
# --------------------------------------------------------------------------


@patch("api.routes.manage_metadata.publish_event")
@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_patch_metadata_persists_and_returns_compliance(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "schemas": [], "metadata": {}}
    mock_repo.get_meta_alias.return_value = None
    mock_repo.advance_meta_alias.return_value = "advanced"
    mock_repo.set_meta_mirror.return_value = {"asset_id": "a1", "compliance_status": "unvalidated"}

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"core": {"description": "hello"}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    assert json.loads(resp["body"])["data"]["complianceStatus"] == "unvalidated"
    # The value moves with its alias; the closing core write carries only the
    # asset-level compliance, never a rewritten metadata map.
    assert mock_repo.advance_meta_alias.call_args.kwargs["mirror_value"] == {"description": "hello"}
    mock_repo.set_meta_mirror.assert_called_once()
    mirror, core_updates = mock_repo.set_meta_mirror.call_args.args[2:]
    assert mirror == {}
    assert core_updates["compliance_status"] == "unvalidated"
    mock_repo.update_meta_core.assert_not_called()


# --------------------------------------------------------------------------
# Metadata writes — gate-aware
# --------------------------------------------------------------------------


@patch("api.routes.manage_metadata.publish_event")
@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_patch_metadata_review_namespace_held_as_candidate_no_event(
    mock_ctx, mock_repo, mock_publish, lambda_context, monkeypatch
):
    from api.handler import handler

    from tests.assets.domain.metadata_fakes import BindingResolver

    monkeypatch.setattr(
        "routes.manage_metadata._write_mode_resolver",
        BindingResolver([{"schema_id": "dc", "major": 1, "write_mode": "review"}]),
    )
    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "metadata": {}}
    mock_repo.get_meta_alias.return_value = None

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"dc": {"title": "x"}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["results"] == [
        {
            "namespace": "dc",
            "version": 1,
            "fromVersion": None,
            "state": "candidate",
            "writeMode": "review",
            "versioned": True,
        }
    ]
    mock_publish.assert_not_called()  # candidate-only → no search reindex
    mock_repo.update_meta_core.assert_not_called()  # mirror/core untouched


@patch("api.routes.manage_metadata.publish_event")
@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_patch_metadata_direct_namespace_emits_production_fields(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "schemas": [], "metadata": {}}
    mock_repo.get_meta_alias.return_value = None
    mock_repo.update_meta_core.return_value = {"asset_id": "a1"}

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"core": {"x": 1}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["results"][0]["state"] == "production"
    # Contract-shaped: the write, then the production alias move (as a system write emits).
    first, second = (c[0][0] for c in mock_publish.call_args_list)
    assert first.detail_type == "AssetMetadataUpdated"
    assert (first.namespace, first.meta_version, first.alias) == ("core", 1, "production")
    assert (first.scope, first.grain, first.resource_id) == ("asset", "whole", "a1")
    assert first.created_by == "u1" and first.at
    assert second.detail_type == "MetadataAliasUpdated" and second.namespace == "core"
    assert second.from_version is None and second.to_version == 1
    assert second.actor["type"] == "human" and second.resource_id == "a1"


@patch("api.routes.manage_metadata.apply_metadata_patch")
@patch("api.routes.manage_metadata.publish_event")
@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_user_patch_to_production_announces_the_alias_move(
    mock_ctx, mock_repo, mock_publish, mock_apply, lambda_context
):
    """A human correction that lands a versioned namespace at production emits
    MetadataAliasUpdated, like a system write — triggers watching production see it."""
    from types import SimpleNamespace

    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "schemas": [], "metadata": {}}
    mock_apply.return_value = SimpleNamespace(
        ok=True,
        validation_errors=[],
        updated_namespaces=["blk-routing"],
        compliance_status=SimpleNamespace(value="compliant"),
        results=[
            {"namespace": "blk-routing", "version": 12, "state": "production", "versioned": True},
            {"namespace": "held", "version": 3, "state": "candidate", "versioned": True},
            {"namespace": "simple", "version": None, "state": "production", "versioned": False},
        ],
    )

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"blk-routing": {"editorialDomain": "factual"}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    published = [c[0][0] for c in mock_publish.call_args_list]
    moved = [e for e in published if e.detail_type == "MetadataAliasUpdated"]
    assert len(moved) == 1  # only the versioned production write; not the candidate, not simple
    assert moved[0].namespace == "blk-routing" and moved[0].to_version == 12
    assert moved[0].alias == "production" and moved[0].grain == "whole"


# --------------------------------------------------------------------------
# Embedded — summary read
# --------------------------------------------------------------------------


@patch("api.routes.manage_embedded._repository")
@patch("api.routes.manage_embedded.get_current_context")
def test_get_embedded_summary_one_call_shape(mock_ctx, mock_repo, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.list_representations.return_value = [
        {
            "representation_id": "rep-proxy",
            "purposes": ["proxy"],
            "current_version_id": "ver-p1",
            "size_bytes": 10,
            "structure": "single_file",
        },
        {
            "representation_id": "rep-master",
            "purposes": ["master"],
            "current_version_id": "ver-m2",
            "size_bytes": 100,
            "structure": "single_file",
        },
    ]
    mock_repo.list_embedded_block_metas.side_effect = lambda t, a, rep, v: (
        [{"standard": "exif", "field_count": 3}] if rep == "rep-master" else []
    )
    mock_repo.get_embedded_block.return_value = {
        "fields": [
            {"path": "Image.Make", "value": "Canon"},
            {"path": "Photo.FNumber", "value": "1.8"},
        ]
    }

    resp = handler(
        _event("GET", "/assets/a1/embedded", path_params={"asset_id": "a1"}),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    # ordered by purpose (master < proxy alphabetically)
    assert [r["repId"] for r in data["representations"]] == ["rep-master", "rep-proxy"]
    master = data["representations"][0]
    assert master["file"] == {"versionId": "ver-m2", "sizeBytes": 100, "structure": "single_file"}
    (group,) = master["groups"]
    assert group["standard"] == "exif"
    assert group["count"] == 3
    # user field paths verbatim — never camelCased
    assert group["keyFields"] == {"Image.Make": "Canon", "Photo.FNumber": "1.8"}
    # zero-block rep renders honest empty groups
    assert data["representations"][1]["groups"] == []


@patch("api.routes.manage_embedded._repository")
@patch("api.routes.manage_embedded.get_current_context")
def test_embedded_summary_tenant_override_wins_wholesale(mock_ctx, mock_repo, lambda_context):
    """Override replaces the standard's defaults; unknown pins sparse."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_embedded_pinset_overrides.return_value = {
        "exif": ["Photo.LensModel", "Ghost.NotInFile"]
    }
    mock_repo.list_representations.return_value = [
        {"representation_id": "rep-1", "purposes": ["master"], "current_version_id": "ver-1"}
    ]
    mock_repo.list_embedded_block_metas.return_value = [{"standard": "exif", "field_count": 2}]
    mock_repo.get_embedded_block.return_value = {
        "fields": [
            {"path": "Image.Make", "value": "Canon"},  # a platform-default pin
            {"path": "Photo.LensModel", "value": "RF 50mm"},
        ]
    }

    resp = handler(
        _event("GET", "/assets/a1/embedded", path_params={"asset_id": "a1"}),
        lambda_context,
    )

    (group,) = json.loads(resp["body"])["data"]["representations"][0]["groups"]
    # override wins WHOLESALE: the default pin (Image.Make) is NOT served;
    # the unknown pinned path is ignored gracefully (sparse)
    assert group["keyFields"] == {"Photo.LensModel": "RF 50mm"}


@patch("api.routes.manage_embedded._repository")
@patch("api.routes.manage_embedded.get_current_context")
def test_embedded_summary_defaults_when_no_override(mock_ctx, mock_repo, lambda_context):
    """No override row → platform defaults apply."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_embedded_pinset_overrides.return_value = None
    mock_repo.list_representations.return_value = [
        {"representation_id": "rep-1", "purposes": ["master"], "current_version_id": "ver-1"}
    ]
    mock_repo.list_embedded_block_metas.return_value = [{"standard": "exif", "field_count": 1}]
    mock_repo.get_embedded_block.return_value = {
        "fields": [{"path": "Image.Make", "value": "Canon"}]
    }

    resp = handler(
        _event("GET", "/assets/a1/embedded", path_params={"asset_id": "a1"}),
        lambda_context,
    )

    (group,) = json.loads(resp["body"])["data"]["representations"][0]["groups"]
    assert group["keyFields"] == {"Image.Make": "Canon"}  # platform-default pin served


@patch("api.routes.manage_embedded._repository")
@patch("api.routes.manage_embedded.get_current_context")
def test_get_embedded_missing_asset_404s(mock_ctx, mock_repo, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = None

    resp = handler(
        _event("GET", "/assets/ghost/embedded", path_params={"asset_id": "ghost"}),
        lambda_context,
    )

    assert resp["statusCode"] == 404
    mock_repo.list_representations.assert_not_called()


# --------------------------------------------------------------------------
# Embedded — per-rep registry
# --------------------------------------------------------------------------


def _registry_repo(mock_repo, *, rep_version="ver-2"):
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-1",
        "current_version_id": rep_version,
    }
    mock_repo.list_embedded_block_metas.return_value = [
        {"standard": "exif", "field_count": 2},
        {"standard": "makernotes", "field_count": 3},
    ]
    mock_repo.get_embedded_block.side_effect = lambda t, a, r, v, s: {
        "exif": {
            "standard": "exif",
            "fields": [
                {"path": "Image.Make", "value": "Canon"},
                {"path": "Photo.LensModel", "value": "RF 50mm"},
            ],
        },
        "makernotes": {
            "standard": "makernotes",
            "fields": [
                {"path": "Lens.ID", "value": "RF50"},
                {"path": "Lens.Serial", "value": "123"},
                {"path": "FocusMode", "value": "AF-C"},
            ],
        },
    }[s]


@patch("api.routes.manage_embedded._repository")
@patch("api.routes.manage_embedded.get_current_context")
def test_registry_defaults_to_current_version_and_searches(mock_ctx, mock_repo, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    _registry_repo(mock_repo, rep_version="ver-2")

    resp = handler(
        _event(
            "GET",
            "/assets/a1/representations/rep-1/embedded",
            query_params={"q": "lens"},
            path_params={"asset_id": "a1", "rep_id": "rep-1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["versionId"] == "ver-2"  # rep's current version used
    mock_repo.list_embedded_block_metas.assert_called_once_with("t1", "a1", "rep-1", "ver-2")
    assert data["totalFields"] == 3
    assert {g["standard"]: g["count"] for g in data["groups"]} == {
        "exif": 1,
        "makernotes": 2,
    }
    assert data["items"][0]["path"] == "Photo.LensModel"  # exif first (standard order)


@patch("api.routes.manage_embedded._repository")
@patch("api.routes.manage_embedded.get_current_context")
def test_registry_historical_version_and_cursor_paging(mock_ctx, mock_repo, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    _registry_repo(mock_repo)

    resp = handler(
        _event(
            "GET",
            "/assets/a1/representations/rep-1/embedded",
            query_params={"versionId": "ver-1", "limit": "3"},
            path_params={"asset_id": "a1", "rep_id": "rep-1"},
        ),
        lambda_context,
    )

    data = json.loads(resp["body"])["data"]
    assert data["versionId"] == "ver-1"  # explicit historical selection, fetched lazily
    mock_repo.list_embedded_block_metas.assert_called_once_with("t1", "a1", "rep-1", "ver-1")
    assert data["totalFields"] == 5
    assert len(data["items"]) == 3
    assert data["pagination"]["hasMore"] is True

    resp2 = handler(
        _event(
            "GET",
            "/assets/a1/representations/rep-1/embedded",
            query_params={
                "versionId": "ver-1",
                "limit": "3",
                "cursor": data["pagination"]["nextCursor"],
            },
            path_params={"asset_id": "a1", "rep_id": "rep-1"},
        ),
        lambda_context,
    )
    data2 = json.loads(resp2["body"])["data"]
    assert len(data2["items"]) == 2
    assert data2["pagination"]["hasMore"] is False


@patch("api.routes.manage_embedded._repository")
@patch("api.routes.manage_embedded.get_current_context")
def test_registry_unknown_rep_404s(mock_ctx, mock_repo, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_representation.return_value = None

    resp = handler(
        _event(
            "GET",
            "/assets/a1/representations/ghost/embedded",
            path_params={"asset_id": "a1", "rep_id": "ghost"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 404


@patch("api.routes.manage_embedded._repository")
@patch("api.routes.manage_embedded.get_current_context")
def test_registry_empty_extraction_is_200_empty(mock_ctx, mock_repo, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-1",
        "current_version_id": "ver-1",
    }
    mock_repo.list_embedded_block_metas.return_value = []

    resp = handler(
        _event(
            "GET",
            "/assets/a1/representations/rep-1/embedded",
            path_params={"asset_id": "a1", "rep_id": "rep-1"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["totalFields"] == 0 and data["groups"] == [] and data["items"] == []


# --------------------------------------------------------------------------
# Segment plane tests moved to test_manage_segments.py (timeline-metadata-
# model): the grouped-read/marker-CRUD/layer-version tests here pinned the
# deleted layer/kind/SEGLAYER model.
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Metadata promote / rollback
# --------------------------------------------------------------------------


@patch("api.routes.manage_metadata.publish_event")
@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_promote_repoints_production_and_emits_alias_event(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "metadata": {}}
    mock_repo.get_meta_version.return_value = {"version": 2, "value": {"title": "cand"}}
    mock_repo.get_meta_alias.return_value = {"namespace": "dc", "candidate": 2, "latest": 2}

    resp = handler(
        _event(
            "POST",
            "/assets/a1/metadata/dc/versions/2/promote",
            path_params={"asset_id": "a1", "ns": "dc", "n": "2"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["version"] == 2
    assert data["previousVersion"] is None  # candidate-born namespace
    assert data["alias"] == "production"
    # Alias repoint + META#CORE mirror land in ONE transaction.
    mock_repo.repoint_alias_and_mirror.assert_called_once()
    alias_updates = mock_repo.repoint_alias_and_mirror.call_args.kwargs["alias_updates"]
    assert alias_updates["production"] == 2
    assert "candidate" in alias_updates and alias_updates["candidate"] is None
    kwargs = mock_repo.repoint_alias_and_mirror.call_args.kwargs
    # Only this namespace's mirror entry is written, conditioned on what was read.
    assert kwargs["mirror_value"] == {"title": "cand"}
    assert "metadata" not in kwargs["core_updates"]
    assert kwargs["expected_production"] is None
    assert kwargs["expected_candidate"] == 2
    # event emitted with plan fields
    evt = mock_publish.call_args[0][0]
    # The contract's vocabulary (contracts/events/metadata-alias-updated).
    assert evt.detail_type == "MetadataAliasUpdated"
    assert evt.action == "promoted"
    assert evt.to_version == 2
    assert evt.from_version is None
    assert evt.scope == "asset" and evt.grain == "whole" and evt.resource_id == "a1"
    assert evt.actor == {"type": "human", "id": "u1", "principal_type": evt.actor["principal_type"]}
    assert evt.at


@patch("api.routes.manage_metadata.publish_event")
@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_rollback_unknown_version_404s_without_event(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "metadata": {}}
    mock_repo.get_meta_version.return_value = None

    resp = handler(
        _event(
            "POST",
            "/assets/a1/metadata/dc/versions/9/rollback",
            path_params={"asset_id": "a1", "ns": "dc", "n": "9"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 404
    mock_publish.assert_not_called()
    mock_repo.update_meta_alias.assert_not_called()


# --------------------------------------------------------------------------
# Metadata reads — alias-resolved + version history
# --------------------------------------------------------------------------


def _meta_version(n, value, created_at="2026-07-15T00:00:00Z"):
    return {
        "version": n,
        "value": value,
        "origin": "write",
        "created_by": "u1",
        "created_at": created_at,
    }


@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_get_metadata_returns_namespaces_and_preserves_user_keys(
    mock_ctx, mock_repo, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {
        "asset_id": "a1",
        "schemas": [{"schema_id": "dc", "major": 1}],
        "compliance_status": "compliant",
        "metadata": {"dc": {"frame_rate": 25, "camera_model": "X"}},
    }
    mock_repo.list_meta_aliases.return_value = [
        {"namespace": "dc", "production": 2, "latest": 2, "updated_at": "2026-07-15T00:00:01Z"}
    ]
    mock_repo.get_meta_version.return_value = _meta_version(2, {"frame_rate": 25})

    resp = handler(
        _event("GET", "/assets/a1/metadata", path_params={"asset_id": "a1"}),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    # user metadata field names round-trip verbatim (never camelCased)
    assert data["metadata"]["dc"] == {"frame_rate": 25, "camera_model": "X"}
    # existing keys survive
    assert data["complianceStatus"] == "compliant"
    assert data["schemas"] == [{"schemaId": "dc", "major": 1}]
    (entry,) = data["namespaces"]
    assert entry["namespace"] == "dc"
    assert entry["activeVersion"] == 2
    assert entry["versionCount"] == 2
    assert entry["provenance"]["createdBy"] == "u1"
    assert entry["complianceStatus"] == "compliant"


@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_get_metadata_returns_a_null_block_version_for_a_namespace_with_no_version_row(
    mock_ctx, mock_repo, lambda_context
):
    """A namespace with versioning off keeps only the mirror value: no version row, so no stamp.
    The read says so with `blockVersion: null` and does not leave the key out."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {
        "asset_id": "a1",
        "metadata": {"plain": {"note": "x"}},
    }
    mock_repo.list_meta_aliases.return_value = []

    resp = handler(
        _event("GET", "/assets/a1/metadata", path_params={"asset_id": "a1"}),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    (entry,) = json.loads(resp["body"])["data"]["namespaces"]
    assert entry["namespace"] == "plain"
    assert "blockVersion" in entry and entry["blockVersion"] is None


@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_get_metadata_versions_newest_first_paginated(mock_ctx, mock_repo, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "metadata": {"dc": {}}}
    mock_repo.list_meta_versions.return_value = [
        _meta_version(n, {"rev": n, "user_field": True}) for n in (1, 2, 3)
    ]

    resp = handler(
        _event(
            "GET",
            "/assets/a1/metadata/dc/versions",
            query_params={"limit": "2"},
            path_params={"asset_id": "a1", "ns": "dc"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert [i["version"] for i in data["items"]] == [3, 2]  # newest first
    assert data["items"][0]["value"] == {"rev": 3, "user_field": True}  # value verbatim
    assert data["pagination"]["hasMore"] is True
    assert data["pagination"]["nextCursor"]

    # follow the cursor to the second page
    resp2 = handler(
        _event(
            "GET",
            "/assets/a1/metadata/dc/versions",
            query_params={"limit": "2", "cursor": data["pagination"]["nextCursor"]},
            path_params={"asset_id": "a1", "ns": "dc"},
        ),
        lambda_context,
    )
    data2 = json.loads(resp2["body"])["data"]
    assert [i["version"] for i in data2["items"]] == [1]
    assert data2["pagination"]["hasMore"] is False


@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_get_metadata_versions_unknown_namespace_404s(mock_ctx, mock_repo, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "metadata": {}}
    mock_repo.list_meta_versions.return_value = []

    resp = handler(
        _event(
            "GET",
            "/assets/a1/metadata/ghost/versions",
            path_params={"asset_id": "a1", "ns": "ghost"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 404


@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_get_metadata_versions_mirror_only_namespace_returns_empty_page(
    mock_ctx, mock_repo, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_repo.find_meta_core.return_value = {
        "asset_id": "a1",
        "metadata": {"technical": {"codec": "h264"}},
    }
    mock_repo.list_meta_versions.return_value = []

    resp = handler(
        _event(
            "GET",
            "/assets/a1/metadata/technical/versions",
            path_params={"asset_id": "a1", "ns": "technical"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["items"] == []
    assert data["pagination"]["hasMore"] is False


@pytest.mark.parametrize("action", ["promote", "rollback"])
@pytest.mark.parametrize(
    ("make", "status", "code"),
    [
        ("unavailable", 503, "SCHEMA_UNAVAILABLE"),
        ("no_block", 422, "METADATA_NAMESPACE_NOT_GOVERNED"),
        ("no_usable_major", 422, "METADATA_NAMESPACE_NO_USABLE_MAJOR"),
    ],
)
@patch("api.routes.manage_metadata.publish_event")
@patch("api.routes.manage_metadata._repository")
@patch("api.routes.manage_metadata.get_current_context")
def test_a_state_change_that_cannot_read_the_namespace_config_moves_nothing(
    mock_ctx, mock_repo, mock_publish, lambda_context, monkeypatch, action, make, status, code
):
    """The four-eyes flag lives in the config: unreadable means refused, never "off"."""
    from api.handler import handler

    from tests.assets.domain import metadata_fakes

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr(
        "routes.manage_metadata._write_mode_resolver", getattr(metadata_fakes, make)()
    )
    mock_repo.find_meta_core.return_value = {"asset_id": "a1", "metadata": {}}
    mock_repo.get_meta_version.return_value = {"version": 2, "value": {"title": "cand"}}
    mock_repo.get_meta_alias.return_value = {
        "namespace": "dc",
        "production": 1,
        "candidate": 2,
        "latest": 2,
    }

    resp = handler(
        _event(
            "POST",
            f"/assets/a1/metadata/dc/versions/2/{action}",
            path_params={"asset_id": "a1", "ns": "dc", "n": "2"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == status
    assert json.loads(resp["body"])["error"]["code"] == code
    mock_repo.repoint_alias_and_mirror.assert_not_called()
    mock_publish.assert_not_called()
