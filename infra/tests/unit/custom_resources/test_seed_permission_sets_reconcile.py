"""Unit tests for the cross-tenant system-set reconciliation sweep.

Runtime tenant provisioning is create-only (idempotent TenantCreated
re-delivery must not clobber tenant customisations), so a tenant provisioned
BEFORE a system-permission-set change kept its old copy forever — the
affordance was simply missing, with nothing in any log.

The sweep re-applies ONLY the ``system-*`` sets to every provisioned tenant,
records the applied definitions hash per tenant so it is a no-op afterwards,
and emits ``PermissionSetUpdated`` so the resolution worker recomputes
RESOLVED_PERMISSIONS honouring tenant-customized team assignments.

"""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock


def _events_client(failed: int = 0, entries: list | None = None) -> MagicMock:
    client = MagicMock()
    client.put_events.return_value = {
        "FailedEntryCount": failed,
        "Entries": entries or [],
    }
    return client


_HANDLER_DIR = (
    Path(__file__).parent.parent.parent.parent / "custom_resources" / "seed_permission_sets"
)
if str(_HANDLER_DIR) not in sys.path:
    sys.path.insert(0, str(_HANDLER_DIR))

from handler import reconcile_all_tenants  # noqa: E402


class _FakeTable:
    """Minimal DynamoDB table double: scan pages, get/put items."""

    def __init__(self, tenants: list[str], markers: dict[str, str] | None = None):
        self._tenants = tenants
        self.items: dict[tuple[str, str], dict] = {}
        for tenant, applied in (markers or {}).items():
            self.items[(f"TENANT#{tenant}#SYSTEM_SEED", "MARKER")] = {"applied_hash": applied}
        self.put_item_calls: list[dict] = []
        self.scan_calls: list[dict] = []
        # seed_system_sets probes this for the conditional-failure class.
        self.meta = MagicMock()
        self.meta.client.exceptions.ConditionalCheckFailedException = KeyError

    def scan(self, **kwargs):
        # One system-set row per tenant is enough for discovery. Two pages,
        # continuation via ExclusiveStartKey — so a sweep that dropped the
        # LastEvaluatedKey loop would silently miss the second page's tenants.
        self.scan_calls.append(dict(kwargs))
        half = max(1, len(self._tenants) // 2) if len(self._tenants) > 1 else len(self._tenants)
        if "ExclusiveStartKey" not in kwargs:
            page = {"Items": [{"tenant_id": t} for t in self._tenants[:half]]}
            if len(self._tenants) > half:
                page["LastEvaluatedKey"] = {"PK": f"page-1-ends-{half}"}
            return page
        return {"Items": [{"tenant_id": t} for t in self._tenants[half:]]}

    def get_item(self, Key):
        item = self.items.get((Key["PK"], Key["SK"]))
        return {"Item": item} if item else {}

    def put_item(self, Item=None, **kwargs):
        self.put_item_calls.append(Item)
        self.items[(Item["PK"], Item["SK"])] = Item
        return {}


def test_reconciles_stale_tenants_and_records_hash():
    table = _FakeTable(["default", "t-old", "t-current"], markers={"t-current": "hash-2"})
    events_client = _events_client()

    count = reconcile_all_tenants(
        table, "hash-2", "default", events_client=events_client, bus_name="bus"
    )

    # Only t-old was stale: default is excluded, t-current matched the hash.
    assert count == 1
    # System sets were force-written for t-old only.
    ps_writes = [
        i
        for i in table.put_item_calls
        if i["PK"].startswith("TENANT#t-old#PS#") and i.get("type") == "PERMISSION_SET"
    ]
    assert len(ps_writes) == 3
    assert not any(i["PK"].startswith("TENANT#t-current#PS#") for i in table.put_item_calls)
    assert not any(i["PK"].startswith("TENANT#default#PS#") for i in table.put_item_calls)
    # Marker recorded so the next run is a no-op.
    assert table.items[("TENANT#t-old#SYSTEM_SEED", "MARKER")]["applied_hash"] == "hash-2"


def test_never_touches_team_assignments_or_resolved_rows():
    """(a) of the ticket: only is_system sets — assignments may be customized."""
    table = _FakeTable(["default", "t-old"])
    reconcile_all_tenants(table, "h", "default", events_client=_events_client(), bus_name="bus")

    for item in table.put_item_calls:
        assert "#TEAM#" not in item["PK"], f"sweep wrote a team row: {item['PK']}"
        assert item.get("type") in ("PERMISSION_SET", "SYSTEM_SEED_MARKER")


def test_emits_permission_set_updated_for_each_system_set():
    """(d): re-resolution goes through the real worker, one event per set."""
    table = _FakeTable(["t-old"])
    events_client = _events_client()

    reconcile_all_tenants(table, "h", "default", events_client=events_client, bus_name="bus")

    entries = events_client.put_events.call_args.kwargs["Entries"]
    assert len(entries) == 3
    assert {e["DetailType"] for e in entries} == {"PermissionSetUpdated"}
    details = [json.loads(e["Detail"]) for e in entries]
    assert {d["permission_set_id"] for d in details} == {
        "system-viewer",
        "system-editor",
        "tenant-administrators",
    }
    assert all(d["tenant_id"] == "t-old" for d in details)
    assert all(e["Source"] == "media-lake.permissions" for e in entries)
    assert all(e["EventBusName"] == "bus" for e in entries)


def test_second_run_is_a_noop():
    """(b)+(c): idempotent — the marker makes a re-run write nothing."""
    table = _FakeTable(["t-old"])
    events_client = _events_client()
    reconcile_all_tenants(table, "h", "default", events_client=events_client, bus_name="bus")
    table.put_item_calls.clear()
    events_client.reset_mock()

    count = reconcile_all_tenants(
        table, "h", "default", events_client=events_client, bus_name="bus"
    )

    assert count == 0
    assert table.put_item_calls == []
    # No re-resolution fan-out either: an event per no-op sweep would make
    # every deploy recompute every tenant's RESOLVED_PERMISSIONS for nothing.
    events_client.put_events.assert_not_called()


def test_missing_bus_still_reseeds_but_emits_nothing():
    """Event emission is best-effort wiring; the data fix must not depend on it."""
    table = _FakeTable(["t-old"])
    count = reconcile_all_tenants(table, "h", "default", events_client=None, bus_name="")
    assert count == 1
    assert any(
        i["PK"].startswith("TENANT#t-old#PS#") and i.get("type") == "PERMISSION_SET"
        for i in table.put_item_calls
    )


def test_discovery_walks_every_scan_page():
    """Tenants on the second scan page are reconciled, not silently skipped."""
    table = _FakeTable(["t-a", "t-b", "t-c", "t-d"])
    count = reconcile_all_tenants(
        table, "h", "default", events_client=_events_client(), bus_name="bus"
    )

    assert count == 4
    # The continuation actually happened: second call carried the first
    # page's LastEvaluatedKey as ExclusiveStartKey.
    assert len(table.scan_calls) == 2
    assert "ExclusiveStartKey" not in table.scan_calls[0]
    assert table.scan_calls[1]["ExclusiveStartKey"] == {"PK": "page-1-ends-2"}
    for tenant in ("t-a", "t-b", "t-c", "t-d"):
        assert (f"TENANT#{tenant}#SYSTEM_SEED", "MARKER") in table.items


def test_rejected_event_entry_fails_the_sweep_before_the_marker():
    """put_events reports rejections in the body, not as an exception.

    Unchecked, a dropped PermissionSetUpdated would leave the tenant's
    RESOLVED_PERMISSIONS stale while the applied-hash marker records the
    reconcile as done — no later deployment would ever retry. The sweep must
    raise BEFORE recording the marker so the next deploy re-runs the tenant.
    """
    import pytest

    table = _FakeTable(["t-old"])
    failing = _events_client(
        failed=1,
        entries=[{"ErrorCode": "ThrottlingException", "ErrorMessage": "slow down"}],
    )

    with pytest.raises(RuntimeError, match="rejected 1"):
        reconcile_all_tenants(table, "h", "default", events_client=failing, bus_name="bus")

    # The marker was NOT recorded — the tenant stays eligible for retry.
    assert ("TENANT#t-old#SYSTEM_SEED", "MARKER") not in table.items
