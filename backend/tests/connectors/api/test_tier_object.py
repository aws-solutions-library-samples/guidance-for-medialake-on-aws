"""POST /connectors/{id}/tier-object — the Worker commands storage tiering needs."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

for _path in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import connectors.api.models as _models  # noqa: E402
import connectors.domain as _c_domain  # noqa: E402
import connectors.domain.tiering as _c_tiering  # noqa: E402

sys.modules.setdefault("models", _models)
_saved_domain = sys.modules.get("domain")
_saved_tiering = sys.modules.get("domain.tiering")
sys.modules["domain"] = _c_domain
sys.modules["domain.tiering"] = _c_tiering
_c_domain.tiering = _c_tiering

_mock_app = MagicMock()
# Identity decorators for every verb: other route modules reloaded after this one
# (test_manage_explorer reloads storage_roots) must keep their functions callable.
for _verb in ("get", "post", "put", "patch", "delete"):
    setattr(_mock_app, _verb, lambda _path: lambda function: function)
_mock_handler = MagicMock()
_mock_handler.app = _mock_app
_mock_handler.logger = MagicMock()
_mock_handler.metrics = MagicMock()
_mock_handler.repository = MagicMock()
_mock_handler.tracer = MagicMock()
_mock_handler.tracer.capture_method = lambda function: function
sys.modules["handler"] = _mock_handler

import connectors.api.routes.tier_object as tier_object  # noqa: E402

for _name, _module in (("domain", _saved_domain), ("domain.tiering", _saved_tiering)):
    if _module is None:
        sys.modules.pop(_name, None)
    else:
        sys.modules[_name] = _module

from shared_utilities.exceptions import MediaLakeError, NotFoundError  # noqa: E402

CONNECTOR = {
    "connector_id": "conn-1",
    "tenant_id": "t1",
    "config": {
        "bucketName": "customer-live-channel",
        "prefix": "masters",
        "uploadPermission": "read_write",
    },
    "sqs_queue_url": "https://sqs/q",
    "tiering": {"enabled": True},
}
BODY = {
    "command": "set_tier",
    "key": "masters/clip.mxf",
    "objectVersionId": "ov-1",
    "storageClass": "DEEP_ARCHIVE",
    "assetId": "a-1",
    "representationId": "rep-1",
    "requestId": "tp-1",
}


@pytest.fixture(autouse=True)
def _wire(monkeypatch):
    sqs = MagicMock()
    repo = MagicMock()
    repo.get_connector.return_value = dict(CONNECTOR)
    monkeypatch.setattr(tier_object, "repository", repo)
    monkeypatch.setattr(tier_object, "_get_sqs_client", lambda: sqs)
    monkeypatch.setattr(
        tier_object,
        "get_current_context",
        lambda: SimpleNamespace(tenant_id="t1", user_id="asset-service"),
    )
    monkeypatch.setattr(
        tier_object, "json_response", lambda data, status_code=200: (status_code, data)
    )
    yield SimpleNamespace(sqs=sqs, repo=repo)


def _post(body, wire):
    tier_object.app.current_event = SimpleNamespace(json_body=body)
    return tier_object.tier_object("conn-1")


def _sent(wire) -> dict:
    return json.loads(wire.sqs.send_message.call_args.kwargs["MessageBody"])


def test_set_tier_is_queued_with_the_command_shape(_wire):
    status, data = _post(BODY, _wire)
    assert status == 202 and data["status"] == "queued"
    message = _sent(_wire)
    stamped = _wire.sqs.send_message.call_args.kwargs["MessageAttributes"]["tenant_id"]
    assert stamped["StringValue"] == message["tenantId"]
    assert message["_command"] == "set_tier"
    assert message["bucket"] == "customer-live-channel"
    assert message["storageClass"] == "DEEP_ARCHIVE"
    assert message["requestId"] == "tp-1" and message["tenantId"] == "t1"
    assert "retrievalTier" not in message


def test_restore_archived_is_allowed_on_a_read_only_connector(_wire):
    _wire.repo.get_connector.return_value = {
        **CONNECTOR,
        "config": {**CONNECTOR["config"], "uploadPermission": "read_only"},
        "tiering": {},
    }
    body = {**BODY, "command": "restore_archived", "retrievalTier": "Bulk", "days": 3}
    body.pop("storageClass")
    status, _ = _post(body, _wire)
    assert status == 202
    message = _sent(_wire)
    assert message["retrievalTier"] == "Bulk" and message["days"] == 3


@pytest.mark.parametrize("command", ["set_tier", "copy_class"])
def test_writing_commands_need_read_write(_wire, command):
    _wire.repo.get_connector.return_value = {
        **CONNECTOR,
        "config": {**CONNECTOR["config"], "uploadPermission": "read_only"},
    }
    with pytest.raises(MediaLakeError) as info:
        _post({**BODY, "command": command}, _wire)
    assert (info.value.status_code, info.value.error_code) == (422, "CONNECTOR_READ_ONLY")


def test_set_tier_needs_the_opt_in_but_copy_class_does_not(_wire):
    _wire.repo.get_connector.return_value = {**CONNECTOR, "tiering": {"enabled": False}}
    with pytest.raises(MediaLakeError) as info:
        _post(BODY, _wire)
    assert info.value.error_code == "TIERING_NOT_ENABLED"
    status, _ = _post({**BODY, "command": "copy_class", "storageClass": "STANDARD"}, _wire)
    assert status == 202


def test_a_key_outside_the_prefix_is_refused(_wire):
    with pytest.raises(MediaLakeError) as info:
        _post({**BODY, "key": "elsewhere/clip.mxf"}, _wire)
    assert info.value.error_code == "LOCATION_OUTSIDE_ROOT"


def test_unknown_connector_and_unknown_command(_wire):
    _wire.repo.get_connector.return_value = None
    with pytest.raises(NotFoundError):
        _post(BODY, _wire)
    _wire.repo.get_connector.return_value = dict(CONNECTOR)
    from aws_lambda_powertools.event_handler.exceptions import BadRequestError

    with pytest.raises(BadRequestError):
        _post({**BODY, "command": "delete_everything"}, _wire)
    with pytest.raises(BadRequestError):
        _post({k: v for k, v in BODY.items() if k != "storageClass"}, _wire)
