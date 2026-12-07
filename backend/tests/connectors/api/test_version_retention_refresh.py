"""A connector change that moves the retention in force is audited."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

_API = str(Path(__file__).resolve().parents[3] / "src" / "connectors" / "api")
if _API not in sys.path:
    sys.path.insert(0, _API)

from connectors.api.routes import manage_connectors  # noqa: E402


def _refresh(item: dict, policy: dict):
    published: list[tuple] = []
    repo = MagicMock()
    provisioner = MagicMock()
    with (
        patch.object(manage_connectors, "effective_policy", return_value=policy),
        patch.object(manage_connectors, "_RetentionS3"),
        patch.dict(sys.modules, {"explorer_gateway": MagicMock()}),
        patch.object(manage_connectors, "repository", repo),
        patch.object(manage_connectors, "push_worker_config", provisioner.push_worker_config),
        patch.object(
            manage_connectors, "_publish_event", side_effect=lambda *a: published.append(a)
        ),
    ):
        result = manage_connectors.refresh_effective_version_retention("t1", item, "u-1")
    return result, repo, provisioner, published


def test_a_changed_retention_is_stored_pushed_and_audited():
    old = {"mode": "fixed", "max_versions": 10, "source": "deploy_default"}
    new = {"mode": "fixed", "max_versions": 4, "source": "connector"}
    item = {
        "connector_id": "c-1",
        "tenant_id": "t1",
        "lambda_function_name": "fn",
        "effective_version_retention": old,
    }
    result, repo, provisioner, published = _refresh(item, new)
    assert result == new
    repo.update_connector.assert_called_once()
    # The worker's environment is merged in place (push_worker_config), the live-source
    # line's replacement for main's provisioner.update_worker_runtime_config.
    provisioner.push_worker_config.assert_called_once_with(
        item, None, set_variables={"VERSION_RETENTION": json.dumps(new, default=str)}
    )
    ((event_type, tenant, user, detail),) = published
    assert (event_type, tenant, user) == ("ConnectorVersionRetentionChanged", "t1", "u-1")
    assert (detail["previous"], detail["current"], detail["trigger"]) == (
        old,
        new,
        "connector_change",
    )


def test_an_unchanged_retention_is_not_audited():
    policy = {"mode": "fixed", "max_versions": 4, "source": "connector"}
    item = {"connector_id": "c-1", "tenant_id": "t1", "effective_version_retention": policy}
    _result, repo, _prov, published = _refresh(item, {**policy, "evaluated_at": "later"})
    repo.update_connector.assert_not_called()
    assert published == []
