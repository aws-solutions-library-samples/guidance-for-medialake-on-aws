"""CDK tests for SatelliteSupport construct.

Verifies that the SatelliteSupport construct creates the expected
primary-side infrastructure for satellite region/account management:
- IAM role with cross-account AssumeRole permissions (Req 6.1)
- Step Functions state machine (Req 6.2)
- Lambda functions for satellite workers (Req 6.3, 6.4)
- Default-bus rule: satellite layer CodeBuild build SUCCEEDED → layer sync (Req 6.3)
- SSM parameters for role ARN and state machine ARN

"""

import json
import os

import pytest
from aws_cdk import App, Environment, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Match, Template

from constructs.domain.satellite_support import SatelliteSupport, SatelliteSupportProps


@pytest.fixture(autouse=True)
def _infrastructure_symlink():
    """Create symlink so Lambda entry paths resolve from test CWD."""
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
    environment: str = "dev", resource_prefix: str = "ml2", region: str = "us-east-1"
) -> Stack:
    """Create a standalone CDK stack containing SatelliteSupport for testing."""
    app = App()
    env = Environment(account="123456789012", region=region)
    stack = Stack(app, f"TestSatelliteSupport-{environment}", env=env)

    # Create a mock config table
    config_table = dynamodb.Table(
        stack,
        "ConfigTable",
        partition_key=dynamodb.Attribute(name="PK", type=dynamodb.AttributeType.STRING),
        sort_key=dynamodb.Attribute(name="SK", type=dynamodb.AttributeType.STRING),
    )

    # Create a mock event bus
    event_bus = events.EventBus(stack, "EventBus", event_bus_name="test-events")

    # Create a mock domain layer for config domain
    config_domain_layer = lambda_.LayerVersion.from_layer_version_arn(
        stack,
        "MockConfigDomainLayer",
        f"arn:aws:lambda:{region}:123456789012:layer:mock-domain-config:1",
    )

    SatelliteSupport(
        stack,
        "SatelliteSupport",
        props=SatelliteSupportProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus.event_bus_name,
            config_table=config_table,
            config_domain_layer=config_domain_layer,
        ),
    )
    return stack


@pytest.fixture
def template():
    """Synthesize the test stack and return the CloudFormation template."""
    return Template.from_stack(_create_stack())


class TestSatelliteRegionManagerRole:
    """Req 6.1: SatelliteSupport SHALL create a SatelliteRegionManagerRole IAM role."""

    def test_manager_role_created(self, template):
        """IAM role with name containing 'satellite-region-manager' exists."""
        template.has_resource_properties(
            "AWS::IAM::Role",
            {
                "RoleName": "mlake-dev-satellite-region-manager",
                "AssumeRolePolicyDocument": Match.object_like(
                    {
                        "Statement": Match.array_with(
                            [
                                Match.object_like(
                                    {
                                        "Effect": "Allow",
                                        "Principal": Match.object_like(
                                            {"Service": "lambda.amazonaws.com"}
                                        ),
                                    }
                                ),
                            ]
                        ),
                    }
                ),
            },
        )

    def test_cross_account_assume_role_policy(self, template):
        """Manager role has cross-account AssumeRole policy for satellite accounts."""
        policies = template.find_resources("AWS::IAM::Policy")
        found_assume_role = False
        for policy in policies.values():
            statements = policy.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "sts:AssumeRole" in actions:
                    found_assume_role = True
                    break
            if found_assume_role:
                break
        assert found_assume_role, "Expected IAM policy with sts:AssumeRole for cross-account access"

    def test_sfn_role_created(self, template):
        """Separate Step Functions execution role is created."""
        template.has_resource_properties(
            "AWS::IAM::Role",
            {
                "RoleName": "mlake-dev-satellite-manager-sfn",
                "AssumeRolePolicyDocument": Match.object_like(
                    {
                        "Statement": Match.array_with(
                            [
                                Match.object_like(
                                    {
                                        "Effect": "Allow",
                                        "Principal": Match.object_like(
                                            {"Service": "states.amazonaws.com"}
                                        ),
                                    }
                                ),
                            ]
                        ),
                    }
                ),
            },
        )


class TestStepFunctionsStateMachine:
    """Req 6.2: SatelliteSupport SHALL create the Satellite Region Manager state machine."""

    def test_state_machine_created(self, template):
        """Step Functions state machine with correct name exists."""
        template.has_resource_properties(
            "AWS::StepFunctions::StateMachine",
            {
                "StateMachineName": "mlake-dev-satellite-region-manager",
                "TracingConfiguration": {"Enabled": True},
            },
        )

    def test_state_machine_has_log_group(self, template):
        """State machine has a CloudWatch log group for error logging.

        The log group name is intentionally left CloudFormation-generated to
        avoid physical-name collisions with orphaned/auto-created log groups.
        """
        template.has_resource_properties(
            "AWS::Logs::LogGroup",
            {
                "RetentionInDays": 14,
            },
        )


class TestWorkerLambdas:
    """Req 6.3, 6.4: SatelliteSupport SHALL create worker Lambda functions."""

    def test_four_lambda_functions_created(self, template):
        """Four Lambda functions are created for satellite workers."""
        lambdas = template.find_resources("AWS::Lambda::Function")
        # Filter to only satellite-related Lambdas (exclude any CDK framework Lambdas)
        satellite_lambdas = {
            k: v
            for k, v in lambdas.items()
            if v.get("Properties", {}).get("Handler") == "handler.handler"
        }
        assert len(satellite_lambdas) >= 4, (
            f"Expected at least 4 satellite worker Lambda functions, got {len(satellite_lambdas)}"
        )

    def test_satellite_manager_lambda(self, template):
        """Provisioning worker Lambda (satellite-manager) is created."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "handler.handler",
                "Description": Match.string_like_regexp(".*Satellite Region Manager.*"),
            },
        )

    def test_layer_sync_lambda(self, template):
        """Layer Sync Worker Lambda is created."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "handler.handler",
                "Description": Match.string_like_regexp(".*Layer Sync.*"),
            },
        )

    def test_artifact_sync_lambda(self, template):
        """Artifact Sync Worker Lambda is created."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "handler.handler",
                "Description": Match.string_like_regexp(".*Artifact Sync.*"),
            },
        )

    def test_cf_template_generator_lambda(self, template):
        """CF Template Generator Lambda is created."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "handler.handler",
                "Description": Match.string_like_regexp(".*CloudFormation Template Generator.*"),
            },
        )

    def test_cf_template_generator_has_no_s3_object_grant(self, template):
        """It only uploads when TEMPLATE_BUCKET is set, and nothing sets it, so the
        s3:PutObject/GetObject it had on "*" was unused."""
        (generator,) = [
            fn
            for fn in template.find_resources("AWS::Lambda::Function").values()
            if "CloudFormation Template Generator" in fn["Properties"].get("Description", "")
        ]
        role_id = generator["Properties"]["Role"]["Fn::GetAtt"][0]
        policies = [
            policy
            for policy in template.find_resources("AWS::IAM::Policy").values()
            if {"Ref": role_id} in policy["Properties"]["Roles"]
        ]
        assert policies
        for policy in policies:
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = statement["Action"]
                actions = [actions] if isinstance(actions, str) else actions
                assert not {"s3:PutObject", "s3:GetObject"} & set(actions), statement

    def test_lambdas_have_config_table_env_var(self, template):
        """Worker Lambdas have CONFIG_TABLE_NAME environment variable."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "handler.handler",
                "Environment": {
                    "Variables": Match.object_like({"CONFIG_TABLE_NAME": Match.any_value()}),
                },
            },
        )


class TestEventBridgeRules:
    """Req 6.3: SatelliteSupport SHALL create EventBridge rules for sync triggers."""

    @staticmethod
    def _rule(template) -> dict:
        [rule] = [
            r["Properties"]
            for r in template.find_resources("AWS::Events::Rule").values()
            if r["Properties"].get("Name", "").endswith("-satellite-layer-sync-trigger")
        ]
        return rule

    def test_the_layer_sync_trigger_is_codebuild_success_on_the_default_bus(self, template):
        """The layer builds deploy before the app bus exists, so CodeBuild's own
        state-change event (default bus) is the trigger, not an app-bus event."""
        rule = self._rule(template)
        assert "EventBusName" not in rule
        assert rule["EventPattern"] == {
            "source": ["aws.codebuild"],
            "detail-type": ["CodeBuild Build State Change"],
            "detail": {
                "build-status": ["SUCCEEDED"],
                "project-name": ["ml2-dev-layer-shared-utilities-py313-arm64"],
            },
        }

    def test_the_trigger_targets_the_layer_sync_worker(self, template):
        rule = self._rule(template)
        [target] = rule["Targets"]
        [(logical_id, _)] = [
            (k, v)
            for k, v in template.find_resources("AWS::Lambda::Function").items()
            if v["Properties"].get("FunctionName", "").endswith("satellite-layer-sync")
        ]
        assert target["Arn"] == {"Fn::GetAtt": [logical_id, "Arn"]}
        assert target["RetryPolicy"]["MaximumRetryAttempts"] == 2

    def test_the_worker_maps_the_build_project_to_its_layer(self, template):
        import json

        [fn] = [
            v["Properties"]
            for v in template.find_resources("AWS::Lambda::Function").values()
            if v["Properties"].get("FunctionName", "").endswith("satellite-layer-sync")
        ]
        projects = json.loads(fn["Environment"]["Variables"]["SATELLITE_LAYER_BUILD_PROJECTS"])
        assert projects == {"ml2-dev-layer-shared-utilities-py313-arm64": "shared-utilities"}


class TestSSMParameters:
    """SatelliteSupport SHALL publish SSM parameters for cross-stack references."""

    def test_manager_role_arn_ssm_parameter(self, template):
        """SSM parameter for Satellite Region Manager role ARN is published."""
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/dev/satellite/manager-role-arn",
                "Type": "String",
            },
        )

    def test_state_machine_arn_ssm_parameter(self, template):
        """SSM parameter for Satellite Region Manager state machine ARN is published."""
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/dev/satellite/manager-state-machine-arn",
                "Type": "String",
            },
        )

    def test_exactly_two_satellite_ssm_parameters(self, template):
        """Exactly 2 SSM parameters are published for satellite support."""
        params = template.find_resources("AWS::SSM::Parameter")
        satellite_params = {
            k: v
            for k, v in params.items()
            if "/satellite/" in str(v.get("Properties", {}).get("Name", ""))
        }
        assert len(satellite_params) == 2, (
            f"Expected 2 satellite SSM parameters, got {len(satellite_params)}: "
            f"{[v['Properties']['Name'] for v in satellite_params.values()]}"
        )


# ---------------------------------------------------------------------------
# Runtime-role boundary
# ---------------------------------------------------------------------------

_ACCOUNT = "123456789012"


def _manager_statements(template) -> dict[str, dict]:
    """Every Sid'd statement in the stack's inline policies, by Sid."""
    statements: dict[str, dict] = {}
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
            if "Sid" in stmt:
                statements[stmt["Sid"]] = stmt
    return statements


def _as_list(value):
    return value if isinstance(value, list) else [value]


def _boundary(template) -> tuple[str, dict]:
    policies = template.find_resources("AWS::IAM::ManagedPolicy")
    [(logical_id, policy)] = [
        (k, v)
        for k, v in policies.items()
        if v["Properties"].get("ManagedPolicyName", "").endswith("-satellite-role-boundary")
    ]
    return logical_id, policy["Properties"]


def _forwarding_role(template) -> tuple[str, dict]:
    roles = template.find_resources("AWS::IAM::Role")
    [(logical_id, role)] = [
        (k, v)
        for k, v in roles.items()
        if v["Properties"].get("RoleName", "").endswith("-satellite-event-forwarding")
    ]
    return logical_id, role["Properties"]


def _flatten(value) -> str:
    """Render an ARN, with the fixture's event-bus name token shown as BUS (partition as aws)."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and "Fn::Join" in value:
        sep, parts = value["Fn::Join"]
        return sep.join(_flatten(p) for p in parts)
    if isinstance(value, dict) and value.get("Ref") == "AWS::Partition":
        return "aws"
    if isinstance(value, dict) and "Ref" in value:
        return "BUS"
    return str(value)


def _resources(stmt) -> list[str]:
    return [_flatten(r) for r in _as_list(stmt["Resource"])]


def _stem(template) -> str:
    _, props = _boundary(template)
    return props["ManagedPolicyName"].removesuffix("-satellite-role-boundary")


class TestSatelliteRoleBoundary:
    """The manager may create or widen its runtime role only under the stack-owned boundary."""

    def test_the_boundary_is_the_rendered_template(self, template):
        import json

        from constants import ConfigService
        from repo_paths import REPO_ROOT

        stem = _stem(template)
        _, props = _boundary(template)
        text = (REPO_ROOT / ConfigService.SATELLITE_ROLE_BOUNDARY_TEMPLATE).read_text()
        for key, value in {
            "Account": _ACCOUNT,
            "Stem": stem,
            "PrimaryRegion": "us-east-1",
        }.items():
            text = text.replace("{{" + key + "}}", value)
        expected = json.loads(text)["Statement"]
        actual = props["PolicyDocument"]["Statement"]
        assert [s["Sid"] for s in actual] == [s["Sid"] for s in expected]
        for got, want in zip(actual, expected, strict=True):
            assert _as_list(got["Action"]) == _as_list(want["Action"])
            if got["Sid"] != "PrimaryBusPublish":  # bus name is a token in this fixture
                assert _as_list(got["Resource"]) == _as_list(want["Resource"])

    def test_create_and_widen_require_the_boundary(self, template):
        boundary_id, _ = _boundary(template)
        statements = _manager_statements(template)
        create = statements["IAMCreateBoundedRedriveRole"]
        assert set(create["Action"]) == {
            "iam:CreateRole",
            "iam:PutRolePermissionsBoundary",
            "iam:PutRolePolicy",
        }
        assert create["Condition"] == {
            "StringEquals": {"iam:PermissionsBoundary": {"Ref": boundary_id}}
        }
        attach = statements["IAMAttachBasicExecutionToRedriveRole"]
        assert attach["Action"] == "iam:AttachRolePolicy"
        assert attach["Condition"] == {
            "StringEquals": {"iam:PermissionsBoundary": {"Ref": boundary_id}},
            "ArnEquals": {
                "iam:PolicyARN": "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
            },
        }

    def test_iam_role_actions_reach_only_the_redrive_role(self, template):
        redrive = f"arn:aws:iam::{_ACCOUNT}:role/{_stem(template)}-satellite-redrive-role"
        for stmt in _manager_statements(template).values():
            actions = _as_list(stmt["Action"])
            assert "iam:DeleteRolePermissionsBoundary" not in actions
            role_actions = [a for a in actions if a.startswith("iam:") and a != "iam:PassRole"]
            if role_actions:
                assert _as_list(stmt["Resource"]) == [redrive], stmt["Sid"]

    def test_pass_role_is_scoped_by_service(self, template):
        statements = _manager_statements(template)
        redrive = f"arn:aws:iam::{_ACCOUNT}:role/{_stem(template)}-satellite-redrive-role"
        assert statements["IAMPassRedriveRole"]["Resource"] == redrive
        assert statements["IAMPassRedriveRole"]["Condition"] == {
            "StringEquals": {"iam:PassedToService": "lambda.amazonaws.com"}
        }
        forwarding_id = _forwarding_role(template)[0]
        assert statements["IAMPassForwardingRoleToEvents"]["Resource"] == {
            "Fn::GetAtt": [forwarding_id, "Arn"]
        }
        assert statements["IAMPassForwardingRoleToEvents"]["Condition"] == {
            "StringEquals": {"iam:PassedToService": "events.amazonaws.com"}
        }
        # Runtime-model locations: the same-account foundation deployer, to
        # CloudFormation only, and that one role.
        deployer = statements["PassModelFoundationDeployer"]
        # The account is the deploy-time AWS::AccountId (an Fn::Join), so match the role.
        resource = json.dumps(deployer["Resource"])
        assert f":role/{_stem(template)}-modelctl-foundation-deployer" in resource
        assert "*" not in resource
        assert deployer["Condition"] == {
            "StringEquals": {"iam:PassedToService": "cloudformation.amazonaws.com"}
        }
        passes = [s for s in statements.values() if "iam:PassRole" in _as_list(s["Action"])]
        assert {s["Sid"] for s in passes} == {
            "IAMPassRedriveRole",
            "IAMPassForwardingRoleToEvents",
            "PassModelFoundationDeployer",
        }

    def test_primary_region_functions_and_same_account_roles_are_denied(self, template):
        statements = _manager_statements(template)
        deny_lambda = statements["DenyPrimaryRegionFunctionChanges"]
        assert deny_lambda["Effect"] == "Deny"
        assert deny_lambda["Resource"] == f"arn:aws:lambda:us-east-1:{_ACCOUNT}:function:*"
        assert {"lambda:UpdateFunctionCode", "lambda:InvokeFunction"} <= set(deny_lambda["Action"])
        # The reads too: the manager reaches no primary-region function at all.
        assert {"lambda:GetFunction", "lambda:GetFunctionConfiguration"} <= set(
            deny_lambda["Action"]
        )
        deny_sts = statements["DenySameAccountAssumeRole"]
        assert deny_sts["Effect"] == "Deny"
        assert deny_sts["Action"] == "sts:AssumeRole"
        assert deny_sts["Resource"] == f"arn:aws:iam::{_ACCOUNT}:role/*"

    def test_no_lambda_function_action_on_star(self, template):
        for stmt in _manager_statements(template).values():
            if stmt.get("Effect") != "Allow":
                continue
            function_actions = [
                a
                for a in _as_list(stmt["Action"])
                if a.startswith("lambda:")
                and "Function" in a
                and "EventSourceMapping" not in a
                # ListFunctions has no resource type (LambdaListFunctions).
                and a != "lambda:ListFunctions"
            ]
            if function_actions:
                assert "*" not in _as_list(stmt["Resource"]), stmt["Sid"]

    def test_s3_grants_name_buckets(self, template):
        for stmt in _manager_statements(template).values():
            if any(a.startswith("s3:") for a in _as_list(stmt["Action"])):
                resources = _as_list(stmt["Resource"])
                assert "*" not in resources and "arn:aws:s3:::*" not in resources, stmt["Sid"]

    def test_the_workers_receive_the_boundary_arn(self, template):
        boundary_id, _ = _boundary(template)
        functions = template.find_resources("AWS::Lambda::Function")
        carrying = {
            props["Properties"]["FunctionName"]
            for props in functions.values()
            if props["Properties"]
            .get("Environment", {})
            .get("Variables", {})
            .get("SATELLITE_ROLE_BOUNDARY_ARN")
            == {"Ref": boundary_id}
        }
        for worker in ("satellite-manager", "satellite-layer-sync", "satellite-artifact-sync"):
            assert any(name.endswith(worker) for name in carrying), worker


_PRIMARY_BUS = f"arn:aws:events:us-east-1:{_ACCOUNT}:event-bus/BUS"
#: The same bus by its EventsV2 name (us-east-1 offers EventsV2).
_PRIMARY_BUS_V2 = f"arn:aws:events:us-east-1:{_ACCOUNT}:event-busv2/BUS/*"


class TestSatelliteForwardingRole:
    """EventBridge assumes a CDK-owned role, not the manager role, to forward events."""

    def test_trusts_only_eventbridge_from_this_account(self, template):
        _, props = _forwarding_role(template)
        assert props["RoleName"] == "ml2-dev-satellite-event-forwarding"
        [trust] = props["AssumeRolePolicyDocument"]["Statement"]
        assert trust["Principal"] == {"Service": "events.amazonaws.com"}
        assert trust["Action"] == "sts:AssumeRole"
        assert trust["Condition"] == {
            "StringEquals": {"aws:SourceAccount": _ACCOUNT},
            # Only the satellite forwarding rules (provision._satellite_name).
            "ArnLike": {
                "aws:SourceArn": (
                    f"arn:aws:events:*:{_ACCOUNT}:rule/ml2-dev-satellite-bus-{_ACCOUNT}-*"
                    f"/ml2-dev-satellite-fwd-{_ACCOUNT}-*"
                )
            },
        }

    def test_may_only_put_events_on_the_primary_bus(self, template):
        _, props = _forwarding_role(template)
        statements = [s for p in props["Policies"] for s in p["PolicyDocument"]["Statement"]]
        assert [(s["Sid"], s["Action"], _resources(s)) for s in statements] == [
            ("ForwardToPrimaryBus", "events:PutEvents", [_PRIMARY_BUS, _PRIMARY_BUS_V2])
        ]
        assert "ManagedPolicyArns" not in props
        attached = [
            p
            for p in template.find_resources("AWS::IAM::Policy").values()
            if {"Ref": _forwarding_role(template)[0]} in p["Properties"].get("Roles", [])
        ]
        assert attached == []

    def test_the_workers_receive_the_forwarding_role_arn(self, template):
        forwarding_id, _ = _forwarding_role(template)
        carrying = {
            props["Properties"]["FunctionName"]
            for props in template.find_resources("AWS::Lambda::Function").values()
            if props["Properties"]
            .get("Environment", {})
            .get("Variables", {})
            .get("SATELLITE_FORWARDING_ROLE_ARN")
            == {"Fn::GetAtt": [forwarding_id, "Arn"]}
        }
        for worker in ("satellite-manager", "satellite-layer-sync", "satellite-artifact-sync"):
            assert any(name.endswith(worker) for name in carrying), worker


class TestManagerGrantsAreNarrow:
    """The manager's statements name satellite resources; only actions with no
    resource type stay on '*'."""

    def test_only_resource_typeless_actions_are_allowed_on_star(self, template):
        on_star = {
            sid
            for sid, stmt in _manager_statements(template).items()
            if stmt.get("Effect") == "Allow" and "*" in _as_list(stmt["Resource"])
        }
        assert on_star == {
            "LambdaListFunctions",
            "EventBridgePrimaryBusPolicy",
            "LambdaCreateSatelliteEventSourceMappings",
            "STSOperations",
            # Runtime-model locations: ec2:DescribeManagedPrefixLists has no resource type.
            "ModelFoundationLookups",
        }
        create_esm = _manager_statements(template)["LambdaCreateSatelliteEventSourceMappings"]
        assert create_esm["Condition"] == {
            "ArnLike": {"lambda:FunctionArn": f"arn:aws:lambda:*:{_ACCOUNT}:function:ml2-dev-*"}
        }

    @pytest.mark.parametrize(
        ("sid", "expected"),
        [
            (
                "EventBridgeSatelliteBuses",
                [f"arn:aws:events:*:{_ACCOUNT}:event-bus/ml2-dev-satellite-bus-{_ACCOUNT}-*"],
            ),
            ("EventBridgeDescribePrimaryBus", [_PRIMARY_BUS]),
            (
                "EventBridgeSatelliteRules",
                [
                    f"arn:aws:events:*:{_ACCOUNT}:rule/ml2-dev-satellite-bus-{_ACCOUNT}-*"
                    f"/ml2-dev-satellite-fwd-{_ACCOUNT}-*"
                ],
            ),
            ("EventBridgePublishToPrimaryBus", [_PRIMARY_BUS]),
            (
                "SQSSatelliteForwardingDlq",
                [f"arn:aws:sqs:*:{_ACCOUNT}:ml2-dev-satellite-fwd-dlq-{_ACCOUNT}-*"],
            ),
            (
                "CloudWatchSatelliteAlarms",
                [f"arn:aws:cloudwatch:*:{_ACCOUNT}:alarm:ml2-dev-alarm-{_ACCOUNT}-*"],
            ),
            (
                "SatelliteWorkerLogs",
                [
                    f"arn:aws:logs:*:{_ACCOUNT}:log-group:/aws/lambda/ml2-dev-satellite-*",
                    f"arn:aws:logs:*:{_ACCOUNT}:log-group:/aws/lambda/ml2-dev-satellite-*:*",
                ],
            ),
            (
                "LambdaManageSatelliteEventSourceMappings",
                [f"arn:aws:lambda:*:{_ACCOUNT}:event-source-mapping:*"],
            ),
        ],
    )
    def test_resources_match_the_satellite_names(self, template, sid, expected):
        assert _resources(_manager_statements(template)[sid]) == expected

    def test_the_old_star_statements_are_gone(self, template):
        statements = _manager_statements(template)
        for sid in (
            "EventBridgeSatelliteManagement",
            "SQSSatelliteManagement",
            "CloudWatchSatelliteMonitoring",
            "LambdaSatelliteEventSourceMappings",
            "IAMPassManagerRoleToEvents",
        ):
            assert sid not in statements

    def test_primary_region_event_source_mappings_are_denied(self, template):
        deny = _manager_statements(template)["DenyPrimaryRegionEventSourceMappingChanges"]
        assert deny["Effect"] == "Deny"
        assert deny["Resource"] == "*"
        assert set(deny["Action"]) == {
            "lambda:CreateEventSourceMapping",
            "lambda:UpdateEventSourceMapping",
            "lambda:DeleteEventSourceMapping",
        }
        assert deny["Condition"] == {
            "ArnLike": {"lambda:FunctionArn": f"arn:aws:lambda:us-east-1:{_ACCOUNT}:function:*"}
        }

    def test_the_actions_the_code_calls_are_granted(self, template):
        statements = _manager_statements(template)
        assert (
            "lambda:GetFunctionConfiguration" in statements["LambdaSatelliteManagement"]["Action"]
        )
        assert "s3:PutBucketPublicAccessBlock" in statements["S3SatelliteProvisioning"]["Action"]
        assert statements["LambdaListFunctions"]["Action"] == "lambda:ListFunctions"
        assert "sqs:GetQueueUrl" in statements["SQSSatelliteForwardingDlq"]["Action"]

    def test_event_source_mapping_reads_are_not_granted_under_a_dead_condition(self, template):
        # GetEventSourceMapping carries no lambda:FunctionArn, so the condition on
        # this statement could never match it; it is not granted at all.
        stmt = _manager_statements(template)["LambdaManageSatelliteEventSourceMappings"]
        assert set(stmt["Action"]) == {
            "lambda:UpdateEventSourceMapping",
            "lambda:DeleteEventSourceMapping",
        }


class TestManagerPolicySize:
    """The manager role's inline policies must fit IAM's 10,240-character limit.

    IAM caps the total of a role's inline policies at 10,240 characters
    (whitespace excluded), and the manager's grants are many and name-scoped,
    so they grow with the resource prefix and environment. Rendered with the
    longest allowed names (10-character prefix, 4-character environment), the
    longest commercial Region name, and every token replaced by a 100-character
    string.
    """

    IAM_ROLE_INLINE_POLICY_MAX_CHARS = 10240
    _WORST = "x" * 100

    @classmethod
    def _render(cls, node, region: str):
        if isinstance(node, list):
            return [cls._render(item, region) for item in node]
        if not isinstance(node, dict):
            return node
        if set(node) == {"Ref"}:
            return {"AWS::Region": region, "AWS::AccountId": _ACCOUNT, "AWS::Partition": "aws"}.get(
                node["Ref"], cls._WORST
            )
        if set(node) == {"Fn::GetAtt"}:
            return cls._WORST
        if set(node) == {"Fn::Join"}:
            sep, parts = node["Fn::Join"]
            return sep.join(str(cls._render(part, region)) for part in parts)
        return {key: cls._render(value, region) for key, value in node.items()}

    def test_the_manager_policies_fit_with_the_longest_names(self):
        region = "ap-southeast-2"
        template = Template.from_stack(
            _create_stack(environment="abcd", resource_prefix="abcdefghij", region=region)
        )
        [manager_id] = [
            k
            for k, v in template.find_resources("AWS::IAM::Role").items()
            if v["Properties"].get("RoleName", "").endswith("-satellite-region-manager")
        ]
        documents = [
            p["Properties"]["PolicyDocument"]
            for p in template.find_resources("AWS::IAM::Policy").values()
            if {"Ref": manager_id} in p["Properties"].get("Roles", [])
        ]
        assert documents, "no inline policy found on the manager role"
        import json

        text = "".join(
            json.dumps(self._render(doc, region), separators=(",", ":")) for doc in documents
        )
        assert "Fn::" not in text and '"Ref"' not in text, "a token was left unrendered"
        assert len(text) <= self.IAM_ROLE_INLINE_POLICY_MAX_CHARS, (
            f"the manager role's inline policies render at {len(text)} characters, over "
            f"IAM's {self.IAM_ROLE_INLINE_POLICY_MAX_CHARS}-character limit"
        )
        print(f"manager inline policies: {len(text)} of {self.IAM_ROLE_INLINE_POLICY_MAX_CHARS}")
