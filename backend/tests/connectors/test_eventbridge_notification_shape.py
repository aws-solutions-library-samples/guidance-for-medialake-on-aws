"""S3 reports EventBridge delivery as the presence of ``EventBridgeConfiguration``.

``GetBucketNotificationConfiguration`` returns ``"EventBridgeConfiguration": {}``
when EventBridge delivery is on and omits the key when it is off. The response has
no ``EventBridgeEnabled`` field, so code that reads one reports every enabled bucket
as not configured. That is how ``POST /connectors/{id}/test`` answered
``passed: false`` for a connector whose bucket the provisioner had just enabled.
"""

from __future__ import annotations

from pathlib import Path

_CONNECTORS = Path(__file__).resolve().parents[2] / "src" / "connectors"


def test_no_connector_code_reads_a_field_s3_never_returns() -> None:
    offenders = [
        str(path.relative_to(_CONNECTORS))
        for path in _CONNECTORS.rglob("*.py")
        if ".venv" not in path.parts and "EventBridgeEnabled" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_the_connectivity_check_tests_for_the_key_itself() -> None:
    source = (_CONNECTORS / "api" / "routes" / "manage_connectors.py").read_text(encoding="utf-8")
    assert 'result.eventBridgeConfigured = "EventBridgeConfiguration" in notif' in source
