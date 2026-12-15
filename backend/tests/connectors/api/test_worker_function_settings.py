"""A changed concurrency setting on a live connector moves its worker function's cap."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

_API = str(Path(__file__).resolve().parents[3] / "src" / "connectors" / "api")
if _API not in sys.path:
    sys.path.insert(0, _API)

from domain.declaration import ConnectorDeclaration, WorkerFunction  # noqa: E402

from connectors.api.routes import manage_connectors  # noqa: E402

COPY = WorkerFunction(name="copy", handler="a.b", concurrency_setting="maxCopyRuns")
CONNECTOR = {"connector_id": "c-1", "tick_schedule_name": "ml-dev-connector-c-1-tick"}


def _apply(before: dict, after: dict):
    declaration = ConnectorDeclaration(functions=(COPY,), declared=True, capabilities=("poll",))
    with (
        patch.object(manage_connectors, "declaration_for", return_value=declaration),
        patch.object(manage_connectors, "set_worker_function_concurrency") as setter,
        patch.object(manage_connectors, "refresh_connector_role_policy"),
        patch.object(manage_connectors, "provisioner"),
        patch.object(manage_connectors, "set_worker_max_concurrency"),
    ):
        manage_connectors._apply_platform_settings(
            tenant_id="t-1", user_id="u-1", connector=CONNECTOR, before=before, after=after
        )
    return setter


def test_a_changed_cap_is_applied():
    setter = _apply({"maxCopyRuns": 8}, {"maxCopyRuns": 4})
    setter.assert_called_once_with(CONNECTOR, COPY, {"maxCopyRuns": 4})


def test_an_unchanged_cap_is_left_alone():
    _apply({"maxCopyRuns": 8}, {"maxCopyRuns": 8}).assert_not_called()
