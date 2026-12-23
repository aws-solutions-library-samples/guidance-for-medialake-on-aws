"""The template declares what the worker does, and the worker reads what it declares."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml
from config import ConfigError, settings_from

VERSION_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = yaml.safe_load((VERSION_ROOT / "template.yaml").read_text())


RELEASE = yaml.safe_load((VERSION_ROOT / "release.yaml").read_text())


def test_the_declaration():
    assert TEMPLATE["name"] == "tams-connector"
    assert TEMPLATE["version"] == VERSION_ROOT.name
    # 1.0.0 publishes TAMS events and leaves the derived assets' own store Sources to the
    # Default TAMS Pipeline, so it no longer declares create_derived_asset_sources.
    assert TEMPLATE["capabilities"] == [
        "poll",
        "sources",
        "read_range",
        "notify",
        "publish_events",
        "source_preview",
    ]
    # The switch and the write integration stay editable; the store does not.
    assert TEMPLATE["immutable_parameters"] == ["integrationId"]
    assert "emits" not in TEMPLATE and "recommends" not in TEMPLATE
    params = {p["name"]: p for p in TEMPLATE["parameters"]}
    assert set(params) == {
        "integrationId",
        "completeAfterSeconds",
        "ingestMode",
        "reconcileIntervalMinutes",
        "pollIntervalMinutes",
        "createDerivedAssetSources",
        "writeIntegrationId",
        "renditionRefreshMinutes",
        "storeClock",
        "clockOffsetSeconds",
    }
    poll = params["pollIntervalMinutes"]
    assert (poll["integer"], poll["min"], poll["max"], poll["default"]) == (True, 1, 1440, 1)
    assert params["integrationId"]["type"] == "integration_reference"
    assert params["integrationId"]["provider"] == "tams"
    complete = params["completeAfterSeconds"]
    assert (complete["integer"], complete["min"], complete["max"], complete["default"]) == (
        True,
        60,
        604800,
        3600,
    )
    assert TEMPLATE["lambda"]["runtime"] == "python3.13"
    assert TEMPLATE["lambda"]["architecture"] == "arm64"
    # Conditional state writes and the TAMS events; no CUTSTORE# row to delete.
    assert "dynamodb:UpdateItem" in TEMPLATE["permissions"]
    assert "dynamodb:DeleteItem" not in TEMPLATE["permissions"]
    assert "events:PutEvents" in TEMPLATE["permissions"]
    assert {"DEPLOYMENT_NAME", "EVENT_BUS_NAME"} <= set(TEMPLATE["environment"]["required"])


def test_webhook_mode_is_declared_off_by_default():
    params = {p["name"]: p for p in TEMPLATE["parameters"]}
    mode = params["ingestMode"]
    assert (mode["type"], mode["default"]) == ("select", "poll")
    assert [o["value"] for o in mode["options"]] == ["poll", "webhook"]
    reconcile = params["reconcileIntervalMinutes"]
    assert (reconcile["integer"], reconcile["min"], reconcile["max"], reconcile["default"]) == (
        True,
        1,
        60,
        5,
    )
    assert reconcile["visible_when"] == {"field": "ingestMode", "equals": "webhook"}
    assert params["pollIntervalMinutes"]["visible_when"] == {
        "field": "ingestMode",
        "equals": "poll",
    }
    # The labels are i18n keys (EN and FR in the frontend's common namespace).
    for param in (mode, reconcile, *mode["options"]):
        assert param["label"].startswith("CONNECTOR_PARAMETERS.TAMS.")
    for param in (mode, reconcile):
        assert param["description"].startswith("CONNECTOR_PARAMETERS.TAMS.")
    webhook_check = [c for c in TEMPLATE["integration_checks"] if c["purpose"] == "webhook"]
    assert webhook_check == [
        {
            "parameter": "writeIntegrationId",
            "purpose": "webhook",
            "required_when": {"field": "ingestMode", "equals": "webhook"},
            "distinct_from": "integrationId",
            "same_endpoint_as": "integrationId",
        }
    ]
    for permission in (
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sqs:GetQueueAttributes",
        "sqs:ChangeMessageVisibility",
        "sqs:SendMessage",
        "secretsmanager:PutSecretValue",
        "secretsmanager:DescribeSecret",
        "secretsmanager:GetRandomPassword",
    ):
        assert permission in TEMPLATE["permissions"]
    assert {"HOOKS_QUEUE_URL", "WEBHOOK_KEY_SECRET_ARN", "WEBHOOK_ENDPOINT_URL"} <= set(
        TEMPLATE["environment"]["optional"]
    )
    settings = settings_from({"integrationId": "i"})
    assert (settings.ingest_mode, settings.reconcile_interval_minutes) == ("poll", 5)
    on = settings_from(
        {"integrationId": "i", "ingestMode": "webhook", "reconcileIntervalMinutes": 15}
    )
    assert (on.ingest_mode, on.reconcile_interval_minutes) == ("webhook", 15)
    for bad in (
        {"ingestMode": "push"},
        {"reconcileIntervalMinutes": 0},
        {"reconcileIntervalMinutes": 61},
        {"pollIntervalMinutes": 1441},
    ):
        with pytest.raises(ConfigError):
            settings_from({"integrationId": "i", **bad})


def test_creating_derived_asset_sources_is_off_by_default_and_needs_its_own_integration():
    params = {p["name"]: p for p in TEMPLATE["parameters"]}
    switch = params["createDerivedAssetSources"]
    assert (switch["type"], switch["default"]) == ("boolean", False)
    write = params["writeIntegrationId"]
    assert write["type"] == "integration_reference"
    assert (write["provider"], write["integration_type"]) == ("tams", "storage_connector")
    assert write["auth_methods"] == ["oauth2_client_credentials"]
    # Both features use the write integration, so it is always shown.
    assert "visible_when" not in write
    assert not write.get("required")
    # The labels are i18n keys (EN and FR in the frontend's common namespace).
    for param in (switch, write):
        assert param["label"].startswith("CONNECTOR_PARAMETERS.TAMS.")
        assert param["description"].startswith("CONNECTOR_PARAMETERS.TAMS.")
    settings = settings_from({"integrationId": "i"})
    assert settings.create_derived_asset_sources is False
    assert settings.write_integration_id is None
    on = settings_from(
        {"integrationId": "i", "createDerivedAssetSources": True, "writeIntegrationId": " w "}
    )
    assert (on.create_derived_asset_sources, on.write_integration_id) == (True, "w")
    for bad in ({"createDerivedAssetSources": "yes"}, {"writeIntegrationId": 5}):
        with pytest.raises(ConfigError):
            settings_from({"integrationId": "i", **bad})


def test_the_release_record():
    from shared_utilities.release import ReleaseRecord

    record = ReleaseRecord.model_validate(RELEASE)
    # 1.2.0 is a non-breaking feature release that supersedes 1.1.0.
    assert record.supersedes == "1.1.0"
    assert record.change_kind.value == "feature" and record.breaking is False
    assert "cut" not in RELEASE["notes"].lower()


def test_the_rendition_refresh_setting_defaults_per_mode():
    from config import effective_rendition_refresh_minutes

    params = {p["name"]: p for p in TEMPLATE["parameters"]}
    refresh = params["renditionRefreshMinutes"]
    assert (refresh["type"], refresh["integer"], refresh["min"], refresh["max"]) == (
        "number",
        True,
        5,
        1440,
    )
    assert "default" not in refresh
    for key in ("label", "description"):
        assert refresh[key].startswith("CONNECTOR_PARAMETERS.TAMS.RENDITION_REFRESH.")
    unset = settings_from({"integrationId": "i"})
    assert effective_rendition_refresh_minutes(unset, webhook=True) == 60
    assert effective_rendition_refresh_minutes(unset, webhook=False) == 10
    set_ = settings_from({"integrationId": "i", "renditionRefreshMinutes": 30})
    assert effective_rendition_refresh_minutes(set_, webhook=True) == 30
    for bad in (4, 1441, 7.5, "30"):
        with pytest.raises(ConfigError):
            settings_from({"integrationId": "i", "renditionRefreshMinutes": bad})


def test_no_media_event_cadence_setting_is_declared():
    names = {p["name"] for p in TEMPLATE["parameters"]}
    assert not {n for n in names if "cadence" in n.lower() or "mediaevent" in n.lower()}


def test_the_worker_refuses_what_the_template_refuses():
    assert settings_from({"integrationId": "i"}).complete_after_seconds == 3600
    assert (
        settings_from({"integrationId": "i", "completeAfterSeconds": 60.0}).complete_after_seconds
        == 60
    )
    for bad in (59, 604801, 90.5, True, "3600"):
        with pytest.raises(ConfigError):
            settings_from({"integrationId": "i", "completeAfterSeconds": bad})
    with pytest.raises(ConfigError):
        settings_from({})


def _environ_reads() -> set[str]:
    """Every ``os.environ[...]`` / ``os.environ.get(...)`` name the worker's code reads."""
    names: set[str] = set()
    for path in (VERSION_ROOT / "src").glob("*.py"):
        if path.name == "identity_proof.py":
            continue  # the shared module's own AWS region lookups
        for node in ast.walk(ast.parse(path.read_text())):
            target = None
            if isinstance(node, ast.Subscript):
                target = node
                key = node.slice
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and node.args
            ):
                target = node.func
                key = node.args[0]
            else:
                continue
            value = target.value
            # ``worker_input`` reads the environment through its injectable ``env``
            # mapping (``os.environ`` by default), so ``env[...]`` is a read there.
            is_environ = (isinstance(value, ast.Attribute) and value.attr == "environ") or (
                path.name == "worker_input.py" and isinstance(value, ast.Name) and value.id == "env"
            )
            if is_environ and isinstance(key, ast.Constant) and isinstance(key.value, str):
                names.add(key.value)
    return names


def test_the_environment_the_worker_reads_is_declared():
    declared = set(TEMPLATE["environment"]["required"]) | set(TEMPLATE["environment"]["optional"])
    lambda_runtime = {"AWS_REGION", "AWS_LAMBDA_FUNCTION_NAME"}

    assert _environ_reads() - lambda_runtime <= declared
    assert set(TEMPLATE["environment"]["required"]) <= _environ_reads()


def test_the_published_events_are_declared_and_match_what_the_worker_publishes():
    from shared_utilities.event_constants import EventTypes

    declared = TEMPLATE["published_events"]
    assert len(declared) == len(set(declared)) == 11
    assert set(declared) == {
        EventTypes.TAMS_FLOW_SEGMENTS_ADDED,
        EventTypes.TAMS_FLOW_SEGMENTS_DELETED,
        EventTypes.TAMS_FLOW_CREATED,
        EventTypes.TAMS_FLOW_UPDATED,
        EventTypes.TAMS_FLOW_DELETED,
        EventTypes.TAMS_SOURCE_CREATED,
        EventTypes.TAMS_SOURCE_UPDATED,
        EventTypes.TAMS_SOURCE_DELETED,
        EventTypes.TAMS_SOURCE_WATCHED,
        EventTypes.TAMS_SOURCE_IDLE,
        EventTypes.TAMS_RENDITIONS_REFRESH_DUE,
    }
    assert "publish_events" in TEMPLATE["capabilities"]
