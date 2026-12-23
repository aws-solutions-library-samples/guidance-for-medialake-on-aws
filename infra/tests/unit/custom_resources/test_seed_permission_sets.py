"""Unit tests for the seed_permission_sets custom resource handler.

Validates that system permission sets and default team assignments are
seeded correctly with idempotent conditional writes.

"""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Add the custom resource handler to the path
_HANDLER_DIR = (
    Path(__file__).parent.parent.parent.parent / "custom_resources" / "seed_permission_sets"
)
sys.path.insert(0, str(_HANDLER_DIR))

from handler import (  # noqa: E402, I001
    SYSTEM_PERMISSION_SETS,
    handler,
    reconcile_all_tenants,
)
from shared_utilities.system_permission_sets import (  # noqa: E402
    ROLE_PERMISSION_SETS,
    definitions_hash,
    ps_pk as _ps_pk,
    seed_system_sets as _seed_system_sets_full,
)


def _seed_system_sets(table, tenant_id):
    """Wrapper matching the old test API (default tenant, no force)."""
    _seed_system_sets_full(table, tenant_id, is_default=True)


class TestKeyPatterns:
    """Test DynamoDB key pattern helpers."""

    def test_ps_pk(self) -> None:
        assert _ps_pk("t1", "system-viewer") == "TENANT#t1#PS#system-viewer"


class TestSystemPermissionSetDefinitions:
    """Verify the system permission set definitions match requirements."""

    def test_viewer_permissions(self) -> None:
        """Viewer has read/list on core resources."""
        viewer = SYSTEM_PERMISSION_SETS["system-viewer"]["permissions"]
        assert viewer["assets:read"] is True
        # Assets are listed through search; there is no assets:list route.
        assert "assets:list" not in viewer
        assert viewer["collections:read"] is True
        assert viewer["collections:list"] is True
        assert viewer["collections.grants:list"] is True
        assert not {
            k
            for k in viewer
            if k.startswith(
                (
                    "collection-types:",
                    "collections.rules:",
                    "collections.grants:a",
                    "collections.grants:r",
                )
            )
        }
        assert "collections:admin" not in viewer
        assert viewer["search:read"] is True
        assert viewer["teams:read"] is True
        assert viewer["teams:list"] is True
        assert viewer["entities:read"] is True
        assert viewer["entities:list"] is True
        assert viewer["schemas:read"] is True
        assert viewer["dashboards:read"] is True
        assert viewer["dashboards:create"] is True
        assert viewer["dashboards:update"] is True
        assert viewer["dashboards:delete"] is True
        # Node catalog + preset library reads. Granted here
        # BEFORE any route gates on it — see the comment in
        # system_permission_sets.py for the two-deploy ordering.
        assert viewer["nodes:read"] is True
        # Read-only: the Viewer must not hold the preset write tier.
        assert "nodes:update" not in viewer
        assert "nodes:delete" not in viewer

    def test_editor_permissions(self) -> None:
        """Editor has CRUD on assets/collections, read/execute pipelines, etc."""
        editor = SYSTEM_PERMISSION_SETS["system-editor"]["permissions"]
        assert editor["assets:create"] is True
        assert editor["assets:delete"] is True
        assert editor["assets:download"] is True
        assert editor["collections:create"] is True
        assert editor["collections:update"] is True
        assert editor["collections.grants:add"] is True
        assert editor["collections.grants:remove"] is True
        assert not any(k.startswith("collections.members") for k in editor)
        assert not any(k.startswith("collection-types:") for k in editor)
        assert "collections:admin" not in editor
        assert editor["pipelines:execute"] is True
        assert editor["uploads:create"] is True
        assert editor["chat:create"] is True
        # Entity domain: Editors can create/read/list/update + link (not delete).
        assert editor["entities:create"] is True
        assert editor["entities:link"] is True
        assert "entities:delete" not in editor
        # Dashboard personalization: Editors can CRUD their own dashboards.
        assert editor["dashboards:read"] is True
        assert editor["dashboards:create"] is True
        assert editor["dashboards:update"] is True
        assert editor["dashboards:delete"] is True
        # Node catalog reads + the single preset write tier.
        # Every preset mutation — create, save-as, copy, patch, publish,
        # deprecate, delete, restore — gates on ``nodes:update`` (decision
        # 3a(ii)), so an Editor who may author a preset may also remove it.
        assert editor["nodes:read"] is True
        assert editor["nodes:update"] is True
        # Catalog delete stays Admin-only; nothing below the wildcard set holds it.
        assert "nodes:delete" not in editor

    def test_admin_permissions(self) -> None:
        """Admin has the tenant-wide wildcard only, even in ``default``.

        The platform plane is the separate platform-operators set.
        """
        assert SYSTEM_PERMISSION_SETS["tenant-administrators"]["permissions"] == {"*:*": True}
        # The platform plane, plus Console's entry permission by name (the platform wildcard
        # matches no ``spaces.<id>:open``).
        assert SYSTEM_PERMISSION_SETS["platform-operators"]["permissions"] == {
            "platform.*:*": True,
            "spaces.console:open": True,
        }

    def test_system_sets_defined(self) -> None:
        """``default`` has the three tenant sets plus platform-operators."""
        assert set(SYSTEM_PERMISSION_SETS.keys()) == {
            "system-viewer",
            "system-editor",
            "tenant-administrators",
            "platform-operators",
        }


class TestSeedSystemSets:
    """Test _seed_system_sets function."""

    def test_seeds_all_system_sets(self) -> None:
        """Every system permission set of the default tenant is written."""
        table = MagicMock()
        table.meta.client.exceptions.ConditionalCheckFailedException = type(
            "ConditionalCheckFailedException", (Exception,), {}
        )

        _seed_system_sets(table, "default")

        assert table.put_item.call_count == 4
        calls = table.put_item.call_args_list
        pks = {call.kwargs["Item"]["PK"] for call in calls}
        assert pks == {
            "TENANT#default#PS#system-viewer",
            "TENANT#default#PS#system-editor",
            "TENANT#default#PS#tenant-administrators",
            "TENANT#default#PS#platform-operators",
        }

    def test_uses_conditional_put(self) -> None:
        """Each put uses attribute_not_exists(PK) for idempotency."""
        table = MagicMock()
        table.meta.client.exceptions.ConditionalCheckFailedException = type(
            "ConditionalCheckFailedException", (Exception,), {}
        )

        _seed_system_sets(table, "default")

        for call in table.put_item.call_args_list:
            assert call.kwargs["ConditionExpression"] == "attribute_not_exists(PK)"

    def test_skips_existing_sets(self) -> None:
        """ConditionalCheckFailedException is caught and logged, not raised."""
        table = MagicMock()
        exc_class = type("ConditionalCheckFailedException", (Exception,), {})
        table.meta.client.exceptions.ConditionalCheckFailedException = exc_class
        table.put_item.side_effect = exc_class("already exists")

        # Should not raise
        _seed_system_sets(table, "default")

    def test_item_structure(self) -> None:
        """Seeded items have correct GSI keys and metadata."""
        table = MagicMock()
        table.meta.client.exceptions.ConditionalCheckFailedException = type(
            "ConditionalCheckFailedException", (Exception,), {}
        )

        _seed_system_sets(table, "t1")

        # Find the viewer call
        for call in table.put_item.call_args_list:
            item = call.kwargs["Item"]
            if item["permission_set_id"] == "system-viewer":
                assert item["GSI1PK"] == "TENANT#t1#PERMISSION_SETS"
                assert item["GSI1SK"] == "PS#system-viewer"
                assert item["status"] == "active"
                assert item["version"] == 1
                assert item["created_by"] == "system"
                assert item["type"] == "PERMISSION_SET"
                break
        else:
            pytest.fail("system-viewer item not found")


class TestHandler:
    """Test the Lambda handler entry point."""

    @patch("handler.boto3")
    def test_create_event_seeds(self, mock_boto3) -> None:
        """Create event triggers seeding."""
        mock_table = MagicMock()
        mock_table.meta.client.exceptions.ConditionalCheckFailedException = type(
            "ConditionalCheckFailedException", (Exception,), {}
        )
        mock_boto3.resource.return_value.Table.return_value = mock_table

        event = {
            "RequestType": "Create",
            "ResourceProperties": {
                "TableName": "test-permissions",
                "DefaultTenantId": "default",
            },
        }

        result = handler(event, None)

        assert result["PhysicalResourceId"] == "seed-permissions-default"
        # 3 PS + 4 team assignments + 4 resolved permissions + 1 applied-hash
        # marker (the reconciliation sweep's per-tenant no-op record).
        num_ps = len(SYSTEM_PERMISSION_SETS)
        num_roles = len(ROLE_PERMISSION_SETS)
        # sets + role assignments + role resolved + the definitions marker row
        expected_calls = num_ps + 2 * num_roles + 1
        assert mock_table.put_item.call_count == expected_calls

    @patch("handler.boto3")
    def test_update_event_seeds(self, mock_boto3) -> None:
        """Update event also triggers seeding (idempotent)."""
        mock_table = MagicMock()
        mock_table.meta.client.exceptions.ConditionalCheckFailedException = type(
            "ConditionalCheckFailedException", (Exception,), {}
        )
        mock_boto3.resource.return_value.Table.return_value = mock_table
        # The Update path runs the cross-tenant reconciliation sweep, which
        # scans for provisioned tenants — return none here.
        mock_table.scan.return_value = {"Items": []}

        event = {
            "RequestType": "Update",
            "ResourceProperties": {
                "TableName": "test-permissions",
                "DefaultTenantId": "tenant-1",
            },
        }

        result = handler(event, None)

        assert result["PhysicalResourceId"] == "seed-permissions-tenant-1"
        # Update also runs the cross-tenant reconciliation sweep; with the
        # mocked table scan returning MagicMocks the discovery yields no real
        # tenants, so only the default-tenant writes + its marker land.
        num_ps = len(SYSTEM_PERMISSION_SETS)
        num_roles = len(ROLE_PERMISSION_SETS)
        # sets + role assignments + role resolved + the definitions marker row
        expected_calls = num_ps + 2 * num_roles + 1
        assert mock_table.put_item.call_count == expected_calls

    @patch("handler.boto3")
    def test_delete_event_noop(self, mock_boto3) -> None:
        """Delete event does not seed — system sets are retained."""
        event = {
            "RequestType": "Delete",
            "ResourceProperties": {
                "TableName": "test-permissions",
                "DefaultTenantId": "default",
            },
        }

        result = handler(event, None)

        assert result["PhysicalResourceId"] == "seed-permissions-default"
        mock_boto3.resource.assert_not_called()


class _FakeTable:
    """Minimal DynamoDB ``Table`` double: records puts, serves canned scan pages.

    Deliberately not a bare ``MagicMock``: the reconciliation sweep branches on
    what ``scan``/``get_item`` return, and a MagicMock returns truthy mocks for
    everything — which is exactly why ``test_update_event_seeds`` above can only
    assert the *no tenants discovered* case.
    """

    def __init__(
        self,
        scan_pages: list[dict] | None = None,
        markers: dict[str, str] | None = None,
    ) -> None:
        self.puts: list[dict] = []
        self.scan_kwargs: list[dict] = []
        self._scan_pages = list(scan_pages or [{"Items": []}])
        self._scan_calls = 0
        self.markers = dict(markers or {})
        self.meta = MagicMock()
        self.meta.client.exceptions.ConditionalCheckFailedException = type(
            "ConditionalCheckFailedException", (Exception,), {}
        )

    def scan(self, **kwargs) -> dict:
        self.scan_kwargs.append(kwargs)
        page = self._scan_pages[min(self._scan_calls, len(self._scan_pages) - 1)]
        self._scan_calls += 1
        return page

    def get_item(self, **kwargs) -> dict:
        key = kwargs["Key"]
        tenant = key["PK"].removeprefix("TENANT#").removesuffix("#SYSTEM_SEED")
        if tenant in self.markers:
            return {"Item": {**key, "applied_hash": self.markers[tenant]}}
        return {}

    def put_item(self, **kwargs) -> None:
        self.puts.append(kwargs["Item"])

    # -- assertions helpers -------------------------------------------------

    def permission_sets_for(self, tenant_id: str) -> dict[str, dict]:
        return {
            item["permission_set_id"]: item
            for item in self.puts
            if item.get("type") == "PERMISSION_SET" and item.get("tenant_id") == tenant_id
        }

    def markers_written(self) -> dict[str, str]:
        return {
            item["tenant_id"]: item["applied_hash"]
            for item in self.puts
            if item.get("type") == "SYSTEM_SEED_MARKER"
        }


def _provisioned(*tenant_ids: str) -> list[dict]:
    """A single scan page shaped like ``_discover_provisioned_tenants`` expects."""
    return [{"Items": [{"tenant_id": t} for t in tenant_ids]}]


def _ok_events_client() -> MagicMock:
    client = MagicMock()
    client.put_events.return_value = {"FailedEntryCount": 0, "Entries": []}
    return client


class TestReconcileAllTenants:
    """The NON-DEFAULT tenant reconcile path.

    Runtime per-tenant provisioning is create-only by design, so a tenant
    provisioned before a system-set change keeps its old copy forever; this sweep
    is the only thing that closes that gap. It is also the *only* mechanism that
    refreshes a non-default tenant's ``RESOLVED_PERMISSIONS`` after a definition
    change — and it does that indirectly, by emitting ``PermissionSetUpdated`` so
    the real resolution worker recomputes every assigned principal. The sweep had
    NO test coverage; every guarantee in its docstring is asserted here, because
    an unreconciled tenant becomes a tenant-wide 403 the moment route enforcement
    moves onto a newly-granted capability.
    """

    def test_reseeds_a_stale_non_default_tenant(self) -> None:
        table = _FakeTable(scan_pages=_provisioned("default", "tenant-b"))

        count = reconcile_all_tenants(
            table, "hash-v2", "default", events_client=_ok_events_client(), bus_name="bus"
        )

        assert count == 1
        # Every tenant set; platform-operators exists only in default.
        assert set(table.permission_sets_for("tenant-b")) == set(SYSTEM_PERMISSION_SETS) - {
            "platform-operators"
        }
        assert table.markers_written() == {"tenant-b": "hash-v2"}

    def test_default_tenant_is_skipped(self) -> None:
        """The main handler path force-seeds it and writes its marker."""
        table = _FakeTable(scan_pages=_provisioned("default"))

        count = reconcile_all_tenants(
            table, "hash-v2", "default", events_client=_ok_events_client(), bus_name="bus"
        )

        assert count == 0
        assert table.puts == []

    def test_reseeded_tenant_does_not_get_the_platform_wildcard(self) -> None:
        """``is_default=False`` — only the default tenant carries ``platform.*:*``.

        A sweep that re-seeded with ``is_default=True`` would silently hand every
        existing tenant cross-tenant platform authority.
        """
        table = _FakeTable(scan_pages=_provisioned("tenant-b"))

        reconcile_all_tenants(
            table, "hash-v2", "default", events_client=_ok_events_client(), bus_name="bus"
        )

        admin = table.permission_sets_for("tenant-b")["tenant-administrators"]
        assert admin["permissions"] == {"*:*": True}

    def test_reseeded_tenant_receives_the_new_nodes_grants(self) -> None:
        """The grant reaches tenants that were provisioned before it.

        This is the whole reason the grant and enforce deploys are separate
        deploys: without this sweep an older tenant would never gain ``nodes:*``
        and would 403 on the entire nodes + preset surface once enforcement flips.
        """
        table = _FakeTable(scan_pages=_provisioned("tenant-b"))

        reconcile_all_tenants(
            table, "hash-v2", "default", events_client=_ok_events_client(), bus_name="bus"
        )

        sets = table.permission_sets_for("tenant-b")
        assert sets["system-viewer"]["permissions"]["nodes:read"] is True
        assert sets["system-editor"]["permissions"]["nodes:read"] is True
        assert sets["system-editor"]["permissions"]["nodes:update"] is True

    def test_up_to_date_tenant_is_a_no_op(self) -> None:
        """Idempotency: a matching applied-hash marker short-circuits the tenant."""
        table = _FakeTable(
            scan_pages=_provisioned("tenant-b"),
            markers={"tenant-b": "hash-v2"},
        )

        count = reconcile_all_tenants(
            table, "hash-v2", "default", events_client=_ok_events_client(), bus_name="bus"
        )

        assert count == 0
        assert table.puts == []

    def test_only_system_sets_are_touched(self) -> None:
        """Team assignments may be tenant-customized — the sweep must not rewrite them."""
        table = _FakeTable(scan_pages=_provisioned("tenant-b"))

        reconcile_all_tenants(
            table, "hash-v2", "default", events_client=_ok_events_client(), bus_name="bus"
        )

        written_types = {item.get("type") for item in table.puts}
        assert written_types == {"PERMISSION_SET", "SYSTEM_SEED_MARKER"}
        assert "TEAM_PS_ASSIGNMENT" not in written_types
        # RESOLVED_PERMISSIONS is deliberately NOT written here either — it is
        # recomputed by the resolution worker off PermissionSetUpdated, which is
        # what honours tenant-customized team assignments.
        assert "TEAM_RESOLVED_PERMISSIONS" not in written_types

    def test_emits_permission_set_updated_for_every_system_set(self) -> None:
        """The only path that refreshes a non-default tenant's RESOLVED_PERMISSIONS."""
        table = _FakeTable(scan_pages=_provisioned("tenant-b"))
        events = _ok_events_client()

        reconcile_all_tenants(table, "hash-v2", "default", events_client=events, bus_name="app-bus")

        assert events.put_events.call_count == 1
        entries = events.put_events.call_args.kwargs["Entries"]
        # Every tenant set; platform-operators exists only in default.
        tenant_sets = set(SYSTEM_PERMISSION_SETS) - {"platform-operators"}
        assert len(entries) == len(tenant_sets)
        assert {e["DetailType"] for e in entries} == {"PermissionSetUpdated"}
        assert {e["EventBusName"] for e in entries} == {"app-bus"}
        details = [json.loads(e["Detail"]) for e in entries]
        assert {d["tenant_id"] for d in details} == {"tenant-b"}
        assert {d["permission_set_id"] for d in details} == tenant_sets

    def test_production_path_publishes_through_eventsv2(self, monkeypatch) -> None:
        """No injected client: the shared transport sends to EventsV2 and raises on rejection."""
        import shared_utilities.events as shared_events
        from handler import _SHARED_TRANSPORT  # the module object the tests imported

        arn = "arn:aws:events:us-east-1:123456789012:event-busv2/app-bus/abcdefghijklmnopqrstuvwxy"
        monkeypatch.setenv("EVENT_BUS_ARN", arn)
        monkeypatch.setenv("EVENT_BUS_NAME", "app-bus")
        v2 = MagicMock()
        v2.put_events.side_effect = lambda **kw: {
            "Entries": [{"SuccessCode": "PUBLISHED"} for _ in kw["Entries"]]
        }
        monkeypatch.setattr(shared_events, "_events_v2_client", v2)
        table = _FakeTable(scan_pages=_provisioned("tenant-b"))

        reconcile_all_tenants(
            table, "hash-v2", "default", events_client=_SHARED_TRANSPORT, bus_name="app-bus"
        )

        entries = v2.put_events.call_args.kwargs["Entries"]
        groups = {e["SystemMetadata"]["EventGroupId"] for e in entries}
        assert all(g.startswith("tenant-b:permission_set:") for g in groups)
        assert table.markers_written() == {"tenant-b": "hash-v2"}

        v2.put_events.side_effect = None
        v2.put_events.return_value = {"Entries": [{"ErrorCode": "AccessDenied"}] * len(entries)}
        stale = _FakeTable(scan_pages=_provisioned("tenant-c"))
        with pytest.raises(RuntimeError, match="tenant-c"):
            reconcile_all_tenants(
                stale, "hash-v2", "default", events_client=_SHARED_TRANSPORT, bus_name="app-bus"
            )
        assert stale.markers_written() == {}

    def test_rejected_fan_out_raises_before_the_marker_is_written(self) -> None:
        """A dropped fan-out must not be recorded as applied.

        ``put_events`` reports per-entry failures in the response body, not as an
        exception. If the marker were written anyway, the tenant's
        RESOLVED_PERMISSIONS would stay stale with NO later deployment retrying —
        the precise shape of the R9 platform-wide 403.
        """
        table = _FakeTable(scan_pages=_provisioned("tenant-b"))
        events = MagicMock()
        events.put_events.return_value = {
            "FailedEntryCount": 1,
            "Entries": [{"ErrorCode": "InternalFailure"}],
        }

        with pytest.raises(RuntimeError, match="tenant-b"):
            reconcile_all_tenants(
                table, "hash-v2", "default", events_client=events, bus_name="app-bus"
            )

        assert table.markers_written() == {}

    def test_discovery_follows_pagination(self) -> None:
        """A tenant on page 2 must not be silently skipped."""
        table = _FakeTable(
            scan_pages=[
                {"Items": [{"tenant_id": "tenant-a"}], "LastEvaluatedKey": {"PK": "x"}},
                {"Items": [{"tenant_id": "tenant-b"}]},
            ]
        )

        count = reconcile_all_tenants(
            table, "hash-v2", "default", events_client=_ok_events_client(), bus_name="bus"
        )

        assert count == 2
        assert table.markers_written() == {"tenant-a": "hash-v2", "tenant-b": "hash-v2"}
        assert table.scan_kwargs[1]["ExclusiveStartKey"] == {"PK": "x"}

    def test_discovery_filter_covers_every_system_set(self) -> None:
        """Discovery must not filter on a stale hardcoded set of ids."""
        table = _FakeTable()

        reconcile_all_tenants(table, "hash-v2", "default")

        values = table.scan_kwargs[0]["ExpressionAttributeValues"]
        seeded = {v for k, v in values.items() if k.startswith(":ps") and k != ":ps"}
        assert seeded == set(SYSTEM_PERMISSION_SETS)

    def test_no_bus_still_reseeds(self) -> None:
        """Without a bus the sweep still applies definitions (fan-out is best-effort).

        The marker IS written, so RESOLVED_PERMISSIONS staleness would persist —
        which is why the verify step checks resolved rows directly rather than trusting
        the sweep's return value.
        """
        table = _FakeTable(scan_pages=_provisioned("tenant-b"))

        count = reconcile_all_tenants(table, "hash-v2", "default")

        assert count == 1
        assert table.markers_written() == {"tenant-b": "hash-v2"}


class TestDefinitionsHashChanges:
    """The seeder only re-runs when ``definitions_hash()`` changes."""

    def test_hash_is_deterministic(self) -> None:
        assert definitions_hash() == definitions_hash()

    def test_hash_covers_the_nodes_grants(self) -> None:
        """Proves the grant actually triggers a CloudFormation Update.

        ``DefinitionsHash`` is the sole ``Update`` trigger for the seed custom
        resource; a grant that did not move the hash would be inert on every
        already-deployed stack.
        """
        baseline = definitions_hash()
        viewer = SYSTEM_PERMISSION_SETS["system-viewer"]["permissions"]
        removed = viewer.pop("nodes:read")
        try:
            assert definitions_hash() != baseline
        finally:
            viewer["nodes:read"] = removed
        assert definitions_hash() == baseline
