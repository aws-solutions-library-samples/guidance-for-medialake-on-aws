"""Storage roots: the projection from connector events, and the managed roots."""

from __future__ import annotations

import pytest
from domain.storage_roots import (
    LOCATION_OUTSIDE_ROOT,
    MANAGED_DERIVED,
    MANAGED_UPLOADS,
    ROOT_NOT_READABLE,
    SOURCE_ROOT_PREFIX,
    IngestState,
    LocationRefused,
    Locator,
    ReadState,
    RootEventRejected,
    StorageRoot,
    intake_refusal,
    managed_root,
    project,
    resolve_location,
    root_from_connector_event,
    roots_from_connector_event,
    source_root_id,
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

    def test_the_uploads_root_scopes_each_tenant(self):
        root = managed_root(MANAGED_UPLOADS, "t1", bucket="uploads", region="us-east-1")
        assert root.tenant_owns_key("user/t1/u1/clip.mov")
        assert root.tenant_owns_key("shared/t1/x.png")
        assert not root.tenant_owns_key("user/t2/u1/clip.mov")
        assert not root.tenant_owns_key("/t1/x.png")
        assert not root.tenant_owns_key("user/t1")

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


SOURCE = {"provider": "gcs", "bucket": "acme-raw", "account": "acme-project"}
LANDING = {
    "provider": "s3",
    "bucket": "ml-dev-connector-c1-xabc1234",
    "region": "us-east-1",
    "prefix": "",
    "ownership": "landing",
}


def _roots(detail_type="ConnectorUpdated", **overrides):
    return roots_from_connector_event(detail_type, _detail(**overrides), now_iso=NOW)


class TestSourceRoot:
    def test_source_storage_adds_a_source_root_after_the_landing_root(self):
        landing, source = _roots("ConnectorCreated", storage=LANDING, source_storage=SOURCE)
        assert landing.root_id == "c-1" and landing.locator.ownership == "landing"
        assert landing.accepts_intake
        assert source.root_id == f"{SOURCE_ROOT_PREFIX}c-1" == source_root_id("c-1")
        assert source.is_source and not landing.is_source
        assert source.tenant_id == "t1" and source.config_rev == 2 and source.name == "masters"
        assert source.locator == Locator(
            provider="gcs", bucket="acme-raw", region="", account_id="acme-project"
        )

    def test_without_source_storage_there_is_one_root(self):
        assert [r.root_id for r in _roots(storage=LANDING)] == ["c-1"]

    def test_source_storage_without_storage_gives_only_the_source_root(self):
        (only,) = _roots(storage=None, source_storage=SOURCE)
        assert only.root_id == "source:c-1"
        assert (
            root_from_connector_event("ConnectorUpdated", _detail(storage=None), now_iso=NOW)
            is None
        )

    def test_no_storage_at_all_gives_no_root(self):
        assert _roots(storage=None) == ()

    @pytest.mark.parametrize("state", ["enabled", "paused", "sideways"])
    def test_a_source_root_never_accepts_intake(self, state):
        (_, source) = _roots(storage=LANDING, source_storage=SOURCE, ingest_state=state)
        assert source.ingest_state is IngestState.PAUSED
        assert not source.accepts_intake and source.readable

    def test_a_stored_source_root_marked_enabled_still_refuses_intake(self):
        (_, source) = _roots(storage=LANDING, source_storage=SOURCE)
        forged = StorageRoot.from_item({**source.as_item(), "ingest_state": "enabled"})
        assert forged.ingest_state is IngestState.ENABLED and not forged.accepts_intake

    def test_the_source_root_follows_the_connector_delete(self):
        (_, source) = _roots(
            "ConnectorDeleted", storage=LANDING, source_storage=SOURCE, mode="orphan_assets"
        )
        assert source.ingest_state is IngestState.DELETED
        assert source.deletion_mode == "orphan_assets" and source.readable

    def test_a_deleted_source_root_is_never_revived(self):
        (_, deleted) = _roots("ConnectorDeleted", config_rev=4, source_storage=SOURCE)
        (_, later) = _roots("ConnectorEnabled", config_rev=5, source_storage=SOURCE)
        assert project(deleted, later).root.ingest_state is IngestState.DELETED

    def test_the_source_locator_is_immutable(self):
        (_, held) = _roots(config_rev=2, source_storage=SOURCE)
        (_, moved) = _roots(config_rev=3, source_storage={**SOURCE, "bucket": "elsewhere"})
        result = project(held, moved)
        assert result.locator_kept and result.root.locator.bucket == "acme-raw"

    @pytest.mark.parametrize("connector_id", ["source:c-1", "source:"])
    def test_a_connector_id_with_the_source_prefix_is_refused(self, connector_id):
        with pytest.raises(RootEventRejected):
            _roots(connector_id=connector_id)
        with pytest.raises(RootEventRejected):
            _root(connector_id=connector_id)

    @pytest.mark.parametrize("source", [{"bucket": "b"}, {"provider": ""}, "gcs"])
    def test_a_source_storage_without_a_provider_is_refused(self, source):
        with pytest.raises(RootEventRejected):
            _roots(source_storage=source)

    def test_source_root_items_round_trip(self):
        (_, source) = _roots(source_storage=SOURCE)
        assert StorageRoot.from_item(source.as_item()) == source


class TestSourceRootIsNeverStorage:
    def _source(self):
        return _roots(storage=LANDING, source_storage=SOURCE)[1]

    def test_no_location_resolves_in_a_source_root(self):
        source = self._source()
        with pytest.raises(LocationRefused) as refused:
            resolve_location(source, root_id=source.root_id, key="raw/clip.mxf")
        assert refused.value.code == ROOT_NOT_READABLE

    def test_the_landing_root_still_resolves(self):
        landing = _roots(storage=LANDING, source_storage=SOURCE)[0]
        resolved = resolve_location(landing, root_id="c-1", key="raw/clip.mxf")
        assert resolved.uri == f"s3://{LANDING['bucket']}/raw/clip.mxf"

    def test_nothing_registers_through_a_source_root(self):
        source = self._source()
        for connector_id in ("c-1", source.root_id):
            refusal = intake_refusal(
                source,
                connector_id=connector_id,
                root_id=source.root_id,
                key="raw/clip.mxf",
                new_location=False,
            )
            assert refusal is not None and refusal.code == LOCATION_OUTSIDE_ROOT

    def test_the_landing_root_accepts_its_own_worker(self):
        landing = _roots(storage=LANDING, source_storage=SOURCE)[0]
        assert (
            intake_refusal(
                landing, connector_id="c-1", root_id="c-1", key="raw/clip.mxf", new_location=True
            )
            is None
        )
