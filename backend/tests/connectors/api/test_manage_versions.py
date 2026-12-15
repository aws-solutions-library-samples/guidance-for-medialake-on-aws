"""Connector upgrade and rollback regression tests.

The connector build publishes immutable, content-addressed artifact keys. Upgrade
and rollback must use the exact key retained in the version catalog rather than
reconstructing the former ``connectors/<type>/<version>/handler.zip`` path.
"""

from __future__ import annotations

import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

from tests._support.connector_templates import template

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

for _path in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import connectors.api.models as _models  # noqa: E402
import connectors.api.repository as _repository  # noqa: E402

sys.modules.setdefault("models", _models)
sys.modules.setdefault("repository", _repository)


def _extract_version_info(version: str) -> tuple[str, str, int]:
    connector_type, semantic_version = version.split("#", 1)
    return connector_type, semantic_version, int(semantic_version.split(".", 1)[0])


_mock_app = MagicMock()
_mock_app.get = lambda _path: lambda function: function
_mock_app.post = lambda _path: lambda function: function

_mock_handler = MagicMock()
_mock_handler.app = _mock_app
_mock_handler.extract_version_info = _extract_version_info
_mock_handler.lambda_client = MagicMock()
_mock_handler.logger = MagicMock()
_mock_handler.metrics = MagicMock()
_mock_handler.repository = MagicMock()
_mock_handler.tracer = MagicMock()
_mock_handler.tracer.capture_method = lambda function: function
_mock_handler._publish_event = MagicMock()
sys.modules["handler"] = _mock_handler

import connectors.api.routes.manage_versions as manage_versions  # noqa: E402

CONNECTOR_ID = "connector-123"
FUNCTION_NAME = "ml2-dev-connector-connector-123"
TENANT_ID = "tenant-123"
USER_ID = "user-123"

_CONTEXT = SimpleNamespace(tenant_id=TENANT_ID, user_id=USER_ID)


def _catalog_entry(
    version: str,
    digest: str,
    *,
    status: str = "available",
    declared: bool = True,
    template_version: str = "1.0.0",
) -> _models.VersionCatalogEntry:
    """A catalog row; a declared one carries a shipped S3 template (1.0.0 unless named)."""
    key = f"connectors/s3/{version}/{digest}/handler.zip"
    return _models.VersionCatalogEntry(
        connector_type="s3",
        version=version,
        release_date="2026-08-21T00:00:00Z",
        status="available",
        s3_location=f"s3://artifacts/{key}",
        s3_bucket="artifacts",
        s3_key=key,
        s3_hash=f"sha256:{digest}",
        template=template("s3", template_version) if declared else {"name": "s3-connector"},
    )


#: A connector's settings as stored, and as S3 4.0.0 fills them in.
STORED = {"bucketName": "media-bucket"}
VALIDATED = {
    "bucketName": "media-bucket",
    "uploadPermission": "read_only",
    "prefixFilter": {"include": [], "exclude": []},
    "dedupStrategy": "link_and_review",
}
ENCODED = (
    '{"bucketName":"media-bucket","dedupStrategy":"link_and_review",'
    '"prefixFilter":{"exclude":[],"include":[]},"uploadPermission":"read_only"}'
)


def _response_body(model, status_code: int = 200):
    return {"statusCode": status_code, "body": model.model_dump(by_alias=True)}


#: The module the route deploys through (imported flat, as in the Lambda).
_flow = sys.modules[manage_versions.deploy_connector_version.__module__]
PRIMARY_ACCOUNT = "123456789012"


def _patch_route(repository: MagicMock, lambda_client: MagicMock):
    return (
        patch.object(manage_versions, "get_current_context", return_value=_CONTEXT),
        patch.object(manage_versions, "repository", repository),
        # The Worker runs in this account and region: the deployment's own client.
        patch.object(
            _flow,
            "provisioner",
            SimpleNamespace(lambda_client=lambda_client, account_id=PRIMARY_ACCOUNT),
        ),
        patch.object(manage_versions, "json_response", side_effect=_response_body),
        patch.object(manage_versions, "_publish_event"),
    )


def _successful_lambda_client() -> MagicMock:
    client = MagicMock()
    client.get_function_configuration.return_value = {
        "Environment": {
            "Variables": {
                "EXISTING_SETTING": "preserved",
                "DEPLOYED_VERSION": "s3#old",
                # A setting variable from before the declared model is dropped.
                "PREFIX_FILTER": "{}",
            }
        }
    }
    return client


def test_upgrade_uses_the_catalogs_content_addressed_artifact() -> None:
    repository = MagicMock()
    repository.get_connector.return_value = {
        "deployed_version": "s3#3.4.0",
        "lambda_function_name": FUNCTION_NAME,
        "config": STORED,
    }
    repository.get_version_from_catalog.return_value = _catalog_entry("4.0.0", "upgrade-digest")
    lambda_client = _successful_lambda_client()

    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        stack.enter_context(
            patch.object(
                manage_versions,
                "parse_request_body",
                return_value=_models.UpgradeRequest(targetVersion="4.0.0"),
            )
        )
        response = manage_versions.upgrade_connector(CONNECTOR_ID)

    lambda_client.update_function_code.assert_called_once_with(
        FunctionName=FUNCTION_NAME,
        S3Bucket="artifacts",
        S3Key="connectors/s3/4.0.0/upgrade-digest/handler.zip",
    )
    # The version marker and the settings the target version declares, in one update.
    lambda_client.update_function_configuration.assert_called_once_with(
        FunctionName=FUNCTION_NAME,
        Environment={
            "Variables": {
                "EXISTING_SETTING": "preserved",
                "DEPLOYED_VERSION": "s3#4.0.0",
                "POWERTOOLS_METRICS_NAMESPACE": "MediaLake/Connectors",
                "CONNECTOR_CONFIG": ENCODED,
                # The version change also applies the SDK retry policy; the fixture
                # reports no timeout, which is Lambda's 3 s default (in-request).
                "AWS_RETRY_MODE": "standard",
                "AWS_MAX_ATTEMPTS": "4",
            }
        },
    )
    assert lambda_client.get_waiter.return_value.wait.call_count == 2
    lambda_client.put_function_concurrency.assert_not_called()
    # The target version's defaults are recorded, so the record says what runs.
    repository.update_connector.assert_called_once_with(
        TENANT_ID, CONNECTOR_ID, {"config": VALIDATED}, USER_ID
    )
    repository.update_connector_version.assert_called_once_with(
        CONNECTOR_ID,
        "s3#4.0.0",
        USER_ID,
        "s3#3.4.0",
        TENANT_ID,
    )
    repository.increment_deployment_count.assert_called_once_with("s3", "4.0.0")
    assert response["body"]["previousVersion"] == "s3#3.4.0"
    assert response["body"]["newVersion"] == "s3#4.0.0"


def _refusals():
    return patch.object(
        manage_versions,
        "error_response",
        side_effect=lambda status, code, message, details=None: {
            "statusCode": status,
            "body": {"code": code, "message": message, "details": details},
        },
    )


def test_an_upgrade_to_an_undeclared_version_is_refused() -> None:
    repository = MagicMock()
    repository.get_connector.return_value = {
        "deployed_version": "s3#3.3.0",
        "lambda_function_name": FUNCTION_NAME,
        "config": STORED,
    }
    repository.get_version_from_catalog.return_value = _catalog_entry(
        "3.4.0", "old", declared=False
    )
    lambda_client = _successful_lambda_client()

    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        stack.enter_context(_refusals())
        stack.enter_context(
            patch.object(
                manage_versions,
                "parse_request_body",
                return_value=_models.UpgradeRequest(targetVersion="3.4.0"),
            )
        )
        response = manage_versions.upgrade_connector(CONNECTOR_ID)

    assert (response["statusCode"], response["body"]["code"]) == (409, "UNDECLARED_VERSION")
    lambda_client.update_function_code.assert_not_called()
    repository.update_connector_version.assert_not_called()


def test_settings_the_target_version_refuses_stop_the_upgrade() -> None:
    """A record without settings (written before the declared model) cannot move onto
    a declared version: it would start without the bucket it watches."""
    repository = MagicMock()
    repository.get_connector.return_value = {
        "deployed_version": "s3#3.4.1",
        "lambda_function_name": FUNCTION_NAME,
        "bucket_name": "media-bucket",
    }
    repository.get_version_from_catalog.return_value = _catalog_entry("4.0.0", "upgrade-digest")
    lambda_client = _successful_lambda_client()

    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        stack.enter_context(_refusals())
        stack.enter_context(
            patch.object(
                manage_versions,
                "parse_request_body",
                return_value=_models.UpgradeRequest(targetVersion="4.0.0"),
            )
        )
        response = manage_versions.upgrade_connector(CONNECTOR_ID)

    assert (response["statusCode"], response["body"]["code"]) == (400, "INVALID_CONFIG")
    assert response["body"]["details"][0]["message"] == "'bucketName' is a required property"
    lambda_client.update_function_code.assert_not_called()


def test_an_environment_lambda_would_refuse_stops_the_upgrade_before_the_code_changes() -> None:
    """The worker must never run the new code on the old settings: the environment the
    target version gets is checked whole, beside the worker's own variables, first."""
    repository = MagicMock()
    repository.get_connector.return_value = {
        "deployed_version": "s3#3.4.0",
        "lambda_function_name": FUNCTION_NAME,
        "config": STORED,
    }
    repository.get_version_from_catalog.return_value = _catalog_entry("4.0.0", "upgrade-digest")
    lambda_client = _successful_lambda_client()
    lambda_client.get_function_configuration.return_value = {
        "Environment": {"Variables": {"LONG_PLATFORM_URL": "z" * 4000}}
    }

    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        stack.enter_context(_refusals())
        stack.enter_context(
            patch.object(
                manage_versions,
                "parse_request_body",
                return_value=_models.UpgradeRequest(targetVersion="4.0.0"),
            )
        )
        response = manage_versions.upgrade_connector(CONNECTOR_ID)

    assert (response["statusCode"], response["body"]["code"]) == (400, "INVALID_CONFIG")
    assert "4096" in response["body"]["details"][0]["message"]
    lambda_client.update_function_code.assert_not_called()
    lambda_client.update_function_configuration.assert_not_called()
    repository.update_connector_version.assert_not_called()


def test_rollback_uses_the_retained_catalog_artifact() -> None:
    repository = MagicMock()
    repository.get_connector.return_value = {
        "deployed_version": "s3#4.0.1",
        "lambda_function_name": FUNCTION_NAME,
        "config": VALIDATED,
    }
    repository.get_previous_versions.return_value = [
        _models.PreviousVersion(
            version="s3#4.0.0",
            deployed_at="2026-08-20T00:00:00Z",
            deployed_by="previous-user",
        )
    ]
    repository.get_version_from_catalog.return_value = _catalog_entry("4.0.0", "rollback-digest")
    lambda_client = _successful_lambda_client()

    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        response = manage_versions.rollback_connector(CONNECTOR_ID)

    lambda_client.update_function_code.assert_called_once_with(
        FunctionName=FUNCTION_NAME,
        S3Bucket="artifacts",
        S3Key="connectors/s3/4.0.0/rollback-digest/handler.zip",
    )
    lambda_client.update_function_configuration.assert_called_once_with(
        FunctionName=FUNCTION_NAME,
        Environment={
            "Variables": {
                "EXISTING_SETTING": "preserved",
                "DEPLOYED_VERSION": "s3#4.0.0",
                "POWERTOOLS_METRICS_NAMESPACE": "MediaLake/Connectors",
                "CONNECTOR_CONFIG": ENCODED,
                # The version change also applies the SDK retry policy; the fixture
                # reports no timeout, which is Lambda's 3 s default (in-request).
                "AWS_RETRY_MODE": "standard",
                "AWS_MAX_ATTEMPTS": "4",
            }
        },
    )
    assert lambda_client.get_waiter.return_value.wait.call_count == 2
    lambda_client.put_function_concurrency.assert_not_called()
    # The settings already satisfy the target: nothing to record.
    repository.update_connector.assert_not_called()
    repository.update_connector_version.assert_called_once_with(
        CONNECTOR_ID,
        "s3#4.0.0",
        USER_ID,
        "s3#4.0.1",
        TENANT_ID,
    )
    repository.increment_deployment_count.assert_called_once_with("s3", "4.0.0")
    assert response["body"]["previousVersion"] == "s3#4.0.1"
    assert response["body"]["newVersion"] == "s3#4.0.0"


def _rollback_with(repository: MagicMock, lambda_client: MagicMock, refresh: MagicMock):
    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        stack.enter_context(_refusals())
        stack.enter_context(patch.object(manage_versions, "refresh_connector_role_policy", refresh))
        return manage_versions.rollback_connector(CONNECTOR_ID)


def _rolling_back_repository() -> MagicMock:
    repository = MagicMock()
    repository.get_connector.return_value = {
        "deployed_version": "s3#4.0.1",
        "lambda_function_name": FUNCTION_NAME,
        "config": VALIDATED,
    }
    repository.get_previous_versions.return_value = [
        _models.PreviousVersion(
            version="s3#4.0.0",
            deployed_at="2026-08-20T00:00:00Z",
            deployed_by="previous-user",
        )
    ]
    repository.get_version_from_catalog.return_value = _catalog_entry("4.0.0", "rollback-digest")
    return repository


def test_a_rollback_gives_the_role_the_policy_of_the_version_it_returns_to() -> None:
    """The version rolled back to may need grants the current one dropped (a version
    may drop or add grants), so its policy is written before the code."""
    repository = _rolling_back_repository()
    lambda_client = _successful_lambda_client()
    order: list[str] = []
    refresh = MagicMock(side_effect=lambda _item: order.append("refresh") or True)
    lambda_client.update_function_code.side_effect = lambda **_kw: order.append("code")

    _rollback_with(repository, lambda_client, refresh)

    assert refresh.call_args.args[0]["deployed_version"] == "s3#4.0.0"
    assert order == ["refresh", "code"]
    repository.update_connector_version.assert_called_once()


def test_a_refused_role_refresh_leaves_a_rollback_unstarted() -> None:
    repository = _rolling_back_repository()
    lambda_client = _successful_lambda_client()
    refresh = MagicMock(
        side_effect=ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "not allowed"}}, "PutRolePolicy"
        )
    )

    response = _rollback_with(repository, lambda_client, refresh)

    assert response["statusCode"] == 500
    assert response["body"]["code"] == "ROLE_POLICY_REFRESH_FAILED"
    lambda_client.update_function_code.assert_not_called()
    repository.update_connector_version.assert_not_called()


def test_a_rollback_to_an_undeclared_version_is_refused() -> None:
    repository = MagicMock()
    repository.get_connector.return_value = {
        "deployed_version": "s3#4.0.0",
        "lambda_function_name": FUNCTION_NAME,
        "config": VALIDATED,
    }
    repository.get_previous_versions.return_value = [
        _models.PreviousVersion(
            version="s3#3.4.0", deployed_at="2026-08-20T00:00:00Z", deployed_by="u"
        )
    ]
    repository.get_version_from_catalog.return_value = _catalog_entry(
        "3.4.0", "old", declared=False
    )
    lambda_client = _successful_lambda_client()

    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        stack.enter_context(_refusals())
        response = manage_versions.rollback_connector(CONNECTOR_ID)

    assert (response["statusCode"], response["body"]["code"]) == (409, "UNDECLARED_VERSION")
    lambda_client.update_function_code.assert_not_called()


def test_failed_code_update_does_not_advance_the_catalog_state() -> None:
    repository = MagicMock()
    repository.get_connector.return_value = {
        "deployed_version": "s3#3.4.1",
        "lambda_function_name": FUNCTION_NAME,
        "config": STORED,
    }
    repository.get_version_from_catalog.return_value = _catalog_entry("4.0.0", "upgrade-digest")
    lambda_client = _successful_lambda_client()
    lambda_client.update_function_code.side_effect = ClientError(
        {"Error": {"Code": "InvalidParameterValueException", "Message": "bad artifact"}},
        "UpdateFunctionCode",
    )

    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        stack.enter_context(
            patch.object(
                manage_versions,
                "parse_request_body",
                return_value=_models.UpgradeRequest(targetVersion="4.0.0"),
            )
        )
        stack.enter_context(_refusals())
        response = manage_versions.upgrade_connector(CONNECTOR_ID)

    assert response["statusCode"] == 500
    assert response["body"]["code"] == "LAMBDA_UPDATE_FAILED"
    repository.update_connector_version.assert_not_called()
    repository.increment_deployment_count.assert_not_called()


def test_upgrade_refuses_an_unprovisioned_connector() -> None:
    repository = MagicMock()
    repository.get_connector.return_value = {"deployed_version": "s3#3.4.0", "config": STORED}
    repository.get_version_from_catalog.return_value = _catalog_entry("4.0.0", "upgrade-digest")
    lambda_client = MagicMock()

    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        stack.enter_context(
            patch.object(
                manage_versions,
                "parse_request_body",
                return_value=_models.UpgradeRequest(targetVersion="4.0.0"),
            )
        )
        stack.enter_context(
            patch.object(
                manage_versions,
                "error_response",
                side_effect=lambda status, code, message, details=None: {
                    "statusCode": status,
                    "body": {"code": code, "message": message},
                },
            )
        )
        response = manage_versions.upgrade_connector(CONNECTOR_ID)

    assert response["statusCode"] == 409
    assert response["body"]["code"] == "CONNECTOR_NOT_PROVISIONED"
    lambda_client.update_function_code.assert_not_called()
    repository.update_connector_version.assert_not_called()


def _upgrade_with(repository: MagicMock, lambda_client: MagicMock, refresh: MagicMock):
    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        stack.enter_context(
            patch.object(
                manage_versions,
                "parse_request_body",
                return_value=_models.UpgradeRequest(targetVersion="4.0.0"),
            )
        )
        stack.enter_context(_refusals())
        stack.enter_context(patch.object(manage_versions, "refresh_connector_role_policy", refresh))
        return manage_versions.upgrade_connector(CONNECTOR_ID)


def test_an_upgrade_refreshes_the_role_before_it_swaps_the_code() -> None:
    """The Worker role's policy is written once, at creation; an upgrade is one of the
    moments an existing Worker picks up a grant added since (kms:Decrypt via S3)."""
    repository = MagicMock()
    connector = {
        "deployed_version": "s3#3.4.1",
        "lambda_function_name": FUNCTION_NAME,
        "config": STORED,
    }
    repository.get_connector.return_value = connector
    repository.get_version_from_catalog.return_value = _catalog_entry("4.0.0", "upgrade-digest")
    lambda_client = _successful_lambda_client()
    order: list[str] = []
    refresh = MagicMock(side_effect=lambda _item: order.append("refresh") or True)
    lambda_client.update_function_code.side_effect = lambda **_kw: order.append("code")

    _upgrade_with(repository, lambda_client, refresh)

    # The role the target needs: built from the version and settings it will run on.
    refreshed = refresh.call_args.args[0]
    assert refreshed["deployed_version"] == "s3#4.0.0"
    assert refreshed["config"] == VALIDATED
    assert refreshed["lambda_function_name"] == FUNCTION_NAME
    assert connector["deployed_version"] == "s3#3.4.1"
    assert order == ["refresh", "code"]
    repository.update_connector_version.assert_called_once()


def test_a_refused_role_refresh_leaves_the_connector_as_it_was() -> None:
    repository = MagicMock()
    repository.get_connector.return_value = {
        "deployed_version": "s3#3.4.1",
        "lambda_function_name": FUNCTION_NAME,
        "config": STORED,
    }
    repository.get_version_from_catalog.return_value = _catalog_entry("4.0.0", "upgrade-digest")
    lambda_client = _successful_lambda_client()
    refresh = MagicMock(
        side_effect=ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "not allowed"}}, "PutRolePolicy"
        )
    )

    response = _upgrade_with(repository, lambda_client, refresh)

    assert response["statusCode"] == 500
    assert response["body"]["code"] == "ROLE_POLICY_REFRESH_FAILED"
    # Nothing moved, so the upgrade can simply be retried.
    lambda_client.update_function_code.assert_not_called()
    repository.update_connector_version.assert_not_called()
    repository.increment_deployment_count.assert_not_called()


# ---------------------------------------------------------------------------
# deploy_connector_version — wherever the Worker runs
# ---------------------------------------------------------------------------


def _artifact_bucket(zip_bytes: bytes = b"zip") -> MagicMock:
    s3 = MagicMock()
    s3.get_object.return_value = {"Body": SimpleNamespace(read=lambda: zip_bytes)}
    return s3


def test_a_worker_in_another_region_gets_the_artifact_inline() -> None:
    """The Worker's region cannot read the primary artifact bucket, so the code is
    passed as ``ZipFile`` through a provisioner for that region."""
    regional = SimpleNamespace(lambda_client=_successful_lambda_client())
    item = {
        "lambda_function_name": FUNCTION_NAME,
        "sqs_queue_arn": f"arn:aws:sqs:eu-west-1:{PRIMARY_ACCOUNT}:q",
    }
    with (
        patch.object(_flow, "provisioner", SimpleNamespace(account_id=PRIMARY_ACCOUNT)),
        patch.object(_flow, "AWS_REGION", "us-east-1"),
        patch.object(_flow, "ConnectorProvisioner", return_value=regional) as regional_cls,
        patch.object(_flow.boto3, "client", return_value=_artifact_bucket(b"code")),
    ):
        _flow.deploy_connector_version(item, _catalog_entry("4.0.0", "d"), "s3#4.0.0", VALIDATED)

    regional_cls.assert_called_once_with(region="eu-west-1")
    regional.lambda_client.update_function_code.assert_called_once_with(
        FunctionName=FUNCTION_NAME, ZipFile=b"code"
    )
    env = regional.lambda_client.update_function_configuration.call_args.kwargs["Environment"]
    assert env["Variables"]["DEPLOYED_VERSION"] == "s3#4.0.0"
    assert env["Variables"]["CONNECTOR_CONFIG"] == ENCODED
    assert env["Variables"]["POWERTOOLS_METRICS_NAMESPACE"] == "MediaLake/Connectors"


def test_an_upgrade_keeps_a_workers_own_metrics_namespace() -> None:
    lambda_client = _successful_lambda_client()
    variables = lambda_client.get_function_configuration.return_value["Environment"]["Variables"]
    variables["POWERTOOLS_METRICS_NAMESPACE"] = "Custom/Namespace"
    regional = SimpleNamespace(lambda_client=lambda_client)
    item = {
        "lambda_function_name": FUNCTION_NAME,
        "sqs_queue_arn": f"arn:aws:sqs:eu-west-1:{PRIMARY_ACCOUNT}:q",
    }
    with (
        patch.object(_flow, "provisioner", SimpleNamespace(account_id=PRIMARY_ACCOUNT)),
        patch.object(_flow, "AWS_REGION", "us-east-1"),
        patch.object(_flow, "ConnectorProvisioner", return_value=regional),
        patch.object(_flow.boto3, "client", return_value=_artifact_bucket(b"code")),
    ):
        _flow.deploy_connector_version(item, _catalog_entry("4.0.0", "d"), "s3#4.0.0", VALIDATED)

    env = lambda_client.update_function_configuration.call_args.kwargs["Environment"]
    assert env["Variables"]["POWERTOOLS_METRICS_NAMESPACE"] == "Custom/Namespace"


def test_an_upgraded_poll_worker_learns_its_deployment_name() -> None:
    """A version that creates sources in the remote system tags them with the
    deployment's identifier; a worker provisioned before that had none."""
    lambda_client = _successful_lambda_client()
    regional = SimpleNamespace(lambda_client=lambda_client)
    item = {
        "lambda_function_name": FUNCTION_NAME,
        "tick_schedule_name": "ml-dev-connector-c-1-tick",
        "sqs_queue_arn": f"arn:aws:sqs:eu-west-1:{PRIMARY_ACCOUNT}:q",
    }
    primary = SimpleNamespace(account_id=PRIMARY_ACCOUNT, deployment_name="ml-dev")
    with (
        patch.object(_flow, "provisioner", primary),
        patch.object(_flow, "AWS_REGION", "us-east-1"),
        patch.object(_flow, "ConnectorProvisioner", return_value=regional),
        patch.object(_flow.boto3, "client", return_value=_artifact_bucket(b"code")),
    ):
        _flow.deploy_connector_version(item, _catalog_entry("4.0.0", "d"), "s3#4.0.0", VALIDATED)

    env = lambda_client.update_function_configuration.call_args.kwargs["Environment"]
    assert env["Variables"]["DEPLOYMENT_NAME"] == "ml-dev"


def test_an_upgraded_poll_worker_learns_the_platform_bus(monkeypatch) -> None:
    """A version that publishes its own events (TAMS 1.0.0) puts them on the platform
    bus; a worker provisioned on an earlier version had no bus variable."""
    monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-events")
    lambda_client = _successful_lambda_client()
    regional = SimpleNamespace(lambda_client=lambda_client)
    item = {
        "lambda_function_name": FUNCTION_NAME,
        "tick_schedule_name": "ml-dev-connector-c-1-tick",
        "sqs_queue_arn": f"arn:aws:sqs:eu-west-1:{PRIMARY_ACCOUNT}:q",
    }
    primary = SimpleNamespace(account_id=PRIMARY_ACCOUNT, deployment_name="ml-dev")
    with (
        patch.object(_flow, "provisioner", primary),
        patch.object(_flow, "AWS_REGION", "us-east-1"),
        patch.object(_flow, "ConnectorProvisioner", return_value=regional),
        patch.object(_flow.boto3, "client", return_value=_artifact_bucket(b"code")),
    ):
        _flow.deploy_connector_version(item, _catalog_entry("4.0.0", "d"), "s3#4.0.0", VALIDATED)

    env = lambda_client.update_function_configuration.call_args.kwargs["Environment"]
    assert env["Variables"]["EVENT_BUS_NAME"] == "ml-dev-events"


CURRENT_LAYERS = [
    "arn:aws:lambda:us-east-1:017000801446:layer:AWSLambdaPowertoolsPythonV3-python313-arm64:7",
    f"arn:aws:lambda:us-east-1:{PRIMARY_ACCOUNT}:layer:ml2-dev-layer-shared-utilities:8",
]


def _deploy_in_this_region(lambda_client: MagicMock, layers: list[str]) -> None:
    item = {
        "lambda_function_name": FUNCTION_NAME,
        "sqs_queue_arn": f"arn:aws:sqs:us-east-1:{PRIMARY_ACCOUNT}:q",
    }
    with (
        patch.object(
            _flow,
            "provisioner",
            SimpleNamespace(lambda_client=lambda_client, account_id=PRIMARY_ACCOUNT),
        ),
        patch.object(_flow, "AWS_REGION", "us-east-1"),
        patch.object(_flow, "_parse_lambda_layers", return_value=layers),
    ):
        _flow.deploy_connector_version(item, _catalog_entry("4.0.0", "d"), "s3#4.0.0", VALIDATED)


def test_an_upgrade_in_this_region_moves_the_worker_to_the_current_layers() -> None:
    # A worker keeps the layer versions it was created with; a newer version that
    # imports a module only today's shared_utilities layer has would fail at init.
    lambda_client = _successful_lambda_client()
    _deploy_in_this_region(lambda_client, CURRENT_LAYERS)

    settings = lambda_client.update_function_configuration.call_args.kwargs
    assert settings["Layers"] == CURRENT_LAYERS
    assert settings["Environment"]["Variables"]["DEPLOYED_VERSION"] == "s3#4.0.0"


def test_an_upgrade_without_configured_layers_leaves_the_workers_own() -> None:
    lambda_client = _successful_lambda_client()
    _deploy_in_this_region(lambda_client, [])

    assert "Layers" not in lambda_client.update_function_configuration.call_args.kwargs


def test_a_worker_in_another_region_keeps_its_layers() -> None:
    # This region's layer ARNs are unreachable there, as at provisioning.
    lambda_client = _successful_lambda_client()
    regional = SimpleNamespace(lambda_client=lambda_client)
    item = {
        "lambda_function_name": FUNCTION_NAME,
        "sqs_queue_arn": f"arn:aws:sqs:eu-west-1:{PRIMARY_ACCOUNT}:q",
    }
    with (
        patch.object(_flow, "provisioner", SimpleNamespace(account_id=PRIMARY_ACCOUNT)),
        patch.object(_flow, "AWS_REGION", "us-east-1"),
        patch.object(_flow, "ConnectorProvisioner", return_value=regional),
        patch.object(_flow.boto3, "client", return_value=_artifact_bucket(b"code")),
        patch.object(_flow, "_parse_lambda_layers", return_value=CURRENT_LAYERS),
    ):
        _flow.deploy_connector_version(item, _catalog_entry("4.0.0", "d"), "s3#4.0.0", VALIDATED)

    assert "Layers" not in lambda_client.update_function_configuration.call_args.kwargs


def test_a_satellite_worker_is_deployed_through_the_tenants_provisioning_role() -> None:
    satellite = SimpleNamespace(lambda_client=_successful_lambda_client())
    # The tenant's satellites come from the config API (main's satellite_directory),
    # never the config table.
    directory = MagicMock(
        return_value={
            "status": "active",
            "accountId": "222222222222",
            "provisioningRoleArn": "arn:aws:iam::222222222222:role/prov",
            "externalId": "ext-1",
        }
    )
    item = {
        "tenant_id": TENANT_ID,
        "lambda_function_name": FUNCTION_NAME,
        "sqs_queue_arn": "arn:aws:sqs:us-east-1:222222222222:q",
    }
    with (
        patch.object(_flow, "provisioner", SimpleNamespace(account_id=PRIMARY_ACCOUNT)),
        patch.object(_flow.satellite_directory, "satellite_for_account", directory),
        patch.object(_flow.boto3, "client", return_value=_artifact_bucket()),
        patch.object(
            _flow.ConnectorProvisioner, "for_satellite", return_value=satellite
        ) as for_satellite,
    ):
        _flow.deploy_connector_version(item, _catalog_entry("4.0.0", "d"), "s3#4.0.0", VALIDATED)

    directory.assert_called_once_with(TENANT_ID, "222222222222")
    for_satellite.assert_called_once_with(
        region="us-east-1",
        account_id="222222222222",
        role_arn="arn:aws:iam::222222222222:role/prov",
        external_id="ext-1",
    )
    satellite.lambda_client.update_function_code.assert_called_once_with(
        FunctionName=FUNCTION_NAME, ZipFile=b"zip"
    )


def test_a_worker_in_an_offboarded_satellite_is_not_deployed() -> None:
    # The directory answers active satellites only; an offboarded one is not among them.
    directory = MagicMock(return_value=None)
    item = {
        "tenant_id": TENANT_ID,
        "lambda_function_name": FUNCTION_NAME,
        "sqs_queue_arn": "arn:aws:sqs:us-east-1:222222222222:q",
    }
    with (
        patch.object(_flow, "provisioner", SimpleNamespace(account_id=PRIMARY_ACCOUNT)),
        patch.object(_flow.satellite_directory, "satellite_for_account", directory),
    ):
        try:
            _flow.deploy_connector_version(
                item, _catalog_entry("4.0.0", "d"), "s3#4.0.0", VALIDATED
            )
        except RuntimeError as exc:
            assert "no active satellite" in str(exc)
        else:
            raise AssertionError("deployed to an offboarded satellite")


def test_an_upgrade_reapplies_the_hooks_queue_visibility_from_the_worker_timeout() -> None:
    """Webhook mode: the hooks queue's visibility timeout is six times the worker's
    timeout (at least 120 s), and follows it when an upgrade swaps the worker."""
    lambda_client = _successful_lambda_client()
    regional = MagicMock(lambda_client=lambda_client)
    regional.worker_timeout_seconds.return_value = 90
    item = {
        "lambda_function_name": FUNCTION_NAME,
        "sqs_queue_arn": f"arn:aws:sqs:eu-west-1:{PRIMARY_ACCOUNT}:q",
        "hooks_queue_url": "https://sqs.eu-west-1.amazonaws.com/1/h.fifo",
    }
    with (
        patch.object(_flow, "provisioner", SimpleNamespace(account_id=PRIMARY_ACCOUNT)),
        patch.object(_flow, "AWS_REGION", "us-east-1"),
        patch.object(_flow, "ConnectorProvisioner", return_value=regional),
        patch.object(_flow.boto3, "client", return_value=_artifact_bucket(b"code")),
    ):
        _flow.deploy_connector_version(item, _catalog_entry("4.0.0", "d"), "s3#4.0.0", VALIDATED)

    regional.worker_timeout_seconds.assert_called_once_with(FUNCTION_NAME)
    regional.set_hooks_visibility_timeout.assert_called_once_with(
        "https://sqs.eu-west-1.amazonaws.com/1/h.fifo", 90
    )


# ---------------------------------------------------------------------------
# S3 1.0.0 -> 1.1.0: the reorganised worker, upgraded in place
# ---------------------------------------------------------------------------

#: The only Lambda calls an in-place upgrade or rollback of a worker may make. Anything
#: that created, renamed, deleted or re-pointed a resource would show up outside this set.
IN_PLACE_LAMBDA_CALLS = {
    "get_function_configuration",
    "update_function_code",
    "update_function_configuration",
    "get_waiter",
}


def _lambda_calls(lambda_client: MagicMock) -> set[str]:
    return {call[0].split(".", 1)[0] for call in lambda_client.method_calls}


def _s3_1_0_0_connector() -> dict:
    return {
        "deployed_version": "s3#1.0.0",
        "lambda_function_name": FUNCTION_NAME,
        "config": VALIDATED,
    }


def test_an_s3_1_0_0_connector_upgrades_to_1_1_0_without_renaming_anything() -> None:
    """The existing upgrade route moves a 1.0.0 worker onto the 1.1.0 package: same
    function, same settings, same environment; only the code and the version marker change."""
    repository = MagicMock()
    repository.get_connector.return_value = _s3_1_0_0_connector()
    repository.get_version_from_catalog.return_value = _catalog_entry(
        "1.1.0", "split-digest", template_version="1.1.0"
    )
    lambda_client = _successful_lambda_client()
    refresh = MagicMock(return_value=True)

    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        stack.enter_context(patch.object(manage_versions, "refresh_connector_role_policy", refresh))
        stack.enter_context(
            patch.object(
                manage_versions,
                "parse_request_body",
                return_value=_models.UpgradeRequest(targetVersion="1.1.0"),
            )
        )
        response = manage_versions.upgrade_connector(CONNECTOR_ID)

    assert response["body"]["previousVersion"] == "s3#1.0.0"
    assert response["body"]["newVersion"] == "s3#1.1.0"
    # The same function gets the new package.
    lambda_client.update_function_code.assert_called_once_with(
        FunctionName=FUNCTION_NAME,
        S3Bucket="artifacts",
        S3Key="connectors/s3/1.1.0/split-digest/handler.zip",
    )
    # The environment is the running one (no variable added, renamed or dropped except the
    # pre-declared-model leftover the route always drops) with the new version marker and the
    # settings unchanged: 1.1.0 declares exactly what 1.0.0 declared.
    environment = lambda_client.update_function_configuration.call_args.kwargs["Environment"]
    assert environment["Variables"]["CONNECTOR_CONFIG"] == ENCODED
    assert environment["Variables"]["DEPLOYED_VERSION"] == "s3#1.1.0"
    assert environment["Variables"]["EXISTING_SETTING"] == "preserved"
    assert "PREFIX_FILTER" not in environment["Variables"]
    assert lambda_client.update_function_configuration.call_args.kwargs["FunctionName"] == (
        FUNCTION_NAME
    )
    # No resource is created, renamed or deleted: the function is updated, nothing else.
    assert _lambda_calls(lambda_client) <= IN_PLACE_LAMBDA_CALLS
    lambda_client.put_function_concurrency.assert_not_called()
    # The role keeps its name; its policy is re-applied for the version being deployed.
    assert refresh.call_args.args[0]["lambda_function_name"] == FUNCTION_NAME
    assert refresh.call_args.args[0]["deployed_version"] == "s3#1.1.0"
    # The settings already satisfy 1.1.0, so the connector record keeps its config.
    repository.update_connector.assert_not_called()
    repository.update_connector_version.assert_called_once_with(
        CONNECTOR_ID, "s3#1.1.0", USER_ID, "s3#1.0.0", TENANT_ID
    )
    repository.increment_deployment_count.assert_called_once_with("s3", "1.1.0")


def test_an_s3_1_1_0_connector_rolls_back_to_1_0_0_in_place() -> None:
    repository = MagicMock()
    repository.get_connector.return_value = {
        **_s3_1_0_0_connector(),
        "deployed_version": "s3#1.1.0",
    }
    repository.get_previous_versions.return_value = [
        _models.PreviousVersion(
            version="s3#1.0.0", deployed_at="2026-12-09T00:00:00Z", deployed_by="u"
        )
    ]
    repository.get_version_from_catalog.return_value = _catalog_entry("1.0.0", "initial-digest")
    lambda_client = _successful_lambda_client()

    _rollback_with(repository, lambda_client, MagicMock(return_value=True))

    lambda_client.update_function_code.assert_called_once_with(
        FunctionName=FUNCTION_NAME,
        S3Bucket="artifacts",
        S3Key="connectors/s3/1.0.0/initial-digest/handler.zip",
    )
    assert _lambda_calls(lambda_client) <= IN_PLACE_LAMBDA_CALLS
    repository.update_connector.assert_not_called()
    repository.update_connector_version.assert_called_once_with(
        CONNECTOR_ID, "s3#1.0.0", USER_ID, "s3#1.1.0", TENANT_ID
    )
