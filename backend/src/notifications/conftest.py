"""Pytest configuration for the notifications domain.

Ensures the ``shared_utilities`` Lambda layer is importable when tests
run from ``backend/src/notifications`` (matching the Lambda runtime
where the layer is unpacked at ``/opt/python/``).
"""

from __future__ import annotations

import importlib.util
import json as _json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock

# Keep metrics/tracing quiet in tests.
os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "notifications-tests")
# ``Config`` reads these at import, and this conftest imports it below, before any
# test module runs. Set them here so a test's own ``os.environ[...] = ...`` is a
# no-op rather than too late. Every moto-backed test creates this table name.
os.environ.setdefault("NOTIFICATIONS_TABLE_NAME", "test-notifications")
os.environ.setdefault("EVENT_BUS_NAME", "test-bus")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

_NOTIFICATIONS_ROOT = Path(__file__).resolve().parent

# The Lambda runtime has the notifications directory at the code root,
# so bare module imports (``from config import Config``, ``from models
# import ...``) resolve against it. Mirror that locally: put the
# notifications directory at the head of sys.path so local ``config.py``
# wins over ``backend/src/config`` (a different domain package).
notifications_str = str(_NOTIFICATIONS_ROOT)
if notifications_str in sys.path:
    sys.path.remove(notifications_str)
sys.path.insert(0, notifications_str)

# Also expose it as a top-level ``notifications`` package so the tests'
# relative imports (``from ..models import ...``) work once pytest has
# imported them as ``notifications.tests.test_*``.
_SRC_ROOT = _NOTIFICATIONS_ROOT.parent
src_str = str(_SRC_ROOT)
if src_str not in sys.path:
    sys.path.append(src_str)

# Make the ``shared_utilities`` layer importable if not already.
if importlib.util.find_spec("shared_utilities") is None:
    _layer = _NOTIFICATIONS_ROOT.parents[2] / "layers" / "shared-utilities" / "python"
    layer_str = str(_layer)
    if layer_str not in sys.path:
        sys.path.insert(0, layer_str)

# Pin the ``config`` name to THIS domain's module before any test module (or a
# module it imports, such as ``delivery`` → ``utils.dynamodb`` → ``config``) can
# resolve it. ``backend/src/config`` is a different domain's package and was being
# found first whenever the first import happened through a ``notifications.``-
# qualified path rather than the bare one. Importing it here, with the
# notifications root already at the head of sys.path, settles the name once.
import config as _notifications_config  # noqa: E402,F401  (side effect: wins the name)

assert hasattr(_notifications_config, "Config"), "config resolved to the wrong package"

# Stub aws_xray_sdk if it is not installed in the test environment.
if importlib.util.find_spec("aws_xray_sdk") is None:
    xray = MagicMock()
    xray_core = MagicMock()
    sys.modules["aws_xray_sdk"] = xray
    sys.modules["aws_xray_sdk.core"] = xray_core


# ---------------------------------------------------------------------------
# Bridge test seam: the bridges deliver IN PROCESS now (no NotificationRequested
# bus hop), so "what did the bridge publish?" became "what did the bridge hand
# to delivery.deliver?". ``capture_deliveries`` records each NotificationRequest
# as a synthetic EventBridge entry on a fake client, so the many existing
# assertions written against ``client.put_events.call_args.kwargs["Entries"]``
# keep working unchanged. One ``put_events`` call per delivered request, as the
# real publisher once did.
# ---------------------------------------------------------------------------


class _RecordingClient:
    """Looks enough like a boto3 EventBridge client for the existing assertions."""

    def __init__(self) -> None:
        self.put_events = MagicMock(
            return_value={"FailedEntryCount": 0, "Entries": [{"EventId": "e"}]}
        )

    def _record(self, request) -> None:
        detail = request.model_dump(mode="json", exclude_none=True)
        self.put_events(
            Entries=[
                {
                    "Source": "media-lake.notifications",
                    "DetailType": "NotificationRequested",
                    "Detail": _json.dumps(detail, default=str),
                    "EventBusName": "test-bus",
                }
            ]
        )


@contextmanager
def capture_deliveries(*, fail_on_call: int | None = None, fail_with: Exception | None = None):
    """Patch ``delivery.deliver`` to record requests instead of hitting DynamoDB.

    ``fail_on_call``: make the N-th delivery (1-based) raise ``fail_with`` (default
    ``RuntimeError``) — the seam the failure-contract tests use to simulate a
    transient persistence error for one recipient.
    """
    import delivery

    client = _RecordingClient()
    calls = {"n": 0}

    def fake_deliver(request, *, metrics=None):  # noqa: ARG001 — mirrors delivery.deliver's signature
        calls["n"] += 1
        if fail_on_call is not None and calls["n"] == fail_on_call:
            raise fail_with or RuntimeError("simulated transient delivery failure")
        client._record(request)
        return delivery.DeliveryOutcome.DELIVERED

    original = delivery.deliver
    delivery.deliver = fake_deliver
    try:
        yield client
    finally:
        delivery.deliver = original
