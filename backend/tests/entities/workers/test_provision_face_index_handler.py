"""Face-index provisioning worker.

The rules pinned here are the ones whose reversal produces a wrong durable fact:

* **Both flags gate every create.** ``faces.enrollment_enabled`` is the one place
  face-vector storage is decided; this worker executes that decision earlier, it must
  never make it.
* **The projection is written before provisioning is attempted**, so a tenant whose
  create failed is still known to the sweep.
* **A non-active tenant never gets an index** — not on a late ``TenantCreated``, not
  from the sweep.
* **The sweep counts what it repaired** and raises after the metrics if a tenant could
  not be fixed, so the alarm and the retry both fire.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("FACES_ENABLED", "true")
    monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")


@pytest.fixture
def module():
    from workers.provision_face_index import handler as module

    return module


@pytest.fixture
def ctx():
    context = MagicMock()
    context.get_remaining_time_in_millis.return_value = 30_000
    context.function_name = "test"
    context.memory_limit_in_mb = 128
    context.invoked_function_arn = "arn:aws:lambda:us-east-1:1:function:test"
    context.aws_request_id = "req-1"
    return context


def _event(detail_type: str, tenant_id: str = "tnt_1") -> dict:
    return {
        "detail-type": detail_type,
        "source": "media-lake.tenants",
        "detail": {"tenant_id": tenant_id},
    }


class TestTenantEvents:
    def test_tenant_created_projects_then_provisions(self, module, ctx):
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module.provisioner, "ensure_index") as ensure,
        ):
            identity.get_tenant_lifecycle.return_value = {"status": "active"}
            ensure.return_value = {"collection_id": "c", "status": "active"}
            result = module.handler(_event("TenantCreated"), ctx)

        identity.put_tenant_lifecycle.assert_called_once()
        assert identity.put_tenant_lifecycle.call_args.args[:2] == ("tnt_1", "active")
        ensure.assert_called_once()
        assert result["action"] == "provisioned"

    @pytest.mark.parametrize(
        ("detail_type", "status"),
        [
            ("TenantDeactivated", "inactive"),
            ("TenantSuspended", "suspended"),
            ("TenantDeleted", "deleted"),
        ],
    )
    def test_non_creating_events_only_project(self, module, ctx, detail_type, status):
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module.provisioner, "ensure_index") as ensure,
        ):
            result = module.handler(_event(detail_type), ctx)

        assert identity.put_tenant_lifecycle.call_args.args[:2] == ("tnt_1", status)
        ensure.assert_not_called()
        assert result["action"] == "projected"

    def test_a_late_tenant_created_for_a_deleted_tenant_does_not_resurrect_it(self, module, ctx):
        """The projection write is last-writer-wins on observed_at; the provisioning
        guard then reads the projection, which still says deleted."""
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module.provisioner, "ensure_index") as ensure,
        ):
            identity.get_tenant_lifecycle.return_value = {"status": "deleted"}
            result = module.handler(_event("TenantCreated"), ctx)

        ensure.assert_not_called()
        assert result["reason"] == "tenant not active"

    def test_flags_off_projects_but_never_creates(self, module, ctx, monkeypatch):
        monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "false")
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module.provisioner, "ensure_index") as ensure,
        ):
            result = module.handler(_event("TenantCreated"), ctx)

        identity.put_tenant_lifecycle.assert_called_once()
        ensure.assert_not_called()
        assert result["reason"] == "flags off"

    def test_a_provisioning_failure_raises_so_eventbridge_retries(self, module, ctx):
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module.provisioner, "ensure_index", side_effect=RuntimeError("boom")),
        ):
            identity.get_tenant_lifecycle.return_value = None
            with pytest.raises(RuntimeError, match="boom"):
                module.handler(_event("TenantCreated"), ctx)
        # ...but the projection was written BEFORE the attempt.
        identity.put_tenant_lifecycle.assert_called_once()

    def test_missing_tenant_id_is_ignored(self, module, ctx):
        with patch.object(module, "_identity") as identity:
            result = module.handler({"detail-type": "TenantCreated", "detail": {}}, ctx)
        identity.put_tenant_lifecycle.assert_not_called()
        assert result["action"] == "ignored"


class TestSeed:
    def test_seed_provisions_one_tenant(self, module, ctx):
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module.provisioner, "ensure_index") as ensure,
        ):
            identity.get_tenant_lifecycle.return_value = {"status": "active"}
            ensure.return_value = {"collection_id": "c"}
            result = module.handler({"tenantId": "tnt_9", "seed": True}, ctx)
        ensure.assert_called_once()
        assert result["tenant_id"] == "tnt_9"

    def test_seed_without_tenant_id_raises(self, module, ctx):
        with pytest.raises(ValueError):
            module.handler({"seed": True}, ctx)

    def test_lifecycle_bootstrap_writes_every_row(self, module, ctx):
        with patch.object(module, "_identity") as identity:
            result = module.handler(
                {
                    "lifecycle": [
                        {"tenantId": "a", "status": "active"},
                        {"tenantId": "b", "status": "suspended"},
                    ]
                },
                ctx,
            )
        assert identity.put_tenant_lifecycle.call_count == 2
        assert result["written"] == 2


class TestSweep:
    def test_creates_missing_defaults_and_counts_gaps(self, module, ctx):
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module.provisioner, "ensure_index") as ensure,
            patch.object(module.provisioner, "reconcile_registration", return_value=False),
        ):
            identity.list_active_tenants.return_value = ["a", "b"]
            default_a = module.provisioner.default_collection_id("a")
            identity.list_collections.side_effect = lambda t: (
                [{"collection_id": default_a, "status": "active"}] if t == "a" else []
            )
            result = module.handler({"sweep": True}, ctx)

        ensure.assert_called_once()  # only b was missing
        assert result["gaps"] == 1

    def test_re_registers_active_rows(self, module, ctx):
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module.provisioner, "ensure_index"),
            patch.object(module.provisioner, "reconcile_registration", return_value=True) as rereg,
        ):
            identity.list_active_tenants.return_value = ["a"]
            identity.list_collections.return_value = [
                {
                    "collection_id": module.provisioner.default_collection_id("a"),
                    "status": "active",
                },
                {"collection_id": "custom", "status": "active"},
            ]
            result = module.handler({"sweep": True}, ctx)

        assert rereg.call_count == 2
        assert result["reregistered"] == 2

    def test_skips_entirely_when_flags_off(self, module, ctx, monkeypatch):
        monkeypatch.setenv("FACES_ENABLED", "false")
        with patch.object(module, "_identity") as identity:
            result = module.handler({"sweep": True}, ctx)
        identity.list_active_tenants.assert_not_called()
        assert result["reason"] == "flags off"

    def test_one_failing_tenant_does_not_stop_the_others_but_fails_the_run(self, module, ctx):
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module.provisioner, "ensure_index") as ensure,
            patch.object(module.provisioner, "reconcile_registration", return_value=False),
        ):
            identity.list_active_tenants.return_value = ["bad", "good"]
            identity.list_collections.return_value = []
            ensure.side_effect = [RuntimeError("rekognition down"), {"collection_id": "c"}]
            with pytest.raises(RuntimeError, match="could not provision 1"):
                module.handler({"sweep": True}, ctx)

        assert ensure.call_count == 2  # `good` was still attempted
