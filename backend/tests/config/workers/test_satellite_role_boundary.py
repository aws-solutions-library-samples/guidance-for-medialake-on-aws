"""The satellite manager creates its same-account redrive role under a boundary.

IAM lets the manager create the redrive role, or add a policy to it, only when the
role carries ``SATELLITE_ROLE_BOUNDARY_ARN`` (spec: runtime-role-boundaries). These
tests pin the call order that makes that hold for new and existing roles, check
the redrive policy against the boundary document CDK deploys, and keep the
unwired satellite provisioners (which would need the boundary extended) unwired.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from tests._support.iam_policy_subset import assert_allowed, render

_CONFIG_SRC = Path(__file__).resolve().parents[3] / "src" / "config"
if str(_CONFIG_SRC) not in sys.path:
    sys.path.insert(0, str(_CONFIG_SRC))

import workers.satellite_manager.provision as prov  # noqa: E402
import workers.satellite_manager.satellite_roles as roles  # noqa: E402

ACCOUNT = "111122223333"
REGION = "eu-west-1"
PRIMARY_REGION = "us-east-1"
BUS = "ml-dev-events"
BOUNDARY_ARN = f"arn:aws:iam::{ACCOUNT}:policy/ml-dev-satellite-role-boundary"
ROLE_NAME = "ml-dev-satellite-redrive-role"
TEMPLATE = "backend/src/config/workers/satellite_manager/role_boundary.json"
_SATELLITE_MANAGER = _CONFIG_SRC / "workers" / "satellite_manager"


@pytest.fixture
def clients(monkeypatch):
    monkeypatch.setenv("SATELLITE_ROLE_BOUNDARY_ARN", BOUNDARY_ARN)
    monkeypatch.setattr(prov, "RESOURCE_PREFIX", "ml")
    monkeypatch.setattr(prov, "ENVIRONMENT", "dev")
    monkeypatch.setattr(prov, "PRIMARY_ACCOUNT_ID", ACCOUNT)
    monkeypatch.setattr(prov, "PRIMARY_REGION", PRIMARY_REGION)
    monkeypatch.setattr(prov, "PRIMARY_EVENT_BUS_NAME", BUS)
    iam, lam, s3 = MagicMock(name="iam"), MagicMock(name="lambda"), MagicMock(name="s3")
    lam.create_function.return_value = {"FunctionArn": "arn:fn"}
    by_service = {"iam": iam, "lambda": lam, "s3": s3}
    monkeypatch.setattr(prov, "_boto_client", lambda service, *_a, **_k: by_service[service])
    return iam


def _already_exists():
    return ClientError({"Error": {"Code": "EntityAlreadyExists", "Message": "x"}}, "CreateRole")


def _deploy(credentials=None):
    with patch.object(prov, "register_role") as register, patch("time.sleep"):
        prov.deploy_redrive_lambda(REGION, ACCOUNT, "bucket", {}, credentials)
    return register


def test_a_new_same_account_role_is_created_with_the_boundary_and_registered(clients):
    register = _deploy()
    assert clients.create_role.call_args.kwargs["PermissionsBoundary"] == BOUNDARY_ARN
    clients.put_role_permissions_boundary.assert_not_called()
    register.assert_called_once_with(
        ROLE_NAME, f"arn:aws:iam::{ACCOUNT}:role/{ROLE_NAME}", BOUNDARY_ARN, ACCOUNT
    )


def test_an_existing_role_gets_the_boundary_before_its_policy(clients):
    clients.create_role.side_effect = _already_exists()
    register = _deploy()
    names = [c[0] for c in clients.method_calls]
    assert names.index("put_role_permissions_boundary") < names.index("put_role_policy")
    clients.put_role_permissions_boundary.assert_called_once_with(
        RoleName=ROLE_NAME, PermissionsBoundary=BOUNDARY_ARN
    )
    assert json.loads(clients.put_role_policy.call_args.kwargs["PolicyDocument"]) == (
        prov.redrive_policy_document(ACCOUNT)
    )
    register.assert_called_once()


def _sync(**overrides):
    event = {
        "action": "SYNC",
        "satellite_id": "sat-1",
        "region": REGION,
        "account_id": ACCOUNT,
        "tenant_id": "t-1",
        "sync_type": "all",
        "provisioning_role_arn": None,
        "external_id": None,
        **overrides,
    }
    # The forwarding convergence a regional SYNC also runs is covered in
    # test_satellite_teardown_registration.py.
    with (
        patch.object(prov, "register_role") as register,
        patch.object(prov, "converge_same_account_satellite", return_value="converged"),
    ):
        result = prov.handler(event, MagicMock())
    return result, register


def test_sync_puts_the_boundary_on_a_legacy_redrive_role_before_its_policy(clients):
    result, register = _sync()
    assert result == {"status": "synced", "redrive_role": "converged", "forwarding": "converged"}
    names = [c[0] for c in clients.method_calls]
    assert names.index("put_role_permissions_boundary") < names.index("put_role_policy")
    clients.put_role_permissions_boundary.assert_called_once_with(
        RoleName=ROLE_NAME, PermissionsBoundary=BOUNDARY_ARN
    )
    assert json.loads(clients.put_role_policy.call_args.kwargs["PolicyDocument"]) == (
        prov.redrive_policy_document(ACCOUNT)
    )
    clients.create_role.assert_not_called()
    register.assert_called_once_with(
        ROLE_NAME, f"arn:aws:iam::{ACCOUNT}:role/{ROLE_NAME}", BOUNDARY_ARN, ACCOUNT
    )


def test_sync_without_a_redrive_role_changes_nothing(clients):
    clients.get_role.side_effect = ClientError(
        {"Error": {"Code": "NoSuchEntity", "Message": "x"}}, "GetRole"
    )
    result, register = _sync()
    assert result == {"status": "synced", "redrive_role": "absent", "forwarding": "converged"}
    clients.put_role_permissions_boundary.assert_not_called()
    clients.put_role_policy.assert_not_called()
    register.assert_not_called()


def test_a_cross_account_sync_leaves_iam_alone(clients):
    result, register = _sync(provisioning_role_arn="arn:aws:iam::444455556666:role/p")
    assert result["status"] == "skipped"
    assert clients.method_calls == []
    register.assert_not_called()


def test_cross_account_roles_are_left_to_the_satellite_account(clients, monkeypatch):
    monkeypatch.delenv("SATELLITE_ROLE_BOUNDARY_ARN")
    clients.create_role.side_effect = _already_exists()
    register = _deploy(credentials={"aws_access_key_id": "x"})
    assert "PermissionsBoundary" not in clients.create_role.call_args.kwargs
    clients.put_role_permissions_boundary.assert_not_called()
    clients.put_role_policy.assert_not_called()
    register.assert_not_called()


@pytest.mark.parametrize("value", ["", "not-an-arn", "arn:aws:iam::123:policy/x"])
def test_a_missing_or_malformed_boundary_fails_before_any_iam_call(clients, monkeypatch, value):
    monkeypatch.setenv("SATELLITE_ROLE_BOUNDARY_ARN", value)
    with pytest.raises(roles.SatelliteRoleBoundaryError, match="SATELLITE_ROLE_BOUNDARY_ARN"):
        _deploy()
    assert clients.method_calls == []


def test_the_boundary_allows_everything_the_redrive_role_is_granted(clients):
    boundary = render(
        TEMPLATE,
        {
            "Account": ACCOUNT,
            "Stem": "ml-dev",
            "PrimaryRegion": PRIMARY_REGION,
            "EventBusName": BUS,
        },
    )
    function = prov._satellite_name("satellite-redrive", ACCOUNT, REGION)
    log_group = f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:/aws/lambda/{function}"
    # AWSLambdaBasicExecutionRole grants these on *; the boundary caps them to the
    # redrive function's own log group, which is all the function writes.
    basic_execution = [
        ("logs:CreateLogGroup", log_group),
        ("logs:CreateLogStream", f"{log_group}:*"),
        ("logs:PutLogEvents", f"{log_group}:*"),
    ]
    assert_allowed(
        boundary, prov.redrive_policy_document(ACCOUNT)["Statement"], extra_needs=basic_execution
    )


def test_a_registration_failure_is_logged_and_does_not_raise(monkeypatch):
    monkeypatch.setenv("CONFIG_TABLE_NAME", "config-table")
    with (
        patch(
            "shared_utilities.runtime_registry.RuntimeResourceRegistry.register",
            side_effect=RuntimeError("table unavailable"),
        ),
        patch.object(roles.logger, "warning") as warning,
    ):
        roles.register_role(ROLE_NAME, "arn:role", BOUNDARY_ARN)
    warning.assert_called_once()


def test_registration_records_the_boundary(monkeypatch):
    monkeypatch.setenv("CONFIG_TABLE_NAME", "config-table")
    with patch("shared_utilities.runtime_registry.RuntimeResourceRegistry.register") as register:
        roles.register_role(ROLE_NAME, "arn:role", BOUNDARY_ARN, ACCOUNT)
    kwargs = register.call_args.kwargs
    assert kwargs["tenant_id"] == "platform"
    assert kwargs["service"] == "config"
    assert kwargs["resource_type"] == "iam_role"
    assert kwargs["permissions_boundary_arn"] == BOUNDARY_ARN


def _imported_modules(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[-1] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[-1])
    return names


@pytest.mark.parametrize("entry", ["handler.py", "provision.py", "decommission.py"])
def test_the_unwired_role_creating_provisioners_stay_unwired(entry):
    """``async_job_provisioner`` and ``observability`` create roles the boundary and the
    manager's IAM grants do not cover. Wiring them in needs both extended first."""
    imported = _imported_modules(_SATELLITE_MANAGER / entry)
    assert not imported & {"async_job_provisioner", "observability"}, (
        f"{entry} now imports a satellite provisioner that creates IAM roles the "
        "satellite role boundary does not cover; extend role_boundary.json and the "
        "manager's IAM statements first (runtime-role-boundaries spec)"
    )
