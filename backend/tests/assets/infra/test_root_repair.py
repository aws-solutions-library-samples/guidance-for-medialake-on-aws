"""Repairing the storage-root projection from connector snapshots.

Covers :class:`infra.root_directory.RootDirectory` (read-repair on a miss) and the
reconciler worker (``workers/reconcile_storage_roots``), against a moto table with the
connectors API replaced by a fake.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

TABLE = "test-assets-table"

pytestmark = pytest.mark.real_storage_roots


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("ASSETS_TABLE_NAME", TABLE)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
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
        import infra.storage_root_repository as mod

        mod._dynamodb = None
        yield ddb.Table(TABLE)
        mod._dynamodb = None


@pytest.fixture
def repo(table):
    from infra.storage_root_repository import StorageRootRepository

    return StorageRootRepository(TABLE)


def _detail(connector_id="c-1", tenant_id="t1", rev=2, status="active", **extra):
    return {
        "connector_id": connector_id,
        "tenant_id": tenant_id,
        "config_rev": rev,
        "connector_type": "s3",
        "name": "intake",
        "status": status,
        "ingest_state": {"active": "enabled", "inactive": "paused", "deleted": "deleted"}[status],
        "storage": {
            "provider": "s3",
            "bucket": "uploads",
            "region": "us-east-1",
            "prefix": "",
            "ownership": "managed",
        },
        "upload_permission": "read_write",
        **extra,
    }


class FakeConnectors:
    """Stands in for ``infra.connector_roots``."""

    def __init__(self, snapshots=None, *, fail=False):
        from infra.connector_roots import ConnectorsUnavailable, Snapshot

        self.Snapshot = Snapshot
        self.ConnectorsUnavailable = ConnectorsUnavailable
        self.snapshots = {s["connector_id"]: s for s in (snapshots or [])}
        self.fail = fail
        self.calls = 0

    def _wrap(self, detail):
        kind = "ConnectorDeleted" if detail.get("status") == "deleted" else "ConnectorUpdated"
        return self.Snapshot(detail_type=kind, detail=detail)

    def get_snapshot(self, tenant_id, connector_id):
        self.calls += 1
        if self.fail:
            raise self.ConnectorsUnavailable("down")
        detail = self.snapshots.get(connector_id)
        if detail is None or detail["tenant_id"] != tenant_id:
            return None
        return self._wrap(detail)

    def list_snapshots(self, tenant_id):
        self.calls += 1
        if self.fail:
            raise self.ConnectorsUnavailable("down")
        return [self._wrap(d) for d in self.snapshots.values() if d["tenant_id"] == tenant_id]


# --- read-repair --------------------------------------------------------------------


class TestRootDirectory:
    def test_a_held_root_is_answered_without_asking_the_connectors_api(self, repo):
        from infra.root_directory import RootDirectory
        from infra.root_projection import apply_lifecycle

        apply_lifecycle(repo, "ConnectorCreated", _detail(rev=1))
        fake = FakeConnectors([_detail(rev=2)])
        root = RootDirectory(repo, snapshots=fake).get("t1", "c-1")
        assert root is not None and root.config_rev == 1
        assert fake.calls == 0

    def test_a_missing_root_is_repaired_from_the_snapshot_and_stored(self, repo):
        from infra.root_directory import RootDirectory

        fake = FakeConnectors([_detail(rev=2)])
        root = RootDirectory(repo, snapshots=fake).get("t1", "c-1")
        assert root is not None
        assert root.locator.bucket == "uploads"
        assert root.ingest_state.value == "enabled"
        # Stored, so the next read is the projection's.
        assert repo.get("t1", "c-1").config_rev == 2

    def test_a_deleted_connector_is_repaired_as_a_tombstone(self, repo):
        from infra.root_directory import RootDirectory

        fake = FakeConnectors([_detail(rev=5, status="deleted", deletion_mode="keep_assets")])
        root = RootDirectory(repo, snapshots=fake).get("t1", "c-1")
        assert root.ingest_state.value == "deleted"

    def test_an_unknown_connector_stays_missing_and_is_not_asked_again_at_once(self, repo):
        from infra.root_directory import RootDirectory

        fake = FakeConnectors([])
        directory = RootDirectory(repo, snapshots=fake)
        assert directory.get("t1", "nope") is None
        assert directory.get("t1", "nope") is None
        assert fake.calls == 1

    def test_another_tenants_connector_is_not_repaired_into_this_tenant(self, repo):
        from infra.root_directory import RootDirectory

        fake = FakeConnectors([_detail(tenant_id="t2")])
        assert RootDirectory(repo, snapshots=fake).get("t1", "c-1") is None
        assert repo.get("t1", "c-1") is None

    def test_an_unavailable_api_fails_closed_and_is_retried_next_time(self, repo):
        from infra.root_directory import RootDirectory

        fake = FakeConnectors([_detail()], fail=True)
        directory = RootDirectory(repo, snapshots=fake)
        assert directory.get("t1", "c-1") is None
        assert directory.get("t1", "c-1") is None
        assert fake.calls == 2

    def test_a_missing_source_root_is_repaired_from_its_connectors_snapshot(self, repo):
        from infra.root_directory import RootDirectory

        fake = FakeConnectors([_detail(source_storage={"provider": "gcs", "bucket": "raw"})])
        root = RootDirectory(repo, snapshots=fake).get("t1", "source:c-1")
        assert root is not None and root.root_id == "source:c-1"
        assert root.locator.provider == "gcs" and not root.accepts_intake
        # Both roots the snapshot describes are stored.
        assert repo.get("t1", "c-1") is not None
        assert repo.get("t1", "source:c-1") is not None

    def test_a_connector_without_source_storage_has_no_source_root(self, repo):
        from infra.root_directory import RootDirectory

        fake = FakeConnectors([_detail()])
        directory = RootDirectory(repo, snapshots=fake)
        assert directory.get("t1", "source:c-1") is None
        assert directory.get("t1", "source:c-1") is None
        assert fake.calls == 1

    def test_another_tenants_source_root_is_not_repaired(self, repo):
        from infra.root_directory import RootDirectory

        fake = FakeConnectors([_detail(tenant_id="t2", source_storage={"provider": "gcs"})])
        assert RootDirectory(repo, snapshots=fake).get("t1", "source:c-1") is None
        assert repo.get("t1", "source:c-1") is None

    def test_managed_roots_never_ask_the_connectors_api(self, repo, monkeypatch):
        from infra.root_directory import RootDirectory

        monkeypatch.delenv("MANAGED_DERIVED_BUCKET", raising=False)
        fake = FakeConnectors([])
        assert RootDirectory(repo, snapshots=fake).get("t1", "managed:derived") is None
        assert fake.calls == 0


# --- reconciler ---------------------------------------------------------------------


@pytest.fixture
def worker(table):
    import importlib

    import workers.reconcile_storage_roots.handler as mod

    importlib.reload(mod)
    return mod


class TestReconciler:
    def test_missing_roots_are_created_and_current_ones_left(self, repo, worker):
        from infra.root_projection import apply_lifecycle

        apply_lifecycle(repo, "ConnectorCreated", _detail("c-held", rev=3))
        fake = FakeConnectors([_detail("c-held", rev=3), _detail("c-missing", rev=1)])
        counts = worker.reconcile_tenant("t1", snapshots=fake)
        assert counts == {"repaired": 1, "current": 1, "rejected": 0}
        assert repo.get("t1", "c-missing") is not None

    def test_an_older_held_root_moves_forward_and_a_newer_one_stays(self, repo, worker):
        from infra.root_projection import apply_lifecycle

        apply_lifecycle(repo, "ConnectorCreated", _detail("c-old", rev=1))
        apply_lifecycle(repo, "ConnectorCreated", _detail("c-new", rev=9))
        fake = FakeConnectors(
            [_detail("c-old", rev=2, status="inactive"), _detail("c-new", rev=4, status="inactive")]
        )
        worker.reconcile_tenant("t1", snapshots=fake)
        assert repo.get("t1", "c-old").ingest_state.value == "paused"
        assert repo.get("t1", "c-new").config_rev == 9
        assert repo.get("t1", "c-new").ingest_state.value == "enabled"

    def test_a_snapshot_with_source_storage_repairs_both_roots(self, repo, worker):
        from infra.root_projection import apply_lifecycle

        source = {"provider": "gcs", "bucket": "raw"}
        apply_lifecycle(repo, "ConnectorCreated", _detail("c-1", rev=3))
        fake = FakeConnectors([_detail("c-1", rev=3, source_storage=source)])
        counts = worker.reconcile_tenant("t1", snapshots=fake)
        assert counts == {"repaired": 1, "current": 0, "rejected": 0}
        assert repo.get("t1", "source:c-1").locator.bucket == "raw"
        assert worker.reconcile_tenant("t1", snapshots=fake)["current"] == 1

    def test_a_snapshot_for_another_tenant_or_without_a_revision_is_rejected(self, repo, worker):
        fake = FakeConnectors([_detail("c-bad", rev=0)])
        fake.snapshots["c-other"] = _detail("c-other", tenant_id="t2")
        fake.list_snapshots = lambda tenant_id: [  # the API answering the wrong tenant
            fake._wrap(d) for d in fake.snapshots.values()
        ]
        counts = worker.reconcile_tenant("t1", snapshots=fake)
        assert counts["rejected"] == 2
        assert repo.get("t1", "c-other") is None

    def test_a_tenant_that_fails_does_not_stop_the_others_and_the_run_raises(
        self, repo, worker, monkeypatch
    ):
        ok = FakeConnectors([_detail("c-1", tenant_id="t-ok")])
        down = FakeConnectors(fail=True)
        real = worker.reconcile_tenant
        monkeypatch.setattr(
            worker,
            "reconcile_tenant",
            lambda tenant_id: real(tenant_id, snapshots=down if tenant_id == "t-down" else ok),
        )
        with pytest.raises(RuntimeError, match="1 tenant"):
            worker.handler({"tenantIds": ["t-down", "t-ok"]}, _Context())
        assert repo.get("t-ok", "c-1") is not None


class _Context:
    function_name = "reconcile"
    memory_limit_in_mb = 256
    invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:reconcile"
    aws_request_id = "req"
