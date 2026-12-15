"""Tenant-erasure workers of the assets, connectors and notifications stacks.

Each is the subscriber that makes one more domain acknowledge a tenant deletion
(``TenantDeletionRequested`` → queue with a DLQ → worker → ``TenantDataErased``), and each
has silent failure modes a unit test of the handler cannot see: an event pattern that
never matches, a role that cannot delete, an ack the role may not publish (``publish_event``
swallows AccessDenied) and, for the assets worker, a role that reaches a bucket it must not.
Asserted against the synthesized templates (assets, connectors) and the stack source
(notifications, whose stack needs a large prop set to synthesize).
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
from typing import Any

import pytest
from aws_cdk import App, Environment, assertions

from stacks.connector_service_stack import ConnectorServiceStack, ConnectorServiceStackProps
from tests.stacks.test_asset_service_stack import _create_stack as _create_asset_stack

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")

_STACKS = Path(__file__).resolve().parents[2] / "stacks"


def _resources(template: assertions.Template, kind: str) -> dict[str, dict[str, Any]]:
    return template.find_resources(kind)


def _statements(template: assertions.Template, role_marker: str) -> list[dict[str, Any]]:
    """Every policy statement attached to roles whose logical id contains the marker."""
    out: list[dict[str, Any]] = []
    for logical, resource in _resources(template, "AWS::IAM::Policy").items():
        if role_marker in logical:
            out.extend(resource["Properties"]["PolicyDocument"]["Statement"])
    return out


def _flat(value: Any) -> list[str]:
    """Every string in a JSON-ish value, with intrinsic functions expanded to their parts."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _flat(v)]
    if isinstance(value, list):
        return [s for v in value for s in _flat(v)]
    return []


def _function(template: assertions.Template, env_key: str) -> tuple[str, dict[str, Any]]:
    found = [
        (logical, r["Properties"])
        for logical, r in _resources(template, "AWS::Lambda::Function").items()
        if env_key in r["Properties"].get("Environment", {}).get("Variables", {})
        and "ERASURE_QUEUE_URL" in r["Properties"]["Environment"]["Variables"]
    ]
    assert len(found) == 1, [f[0] for f in found]
    return found[0]


def _mentions_deletion_request(template: assertions.Template, queue_marker: str) -> bool:
    """A rule/subscriber for TenantDeletionRequested that delivers to the erasure queue."""
    for resource in template.to_json()["Resources"].values():
        text = json.dumps(resource)
        if "TenantDeletionRequested" in text and queue_marker in text:
            return True
    return False


# --------------------------------------------------------------------------- assets


@pytest.fixture(scope="module")
def assets() -> assertions.Template:
    return _create_asset_stack()


class TestAssetsErasureWorker:
    def test_the_event_reaches_a_queue_the_worker_consumes(self, assets):
        assert _mentions_deletion_request(assets, "TenantErasure")
        names = {
            r["Properties"].get("QueueName", "")
            for r in _resources(assets, "AWS::SQS::Queue").values()
        }
        assert any(n.endswith("assets-tenant-erasure") for n in names)
        assert any(n.endswith("assets-tenant-erasure-dlq") for n in names)

    def test_it_has_its_own_role_and_the_environment_it_reads(self, assets):
        logical, props = _function(assets, "DOWNLOAD_JOBS_TABLE_NAME")
        assert "TenantErasureFn" in logical
        env = props["Environment"]["Variables"]
        for key in (
            "ASSETS_TABLE_NAME",
            "DUPLICATE_REVIEW_TABLE_NAME",
            "DOWNLOAD_JOBS_TABLE_NAME",
            "DERIVED_BUCKET_NAME",
            "DOWNLOADS_BUCKET_NAME",
            "ERASURE_QUEUE_URL",
            "EVENT_BUS_NAME",
        ):
            assert key in env, key
        role = json.dumps(props["Role"])
        assert "TenantErasureFn" in role

    def test_files_are_deleted_only_under_the_tenant_prefixes(self, assets):
        statements = _statements(assets, "TenantErasureFn")
        deletes = [
            s
            for s in statements
            if "s3:DeleteObject" in _as_list(s["Action"])
            and "s3:ListBucket" not in _as_list(s["Action"])
        ]
        resources = [r for s in deletes for r in _flat(s["Resource"])]
        assert resources, "the worker cannot delete anything"
        assert any(r.endswith("/tenant/*") for r in resources)
        assert any(r.endswith("/tenants/*/downloads/*") for r in resources)
        # Never a bucket-wide or connector-bucket grant.
        assert not any(r.endswith("/*") and "tenant" not in r for r in resources), resources
        lists = [s for s in statements if "s3:ListBucket" in _as_list(s["Action"])]
        assert lists and all(s.get("Condition") for s in lists), "ListBucket must be prefix-scoped"

    def test_it_can_publish_the_ack(self, assets):
        actions = {a for s in _statements(assets, "TenantErasureFn") for a in _as_list(s["Action"])}
        assert "events:PutEvents" in actions

    def test_it_can_continue_itself(self, assets):
        actions = {a for s in _statements(assets, "TenantErasureFn") for a in _as_list(s["Action"])}
        assert "sqs:SendMessage" in actions

    def test_it_holds_no_other_service_s_write_grants(self, assets):
        actions = {a for s in _statements(assets, "TenantErasureFn") for a in _as_list(s["Action"])}
        assert not {a for a in actions if a.startswith(("lambda:", "iam:", "sts:"))}
        assert "s3:PutObject" not in actions and "s3:GetObject" not in actions


def _as_list(value: Any) -> list[str]:
    return value if isinstance(value, list) else [value]


# ------------------------------------------------------------------------ connectors


@pytest.fixture(scope="module")
def connectors() -> assertions.Template:
    app = App(context={"environment": "dev"})
    stack = ConnectorServiceStack(
        app,
        "TestConnectorErasureStack",
        props=ConnectorServiceStackProps(
            environment="dev", event_bus_name="test-events", resource_prefix="ml2"
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


class TestConnectorsErasureWorker:
    def test_the_event_reaches_a_queue_the_worker_consumes(self, connectors):
        assert _mentions_deletion_request(connectors, "TenantErasureSubscription")
        names = {
            r["Properties"].get("QueueName", "")
            for r in _resources(connectors, "AWS::SQS::Queue").values()
        }
        assert any(n.endswith("connectors-tenant-erasure") for n in names)
        assert any(n.endswith("connectors-tenant-erasure-dlq") for n in names)

    def test_it_runs_the_erasure_handler_on_the_api_role(self, connectors):
        logical, props = _function(connectors, "CONNECTORS_TABLE")
        assert props["Handler"] == "tenant_erasure_worker.handler"
        assert props["FunctionName"].endswith("connector-tenant-erasure")
        api_roles = {
            json.dumps(p["Role"])
            for _k, r in _resources(connectors, "AWS::Lambda::Function").items()
            for p in [r["Properties"]]
            if p.get("Handler") == "handler.handler"
            and "Connector Service API" in str(p.get("Description", ""))
        }
        assert json.dumps(props["Role"]) in api_roles, "must share the API role"

    def test_the_shared_role_can_publish_the_ack_and_continue(self, connectors):
        actions = {
            a
            for r in _resources(connectors, "AWS::IAM::Policy").values()
            for s in r["Properties"]["PolicyDocument"]["Statement"]
            for a in _as_list(s["Action"])
        }
        assert {"events:PutEvents", "sqs:SendMessage"} <= actions

    def test_only_the_sync_job_eraser_deletes_sync_job_rows(self, connectors):
        """The shared API role only queues work and updates job rows; the delete is its own
        function on its own role, scoped to the sync-job table and its connector index."""
        deleters = [
            (logical, s)
            for logical, r in _resources(connectors, "AWS::IAM::Policy").items()
            for s in r["Properties"]["PolicyDocument"]["Statement"]
            if {"dynamodb:BatchWriteItem", "dynamodb:DeleteItem"} & set(_as_list(s["Action"]))
            and "SyncJobTable" in json.dumps(s["Resource"])
        ]
        eraser = [(lg, s) for lg, s in deleters if "SyncJobEraser" in lg]
        assert len(eraser) == 1, [lg for lg, _ in deleters]
        assert {"dynamodb:Query", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem"} == set(
            _as_list(eraser[0][1]["Action"])
        )
        assert not any("*" in r.replace("/index/GSI1", "") for r in _flat(eraser[0][1]["Resource"]))
        # No other role (the API, the sync workers' other roles aside) gained a delete here.
        assert not [lg for lg, _ in deleters if "SyncJobEraser" not in lg and "ApiRole" in lg]

    def test_the_eraser_role_holds_every_call_the_eraser_makes(self, connectors):
        """Live, the eraser read each job's INFO row with no GetItem grant: AccessDenied, and
        tenant erasure retried forever for every tenant that had a sync job."""
        granted: set[str] = set()
        for logical, r in _resources(connectors, "AWS::IAM::Policy").items():
            if "SyncJobEraser" not in logical:
                continue
            for s in r["Properties"]["PolicyDocument"]["Statement"]:
                granted |= set(_as_list(s["Action"]))
        source = (
            _STACKS.parents[1] / "backend" / "src" / "connectors" / "api" / "sync_job_eraser.py"
        ).read_text(encoding="utf-8")
        needed = {
            "table.get_item(": "dynamodb:GetItem",
            "table.update_item(": "dynamodb:UpdateItem",
            "table.query(": "dynamodb:Query",
            "batch.delete_item(": "dynamodb:BatchWriteItem",
            "lambda_client.delete_function(": "lambda:DeleteFunction",
            "s3control.update_job_status(": "s3:UpdateJobStatus",
        }
        missing = [
            action for call, action in needed.items() if call in source and action not in granted
        ]
        assert not missing, missing

    def test_the_erasure_worker_invokes_the_eraser_and_the_api_role_cannot_delete(self, connectors):
        _logical, props = _function(connectors, "CONNECTORS_TABLE")
        env = props["Environment"]["Variables"]
        assert "SyncJobEraser" in json.dumps(env["SYNC_JOB_ERASER_FUNCTION"])
        eraser = [
            r["Properties"]
            for r in _resources(connectors, "AWS::Lambda::Function").values()
            if r["Properties"].get("Handler") == "sync_job_eraser.handler"
        ]
        assert len(eraser) == 1
        assert json.dumps(eraser[0]["Role"]) != json.dumps(props["Role"])


# --------------------------------------------------------------------- notifications

_NOTIFICATIONS = ast.parse((_STACKS / "notifications_stack.py").read_text(encoding="utf-8"))


def _fn(name: str) -> ast.FunctionDef:
    for node in ast.walk(_NOTIFICATIONS):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    pytest.fail(f"no {name}() in notifications_stack.py")


def _literals(node: ast.AST) -> set[str]:
    return {
        n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }


class TestNotificationsErasureWorker:
    def _subscription(self) -> ast.Call:
        for node in ast.walk(_NOTIFICATIONS):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "_subscribe"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == "TenantErasureSubscription"
            ):
                return node
        pytest.fail("no _subscribe('TenantErasureSubscription') in notifications_stack.py")

    def test_it_matches_the_tenant_deletion_request_only(self):
        pattern = next(
            kw.value for kw in self._subscription().keywords if kw.arg == "event_pattern"
        )
        assert {"media-lake.tenants", "TenantDeletionRequested"} <= _literals(pattern)
        assert "CommentCreated" not in _literals(pattern)

    def test_the_handler_names_the_module_that_exists(self):
        factory = _fn("_create_tenant_erasure_lambda")
        assert "tenant_erasure_handler.handler" in _literals(factory)
        module = (
            _STACKS.parents[1] / "backend" / "src" / "notifications" / "tenant_erasure_handler.py"
        )
        assert module.exists()

    def test_it_has_its_own_role_and_can_publish_the_ack(self):
        factory = _fn("_create_tenant_erasure_lambda")
        keywords = {
            kw.arg
            for node in ast.walk(factory)
            if isinstance(node, ast.Call)
            for kw in node.keywords
        }
        assert "role" not in keywords, "must not share the bridges' role"
        assert "events:PutEvents" in _literals(factory)
        assert "NOTIFICATIONS_TABLE_NAME" in _literals(factory)

    def test_the_erasure_queue_url_reaches_the_function(self):
        source = (_STACKS / "notifications_stack.py").read_text(encoding="utf-8")
        assert '"ERASURE_QUEUE_URL"' in source
        assert "grant_send_messages(self._tenant_erasure_lambda)" in source
