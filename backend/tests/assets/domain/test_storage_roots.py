"""Storage roots: the projection from connector events, and the managed roots."""

from __future__ import annotations

import pytest
from domain.storage_roots import (
    MANAGED_DERIVED,
    MANAGED_MEDIA_ASSETS,
    IngestState,
    Locator,
    ReadState,
    RootEventRejected,
    StorageRoot,
    managed_root,
    project,
    root_from_connector_event,
)

NOW = "2026-11-17T00:00:00Z"


def _detail(**overrides):
    detail = {
        "connector_id": "c-1",
        "tenant_id": "t1",
        "config_rev": 2,
        "connector_type": "s3",
        "name": "masters",
        "status": "active",
        "ingest_state": "enabled",
        "storage": {
            "provider": "s3",
            "bucket": "acme-masters",
            "region": "eu-west-1",
            "prefix": "masters/",
            "ownership": "customer",
            "account_id": "111122223333",
        },
        "upload_permission": "read_only",
        "prefix_filter": {"mode": "allowlist", "prefixes": ["masters/a/"]},
        "event_id": "ev-2",
    }
    detail.update(overrides)
    return detail


def _root(detail_type="ConnectorUpdated", **overrides):
    return root_from_connector_event(detail_type, _detail(**overrides), now_iso=NOW)


class TestFromEvent:
    def test_carries_the_storage_identity_and_state(self):
        root = _root("ConnectorCreated")
        assert root.root_id == "c-1" and root.tenant_id == "t1" and root.config_rev == 2
        assert root.locator == Locator(
            provider="s3",
            bucket="acme-masters",
            region="eu-west-1",
            prefix="masters/",
            account_id="111122223333",
            ownership="customer",
        )
        assert root.ingest_state is IngestState.ENABLED
        assert root.read_state is ReadState.READABLE
        assert root.filters == {"mode": "allowlist", "prefixes": ["masters/a/"]}
        assert root.source_event_id == "ev-2" and root.deletion_mode is None

    def test_a_paused_connector_pauses_intake_only(self):
        root = _root("ConnectorDisabled", ingest_state="paused", status="inactive")
        assert root.ingest_state is IngestState.PAUSED
        assert root.readable and not root.accepts_intake

    def test_delete_is_a_readable_tombstone_with_its_mode(self):
        root = _root("ConnectorDeleted", ingest_state="deleted", mode="archive_assets")
        assert root.ingest_state is IngestState.DELETED
        assert root.deletion_mode == "archive_assets"
        assert root.readable

    def test_delete_without_a_mode_keeps_assets(self):
        assert _root("ConnectorDeleted").deletion_mode == "keep_assets"

    def test_a_connector_with_no_storage_has_no_root(self):
        assert _root(connector_type="tams", storage=None) is None

    def test_an_unknown_ingest_state_fails_closed_to_paused(self):
        assert _root(ingest_state="sideways").ingest_state is IngestState.PAUSED

    @pytest.mark.parametrize(
        "overrides",
        [
            {"connector_id": ""},
            {"tenant_id": ""},
            {"config_rev": 0},
            {"config_rev": "x"},
            {"connector_id": MANAGED_DERIVED},
            {"storage": {"provider": "s3", "bucket": ""}},
        ],
    )
    def test_malformed_events_are_rejected(self, overrides):
        with pytest.raises(RootEventRejected):
            _root(**overrides)

    def test_other_detail_types_are_rejected(self):
        with pytest.raises(RootEventRejected):
            root_from_connector_event("AssetCreated", _detail(), now_iso=NOW)


class TestProject:
    def test_a_first_event_creates_the_root(self):
        result = project(None, _root())
        assert result.outcome == "created" and result.root.config_rev == 2

    @pytest.mark.parametrize("rev", [1, 2])
    def test_an_older_or_repeated_revision_changes_nothing(self, rev):
        result = project(_root(config_rev=2), _root(config_rev=rev, name="renamed"))
        assert result.outcome == "stale" and result.root is None

    def test_a_newer_revision_replaces_the_mutable_fields(self):
        result = project(
            _root(config_rev=2),
            _root("ConnectorDisabled", config_rev=3, name="renamed", ingest_state="paused"),
        )
        assert result.outcome == "updated"
        assert result.root.name == "renamed"
        assert result.root.ingest_state is IngestState.PAUSED

    def test_the_locator_is_never_changed(self):
        moved = _detail(config_rev=3)
        moved["storage"] = {**moved["storage"], "bucket": "elsewhere", "prefix": ""}
        incoming = root_from_connector_event("ConnectorUpdated", moved, now_iso=NOW)
        result = project(_root(config_rev=2), incoming)
        assert result.locator_kept
        assert result.root.locator.bucket == "acme-masters"
        assert result.root.locator.prefix == "masters/"
        assert result.root.config_rev == 3

    def test_a_deleted_root_is_never_revived(self):
        deleted = _root("ConnectorDeleted", config_rev=4, mode="orphan_assets")
        result = project(deleted, _root("ConnectorEnabled", config_rev=5))
        assert result.root.ingest_state is IngestState.DELETED
        assert result.root.deletion_mode == "orphan_assets"

    def test_a_revoked_root_stays_revoked(self):
        revoked = StorageRoot(
            root_id="c-1",
            tenant_id="t1",
            locator=_root().locator,
            config_rev=2,
            read_state=ReadState.REVOKED,
        )
        assert project(revoked, _root(config_rev=3)).root.read_state is ReadState.REVOKED

    def test_no_storage_is_reported(self):
        assert project(None, None).outcome == "no_storage"


class TestScope:
    def test_keys_keep_their_exact_identity(self):
        root = _root()
        for key in ("masters/a/../b", "masters//x", "masters/a\\b", "masters/a+b"):
            assert root.key_in_scope(key) and root.tenant_owns_key(key)

    def test_keys_outside_the_prefix_are_out_of_scope(self):
        root = _root()
        assert not root.key_in_scope("other/x")
        assert not root.key_in_scope("")
        assert not root.key_in_scope("masters")

    def test_an_empty_prefix_is_the_whole_bucket(self):
        storage = {**_detail()["storage"], "prefix": ""}
        assert _root(storage=storage).key_in_scope("anything/at/all")

    def test_the_derived_root_scopes_each_tenant(self):
        root = managed_root(MANAGED_DERIVED, "t1", bucket="derived", region="us-east-1")
        assert root.tenant_owns_key("tenant/t1/assets/a/proxy.mp4")
        assert not root.tenant_owns_key("tenant/t2/assets/a/proxy.mp4")
        assert not root.tenant_owns_key("tenant/t1")

    def test_the_media_assets_root_scopes_each_tenant(self):
        root = managed_root(MANAGED_MEDIA_ASSETS, "t1", bucket="media", region="us-east-1")
        assert root.tenant_owns_key("assets/t1/u1/clip.mov")
        assert root.tenant_owns_key("scratch/t1/x.png")
        assert not root.tenant_owns_key("assets/t2/u1/clip.mov")
        assert not root.tenant_owns_key("/t1/x.png")
        assert not root.tenant_owns_key("assets/t1")

    def test_managed_roots_are_enabled_readable_and_managed(self):
        root = managed_root(MANAGED_DERIVED, "t1", bucket="derived", region="us-east-1")
        assert root.managed and root.accepts_intake and root.readable
        assert root.locator.ownership == "managed"

    def test_only_reserved_ids_are_managed_roots(self):
        with pytest.raises(ValueError):
            managed_root("c-1", "t1", bucket="b", region="r")


def test_items_round_trip():
    root = _root("ConnectorDeleted", mode="archive_assets")
    assert StorageRoot.from_item(root.as_item()) == root
