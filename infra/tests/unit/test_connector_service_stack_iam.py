"""Unit tests for ConnectorServiceStack IAM policies (Gaps 1, 2, 7, 9).

Validates that the CDK stack includes the required IAM policies
for EventBridge, SQS, S3, and Scheduler.

"""

import fnmatch
import os
import sys
from pathlib import Path

os.environ["POWERTOOLS_TRACE_DISABLED"] = "true"
os.environ["POWERTOOLS_DEV"] = "true"
os.environ["POWERTOOLS_LOG_LEVEL"] = "DEBUG"
os.environ["POWERTOOLS_METRICS_NAMESPACE"] = "test"
os.environ["POWERTOOLS_SERVICE_NAME"] = "test"
os.environ.setdefault("CDK_DEFAULT_ACCOUNT", "123456789012")
os.environ.setdefault("CDK_DEFAULT_REGION", "us-east-1")

import pytest

infrastructure_root = Path(__file__).parent.parent.parent
sys.path.insert(0, str(infrastructure_root))

from aws_cdk import App, Environment, assertions  # noqa: E402

from stacks.connector_service_stack import (  # noqa: E402
    ConnectorServiceStack,
    ConnectorServiceStackProps,
)


@pytest.fixture
def template():
    """Synthesize the stack and return a Template for assertions."""
    app = App(
        context={
            "environment": "dev",
        }
    )
    stack = ConnectorServiceStack(
        app,
        "TestConnectorStack",
        props=ConnectorServiceStackProps(
            environment="dev",
            event_bus_name="test-events",
            resource_prefix="ml2",
            deploy_api=False,  # Skip API deployment to avoid SSM lookups
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


@pytest.fixture
def api_template():
    """Synthesize the stack WITH the API Lambda (deploy_api=True).

    Exercises the Connectors API Lambda path where ASSET_API_EXECUTE_ARN is consumed
    and locks the breaking change (no shared ConnectorLambdaRole, no PassRole
    backward-compat, scoped role only).
    """
    app = App(context={"environment": "dev"})
    stack = ConnectorServiceStack(
        app,
        "TestConnectorApiStack",
        props=ConnectorServiceStackProps(
            environment="dev",
            event_bus_name="test-events",
            resource_prefix="ml2",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


class TestConnectorLambdaRoleRemoved:
    """The shared ConnectorLambdaRole and shared-Lambda fallback are removed."""

    def test_no_shared_connector_lambda_role(self, api_template):
        roles = api_template.find_resources("AWS::IAM::Role")
        shared = [
            rid
            for rid, r in roles.items()
            if r.get("Properties", {}).get("RoleName") == "ml2-dev-connector-lambda-role"
        ]
        assert not shared, f"shared ConnectorLambdaRole should be removed, found {shared}"

    def test_checksum_compute_queue_and_worker_exist(self, api_template):
        """The async CRC64NVME compute queue + heavy worker are provisioned."""
        queues = api_template.find_resources("AWS::SQS::Queue")
        names = [q.get("Properties", {}).get("QueueName", "") for q in queues.values()]
        assert any("checksum-compute" in n and "dlq" not in n for n in names)
        # The API Lambda advertises the compute queue URL to per-connector Workers.
        funcs = api_template.find_resources("AWS::Lambda::Function")
        api_envs = [
            f.get("Properties", {}).get("Environment", {}).get("Variables", {})
            for f in funcs.values()
        ]
        assert any("CHECKSUM_COMPUTE_QUEUE_URL" in e for e in api_envs)

    def test_checksum_worker_can_decrypt_what_it_reads_but_only_via_s3(self, api_template):
        """GetObject on an SSE-KMS object needs kms:Decrypt; without it every object in
        the core-CMK uploads bucket failed with AccessDenied and was never hashed."""
        statements = [
            s
            for p in api_template.find_resources("AWS::IAM::Policy").values()
            for s in p["Properties"]["PolicyDocument"]["Statement"]
            if s.get("Sid") == "DecryptObjectsBeingHashed"
        ]
        assert len(statements) == 1, statements
        (stmt,) = statements
        assert stmt["Action"] == "kms:Decrypt"
        assert stmt["Condition"] == {
            "StringEquals": {"kms:ViaService": "s3.us-east-1.amazonaws.com"}
        }

    def test_api_lambda_env_has_asset_api_execute_arn_not_shared_role(self, api_template):
        funcs = api_template.find_resources("AWS::Lambda::Function")
        # The Connectors API Lambda is uniquely identified by VERSION_TABLE +
        # ARTIFACT_BUCKET (workers/sync/health do not carry both).
        all_envs = [
            f.get("Properties", {}).get("Environment", {}).get("Variables", {})
            for f in funcs.values()
        ]
        api_envs = [e for e in all_envs if {"VERSION_TABLE", "ARTIFACT_BUCKET"}.issubset(e)]
        assert api_envs, "Connectors API Lambda not found"
        env = api_envs[0]
        assert "ASSET_API_EXECUTE_ARN" in env
        # The TAMS 1.0.0 feature switch went with that connector.
        assert "TAMS_CONNECTOR_ENABLED" not in env
        assert "CONNECTOR_LAMBDA_ROLE_ARN" not in env
        assert "INGEST_LAMBDA_ARN" not in env

    def test_satellites_are_read_through_the_config_api_not_its_table(self, api_template):
        """The connectors domain must not read the config domain's table; the
        tenant's satellites come from GET /config/settings/regions."""
        statements = [
            s
            for p in api_template.find_resources("AWS::IAM::Policy").values()
            for s in p["Properties"]["PolicyDocument"]["Statement"]
        ]
        assert not [s for s in statements if "-config" in str(s.get("Resource"))]
        invoke = [
            str(s["Resource"])
            for s in statements
            if "execute-api:Invoke"
            in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
        ]
        assert any("/v1/GET/config/settings/regions" in r for r in invoke)
        assert any("/v1/GET/assets/by-location" in r for r in invoke)
        envs = [
            f.get("Properties", {}).get("Environment", {}).get("Variables", {})
            for f in api_template.find_resources("AWS::Lambda::Function").values()
        ]
        assert not any("CONFIG_TABLE" in e for e in envs)


class TestConnectorTableCreation:
    """Tests that DynamoDB tables are created."""

    def test_connectors_table_exists(self, template):
        # connectors + human-review + sync-jobs
        template.resource_count_is("AWS::DynamoDB::GlobalTable", 3)

    def test_tables_have_point_in_time_recovery(self, template):
        # AWS::DynamoDB::GlobalTable carries PITR per-replica, not at the top level.
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "Replicas": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {
                                "PointInTimeRecoverySpecification": {
                                    "PointInTimeRecoveryEnabled": True,
                                }
                            }
                        )
                    ]
                )
            },
        )


def _actions(statement: dict) -> list[str]:
    actions = statement.get("Action", [])
    return actions if isinstance(actions, list) else [actions]


def _resources(statement: dict) -> list[object]:
    resources = statement.get("Resource", [])
    return resources if isinstance(resources, list) else [resources]


def _statements_of(template, *, env_has: set[str]) -> list[dict]:
    """Every policy statement on the role of the functions whose environment matches."""
    functions = [
        f["Properties"]
        for f in template.find_resources("AWS::Lambda::Function").values()
        if env_has <= set(f["Properties"].get("Environment", {}).get("Variables", {}))
    ]
    roles = {f["Role"]["Fn::GetAtt"][0] for f in functions}
    assert len(roles) == 1, roles
    (role_id,) = roles
    # A role whose inline policy outgrows its limit spills the rest into a managed
    # policy attached to the same role.
    return [
        statement
        for resource_type in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy")
        for policy in template.find_resources(resource_type).values()
        if {"Ref": role_id} in policy["Properties"].get("Roles", [])
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
    ]


class TestScheduledFullSync:
    """A connector's ``fullSyncSchedule`` is a Scheduler schedule that starts the sync
    engine through a role it is passed. SCHEDULER_ROLE_ARN was left empty, so every
    schedule was refused."""

    ROLE_NAME = "ml2-dev-connector-scheduler-sync"
    PROVISIONERS = {"VERSION_TABLE", "ARTIFACT_BUCKET"}

    def _sync_role(self, api_template) -> tuple[str, dict]:
        roles = api_template.find_resources("AWS::IAM::Role")
        matching = [
            (rid, r["Properties"])
            for rid, r in roles.items()
            if r.get("Properties", {}).get("RoleName") == self.ROLE_NAME
        ]
        assert len(matching) == 1, matching
        return matching[0]

    @staticmethod
    def _sync_engine_arn(api_template) -> dict:
        (engine_id,) = [
            rid
            for rid, f in api_template.find_resources("AWS::Lambda::Function").items()
            if {"REPORTS_BUCKET", "BATCH_ROLE_ARN"}
            <= set(f["Properties"].get("Environment", {}).get("Variables", {}))
        ]
        return {"Fn::GetAtt": [engine_id, "Arn"]}

    def test_only_this_accounts_default_schedule_group_assumes_it(self, api_template):
        _, props = self._sync_role(api_template)
        (statement,) = props["AssumeRolePolicyDocument"]["Statement"]
        assert statement["Action"] == "sts:AssumeRole"
        assert statement["Principal"] == {"Service": "scheduler.amazonaws.com"}
        assert statement["Condition"] == {
            "StringEquals": {"aws:SourceAccount": "123456789012"},
            "ArnEquals": {
                "aws:SourceArn": "arn:aws:scheduler:us-east-1:123456789012:schedule-group/default"
            },
        }

    def test_it_starts_the_sync_engine_and_nothing_else(self, api_template):
        role_id, props = self._sync_role(api_template)
        statements = [
            statement
            for policy in api_template.find_resources("AWS::IAM::Policy").values()
            if {"Ref": role_id} in policy["Properties"].get("Roles", [])
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        ]
        assert statements == [
            {
                "Action": "lambda:InvokeFunction",
                "Effect": "Allow",
                "Resource": self._sync_engine_arn(api_template),
            }
        ]
        assert not props.get("ManagedPolicyArns")

    def test_every_function_that_applies_a_schedule_is_given_it(self, api_template):
        role_id, _ = self._sync_role(api_template)
        functions = [
            f["Properties"]
            for f in api_template.find_resources("AWS::Lambda::Function").values()
            if self.PROVISIONERS.issubset(
                f["Properties"].get("Environment", {}).get("Variables", {})
            )
        ]
        # The API (PATCH, create) and the provisioning worker (create, settings
        # migration) both run apply_full_sync_schedule.
        handlers = sorted(f["Handler"] for f in functions)
        # The tenant erasure worker tears connectors down with the same code, so it
        # carries the same provisioning environment.
        assert handlers == [
            "handler.handler",
            "provisioning_worker.handler",
            "tenant_erasure_worker.handler",
        ]
        for function in functions:
            env = function["Environment"]["Variables"]
            assert env["SCHEDULER_ROLE_ARN"] == {"Fn::GetAtt": [role_id, "Arn"]}
            assert env["SYNC_LAMBDA_ARN"] == self._sync_engine_arn(api_template)

    def test_the_provisioners_may_hand_it_to_scheduler(self, api_template):
        statements = _statements_of(api_template, env_has=self.PROVISIONERS)
        role_arn = f"arn:aws:iam::123456789012:role/{self.ROLE_NAME}"
        assert any(
            "iam:PassRole" in _actions(s)
            and s.get("Effect") == "Allow"
            and any(isinstance(r, str) and fnmatch.fnmatchcase(role_arn, r) for r in _resources(s))
            for s in statements
        )
        schedule = (
            "arn:aws:scheduler:us-east-1:123456789012:schedule/default/"
            "ml2-dev-connector-abcd1234-sync"
        )
        for action in ("scheduler:CreateSchedule", "scheduler:DeleteSchedule"):
            assert any(
                action in _actions(s)
                and any(
                    isinstance(r, str) and fnmatch.fnmatchcase(schedule, r) for r in _resources(s)
                )
                for s in statements
            ), action


class TestPollConnectors:
    """A ``poll`` connector (live-source, e.g. TAMS 1.0.0) is a worker a Scheduler
    schedule ticks every minute through ONE shared role, and the sources API / read
    route call that worker directly."""

    ROLE_NAME = "ml2-dev-connector-scheduler-tick"
    PROVISIONERS = {"VERSION_TABLE", "ARTIFACT_BUCKET"}
    WORKER = "arn:aws:lambda:us-east-1:123456789012:function:ml2-dev-connector-abcd1234-poll"

    def _tick_role(self, api_template) -> tuple[str, dict]:
        roles = api_template.find_resources("AWS::IAM::Role")
        matching = [
            (rid, r["Properties"])
            for rid, r in roles.items()
            if r.get("Properties", {}).get("RoleName") == self.ROLE_NAME
        ]
        assert len(matching) == 1, matching
        return matching[0]

    def test_only_this_accounts_default_schedule_group_assumes_it(self, api_template):
        _, props = self._tick_role(api_template)
        (statement,) = props["AssumeRolePolicyDocument"]["Statement"]
        assert statement["Action"] == "sts:AssumeRole"
        assert statement["Principal"] == {"Service": "scheduler.amazonaws.com"}
        assert statement["Condition"] == {
            "StringEquals": {"aws:SourceAccount": "123456789012"},
            "ArnEquals": {
                "aws:SourceArn": "arn:aws:scheduler:us-east-1:123456789012:schedule-group/default"
            },
        }

    def test_it_invokes_connector_functions_and_nothing_else(self, api_template):
        role_id, props = self._tick_role(api_template)
        statements = [
            statement
            for policy in api_template.find_resources("AWS::IAM::Policy").values()
            if {"Ref": role_id} in policy["Properties"].get("Roles", [])
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        ]
        assert statements == [
            {
                "Action": "lambda:InvokeFunction",
                "Effect": "Allow",
                "Resource": "arn:aws:lambda:us-east-1:123456789012:function:ml2-dev-connector-*",
            }
        ]
        assert not props.get("ManagedPolicyArns")

    def test_the_api_and_the_provisioning_worker_know_the_tick_role(self, api_template):
        role_id, _ = self._tick_role(api_template)
        functions = [
            f["Properties"]
            for f in api_template.find_resources("AWS::Lambda::Function").values()
            if self.PROVISIONERS.issubset(
                f["Properties"].get("Environment", {}).get("Variables", {})
            )
        ]
        assert sorted(f["Handler"] for f in functions) == [
            "handler.handler",
            "provisioning_worker.handler",
            "tenant_erasure_worker.handler",
        ]
        for function in functions:
            env = function["Environment"]["Variables"]
            assert env["CONNECTOR_TICK_ROLE_ARN"] == {"Fn::GetAtt": [role_id, "Arn"]}
            assert "INTEGRATION_API_EXECUTE_ARN" in env
            assert env["INTEGRATIONS_CMK_ARN"] == ""

    def _allows(self, statements, action: str, resource: str) -> bool:
        return any(
            action in _actions(s)
            and s.get("Effect") == "Allow"
            and not s.get("Condition")
            and any(isinstance(r, str) and fnmatch.fnmatchcase(resource, r) for r in _resources(s))
            for s in statements
        )

    def test_the_api_may_hand_the_tick_role_to_scheduler(self, api_template):
        statements = _statements_of(api_template, env_has=self.PROVISIONERS)
        role_arn = f"arn:aws:iam::123456789012:role/{self.ROLE_NAME}"
        assert self._allows(statements, "iam:PassRole", role_arn)
        schedule = (
            "arn:aws:scheduler:us-east-1:123456789012:schedule/default/"
            "ml2-dev-connector-abcd1234-tick"
        )
        for action in (
            "scheduler:CreateSchedule",
            "scheduler:UpdateSchedule",
            "scheduler:DeleteSchedule",
        ):
            assert self._allows(statements, action, schedule), action

    def test_the_api_may_call_a_connector_worker(self, api_template):
        statements = _statements_of(api_template, env_has=self.PROVISIONERS)
        assert self._allows(statements, "lambda:InvokeFunction", self.WORKER)
        # ...but not an arbitrary function of the account.
        assert not self._allows(
            statements,
            "lambda:InvokeFunction",
            "arn:aws:lambda:us-east-1:123456789012:function:someone-else",
        )

    def test_the_api_may_provision_a_poll_worker(self, api_template):
        statements = _statements_of(api_template, env_has=self.PROVISIONERS)
        for action in (
            "lambda:CreateFunction",
            "lambda:DeleteFunction",
            "lambda:GetFunction",
            "lambda:PutFunctionEventInvokeConfig",
            "lambda:DeleteFunctionEventInvokeConfig",
            "lambda:PutFunctionConcurrency",
        ):
            assert self._allows(statements, action, self.WORKER), action
        role = "arn:aws:iam::123456789012:role/ml2-dev-connector-abcd1234-role"
        for action in ("iam:TagRole", "iam:GetRole"):
            assert self._allows(statements, action, role), action
        # Creating or widening the worker's role is allowed only under the connector
        # permissions boundary, so those grants carry the boundary condition.
        for action in ("iam:CreateRole", "iam:PutRolePolicy"):
            assert any(
                action in _actions(s)
                and s.get("Effect") == "Allow"
                and "iam:PermissionsBoundary" in str(s.get("Condition"))
                and any(isinstance(r, str) and fnmatch.fnmatchcase(role, r) for r in _resources(s))
                for s in statements
            ), action


class TestNoCutStorePurge:
    """The TAMS pipelines' ``derived-source-purge`` node deletes a purged derived asset's
    own store Source (live-source); the connectors service no
    longer consumes ``AssetPermanentlyDeleted`` (the CDK-owned consumer is gone)."""

    def test_no_connectors_consumer_of_permanent_deletion(self, api_template):
        functions = [
            f["Properties"].get("FunctionName")
            for f in api_template.find_resources("AWS::Lambda::Function").values()
        ]
        assert "ml2-dev-connector-cut-store-purge" not in functions
        rules = [
            r["Properties"]
            for r in api_template.find_resources("AWS::Events::Rule").values()
            if r["Properties"].get("EventPattern", {}).get("detail-type")
            == ["AssetPermanentlyDeleted"]
        ]
        assert rules == []


class TestWebhookModeKeyIsolation:
    """Webhook mode (live TAMS sources): the connectors API role creates each connector's
    key secret and attaches its resource policy, but must never read or write the key
    (spec live-source-tams-webhooks, residual and). Its
    ``PutResourcePolicy`` is the one residual path to a key, so the absence of
    ``GetSecretValue``, ``PutSecretValue`` and ``UpdateSecret`` is pinned here."""

    PROVISIONERS = {"VERSION_TABLE", "ARTIFACT_BUCKET"}
    KEY = (
        "arn:aws:secretsmanager:us-east-1:123456789012:secret:"
        "ml2-dev/tenant-a/connector/c0ffee12-3456-4789-abcd-ef0123456789/webhook-key-AbC123"
    )

    @staticmethod
    def _matches(pattern: str, value: str) -> bool:
        return fnmatch.fnmatchcase(value, pattern)

    def test_the_api_role_can_never_read_or_write_a_connector_key(self, api_template):
        statements = _statements_of(api_template, env_has=self.PROVISIONERS)
        for action in (
            "secretsmanager:GetSecretValue",
            "secretsmanager:PutSecretValue",
            "secretsmanager:UpdateSecret",
        ):
            allowed = [
                s
                for s in statements
                if s.get("Effect") == "Allow"
                and any(self._matches(a, action) for a in _actions(s))
                and any(isinstance(r, str) and self._matches(r, self.KEY) for r in _resources(s))
            ]
            assert not allowed, (action, allowed)

    def test_the_api_and_the_provisioning_worker_know_the_ingress_role_name(self, api_template):
        from constants import WebhooksService

        expected = WebhooksService.ingress_role_name("ml2", "dev")
        assert expected == "ml2-dev-webhooks-ingress"
        functions = [
            f["Properties"]
            for f in api_template.find_resources("AWS::Lambda::Function").values()
            if self.PROVISIONERS.issubset(
                f["Properties"].get("Environment", {}).get("Variables", {})
            )
        ]
        assert sorted(f["Handler"] for f in functions) == [
            "handler.handler",
            "provisioning_worker.handler",
            "tenant_erasure_worker.handler",
        ]
        for function in functions:
            assert function["Environment"]["Variables"]["WEBHOOKS_INGRESS_ROLE_NAME"] == expected

    def test_the_api_role_manages_connector_key_secrets_and_nothing_more(self, api_template):
        statements = _statements_of(api_template, env_has=self.PROVISIONERS)
        managing = [
            s
            for s in statements
            if s.get("Effect") == "Allow" and "secretsmanager:CreateSecret" in _actions(s)
        ]
        assert len(managing) == 1, managing
        (statement,) = managing
        assert sorted(_actions(statement)) == [
            "secretsmanager:CreateSecret",
            "secretsmanager:DeleteSecret",
            "secretsmanager:DescribeSecret",
            "secretsmanager:PutResourcePolicy",
            "secretsmanager:RestoreSecret",
            "secretsmanager:TagResource",
        ]
        (resource,) = _resources(statement)
        # A literal string, so the absence test above really examines it.
        assert resource == (
            "arn:aws:secretsmanager:us-east-1:123456789012:secret:"
            "ml2-dev/*/connector/*/webhook-key-*"
        )
        assert self._matches(resource, self.KEY)
        generating = [s for s in statements if "secretsmanager:GetRandomPassword" in _actions(s)]
        assert [_resources(s) for s in generating] == [["*"]]
        assert _actions(generating[0]) == ["secretsmanager:GetRandomPassword"]

    def test_the_api_knows_where_to_dispatch_activation_and_whether_hooks_exist(self, api_template):
        functions = [
            f["Properties"]
            for f in api_template.find_resources("AWS::Lambda::Function").values()
            if self.PROVISIONERS.issubset(
                f["Properties"].get("Environment", {}).get("Variables", {})
            )
        ]
        names = {f["FunctionName"] for f in functions if isinstance(f.get("FunctionName"), str)}
        assert "ml2-dev-connector-provisioning" in names
        for function in functions:
            variables = function["Environment"]["Variables"]
            assert variables["CONNECTOR_PROVISIONING_FUNCTION"] == "ml2-dev-connector-provisioning"
            assert variables["WEBHOOKS_BASE_URL_PARAMETER"] == "/ml2/dev/webhooks/base-url"
        statements = _statements_of(api_template, env_has=self.PROVISIONERS)
        reads = [s for s in statements if "ssm:GetParameter" in _actions(s)]
        assert any(
            _resources(s)
            == ["arn:aws:ssm:us-east-1:123456789012:parameter/ml2/dev/webhooks/base-url"]
            for s in reads
        ), reads
