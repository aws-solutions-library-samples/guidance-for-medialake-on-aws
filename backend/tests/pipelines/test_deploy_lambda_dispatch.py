"""Unit tests for the Deploy Lambda action dispatcher.

Covers task 9.1 — the ``handler`` function that routes on
``event["action"]`` to :func:`deploy_pipeline`, :func:`undeploy_pipeline`,
or :func:`test_pipeline`. Unknown or missing actions raise
:class:`DeployError` with code ``PIPE_DISPATCH``.

Covers:
    * Dispatch on ``action``.
    * Unknown action surfaces ``PIPE_DISPATCH``.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from pipelines.workers.deploy_pipeline.handler import (
    DeployError,
    handler,
)


class TestDispatch:
    """Route to the right lifecycle function and surface unknown actions."""

    def test_deploy_action_routes_to_deploy_pipeline(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """``action=deploy`` invokes :func:`deploy_pipeline`."""
        spy = MagicMock(return_value={"status": "deployed"})
        monkeypatch.setitem(
            __import__("pipelines.workers.deploy_pipeline.handler", fromlist=["*"]).__dict__[
                "_ACTION_DISPATCH"
            ],
            "deploy",
            spy,
        )

        event = {
            "action": "deploy",
            "pipeline_id": "p1",
            "tenant_id": "t1",
            "version_token": "v-1",
        }
        result = handler(event, MagicMock())

        assert result == {"status": "deployed"}
        spy.assert_called_once_with(event)

    def test_undeploy_action_routes_to_undeploy_pipeline(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``action=undeploy`` invokes :func:`undeploy_pipeline`."""
        spy = MagicMock(return_value={"status": "deleted"})
        monkeypatch.setitem(
            __import__("pipelines.workers.deploy_pipeline.handler", fromlist=["*"]).__dict__[
                "_ACTION_DISPATCH"
            ],
            "undeploy",
            spy,
        )

        event = {
            "action": "undeploy",
            "pipeline_id": "p1",
            "tenant_id": "t1",
            "version_token": "v-1",
            "final_status": "deleted",
        }
        result = handler(event, MagicMock())

        assert result == {"status": "deleted"}
        spy.assert_called_once_with(event)

    def test_test_action_routes_to_test_pipeline(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """``action=test`` invokes :func:`test_pipeline`."""
        spy = MagicMock(return_value={"status": "started", "execution_arn": "arn:x"})
        monkeypatch.setitem(
            __import__("pipelines.workers.deploy_pipeline.handler", fromlist=["*"]).__dict__[
                "_ACTION_DISPATCH"
            ],
            "test",
            spy,
        )

        event = {
            "action": "test",
            "pipeline_id": "p1",
            "tenant_id": "t1",
            "test_payload": {"foo": "bar"},
        }
        result = handler(event, MagicMock())

        assert result["status"] == "started"
        spy.assert_called_once_with(event)

    def test_unknown_action_raises_pipe_dispatch(self) -> None:
        """Unknown ``action`` surfaces ``DeployError(code=PIPE_DISPATCH)``."""
        with pytest.raises(DeployError) as exc_info:
            handler(
                {"action": "wat", "pipeline_id": "p1", "tenant_id": "t1"},
                MagicMock(),
            )

        assert exc_info.value.code == "PIPE_DISPATCH"
        assert exc_info.value.stage == "dispatch"
        assert "wat" in exc_info.value.message

    def test_missing_action_raises_pipe_dispatch(self) -> None:
        """A payload with no ``action`` key dispatches to ``PIPE_DISPATCH``."""
        with pytest.raises(DeployError) as exc_info:
            handler({"pipeline_id": "p1", "tenant_id": "t1"}, MagicMock())

        assert exc_info.value.code == "PIPE_DISPATCH"


class TestTriggerMetricsNamespace:
    """The per-pipeline trigger Lambda's metrics namespace is deployment-scoped.

    Two Media Lake deployments can share one AWS account (e.g. ``<prefix>-dev``
    and ``acme-dev``). A bare shared namespace such as ``MediaLake`` merges
    both deployments' pipeline metrics under identical dimensions, so
    per-deployment dashboards and alarms silently read each other's data.
    """

    def test_namespace_carries_deployment_stem(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Default namespace is ``{prefix}-{environment}/Pipelines``."""
        mod = __import__("pipelines.workers.deploy_pipeline.handler", fromlist=["*"])
        monkeypatch.delenv("POWERTOOLS_METRICS_NAMESPACE", raising=False)
        monkeypatch.setattr(mod, "RESOURCE_PREFIX", "acme")
        monkeypatch.setattr(mod, "ENVIRONMENT", "dev")

        assert mod._trigger_metrics_namespace() == "acme-dev/Pipelines"

    def test_unscoped_override_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A shared override (no deployment stem) must not be honoured."""
        mod = __import__("pipelines.workers.deploy_pipeline.handler", fromlist=["*"])
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "MediaLake")
        monkeypatch.setattr(mod, "RESOURCE_PREFIX", "ml2")
        monkeypatch.setattr(mod, "ENVIRONMENT", "dev")

        assert mod._trigger_metrics_namespace() == "ml2-dev/Pipelines"

    def test_scoped_override_is_honoured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An override that already carries the stem passes through."""
        mod = __import__("pipelines.workers.deploy_pipeline.handler", fromlist=["*"])
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "ml2-dev/Custom")
        monkeypatch.setattr(mod, "RESOURCE_PREFIX", "ml2")
        monkeypatch.setattr(mod, "ENVIRONMENT", "dev")

        assert mod._trigger_metrics_namespace() == "ml2-dev/Custom"
