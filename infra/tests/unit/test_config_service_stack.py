"""CDK tests for ConfigServiceStack.

Tests that the Config Service stack correctly:
- Creates a DynamoDB table with streams and PITR
- Creates Config API Lambda with correct handler
- Initializes default tenant and system collection types
- Creates API Gateway deployment
- Publishes table name to SSM

"""

import json
import os

import pytest
from aws_cdk import App, Environment, assertions

from stacks.config_service_stack import ConfigServiceStack, ConfigServiceStackProps


@pytest.fixture
def app():
    return App()


@pytest.fixture
def env():
    return Environment(account="123456789012", region="us-east-1")


@pytest.fixture(autouse=True)
def _infrastructure_symlink():
    """Create symlink so entry paths resolve from test CWD."""
    symlink_path = os.path.join(os.getcwd(), "backend")
    created = False
    if not os.path.exists(symlink_path):
        os.makedirs(symlink_path, exist_ok=True)
        src_symlink = os.path.join(symlink_path, "src")
        if not os.path.exists(src_symlink):
            os.symlink(os.path.join("..", "backend", "src"), src_symlink)
            created = True
    yield
    if created:
        src_symlink = os.path.join(symlink_path, "src")
        if os.path.islink(src_symlink):
            os.unlink(src_symlink)
        if os.path.isdir(symlink_path) and not os.listdir(symlink_path):
            os.rmdir(symlink_path)


def _create_stack(
    app: App,
    env: Environment,
    environment: str = "dev",
    resource_prefix: str = "medialake",
) -> ConfigServiceStack:
    return ConfigServiceStack(
        app,
        f"TestConfigService-{environment}",
        props=ConfigServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name="test-events",
        ),
        env=env,
    )


class TestConfigTable:
    """The Config Service stack SHALL create a DynamoDB table."""

    def test_table_has_pk_sk_keys(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "KeySchema": [
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                "BillingMode": "PAY_PER_REQUEST",
            },
        )

    def test_table_has_pitr(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "Replicas": [
                    assertions.Match.object_like(
                        {"PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": True}}
                    )
                ],
            },
        )

    def test_table_has_streams(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "StreamSpecification": {
                    "StreamViewType": "NEW_AND_OLD_IMAGES",
                },
            },
        )

    def test_table_name_follows_convention(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"TableName": "medialake-dev-config"},
        )

    def test_table_name_ssm_parameter(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/medialake/dev/config/table-name",
                "Type": "String",
            },
        )


class TestConfigApiLambda:
    """The Config Service stack SHALL create a Lambda for /config."""

    def test_lambda_created_with_config_handler(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "handler.handler",
                "Environment": {
                    "Variables": assertions.Match.object_like({"RESOURCE_NAME": "config"}),
                },
            },
        )

    def test_lambda_has_dynamodb_permissions(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        policies = template.find_resources("AWS::IAM::Policy")
        dynamodb_actions = {"dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:Query"}
        found = any(
            any(
                dynamodb_actions.issubset(set(stmt.get("Action", [])))
                for stmt in p.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            )
            for p in policies.values()
        )
        assert found, "Expected IAM policy with DynamoDB read/write permissions"


class TestDefaultInitialization:
    """The Config Service stack SHALL seed the default tenant via the seed registry.

    Seeding moved from inline ``Custom::AWS`` PutItems to a Lambda-backed custom
    resource that drives ``shared_utilities.system_seed_registry`` — the same
    single source of truth the runtime provisioning worker uses. The seeded DATA
    shape (tenant CONFIG row + collection types) is asserted by the shared-layer
    unit tests and the cross-path guardrail
    (``backend/tests/guardrails/test_tenant_seed_registry_guardrail.py``); here we
    assert the stack wires the seed Lambda + custom resource correctly.
    """

    def test_seed_lambda_created(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "medialake-dev-tenant-resources-seed",
                "Handler": "handler.handler",
            },
        )

    def test_seed_custom_resource_has_definitions_hash_and_table(self, app, env):
        """The CR carries a DefinitionsHash (so a definition change re-invokes it)
        and the config table name the handler resolves providers against."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        seed_crs = [
            res
            for res in template.find_resources("AWS::CloudFormation::CustomResource").values()
            if "DefinitionsHash" in res.get("Properties", {})
            and res.get("Properties", {}).get("DefaultTenantId") == "default"
        ]
        # Fall back to the Custom:: prefixed type some CDK versions emit.
        if not seed_crs:
            for res in template.find_resources("Custom::AWS").values():
                props = res.get("Properties", {})
                if "DefinitionsHash" in props:
                    seed_crs.append(res)

        assert seed_crs, "No tenant-resources seed custom resource with DefinitionsHash found"
        props = seed_crs[0]["Properties"]
        assert "CONFIG_TABLE_NAME" in props, "seed CR missing CONFIG_TABLE_NAME property"


class TestApiGatewayIntegration:
    """The Config Service stack SHALL attach /config to the shared API Gateway."""

    def test_api_gateway_resources_created(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        resources = template.find_resources("AWS::ApiGateway::Resource")
        assert len(resources) >= 1, (
            f"Expected at least 1 API Gateway resource, got {len(resources)}"
        )

    def test_proxy_resource_created(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        resources = template.find_resources("AWS::ApiGateway::Resource")
        proxy_resources = [
            r for r in resources.values() if r.get("Properties", {}).get("PathPart") == "{proxy+}"
        ]
        assert len(proxy_resources) == 1, f"Expected 1 proxy resource, got {len(proxy_resources)}"


class TestOutputs:
    """The Config Service stack SHALL create CloudFormation outputs."""

    def test_config_table_name_output(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_output(
            "ConfigTableName",
            {"Description": "Config DynamoDB table name"},
        )

    def test_config_api_function_arn_output(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_output(
            "ConfigApiFunctionArn",
            {"Description": "Config API Lambda function ARN"},
        )


class TestModelLocationGuard:
    """The decommission route and worker read only the attachment index."""

    def test_both_functions_get_the_runtime_table_name_and_an_index_only_query(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)
        functions = template.find_resources("AWS::Lambda::Function")
        with_env = [
            f
            for f in functions.values()
            if (f["Properties"].get("Environment") or {})
            .get("Variables", {})
            .get("MODELS_RUNTIME_TABLE_NAME")
            == "medialake-dev-models-runtime"
        ]
        assert len(with_env) >= 2  # the config API and the satellite manager
        statements = [
            st
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for st in policy["Properties"]["PolicyDocument"]["Statement"]
            if st.get("Sid") == "ModelLocationAttachmentRead"
        ]
        assert len(statements) >= 2
        for st in statements:
            assert st["Action"] == "dynamodb:Query"
            joined = str(st["Resource"])
            assert "table/medialake-dev-models-runtime/index/satellite-attachment-index" in joined


def test_same_account_model_foundations_have_a_deployer_and_stack_grants():
    """Runtime-model locations in this account."""
    import json

    from aws_cdk import App, Environment
    from aws_cdk.assertions import Template

    tpl = Template.from_stack(
        _create_stack(App(), Environment(account="123456789012", region="eu-west-1"))
    ).to_json()
    roles = [
        v
        for v in tpl["Resources"].values()
        if v["Type"] == "AWS::IAM::Role"
        and v["Properties"].get("RoleName") == "medialake-dev-modelctl-foundation-deployer"
    ]
    assert len(roles) == 1
    (role,) = roles
    assert "PermissionsBoundary" not in role["Properties"]
    (trust,) = role["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    assert trust["Principal"] == {"Service": "cloudformation.amazonaws.com"}
    sids = {s["Sid"] for s in role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]}
    # In home's account the deployer may never act in home's region outside IAM and KMS.
    assert "NeverHomeRegion" in sids
    granted = {
        s.get("Sid")
        for v in tpl["Resources"].values()
        if v["Type"] == "AWS::IAM::Policy"
        and "SatelliteRegionManager" in json.dumps(v["Properties"]["Roles"])
        for s in v["Properties"]["PolicyDocument"]["Statement"]
    }
    assert {
        "ModelFoundationStack",
        "PassModelFoundationDeployer",
        "ModelFoundationLookups",
        "ModelFoundationReadsSigningKey",
    } <= granted


def test_the_decommission_guard_can_decrypt_the_runtime_table():
    """The guard reads the runtime table, which the core KMS key encrypts."""
    import json

    from aws_cdk import App, Environment
    from aws_cdk.assertions import Template

    tpl = Template.from_stack(
        _create_stack(App(), Environment(account="123456789012", region="eu-west-1"))
    ).to_json()
    by_sid: dict[str, list[dict]] = {}
    for v in tpl["Resources"].values():
        if v["Type"] == "AWS::IAM::Policy":
            for s in v["Properties"]["PolicyDocument"]["Statement"]:
                by_sid.setdefault(s.get("Sid", ""), []).append(s)
    keys = by_sid["ModelLocationAttachmentKey"]
    # Both the config API and the satellite manager run the guard.
    assert len(keys) == 2
    for s in keys:
        assert s["Action"] == "kms:Decrypt"
        assert json.dumps(s["Condition"]).count("dynamodb.eu-west-1.amazonaws.com") == 1


class TestTenantErasureWorker:
    """``TenantDeletionRequested`` -> queue (DLQ, alarms) -> worker -> ``TenantDataErased``."""

    NAME = "config-tenant-erasure"
    TABLE_ENV = "CONFIG_TABLE_NAME"

    @pytest.fixture
    def template(self, app, env):
        return assertions.Template.from_stack(_create_stack(app, env))

    def _fn(self, template):
        found = [
            (logical, r["Properties"])
            for logical, r in template.find_resources("AWS::Lambda::Function").items()
            if "ERASURE_QUEUE_URL" in r["Properties"].get("Environment", {}).get("Variables", {})
        ]
        assert len(found) == 1, [f[0] for f in found]
        return found[0]

    def _statements(self, template, role_marker):
        out = []
        for logical, r in template.find_resources("AWS::IAM::Policy").items():
            if role_marker in logical:
                out.extend(r["Properties"]["PolicyDocument"]["Statement"])
        return out

    def test_the_event_reaches_a_queue_with_a_dlq(self, template):
        resources = template.to_json()["Resources"].values()
        assert any(
            "TenantDeletionRequested" in json.dumps(r) and "TenantErasure" in json.dumps(r)
            for r in resources
        )
        names = {
            r["Properties"].get("QueueName", "")
            for r in template.find_resources("AWS::SQS::Queue").values()
        }
        assert any(n.endswith(self.NAME) for n in names)
        assert any(n.endswith(self.NAME + "-dlq") for n in names)

    def test_the_worker_reads_its_table_continues_itself_and_acks(self, template):
        logical, props = self._fn(template)
        env_vars = props["Environment"]["Variables"]
        assert self.TABLE_ENV in env_vars and env_vars["EVENT_BUS_NAME"]
        assert props["Handler"] == "handler.handler"
        statements = self._statements(template, "TenantErasureFn")
        actions = {
            a
            for s in statements
            for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
        }
        assert {"events:PutEvents", "sqs:SendMessage", "dynamodb:DeleteItem"} <= actions
        assert not {a for a in actions if a.startswith(("lambda:", "iam:", "sts:", "s3:"))}

    def test_only_its_own_table_may_be_deleted_from(self, template):
        self._fn(template)
        deletes = 0
        for s in self._statements(template, "TenantErasureFn"):
            actions = s["Action"] if isinstance(s["Action"], list) else [s["Action"]]
            if "dynamodb:DeleteItem" in actions:
                deletes += 1
                text = json.dumps(s["Resource"])
                assert "ConfigTable" in text, text
                assert "*" not in json.dumps(s["Resource"]).replace("/index/*", "")
        assert deletes
