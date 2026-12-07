"""GET /connectors/{id}/sync/{jobId} must be readable while the job is in flight.

The route reads the ``SYNC#`` history row (``running`` until closed) and the ``JOB#``
lifecycle row (pending/discovering/processing). ``SyncJobStatus`` only accepts the JOB#
vocabulary, so a raw ``running`` used to fail validation with HTTP 400.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
for _p in (str(_CONNECTORS_ROOT / "api"), str(_CONNECTORS_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


class _FakeNotFoundError(Exception):
    pass


_su_exc_stub = MagicMock()
_su_exc_stub.NotFoundError = _FakeNotFoundError
_su_stub = MagicMock()
_su_stub.exceptions = _su_exc_stub
sys.modules.setdefault("shared_utilities", _su_stub)
sys.modules.setdefault("shared_utilities.exceptions", _su_exc_stub)
sys.modules.setdefault("shared_utilities.models", MagicMock())
sys.modules.setdefault("shared_utilities.dynamo_utils", MagicMock())
sys.modules.setdefault("shared_utilities.runtime_registry", MagicMock())
sys.modules.setdefault("events", MagicMock())
sys.modules.setdefault("provisioner", MagicMock())

import connectors.api.models as _c_models  # noqa: E402
import connectors.domain as _c_domain  # noqa: E402
import connectors.domain.keys as _c_keys  # noqa: E402

sys.modules.setdefault("models", _c_models)
sys.modules.setdefault("domain", _c_domain)
sys.modules.setdefault("domain.keys", _c_keys)
_c_domain.keys = _c_keys

_mock_app = MagicMock()
_mock_app.post = lambda path: lambda fn: fn
_mock_app.get = lambda path: lambda fn: fn
_mock_handler_mod = MagicMock()
_mock_handler_mod.app = _mock_app
_mock_handler_mod.tracer.capture_method = lambda f: f
sys.modules["handler"] = _mock_handler_mod

import connectors.api.routes.manage_sync as manage_sync  # noqa: E402
from connectors.api.models import SyncJobStatus  # noqa: E402

CONNECTOR_ID = "conn-1"
TENANT_ID = "tenant-test"
JOB_ID = "job-1"


class _Ctx:
    tenant_id = TENANT_ID
    user_id = "user-test"


def _history(status: str) -> dict[str, Any]:
    return {
        "sync_id": JOB_ID,
        "status": status,
        "started_at": "2026-01-01T00:00:00+00:00",
        "stats": {"objects_processed": 0},
    }


def _job(status: str, **extra: Any) -> dict[str, Any]:
    return {"connector_id": CONNECTOR_ID, "tenant_id": TENANT_ID, "status": status, **extra}


def _get(history_row: dict, job_row: dict | None) -> dict:
    repo = MagicMock()
    repo.get_connector.return_value = {"connector_id": CONNECTOR_ID}
    repo.list_sync_history.return_value = [history_row]
    gateway = MagicMock()
    gateway.get_job.return_value = job_row
    with (
        patch.object(manage_sync, "get_current_context", return_value=_Ctx()),
        patch.object(manage_sync, "repository", repo),
        patch.object(manage_sync, "_sync_job_gateway", gateway),
        patch.object(manage_sync, "metrics", MagicMock()),
        patch.object(manage_sync, "json_response", lambda data, status_code=200: data),
    ):
        return manage_sync.get_sync_status(CONNECTOR_ID, JOB_ID)


def test_running_history_row_without_job_row_reads_as_processing() -> None:
    body = _get(_history("running"), None)
    assert body["status"] == "processing"


@pytest.mark.parametrize("status", ["pending", "discovering", "processing"])
def test_in_flight_job_row_status_is_returned(status: str) -> None:
    body = _get(_history("running"), _job(status, status_message="working"))
    assert body["status"] == status
    assert body["statusMessage"] == "working"


def test_job_row_of_another_connector_is_ignored() -> None:
    other = {**_job("discovering"), "connector_id": "someone-else"}
    assert _get(_history("running"), other)["status"] == "processing"


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
def test_terminal_history_status_passes_through(status: str) -> None:
    assert _get(_history(status), None)["status"] == status


def test_every_lifecycle_status_the_route_can_emit_validates() -> None:
    allowed = set(SyncJobStatus.model_fields["status"].annotation.__args__)
    emitted = {manage_sync._HISTORY_TO_JOB_STATUS["running"], "completed", "failed", "cancelled"}
    assert emitted <= allowed
