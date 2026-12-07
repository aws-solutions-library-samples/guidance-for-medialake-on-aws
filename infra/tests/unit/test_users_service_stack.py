"""CDK tests for UsersServiceStack.

Tests that the Users Service stack correctly:
- Creates a DynamoDB table for users
- Creates Users API Lambda with correct permissions
- Creates Me API Lambda with correct permissions
- Imports the shared API Gateway via SSM
- Publishes table name to SSM
- Grants least-privilege IAM permissions

"""

import json
import os
from pathlib import Path

import pytest
from aws_cdk import App, Environment, assertions
from hypothesis import given, settings
from hypothesis import strategies as st

from config import ConfigManager
from stacks.users_service_stack import UsersServiceStack, UsersServiceStackProps

# The stack's tables take the resource_prefix the stack props carry (the
# helper below passes "medialake"), so table-name assertions are independent
# of the local deploy-config prefix. ConfigManager is still consulted for the
# set of environments that can synth at all.
_CM = ConfigManager(project_root=Path(__file__).parents[2])
_CONFIG_ENVS = _CM.environments
_STACK_PREFIX = "medialake"


@pytest.fixture
def app():
    """Create CDK app for testing."""
    return App()


@pytest.fixture
def env():
    """Create CDK environment for testing."""
    return Environment(account="123456789012", region="us-east-1")


@pytest.fixture(autouse=True)
def _infrastructure_symlink():
    """Create a symlink so 'backend/src/...' resolves from CWD.

    Tests run from infra/, but entry paths are relative to project root.
    """
    symlink_path = os.path.join(os.getcwd(), "backend")
    created = False
    if not os.path.exists(symlink_path):
        # Create backend/src pointing to ../backend/src
        os.makedirs(symlink_path, exist_ok=True)
        src_symlink = os.path.join(symlink_path, "src")
        if not os.path.exists(src_symlink):
            os.symlink(os.path.join("..", "..", "backend", "src"), src_symlink)
            created = True
    yield
    if created:
        src_symlink = os.path.join(symlink_path, "src")
        if os.path.islink(src_symlink):
            os.unlink(src_symlink)
        if os.path.isdir(symlink_path) and not os.listdir(symlink_path):
            os.rmdir(symlink_path)


def _as_list(value: object) -> list:
    """An IAM ``Action`` is a string when there is one and a list when there are more."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _create_stack(
    app: App,
    env: Environment,
    environment: str = "dev",
    resource_prefix: str = "medialake",
    deploy_users_api: bool = True,
    deploy_me_api: bool = True,
    log_retention=None,
) -> UsersServiceStack:
    """Helper to create a UsersServiceStack for testing."""
    return UsersServiceStack(
        app,
        f"TestUsersService-{environment}",
        props=UsersServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name="test-events",
            deploy_users_api=deploy_users_api,
            deploy_me_api=deploy_me_api,
            log_retention=log_retention,
        ),
        env=env,
    )


class TestUsersTableCreation:
    """The Users Service stack SHALL create a DynamoDB table with STD key schema."""

    def test_users_table_has_pk_sk_keys(self, app, env):
        """Users table uses PK/SK single-table design keys."""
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

    def test_users_table_has_point_in_time_recovery(self, app, env):
        """Users table has point-in-time recovery enabled.

        On ``AWS::DynamoDB::GlobalTable`` PITR is a per-replica setting, so
        every replica must carry it.
        """
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        tables = template.find_resources("AWS::DynamoDB::GlobalTable").values()
        assert len(tables) == 2  # users + me
        for table in tables:
            replicas = table["Properties"]["Replicas"]
            assert replicas
            assert all(
                r.get("PointInTimeRecoverySpecification", {}).get("PointInTimeRecoveryEnabled")
                is True
                for r in replicas
            ), replicas

    def test_users_table_name_follows_convention(self, app, env):
        """Users table name follows the {prefix}-{env}-users convention."""
        stack = _create_stack(app, env, environment="dev")
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"TableName": f"{_STACK_PREFIX}-dev-users"},
        )

    def test_users_table_name_ssm_parameter_created(self, app, env):
        """Users table name is published to SSM for cross-stack reference."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/medialake/dev/users/table-name",
                "Type": "String",
            },
        )


class TestUsersApiLambda:
    """The Users Service stack SHALL create a Lambda for /users with correct config."""

    def test_users_api_lambda_created(self, app, env):
        """Users API Lambda function is created."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": assertions.Match.object_like({"RESOURCE_NAME": "users"}),
                },
            },
        )

    def test_users_api_has_dynamodb_permissions(self, app, env):
        """Users API Lambda has DynamoDB read/write permissions."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        # Check that at least one IAM policy contains DynamoDB read/write actions
        policies = template.find_resources("AWS::IAM::Policy")
        dynamodb_actions = {"dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:GetItem"}
        found = any(
            any(
                dynamodb_actions.issubset(set(stmt.get("Action", [])))
                for stmt in p.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            )
            for p in policies.values()
        )
        assert found, "Expected IAM policy with DynamoDB read/write permissions"

    def test_users_api_has_cognito_admin_permissions(self, app, env):
        """Users API Lambda has the Cognito admin actions its client calls."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        granted = {a for stmt in _statements(template) for a in _actions(stmt)}
        assert {
            "cognito-idp:AdminCreateUser",
            "cognito-idp:AdminGetUser",
            "cognito-idp:AdminDeleteUser",
            "cognito-idp:AdminEnableUser",
            "cognito-idp:AdminDisableUser",
            "cognito-idp:AdminUpdateUserAttributes",
            "cognito-idp:AdminResetUserPassword",
            "cognito-idp:ListUsers",
        } <= granted

    def test_users_api_has_put_events_permission(self, app, env):
        """Regression: users + me APIs can publish to the app event bus.

        Users publishes UserDeleted / UserTeamAdded / ... and /me publishes
        ProfileUpdated / active-tenant events. Without ``events:PutEvents``,
        ``publish_event`` silently drops them (fire-and-forget swallows the
        AccessDenied) → e.g. permission re-resolution never fires on a team
        membership change. Both the users-api and me-api roles need the grant.
        """
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        policies = template.find_resources("AWS::IAM::Policy")
        put_events_grants = sum(
            1
            for p in policies.values()
            for stmt in p.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            if stmt.get("Action") == "events:PutEvents"
            or "events:PutEvents" in (stmt.get("Action") or [])
        )
        assert put_events_grants >= 2, (
            f"expected events:PutEvents grants for both the users-api and me-api "
            f"roles, found {put_events_grants}"
        )

    def test_users_api_not_created_when_disabled(self, app, env):
        """No users or me API Lambda when both APIs are disabled.

        The deprovision worker and the initial-user seed still deploy: they are
        not part of either API.
        """
        stack = _create_stack(app, env, deploy_users_api=False, deploy_me_api=False)
        template = assertions.Template.from_stack(stack)

        resource_names = {
            fn["Properties"].get("Environment", {}).get("Variables", {}).get("RESOURCE_NAME")
            for fn in template.find_resources("AWS::Lambda::Function").values()
        }
        assert not resource_names & {"users", "me"}, resource_names


class TestMeApiLambda:
    """The Me Lambda serves preferences only, with access to the Me table only."""

    def test_me_api_lambda_created(self, app, env):
        template = assertions.Template.from_stack(_create_stack(app, env))
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": assertions.Match.object_like({"RESOURCE_NAME": "me"}),
                },
            },
        )


def _function_by_resource(template: assertions.Template, name: str) -> dict:
    functions = template.find_resources("AWS::Lambda::Function")
    matches = [
        body
        for body in functions.values()
        if body.get("Properties", {})
        .get("Environment", {})
        .get("Variables", {})
        .get("RESOURCE_NAME")
        == name
    ]
    assert len(matches) == 1, f"expected exactly one `{name}` function, found {len(matches)}"
    return matches[0]


def _role_statements(template: assertions.Template, function: dict) -> list[dict]:
    role = TestTheMeApiResolvesTenantNamesWithoutCrossingTheBoundary._role_logical_id(
        function["Properties"]["Role"]
    )
    return [
        statement
        for policy in template.find_resources("AWS::IAM::Policy").values()
        if role in json.dumps(policy["Properties"].get("Roles", []))
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
    ]


class TestMeOwnsOnlyPreferences:
    """Me = what a person chose; identity, account and membership are the Users domain's.

    The Me Lambda used to hold read-write on the whole users table (membership rows
    included), Cognito AdminGetUser and a cross-service grant. Now it reads and
    writes its own table and publishes events, and nothing else.
    """

    def test_the_me_lambda_is_pointed_at_its_own_table_only(self, app, env):
        template = assertions.Template.from_stack(_create_stack(app, env))
        variables = _function_by_resource(template, "me")["Properties"]["Environment"]["Variables"]
        assert "ME_TABLE_NAME" in variables
        for gone in ("USERS_TABLE_NAME", "COGNITO_USER_POOL_ID", "PLATFORM_API_BASE_URL"):
            assert gone not in variables, gone

    def test_the_me_role_can_touch_nothing_but_its_table_and_the_bus(self, app, env):
        template = assertions.Template.from_stack(_create_stack(app, env))
        statements = _role_statements(template, _function_by_resource(template, "me"))
        actions = {a for s in statements for a in _as_list(s.get("Action"))}
        assert not any(a.startswith(("cognito-idp:", "execute-api:")) for a in actions), actions
        for statement in statements:
            rendered = json.dumps(statement.get("Resource"))
            if any(a.startswith("dynamodb:") for a in _as_list(statement.get("Action"))):
                assert "MeTable" in rendered and "UsersTable" not in rendered, rendered

    def test_the_me_table_expires_search_history(self, app, env):
        template = assertions.Template.from_stack(_create_stack(app, env))
        tables = template.find_resources("AWS::DynamoDB::GlobalTable")
        me = [t for t in tables.values() if "-me" in json.dumps(t["Properties"]["TableName"])]
        assert len(me) == 1
        assert me[0]["Properties"]["TimeToLiveSpecification"] == {
            "AttributeName": "ttl",
            "Enabled": True,
        }

    def test_the_users_lambda_reads_tenant_names_over_the_signed_api(self, app, env):
        template = assertions.Template.from_stack(_create_stack(app, env))
        users = _function_by_resource(template, "users")
        assert "PLATFORM_API_BASE_URL" in users["Properties"]["Environment"]["Variables"]
        reached = [
            r
            for s in _role_statements(template, users)
            if "execute-api:Invoke" in _as_list(s.get("Action"))
            for r in _resource_strings(s)
            if "tenants" in r
        ]
        assert reached and all("/display" in r for r in reached), reached

    def test_identity_routes_go_to_the_users_lambda(self, app, env):
        """Explicit /me resources (profile, account, tenants) beat /me/{proxy+}."""
        template = assertions.Template.from_stack(_create_stack(app, env))
        resources = template.find_resources("AWS::ApiGateway::Resource")

        def parent(lid):
            return json.dumps(resources[lid]["Properties"]["ParentId"])

        (me_root,) = [lid for lid, r in resources.items() if r["Properties"]["PathPart"] == "me"]
        (me_proxy,) = [
            lid
            for lid, r in resources.items()
            if r["Properties"]["PathPart"] == "{proxy+}" and me_root in parent(lid)
        ]
        functions = template.find_resources("AWS::Lambda::Function")
        fn = {
            body["Properties"]["Environment"]["Variables"].get("RESOURCE_NAME"): lid
            for lid, body in functions.items()
            if body["Properties"].get("Environment")
        }

        def routes(resource_lid):
            out = {}
            for method in template.find_resources("AWS::ApiGateway::Method").values():
                props = method["Properties"]
                if props["HttpMethod"] == "OPTIONS" or resource_lid not in json.dumps(
                    props["ResourceId"]
                ):
                    continue
                integration = json.dumps(props.get("Integration"))
                out[props["HttpMethod"]] = "users" if fn["users"] in integration else "me"
            return out

        def child(parent_lid, part):
            (lid,) = [
                lid
                for lid, r in resources.items()
                if r["Properties"]["PathPart"] == part and parent_lid in parent(lid)
            ]
            return lid

        assert routes(me_root) == {"GET": "users", "PATCH": "users"}
        account = child(me_root, "account")
        assert routes(account) == {"GET": "users"}
        assert routes(child(account, "change-password")) == {"POST": "users"}
        assert routes(child(me_root, "tenants")) == {"GET": "users"}
        assert routes(child(me_root, "active-tenant")) == {"GET": "users", "PUT": "users"}
        assert set(routes(me_proxy).values()) == {"me"}


class TestTheMeApiResolvesTenantNamesWithoutCrossingTheBoundary:
    """Neither /me Lambda may read the tenants domain's table for a tenant name."""

    @staticmethod
    def _me_function(template: assertions.Template) -> dict:
        return _function_by_resource(template, "me")

    def test_the_me_lambda_cannot_read_the_tenants_domains_table(self, app, env):
        """The boundary itself. This is the assertion the first fix would have failed.

        Any DynamoDB action on the ``-config`` table from this Lambda is the violation,
        so the check is on the table rather than on a particular verb: swapping GetItem
        for Query or BatchGetItem would be the same defect.

        Asserted against the FULL stack — with ``/users`` deployed — and resolved to the
        OWNING role, because ``/users`` legitimately holds a ``-config`` grant. With only
        the Me API deployed this test would pass by absence, and would go on passing if
        the Me grant came back alongside the users one.
        """
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        me_role = self._role_logical_id(self._me_function(template)["Properties"]["Role"])

        violations = []
        for policy in template.find_resources("AWS::IAM::Policy").values():
            attached = json.dumps(policy["Properties"].get("Roles", []))
            if me_role not in attached:
                continue
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = _as_list(statement.get("Action"))
                if "-config" not in json.dumps(statement.get("Resource")):
                    continue
                if any(action.startswith("dynamodb:") for action in actions):
                    violations.append(actions)

        assert not violations, (
            "the Me API Lambda holds DynamoDB access to the shared config table "
            f"({violations}). The tenant CONFIG item belongs to the tenants domain; /me "
            "must read it over the signed API (GET /tenants/{id}/display), not out of "
            "that domain's table."
        )

    @staticmethod
    def _role_logical_id(role_property: object) -> str:
        """The service-role logical id a Lambda ``Role`` intrinsic names.

        The function's ``Role`` is ``{"Fn::GetAtt": ["<LogicalId>", "Arn"]}`` while a
        policy attaches it as ``{"Ref": "<LogicalId>"}`` — the logical id is the one
        token both carry, so ownership is compared on that rather than on the rendered
        intrinsics, which never match.
        """
        rendered = json.dumps(role_property)
        for token in rendered.replace('"', " ").replace(",", " ").split():
            if "ServiceRole" in token:
                return token
        raise AssertionError(f"could not resolve a role logical id from {rendered}")

    def test_the_users_api_still_reads_the_config_table_directly(self, app, env):
        """The ``/users`` half is deliberately UNCHANGED — this pins that, so the scope
        of the boundary fix is visible rather than assumed.

        ``/users`` reads tenant records out of the config table too, and it is the same
        violation; it is not fixed here because it is a separate surface with its own
        callers, and bundling it would make one reviewable change into two. Recording it
        as an assertion means the day someone fixes it, this test fails and points at the
        follow-up rather than letting it drift silently.
        """
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)
        functions = template.find_resources("AWS::Lambda::Function")

        users_env = [
            body["Properties"]["Environment"]["Variables"]
            for body in functions.values()
            if body.get("Properties", {})
            .get("Environment", {})
            .get("Variables", {})
            .get("RESOURCE_NAME")
            == "users"
        ]
        assert len(users_env) == 1
        assert users_env[0]["TENANTS_TABLE_NAME"].endswith("-config"), users_env[0][
            "TENANTS_TABLE_NAME"
        ]

    def test_a_non_default_prefix_does_not_reach_another_deployments_table(self, app, env):
        """``_config_table_name`` must follow the prefix this stack was GIVEN.

        It used to re-read the prefix from ConfigManager — an independent second source.
        A stack constructed with one prefix would then point the ``/users`` Lambda and its
        IAM grants at whatever prefix the local config named, i.e. another deployment's
        config table. ``app.py`` sets the prop from that same config, so the two agree in
        a real deploy; this pins that they cannot diverge.

        Kept from the reverted ``/me`` change: that fix's one durable improvement was
        making this derivation single-sourced off the prop, and ``/users`` still depends
        on it.
        """
        stack = _create_stack(app, env, environment="staging", resource_prefix="acme")
        template = assertions.Template.from_stack(stack)

        users_env = [
            body["Properties"]["Environment"]["Variables"]
            for body in template.find_resources("AWS::Lambda::Function").values()
            if body.get("Properties", {})
            .get("Environment", {})
            .get("Variables", {})
            .get("RESOURCE_NAME")
            == "users"
        ]
        assert len(users_env) == 1
        assert users_env[0]["TENANTS_TABLE_NAME"] == "acme-staging-config", users_env[0][
            "TENANTS_TABLE_NAME"
        ]


class TestApiGatewayIntegration:
    """The Users Service stack SHALL attach resources to the shared API Gateway."""

    def test_api_gateway_resources_created(self, app, env):
        """API Gateway resources are created for /users and /me."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        resources = template.find_resources("AWS::ApiGateway::Resource")
        assert len(resources) >= 2, (
            f"Expected at least 2 API Gateway resources, got {len(resources)}"
        )

    def test_proxy_resources_created(self, app, env):
        """Proxy resources ({proxy+}) are created for both /users and /me."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        resources = template.find_resources("AWS::ApiGateway::Resource")
        proxy_resources = [
            r for r in resources.values() if r.get("Properties", {}).get("PathPart") == "{proxy+}"
        ]
        assert len(proxy_resources) == 2, (  # /users/{proxy+} and /me/{proxy+}
            f"Expected 2 proxy resources (users + me), got {len(proxy_resources)}"
        )


class TestOutputs:
    """The Users Service stack SHALL create CloudFormation outputs."""

    def test_users_table_name_output(self, app, env):
        """Stack outputs the Users table name."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_output(
            "UsersTableName",
            {"Description": "Users DynamoDB table name"},
        )

    def test_users_api_function_arn_output(self, app, env):
        """Stack outputs the Users API function ARN."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_output(
            "UsersApiFunctionArn",
            {"Description": "Users API Lambda function ARN"},
        )

    def test_me_api_function_arn_output(self, app, env):
        """Stack outputs the Me API function ARN."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_output(
            "MeApiFunctionArn",
            {"Description": "Me API Lambda function ARN"},
        )


class TestInitialUserTenantSeed:
    """The Users Service stack SHALL seed the initial admin's tenant records.

    Covers AC #1/#2 via the dedicated seed Lambda (OQ #2 resolved): the previous
    AwsCustomResource seed read the sub via ``UserAttributes.0.Value`` — but
    AdminGetUser returns attributes in NO guaranteed order (in the deployed pool
    index 0 is the *email*), so it wrote ``USER#{email}`` rows the pre-token
    Lambda (which reads ``USER#{sub}``) never finds. The stack now wires a
    custom-resource Lambda that resolves the sub by attribute NAME; the item
    shape and idempotency contracts are unit tested in
    ``tests/unit/custom_resources/test_seed_initial_user_tenant.py``.
    """

    @staticmethod
    def _seed_fn_resources(template: assertions.Template) -> dict:
        """All Lambda functions named as the users-tenant-seed handler."""
        return {
            logical_id: res
            for logical_id, res in template.find_resources("AWS::Lambda::Function").items()
            if "users-tenant-seed" in str(res.get("Properties", {}).get("FunctionName", ""))
        }

    def test_seed_lambda_present(self, app, env):
        """The initial-user tenant seed Lambda exists with the expected runtime."""
        stack = _create_stack(app, env, resource_prefix="ml2")
        template = assertions.Template.from_stack(stack)

        fns = self._seed_fn_resources(template)
        assert fns, "Expected a users-tenant-seed Lambda function in the template"
        props = next(iter(fns.values()))["Properties"]
        assert props["Runtime"] == "python3.13"
        assert props["Handler"] == "handler.handler"

    def test_seed_custom_resource_carries_contract_properties(self, app, env):
        """The seed CustomResource passes table, pool, email and tenant to the handler."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        crs = [
            res
            for res in template.find_resources("AWS::CloudFormation::CustomResource").values()
            if "InitialUserEmail" in res.get("Properties", {})
        ]
        assert crs, "Expected the SeedInitialUserTenantCR custom resource"
        props = crs[0]["Properties"]
        for key in ("TableName", "UserPoolId", "InitialUserEmail", "DefaultTenantId"):
            assert key in props, f"Seed CustomResource missing property {key}"
        assert props["DefaultTenantId"] == "default"
        # SeedVersion forces an Update-event re-run in already-deployed
        # environments (the old AwsCustomResource seed was Create-only, so its
        # fixes never re-executed there).
        assert "SeedVersion" in props

    def test_seed_lambda_iam_grants(self, app, env):
        """The seed Lambda can look up the sub and seed through the membership store.

        Assertions are scoped to policies attached to the seed function's OWN
        role — aggregating every policy in the stack would let another Lambda's
        grants mask a missing seed permission (deploy-time failure).
        """
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        seed_fn = next(iter(self._seed_fn_resources(template).values()))
        seed_role_id = seed_fn["Properties"]["Role"]["Fn::GetAtt"][0]

        actions: set[str] = set()
        for res in template.find_resources("AWS::IAM::Policy").values():
            if {"Ref": seed_role_id} not in res["Properties"].get("Roles", []):
                continue
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]:
                action = stmt.get("Action", [])
                actions.update([action] if isinstance(action, str) else action)
        assert "cognito-idp:AdminGetUser" in actions
        assert {"dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:ConditionCheckItem"} <= actions
        # The seed never deletes: only the membership store writes these rows.
        assert "dynamodb:DeleteItem" not in actions

    def test_seed_grants_the_initial_user_platform_operators(self, app, env):
        """The seed is handed the Permissions table and may put to it only."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)
        cr = next(
            r
            for r in template.find_resources("AWS::CloudFormation::CustomResource").values()
            if "InitialUserEmail" in r["Properties"]
        )
        perms_table = cr["Properties"]["PermissionsTableName"]
        assert "permissions" in perms_table

        seed_fn = next(iter(self._seed_fn_resources(template).values()))
        seed_role_id = seed_fn["Properties"]["Role"]["Fn::GetAtt"][0]
        perms_grants = [
            stmt
            for res in template.find_resources("AWS::IAM::Policy").values()
            if {"Ref": seed_role_id} in res["Properties"].get("Roles", [])
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]
            if f"table/{perms_table}" in str(stmt["Resource"])
        ]
        assert perms_grants and all(s["Action"] == "dynamodb:PutItem" for s in perms_grants)


class TestEnvironmentVariability:
    """The Users Service stack SHALL work across all environments."""

    @settings(max_examples=3, deadline=None)
    @given(environment=st.sampled_from(_CONFIG_ENVS))
    def test_table_name_varies_by_environment(self, environment: str):
        """Table name embeds the environment segment ({prefix}-{env}-users).

        Sampled from the environments the repo config defines — ConfigManager
        refuses to synth any other environment. The prefix segment is the one
        the stack props carry, not the config's.
        """
        app = App()
        env = Environment(account="123456789012", region="us-east-1")
        stack = _create_stack(app, env, environment=environment)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"TableName": f"{_STACK_PREFIX}-{environment}-users"},
        )

    @settings(max_examples=3, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_lambda_count_consistent_across_environments(self, environment: str):
        """Both Lambda functions are created regardless of environment."""
        app = App()
        env = Environment(account="123456789012", region="us-east-1")
        stack = _create_stack(app, env, environment=environment)
        template = assertions.Template.from_stack(stack)

        # 6 Lambdas: users-api + me-api + deprovision-worker +
        # me-erase-user-data worker + users-tenant-seed handler + its
        # Provider-framework onEvent Lambda. The API deployment trigger reuses a
        # shared provider outside this stack.
        template.resource_count_is("AWS::Lambda::Function", 6)


class TestDeprovisionWorker:
    """The tenant-deprovision worker + its erasure-contract wiring."""

    def test_deprovision_worker_lambda_created(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)
        # A worker Lambda with the users-table + cognito-pool env is present.
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": assertions.Match.object_like(
                        {
                            "USERS_TABLE_NAME": assertions.Match.any_value(),
                            "COGNITO_USER_POOL_ID": assertions.Match.any_value(),
                        }
                    )
                }
            },
        )

    def test_subscribes_to_tenant_deletion_requested(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": {
                    "source": ["media-lake.tenants"],
                    "detail-type": ["TenantDeletionRequested"],
                }
            },
        )

    def test_has_dlq(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)
        # At least one SQS DLQ exists (the deprovision worker's).
        queues = template.find_resources("AWS::SQS::Queue")
        assert queues, "expected a deprovision-worker DLQ"

    def test_function_errors_go_to_the_dlq(self, app, env):
        """Retries exhausted on a function error land in the DLQ, not on the floor."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)
        configs = {
            lid: c
            for lid, c in template.find_resources("AWS::Lambda::EventInvokeConfig").items()
            if "Deprovision" in lid
        }
        assert len(configs) == 1, configs
        (config,) = configs.values()
        props = config["Properties"]
        assert props["MaximumRetryAttempts"] == 2
        destination = props["DestinationConfig"]["OnFailure"]["Destination"]
        (queue_ref,) = destination["Fn::GetAtt"][:1]
        assert template.find_resources("AWS::SQS::Queue")[queue_ref]

    def test_worker_can_delete_orphaned_cognito_users(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": assertions.Match.array_with(
                                        ["cognito-idp:AdminDeleteUser"]
                                    ),
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )


def _statements(template) -> list[dict]:
    return [
        stmt
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
    ]


def _actions(stmt: dict) -> list[str]:
    action = stmt.get("Action", [])
    return [action] if isinstance(action, str) else action


def _resource_strings(stmt: dict) -> list[str]:
    import json

    resources = stmt.get("Resource", [])
    resources = resources if isinstance(resources, list) else [resources]
    return [json.dumps(r) for r in resources]


class TestLeastPrivilegeAndConfig:
    def test_tenant_display_grant_matches_the_stage_then_method_arn_shape(self, app, env):
        """execute-api ARNs are ``{api}/{stage}/{METHOD}/{path}``; the stage is ``v1``.

        ``*/*/GET/v1/tenants/displays`` put the stage inside the path, so it
        matched no real method. The grant is bookkeeping today (methods are
        CUSTOM-authorized) but it should describe the route it names.
        """
        template = assertions.Template.from_stack(_create_stack(app, env))
        invoke = [s for s in _statements(template) if "execute-api:Invoke" in _actions(s)]
        resources = [r for s in invoke for r in _resource_strings(s)]
        tenant_grants = [r for r in resources if "tenants" in r]
        assert tenant_grants, resources
        assert all("/v1/GET/tenants/" in r for r in tenant_grants), tenant_grants
        assert not any("GET/v1/" in r for r in resources), resources

    def test_unused_cognito_actions_are_not_granted(self, app, env):
        template = assertions.Template.from_stack(_create_stack(app, env))
        actions = {a for s in _statements(template) for a in _actions(s)}
        assert "cognito-idp:AdminSetUserPassword" not in actions

    def test_deprovision_worker_can_only_find_and_delete_users(self, app, env):
        """Delete, plus ListUsers to find an SSO user's username from their sub."""
        template = assertions.Template.from_stack(_create_stack(app, env))
        cognito = [
            s
            for s in _statements(template)
            if "cognito-idp:AdminDeleteUser" in _actions(s)
            and "cognito-idp:AdminCreateUser" not in _actions(s)
        ]
        assert cognito
        assert all(
            sorted(_actions(s)) == ["cognito-idp:AdminDeleteUser", "cognito-idp:ListUsers"]
            for s in cognito
        )

    def test_lambda_log_retention_follows_the_deploy_config(self, app, env):
        from aws_cdk import aws_logs as logs

        template = assertions.Template.from_stack(
            _create_stack(app, env, log_retention=logs.RetentionDays.ONE_YEAR)
        )
        retentions = {
            g["Properties"].get("RetentionInDays")
            for g in template.find_resources("AWS::Logs::LogGroup").values()
        }
        assert retentions == {365}, retentions


class TestMeErasureWorker:
    def test_subscribes_through_a_buffered_queue(self, app, env):
        """Subscriber → queue → Lambda: an erasure must not be lost (durable event handoff).

        On EventsV2 the queue is fed by a V2 subscriber and no classic rule (the
        V2 → classic bridge would deliver twice). Erasure is not order-sensitive, so
        the subscriber is UNORDERED to a standard queue.
        """
        template = assertions.Template.from_stack(_create_stack(app, env))
        assert not [
            lid for lid in template.find_resources("AWS::Events::Rule") if "MeEraseUserData" in lid
        ]
        subs = [
            r["Properties"]
            for lid, r in template.find_resources("AWS::EventsV2::Subscriber").items()
            if "MeEraseUserData" in lid
        ]
        assert len(subs) == 1
        (sub,) = subs
        assert sub["Type"] == "UNORDERED"
        (flt,) = sub["FilterConfiguration"]["Filters"]
        assert json.loads(flt["Pattern"]) == {
            "source": ["media-lake.tenants", "media-lake.users"],
            "detail-type": ["TenantDeletionRequested", "MemberRemoved", "UserDeleted"],
        }
        assert "Queue" in json.dumps(sub["InvokeConfiguration"]["TargetArn"])
        assert "SqsParameters" not in sub["InvokeConfiguration"]
        assert sub["OnFailureConfiguration"]["Arn"]

    def test_the_worker_reads_the_queue_with_partial_batch_reporting(self, app, env):
        template = assertions.Template.from_stack(_create_stack(app, env))
        mappings = [
            m["Properties"]
            for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "MeEraseUserData" in json.dumps(m["Properties"]["FunctionName"])
        ]
        assert len(mappings) == 1
        assert mappings[0]["FunctionResponseTypes"] == ["ReportBatchItemFailures"]

    def test_it_can_reach_only_the_me_table(self, app, env):
        template = assertions.Template.from_stack(_create_stack(app, env))
        (worker,) = [
            body
            for lid, body in template.find_resources("AWS::Lambda::Function").items()
            if "MeEraseUserData" in lid
        ]
        assert set(worker["Properties"]["Environment"]["Variables"]) >= {"ME_TABLE_NAME"}
        for statement in _role_statements(template, worker):
            actions = _as_list(statement.get("Action"))
            assert not any(a.startswith("cognito-idp:") for a in actions)
            if any(a.startswith("dynamodb:") for a in actions):
                assert "UsersTable" not in json.dumps(statement.get("Resource"))


def test_every_method_in_the_stack_uses_the_custom_authorizer(app, env):
    """The /me identity resources were added by mount_routes; none may be open."""
    template = assertions.Template.from_stack(_create_stack(app, env))
    methods = [
        m["Properties"]
        for m in template.find_resources("AWS::ApiGateway::Method").values()
        if m["Properties"]["HttpMethod"] != "OPTIONS"
    ]
    assert len(methods) >= 15
    for props in methods:
        assert props["AuthorizationType"] == "CUSTOM", props
        assert props.get("AuthorizerId"), props
