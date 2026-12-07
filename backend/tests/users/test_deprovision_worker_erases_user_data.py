"""The users deprovision worker erases per-user tenant data before acknowledging.

Drives ``workers/deprovision_tenant/handler.py`` against moto. The acknowledgement
(``TenantDataErased``) is what the audit verifier counts as "users domain done", so
it must not be published while a deleted tenant's user data is still present.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

from moto import mock_aws

from tests.users.test_tenant_deprovision import (
    _ME_SK_FAMILIES,
    USERS_TABLE,
    _add_membership,
    _create_table,
    _partition,
    _seed_user_partition,
)

_HANDLER = Path(__file__).resolve().parents[2] / "src/users/workers/deprovision_tenant/handler.py"


def _load_worker(monkeypatch):
    monkeypatch.setenv("USERS_TABLE_NAME", USERS_TABLE)
    monkeypatch.delenv("COGNITO_USER_POOL_ID", raising=False)
    spec = importlib.util.spec_from_file_location("users_deprovision_worker", _HANDLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ctx():
    c = MagicMock()
    c.function_name, c.memory_limit_in_mb = "users-deprovision", 512
    c.invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:x"
    c.aws_request_id = "req-1"
    return c


@mock_aws
def test_tenant_deletion_erases_user_data_then_acknowledges(monkeypatch):
    table = _create_table()
    _add_membership(table, "u-1", "tenant-a")
    # Still a member elsewhere, so no Cognito identity is erased (not under test).
    _add_membership(table, "u-1", "tenant-b")
    _seed_user_partition(table, "tenant-a", "u-1")
    # Removed from tenant-a before the deletion: out of the member index, data left.
    _seed_user_partition(table, "tenant-a", "u-former")
    _seed_user_partition(table, "tenant-b", "u-1")
    worker = _load_worker(monkeypatch)

    with patch.object(worker, "publish_event") as publish:
        worker.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "tenant-a"}},
            _ctx(),
        )

    assert _partition(table, "tenant-a", "u-1") == []
    assert _partition(table, "tenant-a", "u-former") == []
    assert len(_partition(table, "tenant-b", "u-1")) == len(_ME_SK_FAMILIES)
    publish.assert_called_once()


@mock_aws
def test_a_failed_user_data_erasure_is_not_acknowledged(monkeypatch):
    _create_table()
    worker = _load_worker(monkeypatch)

    with (
        patch.object(worker, "_erase_tenant_user_records", side_effect=RuntimeError("boom")),
        patch.object(worker, "publish_event") as publish,
    ):
        try:
            worker.handler(
                {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "tenant-a"}},
                _ctx(),
            )
        except RuntimeError:
            pass
        else:  # pragma: no cover - the failure must surface for retry + DLQ
            raise AssertionError("erasure failure was swallowed")

    publish.assert_not_called()
