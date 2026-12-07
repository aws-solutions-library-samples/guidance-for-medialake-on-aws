"""The cross-tenant sweep must never be reachable from a request path.

Scheduled maintenance needs to enumerate work across tenants, but that capability
must not be able to leak to the frontend or the API. This module enforces that
structurally rather than by convention:

* No module under ``collections/api/`` may import the sweep scanner.
* The tenant-scoped ``CollectionsRepository`` must not expose a cross-tenant read.
* The sweep projection must not carry names, metadata, or the sharing maps.
* Every tenant the sweep yields must come from the row it read, never a caller.

A failure here is a tenant-isolation regression, not a style problem.
"""

from __future__ import annotations

import ast
import sys
from contextlib import contextmanager
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_COLLECTIONS_SRC = Path(__file__).resolve().parents[2] / "src" / "collections"
_API_DIR = _COLLECTIONS_SRC / "api"

TABLE = "test-collections-sweep"


def _imported_names(path: Path) -> set[str]:
    """Every module name imported by ``path`` (including ``from x import y``)."""
    tree = ast.parse(path.read_text())
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module)
                names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


class TestApiCannotReachTheSweep:
    def test_no_api_module_imports_the_sweep_scanner(self):
        """The request path must not be able to construct a cross-tenant reader."""
        offenders: list[str] = []
        for path in _API_DIR.rglob("*.py"):
            names = _imported_names(path)
            if any("sweep" in name for name in names):
                offenders.append(str(path.relative_to(_COLLECTIONS_SRC)))
        assert not offenders, (
            "these API modules import the cross-tenant sweep scanner, which would "
            f"expose cross-tenant reads to a request path: {offenders}"
        )

    def test_only_workers_import_the_sweep_scanner(self):
        """Locate every importer and assert they are all workers."""
        importers: list[str] = []
        for path in _COLLECTIONS_SRC.rglob("*.py"):
            if path.name == "sweep.py":
                continue
            if any("sweep" in name for name in _imported_names(path)):
                importers.append(str(path.relative_to(_COLLECTIONS_SRC)))
        assert importers, "expected the workers to use the scanner"
        for importer in importers:
            assert importer.startswith("workers/"), (
                f"{importer} imports the cross-tenant sweep scanner but is not a worker"
            )

    def test_tenant_scoped_repository_has_no_cross_tenant_reader(self):
        """``CollectionsRepository`` must stay single-tenant by construction."""
        from infra.repositories import CollectionsRepository

        forbidden = {"iter_collections", "iter_tenants", "list_all_tenants"}
        exposed = forbidden & set(dir(CollectionsRepository))
        assert not exposed, f"tenant-scoped repository exposes cross-tenant reads: {exposed}"


def _create_table(dynamodb):
    return dynamodb.create_table(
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


def _put(dynamodb, tenant, collection_id, **overrides):
    item = {
        "PK": f"TENANT#{tenant}#COLLECTION#{collection_id}",
        "SK": "META#CORE",
        "tenant_id": tenant,
        "collection_id": collection_id,
        "name": "Secret Name",
        "membership_type": "dynamic",
        "status": "active",
        "shared_with_users": {"u-secret": {"permission": "admin"}},
        "metadata": {"budget": 999},
    }
    item.update(overrides)
    dynamodb.Table(TABLE).put_item(Item=item)


@pytest.fixture
def scanner():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)

        import infra.sweep as sweep_module

        # infra.sweep builds its boto3 resource at MODULE IMPORT time. If any
        # earlier test imported it outside mock_aws, that resource is bound to a
        # real client and this fixture would silently exercise the wrong backend.
        # Rebind explicitly so the test does not depend on import order, and
        # restore afterwards so we do not leak a mocked resource into other tests.
        original = sweep_module._dynamodb
        sweep_module._dynamodb = dynamodb
        try:
            yield sweep_module.CollectionsSweepScanner(TABLE), dynamodb
        finally:
            sweep_module._dynamodb = original


class TestSweepEnumeration:
    def test_yields_every_tenant_collection(self, scanner):
        scan, dynamodb = scanner
        _put(dynamodb, "t-1", "c-1")
        _put(dynamodb, "t-2", "c-2")
        targets = list(scan.iter_collections())
        assert {(t.tenant_id, t.collection_id) for t in targets} == {
            ("t-1", "c-1"),
            ("t-2", "c-2"),
        }

    def test_distinct_tenants(self, scanner):
        scan, dynamodb = scanner
        _put(dynamodb, "t-1", "c-1")
        _put(dynamodb, "t-1", "c-2")
        _put(dynamodb, "t-2", "c-3")
        assert sorted(scan.iter_tenants()) == ["t-1", "t-2"]

    def test_projection_excludes_names_metadata_and_the_acl(self, scanner):
        """The sweep must not be able to surface tenant content, only keys."""
        scan, dynamodb = scanner
        _put(dynamodb, "t-1", "c-1")
        target = next(iter(scan.iter_collections()))
        # SweepTarget uses __slots__, so there is nowhere for extra data to ride.
        assert set(target.__slots__) == {
            "tenant_id",
            "collection_id",
            "membership_type",
            "status",
        }
        assert not hasattr(target, "name")
        assert not hasattr(target, "shared_with_users")
        assert not hasattr(target, "metadata")

    def test_tenant_is_taken_from_the_row(self, scanner):
        """Never from a caller — that is the isolation guarantee."""
        scan, dynamodb = scanner
        _put(dynamodb, "t-real", "c-1")
        target = next(iter(scan.iter_collections()))
        assert target.tenant_id == "t-real"

    def test_tenant_falls_back_to_the_key_when_attribute_missing(self, scanner):
        scan, dynamodb = scanner
        _put(dynamodb, "t-legacy", "c-1")
        dynamodb.Table(TABLE).update_item(
            Key={"PK": "TENANT#t-legacy#COLLECTION#c-1", "SK": "META#CORE"},
            UpdateExpression="REMOVE tenant_id",
        )
        target = next(iter(scan.iter_collections()))
        assert target.tenant_id == "t-legacy"

    def test_unattributable_row_is_skipped_not_misattributed(self, scanner):
        scan, dynamodb = scanner
        dynamodb.Table(TABLE).put_item(
            Item={"PK": "GARBAGE", "SK": "META#CORE", "collection_id": "c-x"}
        )
        _put(dynamodb, "t-1", "c-1")
        targets = list(scan.iter_collections())
        assert [t.tenant_id for t in targets] == ["t-1"]

    def test_non_core_rows_are_ignored(self, scanner):
        scan, dynamodb = scanner
        _put(dynamodb, "t-1", "c-1")
        dynamodb.Table(TABLE).put_item(
            Item={
                "PK": "TENANT#t-1#COLLECTION#c-1",
                "SK": "ASSET#a-1",
                "tenant_id": "t-1",
                "collection_id": "c-1",
            }
        )
        assert len(list(scan.iter_collections())) == 1

    def test_membership_type_and_status_are_reported(self, scanner):
        scan, dynamodb = scanner
        _put(dynamodb, "t-1", "c-1", membership_type="manual", status="deleted")
        target = next(iter(scan.iter_collections()))
        assert target.membership_type == "manual"
        assert target.status == "deleted"

    def test_page_budget_is_bounded(self, scanner):
        """A single invocation cannot scan unbounded."""
        scan, dynamodb = scanner
        for i in range(5):
            _put(dynamodb, "t-1", f"c-{i}")
        targets = list(scan.iter_collections(page_size=1, max_pages=2))
        assert len(targets) <= 2

    def test_empty_table_yields_nothing(self, scanner):
        scan, _ = scanner
        assert list(scan.iter_collections()) == []


class TestFanOutStaysTenantScoped:
    """End-to-end: the sweep evaluates several tenants without mixing them.

    This is the property the fan-out exists to guarantee — work is enumerated
    across tenants, but every resulting read/write happens inside one tenant.
    """

    def test_purge_sweep_purges_each_tenant_independently(self, monkeypatch):
        monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE)
        with mock_aws():
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            _create_table(dynamodb)

            from domain.models import Collection, get_current_timestamp
            from infra.repositories import CollectionsRepository

            now = get_current_timestamp()
            repos = {}
            for tenant in ("t-1", "t-2"):
                repo = CollectionsRepository(TABLE, tenant)
                repos[tenant] = repo
                repo.create_collection(
                    Collection(
                        tenant_id=tenant,
                        collection_id=f"c-{tenant}",
                        name=f"{tenant} collection",
                        owner_id="owner",
                        created_at=now,
                        created_by="owner",
                        updated_at=now,
                        updated_by="owner",
                    )
                )
            # Only t-1's collection is expired.
            repos["t-1"].soft_delete_collection("c-t-1", "owner")
            repos["t-1"].update_collection("c-t-1", {"scheduled_purge_at": "2000-01-01T00:00:00Z"})

            with _load_worker_for_fanout(monkeypatch) as worker:
                result = worker.handler({}, _fake_context())

            assert result["tenants"] == 2, "both tenants should be enumerated"
            assert result["purged"] == 1, "only the expired collection is purged"
            # t-2's collection is untouched — no cross-tenant deletion.
            assert repos["t-2"].find_collection("c-t-2") is not None
            assert repos["t-1"].find_collection("c-t-1") is None


class TestFailuresAreReportedNotMasked:
    """Per-collection isolation must not report a lossy run as a success.

    The evaluator deliberately isolates failures so one bad collection cannot
    stop the sweep. But a swallowed ``RuleQueryFailedError`` means membership was
    intentionally NOT reconciled — if the invocation still returns ``ok`` there is
    nothing for an operator or the platform to alarm on or retry.
    """

    def test_sweep_reports_partial_when_a_collection_fails(self, monkeypatch):
        monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE)
        with mock_aws():
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            _create_table(dynamodb)
            _put(dynamodb, "t-1", "c-1", membership_type="dynamic", status="active")

            import infra.sweep as sweep_module

            original = sweep_module._dynamodb
            sweep_module._dynamodb = dynamodb
            try:
                worker = _load_evaluator_for_fanout()
                # Make evaluation of every collection fail the way a search
                # outage does.
                worker.evaluate_collection = _raise_query_failed
                result = worker.handler({}, _fake_context())
            finally:
                sweep_module._dynamodb = original
                sys.modules.pop("_rule_evaluator_fanout", None)

        assert result["failed"] == 1
        assert result["evaluated"] == 0
        assert result["status"] == "partial", (
            "a run that skipped reconciliation must not report success"
        )

    def test_sweep_reports_ok_when_nothing_failed(self, monkeypatch):
        monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE)
        with mock_aws():
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            _create_table(dynamodb)
            _put(dynamodb, "t-1", "c-1", membership_type="dynamic", status="active")

            import infra.sweep as sweep_module

            original = sweep_module._dynamodb
            sweep_module._dynamodb = dynamodb
            try:
                worker = _load_evaluator_for_fanout()
                worker.evaluate_collection = lambda *a, **k: {"added": 1, "removed": 0}
                result = worker.handler({}, _fake_context())
            finally:
                sweep_module._dynamodb = original
                sys.modules.pop("_rule_evaluator_fanout", None)

        assert result["status"] == "ok"
        assert result["failed"] == 0
        assert result["evaluated"] == 1


def _raise_query_failed(*_args, **_kwargs):
    raise RuntimeError("search unavailable")


def _load_evaluator_for_fanout():
    """Load the rule-evaluator worker bound to this module's test table."""
    import importlib.util

    path = _COLLECTIONS_SRC / "workers" / "rule_evaluator" / "handler.py"
    spec = importlib.util.spec_from_file_location("_rule_evaluator_fanout", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["_rule_evaluator_fanout"] = module
    spec.loader.exec_module(module)
    return module


def _fake_context():
    from unittest.mock import MagicMock

    return MagicMock()


@contextmanager
def _load_worker_for_fanout(monkeypatch):
    """Load the purge-sweep worker bound to this module's test table.

    The worker reads ``COLLECTIONS_TABLE_NAME`` at import time, so the variable is
    set through ``monkeypatch`` (auto-reverted) rather than written straight to
    ``os.environ``, and the module is removed from ``sys.modules`` on exit so a
    later import cannot reuse this moto-bound copy.
    """
    import importlib.util
    import sys

    monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE)
    path = _COLLECTIONS_SRC / "workers" / "purge_sweep" / "handler.py"
    spec = importlib.util.spec_from_file_location("_purge_sweep_fanout", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["_purge_sweep_fanout"] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop("_purge_sweep_fanout", None)
