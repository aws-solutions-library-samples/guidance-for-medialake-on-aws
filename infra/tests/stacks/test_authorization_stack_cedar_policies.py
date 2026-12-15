"""Synth-level regression for the permit-only Cedar policy set.

The RBAC + ABAC permit-only composition authors five Cedar policies in
:class:`AuthorizationStack` and validated the synthesized template *manually*
via ``make synth``. The backend guardrail
(``backend/tests/guardrails/test_permit_only_invariant.py``) locks the
permit-only invariant at the **source-text (AST)** level only — it parses
``authorization_stack.py`` and never synthesizes.

This test closes that gap by asserting the invariant on the **synthesized
CloudFormation template**: the actual ``AWS::VerifiedPermissions::Policy``
resources CDK emits. A refactor of how the policies are constructed, a CDK
upgrade, or a mis-wired ``StaticPolicyDefinitionProperty`` could silently break
the synthesized policy set while the source-text guardrail still passes — this
catches that.

Locks:
- Exactly FIVE Cedar policies synthesize.
- Exactly ONE is a ``forbid`` (tenant isolation); the other four are ``permit``.
- The single forbid keys off a cross-tenant ``tenant_id`` mismatch.
- The new ``TenantMemberGeneralAccessPolicy`` synthesizes with its same-tenant
  permit statement.
- The owner policy carries NO fake ``owner == principal`` universal grant beyond
  its guarded ``resource has owner`` form (the fix is a Lambda concern,
  but the policy must still be the guarded owner permit, not an unconditional one).
"""

import re

import pytest
from aws_cdk import App, Environment, assertions

from stacks.authorization_stack import AuthorizationStack, AuthorizationStackProps

# Static, test-only naming inputs (decoupled from the real deploy config).
TEST_RESOURCE_PREFIX = "ml2"
TEST_ENVIRONMENT = "dev"

_POLICY_TYPE = "AWS::VerifiedPermissions::Policy"


@pytest.fixture(autouse=True)
def _symlink_backend():
    """Override the conftest backend-symlink fixture — not needed here."""
    yield


@pytest.fixture
def app() -> App:
    return App()


@pytest.fixture
def env() -> Environment:
    return Environment(account="123456789012", region="us-east-1")


@pytest.fixture
def template(app, env) -> assertions.Template:
    """Synthesize an AuthorizationStack with AVP enabled and return its template.

    Cognito IDs are passed directly so no SSM context lookup is required at synth.
    """
    stack = AuthorizationStack(
        app,
        "TestAuthorizationStack",
        props=AuthorizationStackProps(
            environment=TEST_ENVIRONMENT,
            resource_prefix=TEST_RESOURCE_PREFIX,
            cognito_user_pool_id="us-east-1_TESTPOOL",
            cognito_user_pool_client_id="test-client-id",
            enable_avp=True,
        ),
        env=env,
    )
    return assertions.Template.from_stack(stack)


def _policy_statements(template: assertions.Template) -> list[str]:
    """Return every synthesized Cedar policy statement string."""
    policies = template.find_resources(_POLICY_TYPE)
    statements: list[str] = []
    for resource in policies.values():
        stmt = resource["Properties"]["Definition"]["Static"]["Statement"]
        # Statement is a plain string literal (no CFN intrinsics in these policies).
        assert isinstance(stmt, str), f"unexpected non-string statement: {stmt!r}"
        statements.append(stmt)
    return statements


def _count_effect(statement: str, effect: str) -> int:
    """Count statement-leading ``permit(`` / ``forbid(`` occurrences.

    Mirrors the backend guardrail's matcher so the two layers agree on how an
    effect keyword is counted (leading position + ``(``), ignoring the word
    inside a description or comment.
    """
    pattern = re.compile(rf"(?:^|\s){re.escape(effect)}\s*\(", re.MULTILINE)
    return len(pattern.findall(statement))


class TestSynthesizedCedarPolicySet:
    def test_exactly_nine_cedar_policies_synthesize(self, template):
        """The set materializes as nine AVP policies (the eight below + the collection forbid).

        Original 5 + OwnerTeamFullAccessPolicy +
        SharedResourceAccessPolicy (7.3) + UploadTargetAccessPolicy
        (declared-route authorization).
        """
        template.resource_count_is(_POLICY_TYPE, 9)

    def test_exactly_two_forbids_all_others_permit(self, template):
        """On the synthesized template: tenant isolation and collection no-access forbid."""
        statements = _policy_statements(template)
        assert len(statements) == 9

        forbids = sum(_count_effect(s, "forbid") for s in statements)
        permits = sum(_count_effect(s, "permit") for s in statements)
        assert forbids == 2, (
            f"permit-only invariant broken in synth: expected exactly TWO forbids, found {forbids}"
        )
        assert permits == 7, f"expected seven permit policies, found {permits}"

    def test_epic7_team_owner_and_share_policies_present(self, template):
        """A later change adds a team-owner permit and an additive-share permit."""
        statements = _policy_statements(template)
        team_owner = [s for s in statements if "resource has owner_team" in s]
        shared = [s for s in statements if "shared_with_users" in s or "shared_with_teams" in s]
        assert len(team_owner) == 1, "expected OwnerTeamFullAccessPolicy"
        assert len(shared) == 1, "expected SharedResourceAccessPolicy"
        # Both must be permits (additive; never a forbid).
        assert _count_effect(team_owner[0], "permit") == 1
        assert _count_effect(shared[0], "permit") == 1

    def test_one_forbid_is_tenant_isolation(self, template):
        """One forbid is the cross-tenant ``tenant_id`` mismatch deny."""
        statements = _policy_statements(template)
        forbids = [s for s in statements if _count_effect(s, "forbid") >= 1]
        isolation = [f for f in forbids if "principal.tenant_id != resource.tenant_id" in f]
        assert len(isolation) == 1

    def test_the_other_forbid_denies_a_collection_with_no_level(self, template):
        """It names only the Collection type, denies ``none`` and an absent level, and exempts
        a route that names no instance (``route_scoped``): list and create must keep working."""
        statements = _policy_statements(template)
        (forbid,) = [s for s in statements if "resource is MediaLake::Collection" in s]
        assert _count_effect(forbid, "forbid") == 1 and _count_effect(forbid, "permit") == 0
        # Written with a positive ``has`` guard: Cedar's validator does not refine an
        # optional attribute through ``!(has) || ...``, and AVP rejects that form.
        assert '!(resource has access_level && resource.access_level != "none")' in forbid
        assert "!(resource has route_scoped && resource.route_scoped)" in forbid

    def test_tenant_member_general_access_policy_present(self, template):
        """The in-tenant permit synthesizes with its same-tenant clause."""
        statements = _policy_statements(template)
        same_tenant_permits = [
            s
            for s in statements
            if _count_effect(s, "permit") >= 1
            and "principal.tenant_id == resource.tenant_id" in s
            and "platform_operator" not in s
            and "upload_allowed_users" not in s
        ]
        # Exactly one unconditional (non-admin-scoped) same-tenant permit:
        # the TenantMemberGeneralAccessPolicy. (The upload-target permit also
        # carries the same-tenant clause but is allow-list-guarded — excluded.)
        assert len(same_tenant_permits) == 1, (
            "expected exactly one non-admin same-tenant permit (TenantMemberGeneralAccessPolicy)"
        )
        # Declared-route authorization: the broad permit must carve out the
        # 'upload' action — without the carve-out, per-target upload grants
        # would be unenforceable (any in-tenant member could upload anywhere).
        assert 'MediaLake::Action::"upload"' in same_tenant_permits[0], (
            "TenantMemberGeneralAccessPolicy must carve out the 'upload' action"
        )
        assert "unless" in same_tenant_permits[0]

    def test_policy_descriptions_fit_the_avp_limit(self, template):
        """AWS::VerifiedPermissions::Policy caps Description at 150 chars.

        CloudFormation EARLY-VALIDATES this and rejects the change set — which
        aborts every remaining stack in a --all deploy (found live on a
        41-stack deployment; the env looked half-deployed with no CDK error in
        the failed stack itself)."""
        policies = template.find_resources(_POLICY_TYPE)
        for name, res in policies.items():
            desc = res["Properties"]["Definition"]["Static"].get("Description", "")
            assert len(desc) <= 150, (
                f"{name} Description is {len(desc)} chars (max 150) — "
                f"CloudFormation will reject the change set at deploy time"
            )

    def test_upload_target_policy_is_allowlist_guarded(self, template):
        """UploadTargetAccessPolicy grants 'upload' only via the allow-lists."""
        statements = _policy_statements(template)
        upload_policies = [s for s in statements if "upload_allowed_users" in s]
        assert len(upload_policies) == 1, "expected exactly one UploadTargetAccessPolicy"
        policy = upload_policies[0]
        assert _count_effect(policy, "permit") == 1 and _count_effect(policy, "forbid") == 0
        assert 'action == MediaLake::Action::"upload"' in policy
        assert "principal.tenant_id == resource.tenant_id" in policy
        assert "upload_allowed_teams" in policy

        # The load-bearing clause: the permit must require the PRINCIPAL to be a
        # member of the target's allow-list. Merely referencing the attributes is
        # not enough -- a weakened form such as
        #   when { ... && resource has upload_allowed_users }
        # still mentions them while letting ANY in-tenant member upload to any
        # target that has at least one grant. Assert both membership branches.
        assert "principal in resource.upload_allowed_users" in policy, (
            "upload permit must require principal membership in the user "
            "allow-list, not merely that the attribute exists"
        )
        assert "principal in resource.upload_allowed_teams" in policy, (
            "upload permit must require principal membership in the team "
            "allow-list, not merely that the attribute exists"
        )
        # Both branches stay guarded by `has`, so an ABSENT allow-list (every
        # grant revoked) leaves the permit dormant rather than erroring.
        assert "resource has upload_allowed_users" in policy
        assert "resource has upload_allowed_teams" in policy

    def test_owner_policy_is_guarded_not_unconditional(self, template):
        """The owner permit stays guarded by ``resource has owner`` — it must NOT
        be an unconditional grant (the always-owner bug was on the Lambda side,
        but the policy itself must remain the guarded owner form)."""
        statements = _policy_statements(template)
        owner_permits = [s for s in statements if "resource.owner == principal" in s]
        assert len(owner_permits) == 1
        assert "resource has owner" in owner_permits[0], (
            "owner permit must be guarded by `resource has owner` so an absent "
            "owner attribute makes it dormant"
        )


class TestAvpDisabledSynthesizesNoPolicies:
    def test_no_policies_when_avp_disabled(self, app, env):
        """With AVP disabled the stack authors no Cedar policies at all."""
        stack = AuthorizationStack(
            app,
            "TestAuthorizationStackNoAvp",
            props=AuthorizationStackProps(
                environment=TEST_ENVIRONMENT,
                resource_prefix=TEST_RESOURCE_PREFIX,
                cognito_user_pool_id="us-east-1_TESTPOOL",
                cognito_user_pool_client_id="test-client-id",
                enable_avp=False,
            ),
            env=env,
        )
        template = assertions.Template.from_stack(stack)
        template.resource_count_is(_POLICY_TYPE, 0)


class TestCollectionAccessLevelAttribute:
    """A collection carries the caller's computed level; Cedar never sees grants."""

    def test_the_collection_entity_declares_an_optional_string_access_level(self, template):
        import json

        (store,) = template.find_resources("AWS::VerifiedPermissions::PolicyStore").values()
        schema = json.loads(store["Properties"]["Schema"]["CedarJson"])["MediaLake"]
        attributes = schema["entityTypes"]["Collection"]["shape"]["attributes"]
        assert attributes["access_level"] == {"type": "String", "required": False}
        # ``tenant_id`` stays required: the tenant-isolation forbid keys on it.
        assert attributes["tenant_id"]["required"] is True
