"""Unit tests for the connector enable / disable route helper.

We test ``_toggle_connector`` directly (the @app.post wrappers are thin
pass-throughs) by patching module-level bindings in manage_toggle:

  - ``manage_toggle.get_current_context``
  - ``manage_toggle.repository``
  - ``manage_toggle.set_connector_event_source_enabled``
  - ``manage_toggle.json_response`` / ``manage_toggle.error_response``
  - ``manage_toggle._publish_event``
  - ``manage_toggle._to_detail``
  - ``manage_toggle.NotFoundError``

The route module is imported once at module level (with all bare-name deps
shimmed), then each test patches only the symbols it needs.

Coverage:
  - disable → 200, status "inactive", status_message persisted, enabled=False
  - enable  → 200, status "active",  no status_message,          enabled=True
  - PENDING → 409 CONNECTOR_TRIGGER_PENDING, update NOT called
  - missing connector → NotFoundError raised, toggle NOT called
  - NO_OP   → still 200, still persists status
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# sys.path bootstrap — activate the connectors Lambda layout
# ---------------------------------------------------------------------------

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

for _p in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ---------------------------------------------------------------------------
# Minimal sys.modules shims required before any connectors import
# ---------------------------------------------------------------------------

# shared_utilities — must look like a package so that sub-imports (models, etc.)
# can attach.  The MagicMock already supports attribute access, but we also need
# shared_utilities.models and shared_utilities.exceptions as sub-entries.
_su_stub = MagicMock()
_su_exc_stub = MagicMock()


class _FakeNotFoundError(Exception):
    status_code = 404

    def __init__(self, msg: str = "not found") -> None:
        super().__init__(msg)
        self.message = msg


_su_exc_stub.NotFoundError = _FakeNotFoundError
_su_stub.exceptions = _su_exc_stub

sys.modules.setdefault("shared_utilities", _su_stub)
sys.modules.setdefault("shared_utilities.exceptions", _su_exc_stub)
sys.modules.setdefault("shared_utilities.models", MagicMock())
sys.modules.setdefault("shared_utilities.dynamo_utils", MagicMock())
sys.modules.setdefault("shared_utilities.runtime_registry", MagicMock())
sys.modules.setdefault("events", MagicMock())
sys.modules.setdefault("provisioner", MagicMock())

# bare-name aliases (domain / models) — needed by connectors.api.models
import connectors.api.models as _c_models  # noqa: E402
import connectors.domain as _c_domain  # noqa: E402
import connectors.domain.keys as _c_keys  # noqa: E402

sys.modules.setdefault("models", _c_models)
sys.modules.setdefault("domain", _c_domain)
sys.modules.setdefault("domain.keys", _c_keys)
_c_domain.keys = _c_keys

# handler — the module manage_toggle does ``from handler import ...``
_mock_app = MagicMock()
_mock_app.post = lambda path: lambda fn: fn  # no-op so decorators don't fail

_mock_handler_mod = MagicMock()
_mock_handler_mod.app = _mock_app
_mock_handler_mod.logger = MagicMock()
_mock_handler_mod.tracer = MagicMock()
_mock_handler_mod.tracer.capture_method = lambda f: f
_mock_handler_mod.metrics = MagicMock()
_mock_handler_mod.idempotency = None
_mock_handler_mod.lambda_client = MagicMock()
_mock_handler_mod.provisioner = MagicMock()
_mock_handler_mod.repository = MagicMock()
_mock_handler_mod._publish_event = MagicMock()
_mock_handler_mod._to_detail = lambda item: {k: v for k, v in item.items() if k not in ("PK", "SK")}
_mock_handler_mod.CONNECTOR_PRESERVE_KEYS = frozenset({"config"})

sys.modules["handler"] = _mock_handler_mod

# ---------------------------------------------------------------------------
# Now import the module under test
# ---------------------------------------------------------------------------

# Import via the BARE module path that manage_toggle uses at runtime
# (`from infra.connector_event_source import ...`). Importing the same file
# under the qualified `connectors.infra...` name would create a SECOND module
# object with a distinct ConnectorToggleStatus enum, breaking the `is`
# comparisons inside manage_toggle.
from infra.connector_event_source import (  # noqa: E402
    ConnectorToggleResult,
    ConnectorToggleStatus,
)

import connectors.api.routes.manage_toggle as manage_toggle  # noqa: E402

# ---------------------------------------------------------------------------
# Test data
# ---------------------------------------------------------------------------

CONNECTOR_ID = "conn-abc123"
ESM_UUID = "aaaabbbb-cccc-dddd-eeee-ffffffffffff"

_BASE_ITEM: dict[str, Any] = {
    "connector_id": CONNECTOR_ID,
    "tenant_id": "tenant-test",
    "name": "Test Connector",
    "status": "active",
    "bucket_name": "my-bucket",
    "bucket_region": "us-east-1",
    "event_source_mapping_uuid": ESM_UUID,
    "created_at": "2026-01-01T00:00:00Z",
    "created_by": "user-test",
}

_UPDATED_INACTIVE: dict[str, Any] = {
    **_BASE_ITEM,
    "status": "inactive",
    "status_message": "Connector paused by user",
}
_UPDATED_ACTIVE: dict[str, Any] = {**_BASE_ITEM, "status": "active"}


class _FakeCtx:
    tenant_id = "tenant-test"
    user_id = "user-test"
    request_id = "req-test"


_FAKE_CTX = _FakeCtx()


# ---------------------------------------------------------------------------
# Helper — run _toggle_connector with everything patched
# ---------------------------------------------------------------------------


# Sentinel so callers can still pass ``connector_item=None`` ("not found")
# while the default remains a fresh copy of the base item per call.
_DEFAULT_ITEM: Any = object()


def _run(
    *,
    enabled: bool,
    connector_item: dict | None | Any = _DEFAULT_ITEM,
    updated_item: dict | None = None,
    toggle_result: ConnectorToggleResult | None = None,
) -> tuple[Any, MagicMock, MagicMock]:
    """
    Run manage_toggle._toggle_connector with injected mocks.

    Returns (raw_result, mock_repo, mock_toggle_fn).
    ``raw_result`` is whatever _toggle_connector returns (a dict from
    json_response / error_response, or raises).
    """
    if connector_item is _DEFAULT_ITEM:
        connector_item = dict(_BASE_ITEM)
    if updated_item is None:
        updated_item = dict(_UPDATED_INACTIVE) if not enabled else dict(_UPDATED_ACTIVE)
    if toggle_result is None:
        toggle_result = ConnectorToggleResult(ConnectorToggleStatus.UPDATED, ESM_UUID)

    mock_repo = MagicMock()
    mock_repo.get_connector.return_value = connector_item
    mock_repo.update_connector.return_value = updated_item
    mock_repo.apply_change.return_value = updated_item
    recorded: list = []

    def _recording(detail_type, performed_by, **_kw):
        recorded.append(detail_type)
        return (lambda after: []), []

    def _fake_json_response(data: dict, status_code: int = 200, **_kw) -> dict:
        return {"statusCode": status_code, "body": json.dumps(data)}

    def _fake_error_response(status_code: int, code: str, message: str, **_kw) -> dict:
        return {"statusCode": status_code, "body": json.dumps({"code": code, "message": message})}

    with (
        patch.object(manage_toggle, "get_current_context", return_value=_FAKE_CTX),
        patch.object(manage_toggle, "repository", mock_repo),
        patch.object(
            manage_toggle, "set_connector_event_source_enabled", return_value=toggle_result
        ) as mock_toggle,
        patch.object(manage_toggle, "json_response", side_effect=_fake_json_response),
        patch.object(manage_toggle, "error_response", side_effect=_fake_error_response),
        patch.object(manage_toggle, "recording", side_effect=_recording),
        patch.object(manage_toggle.connector_outbox, "publish"),
        patch.object(manage_toggle, "_to_detail", side_effect=dict),
        patch.object(manage_toggle, "NotFoundError", _FakeNotFoundError),
    ):
        raw = manage_toggle._toggle_connector(CONNECTOR_ID, enabled=enabled)

    mock_repo.recorded = recorded
    return raw, mock_repo, mock_toggle


# ---------------------------------------------------------------------------
# Disable tests
# ---------------------------------------------------------------------------


class TestDisableConnector:
    def test_disable_returns_200_inactive_status(self):
        raw, _, _ = _run(enabled=False)
        assert raw["statusCode"] == 200
        body = json.loads(raw["body"])
        assert body["status"] == "inactive"

    def test_disable_returns_trigger_esm_metadata(self):
        raw, _, _ = _run(enabled=False)
        body = json.loads(raw["body"])
        assert body["trigger"]["esmStatus"] == "updated"
        assert body["trigger"]["esmUuid"] == ESM_UUID

    def test_disable_persists_inactive_with_status_message(self):
        _, mock_repo, _ = _run(enabled=False)
        # One write with its event recorded (outbox), conditioned on the read record.
        mock_repo.apply_change.assert_called_once()
        args, kwargs = mock_repo.apply_change.call_args
        assert args == (
            "tenant-test",
            CONNECTOR_ID,
            {"status": "inactive", "status_message": "Connector paused by user"},
            "user-test",
        )
        assert kwargs["current"]["connector_id"] == CONNECTOR_ID
        assert mock_repo.recorded == ["ConnectorDisabled"]

    def test_disable_calls_toggle_with_enabled_false(self):
        _, _, mock_toggle = _run(enabled=False)
        mock_toggle.assert_called_once_with(dict(_BASE_ITEM), enabled=False)


# ---------------------------------------------------------------------------
# Enable tests
# ---------------------------------------------------------------------------


class TestEnableConnector:
    def test_enable_returns_200_active_status(self):
        raw, _, _ = _run(enabled=True)
        assert raw["statusCode"] == 200
        body = json.loads(raw["body"])
        assert body["status"] == "active"

    def test_enable_persists_active_with_no_status_message(self):
        _, mock_repo, _ = _run(enabled=True)
        # One write with its event recorded (outbox), conditioned on the read record.
        mock_repo.apply_change.assert_called_once()
        args, kwargs = mock_repo.apply_change.call_args
        assert args == (
            "tenant-test",
            CONNECTOR_ID,
            {"status": "active", "status_message": ""},
            "user-test",
        )
        assert kwargs["current"]["connector_id"] == CONNECTOR_ID
        assert mock_repo.recorded == ["ConnectorEnabled"]

    def test_enable_calls_toggle_with_enabled_true(self):
        _, _, mock_toggle = _run(enabled=True)
        mock_toggle.assert_called_once_with(dict(_BASE_ITEM), enabled=True)


# ---------------------------------------------------------------------------
# PENDING tests
# ---------------------------------------------------------------------------


class TestPendingESM:
    def test_pending_returns_409(self):
        raw, _, _ = _run(
            enabled=False,
            toggle_result=ConnectorToggleResult(ConnectorToggleStatus.PENDING, ESM_UUID),
        )
        assert raw["statusCode"] == 409
        body = json.loads(raw["body"])
        assert body["code"] == "CONNECTOR_TRIGGER_PENDING"

    def test_pending_does_not_call_update_connector(self):
        _, mock_repo, _ = _run(
            enabled=False,
            toggle_result=ConnectorToggleResult(ConnectorToggleStatus.PENDING, ESM_UUID),
        )
        mock_repo.apply_change.assert_not_called()


# ---------------------------------------------------------------------------
# Missing connector tests
# ---------------------------------------------------------------------------


class TestMissingConnector:
    def test_missing_connector_raises_not_found_error(self):
        with pytest.raises(_FakeNotFoundError):
            _run(enabled=True, connector_item=None)

    def test_missing_connector_does_not_call_toggle(self):
        with pytest.raises(_FakeNotFoundError):
            _, _, mock_toggle = _run(enabled=True, connector_item=None)
        # The run helper captures mock_toggle inside the with-block; we verify
        # the toggle was never called by checking the exception path didn't call it.
        # Since _run raises before returning, we build a separate inline assertion:
        mock_repo = MagicMock()
        mock_repo.get_connector.return_value = None

        with (
            patch.object(manage_toggle, "get_current_context", return_value=_FAKE_CTX),
            patch.object(manage_toggle, "repository", mock_repo),
            patch.object(manage_toggle, "set_connector_event_source_enabled") as mock_toggle,
            patch.object(manage_toggle, "NotFoundError", _FakeNotFoundError),
            pytest.raises(_FakeNotFoundError),
        ):
            manage_toggle._toggle_connector(CONNECTOR_ID, enabled=True)

        mock_toggle.assert_not_called()


# ---------------------------------------------------------------------------
# NO_OP tests
# ---------------------------------------------------------------------------


class TestNoOpESM:
    def test_noop_returns_200(self):
        raw, _, _ = _run(
            enabled=False,
            toggle_result=ConnectorToggleResult(ConnectorToggleStatus.NO_OP, ESM_UUID),
        )
        assert raw["statusCode"] == 200
        body = json.loads(raw["body"])
        assert body["trigger"]["esmStatus"] == "no_op"

    def test_noop_still_persists_intent(self):
        _, mock_repo, _ = _run(
            enabled=False,
            toggle_result=ConnectorToggleResult(ConnectorToggleStatus.NO_OP, ESM_UUID),
        )
        mock_repo.apply_change.assert_called_once()


# ---------------------------------------------------------------------------
# Poll connectors: no event source; the tick schedule is what pauses them
# ---------------------------------------------------------------------------

_POLL_ITEM: dict[str, Any] = {
    "connector_id": CONNECTOR_ID,
    "tenant_id": "tenant-test",
    "name": "Studio store",
    "status": "active",
    "tick_schedule_name": "ml-dev-connector-conn-abc-tick",
}


class TestPollConnector:
    def _run_poll(self, *, enabled: bool, fails: bool = False):
        provisioner = MagicMock()
        if fails:
            provisioner.set_tick_schedule_enabled.side_effect = RuntimeError("scheduler down")
        with patch.object(manage_toggle, "provisioner", provisioner):
            raw, repo, _ = _run(
                enabled=enabled,
                connector_item=dict(_POLL_ITEM),
                updated_item={**_POLL_ITEM, "status": "active" if enabled else "inactive"},
                toggle_result=ConnectorToggleResult(ConnectorToggleStatus.NOT_FOUND),
            )
        return raw, repo, provisioner

    def test_disabling_disables_the_tick(self):
        raw, repo, provisioner = self._run_poll(enabled=False)
        assert raw["statusCode"] == 200
        provisioner.set_tick_schedule_enabled.assert_called_once_with(
            "ml-dev-connector-conn-abc-tick", enabled=False
        )
        repo.apply_change.assert_called_once()

    def test_enabling_enables_the_tick(self):
        _, _, provisioner = self._run_poll(enabled=True)
        provisioner.set_tick_schedule_enabled.assert_called_once_with(
            "ml-dev-connector-conn-abc-tick", enabled=True
        )

    def test_a_schedule_that_cannot_change_records_nothing(self):
        raw, repo, _ = self._run_poll(enabled=False, fails=True)
        assert raw["statusCode"] == 502
        assert json.loads(raw["body"])["code"] == "CONNECTOR_TRIGGER_FAILED"
        repo.apply_change.assert_not_called()

    def test_an_s3_connector_never_touches_a_schedule(self):
        provisioner = MagicMock()
        with patch.object(manage_toggle, "provisioner", provisioner):
            _run(enabled=False)
        provisioner.set_tick_schedule_enabled.assert_not_called()


_WEBHOOK_ITEM: dict[str, Any] = {
    **{k: v for k, v in _BASE_ITEM.items() if k != "event_source_mapping_uuid"},
    "tick_schedule_name": "ml-dev-connector-conn-abc-tick",
    "webhook": {"state": "active"},
    "webhook_endpoint_id": "whk_test",
}


class TestWebhookConnector:
    """A committed store webhook is paused as ``PATCH status`` pauses it.

    Found live: ``POST /disable`` on a webhook-mode TAMS connector recorded ``inactive``
    while the hooks queue kept feeding the worker, so ingest never stopped.
    """

    def _run_webhook(self, *, enabled: bool, item: dict | None = None, refusal=None):
        item = dict(item or _WEBHOOK_ITEM)
        written = {**item, "status": "active" if enabled else "inactive"}
        fake = MagicMock()
        fake._pause_or_resume_webhook.return_value = (
            (None, refusal) if refusal is not None else (written, None)
        )
        fake._transition_refused.return_value = {"statusCode": 409, "body": "{}"}
        # A ``notify`` type that is not a landing type with a ``setup``: it has the
        # store-webhook lifecycle.
        store_webhook_type = SimpleNamespace(
            landing_bucket=None, setup=None, supports=lambda name: name == "notify"
        )
        with (
            patch.dict(sys.modules, {"routes.manage_connectors": fake}),
            patch.object(manage_toggle, "declaration_for", lambda _item: store_webhook_type),
        ):
            raw, repo, toggle = _run(enabled=enabled, connector_item=item, updated_item=written)
        return raw, repo, toggle, fake

    def test_disabling_pauses_the_webhook_and_not_the_esm(self):
        raw, repo, toggle, fake = self._run_webhook(enabled=False)
        assert raw["statusCode"] == 200
        kwargs = fake._pause_or_resume_webhook.call_args.kwargs
        assert kwargs["updates"]["status"] == "inactive"
        assert kwargs["updates"]["status_message"] == "Connector paused by user"
        toggle.assert_not_called()
        repo.apply_change.assert_not_called()
        assert repo.recorded == [manage_toggle.lifecycle_events.DISABLED]
        assert json.loads(raw["body"])["trigger"]["webhook"] == "paused"

    def test_enabling_resumes_the_webhook(self):
        raw, _, _, fake = self._run_webhook(enabled=True)
        assert raw["statusCode"] == 200
        assert fake._pause_or_resume_webhook.call_args.kwargs["updates"]["status"] == "active"

    def test_a_refused_step_records_nothing(self):
        refusal = {"statusCode": 502, "body": json.dumps({"code": "CONNECTOR_TRIGGER_FAILED"})}
        raw, repo, _, _ = self._run_webhook(enabled=False, refusal=refusal)
        assert raw is refusal
        repo.update_connector.assert_not_called()
        assert repo.recorded == []

    def test_a_transition_in_progress_answers_409(self):
        now = manage_toggle.datetime.now(manage_toggle.UTC).isoformat()
        item = {**_WEBHOOK_ITEM, "webhook": {"state": "activating", "requested_at": now}}
        raw, _, _, fake = self._run_webhook(enabled=False, item=item)
        assert raw["statusCode"] == 409
        fake._pause_or_resume_webhook.assert_not_called()


_AWAITING_ITEM: dict[str, Any] = {**_BASE_ITEM, "status": "awaiting_setup"}


class TestAwaitingSetup:
    """``awaiting_setup`` refuses pause and resume; only a passing setup check resumes it."""

    @pytest.mark.parametrize("enabled", [True, False])
    def test_it_refuses_enable_and_disable_with_a_stable_code(self, enabled):
        raw, repo, toggle = _run(enabled=enabled, connector_item=dict(_AWAITING_ITEM))

        assert raw.status_code == 409
        assert json.loads(raw.body)["error"]["code"] == "CONNECTOR_AWAITING_SETUP"
        toggle.assert_not_called()
        repo.apply_change.assert_not_called()
        repo.update_connector.assert_not_called()

    @pytest.mark.parametrize("status", ["active", "inactive", "error"])
    def test_every_other_status_is_still_toggled(self, status):
        raw, _repo, toggle = _run(enabled=True, connector_item={**_BASE_ITEM, "status": status})

        assert raw["statusCode"] == 200
        toggle.assert_called_once()

    def test_the_setup_check_resumes_it_through_toggle_record(self):
        """``toggle_record`` is the resume path: it does not refuse ``awaiting_setup``."""
        mock_repo = MagicMock()
        mock_repo.apply_change.return_value = dict(_UPDATED_ACTIVE)
        recorded: list = []

        def _recording(detail_type, performed_by, **_kw):
            recorded.append(detail_type)
            return (lambda after: []), []

        with (
            patch.object(manage_toggle, "repository", mock_repo),
            patch.object(
                manage_toggle,
                "set_connector_event_source_enabled",
                return_value=ConnectorToggleResult(ConnectorToggleStatus.UPDATED, ESM_UUID),
            ) as esm,
            patch.object(manage_toggle, "recording", side_effect=_recording),
            patch.object(manage_toggle.connector_outbox, "publish"),
            patch.object(manage_toggle, "_to_detail", side_effect=dict),
            patch.object(
                manage_toggle,
                "json_response",
                side_effect=lambda data, status_code=200, **_kw: {
                    "statusCode": status_code,
                    "body": json.dumps(data),
                },
            ),
        ):
            raw = manage_toggle.toggle_record(
                dict(_AWAITING_ITEM), tenant_id="tenant-test", user_id="user-test", enabled=True
            )

        assert raw["statusCode"] == 200
        esm.assert_called_once()
        assert mock_repo.apply_change.call_args.args[2]["status"] == "active"
        assert recorded == ["ConnectorEnabled"]
