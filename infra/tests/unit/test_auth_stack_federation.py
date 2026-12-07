"""Unit tests for AuthStack enterprise federation.

Validates the synthesized CloudFormation for:
- SAML + OIDC identity providers registered on the pool with configured attribute mapping
- App client supported_identity_providers includes COGNITO PLUS each custom IdP
- custom:idp_source declared on the pool schema
- OIDC client secret sourced from SSM (dynamic reference), never inline
- JIT Lambda wired to BOTH PostConfirmation and PostAuthentication triggers
- JIT Lambda IAM is least-privilege (no over-broad '*' resource on DynamoDB)
- The pre-token Lambda's read-only IAM is unchanged (regression lock on 1.2/1.3)
- No-federation path: no IdP providers, no JIT triggers, single COGNITO provider

Mirrors ``test_auth_stack_v2_trigger.py`` / ``test_auth_stack_initial_user.py``: full
AuthStack via ``Template.from_stack`` with a concrete env.
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import aws_cdk as cdk
from aws_cdk import assertions

from config import ConfigManager
from stacks.auth_stack import AuthStack, AuthStackProps, FederatedIdPProps

# The users table is named by the shared config-driven DynamoDBTable construct, so
# its ARN carries the prefix ConfigManager resolves rather than any prefix this
# test supplies. Derive it instead of hardcoding, so the scoped-grant assertion
# tests the SCOPE (not a wildcard) rather than one deployment's prefix.
_CONFIG_PREFIX = (
    ConfigManager(project_root=Path(__file__).parents[2])
    .get_config("dev")
    .deployment.resource_prefix
)


def _saml_idp() -> FederatedIdPProps:
    return FederatedIdPProps(
        idp_id="okta-corp",
        type="SAML",
        tenant_id="acme",
        metadata_url="https://acme.okta.com/app/x/sso/saml/metadata",
        attribute_mapping={"email": "email", "custom:idp_source": "idp"},
        group_mapping={"Engineering": "eng-team"},
        default_teams=["Viewers"],
    )


def _oidc_idp() -> FederatedIdPProps:
    return FederatedIdPProps(
        idp_id="azure-ad",
        type="OIDC",
        tenant_id="acme",
        issuer="https://login.microsoftonline.com/x/v2.0",
        client_id="client-123",
        client_secret_ssm="/ml2/dev/auth/idp/azure-ad/client-secret",
        attribute_mapping={"email": "email"},
        group_mapping={"Admins": "Admins"},
        default_teams=["Viewers"],
    )


def _template(federated_idps=None) -> assertions.Template:
    app = cdk.App()
    stack = AuthStack(
        app,
        "ml2-dev-AuthStack",
        props=AuthStackProps(
            environment="dev",
            resource_prefix="ml2",
            include_localhost_urls=True,
            federated_idps=federated_idps,
        ),
        env=cdk.Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


class TestIdentityProvidersRegistered:
    """SAML + OIDC providers registered with attribute mapping (AC #1, #3)."""

    def test_both_provider_types_present(self):
        """SAML and OIDC providers are synthesized."""
        t = _template([_saml_idp(), _oidc_idp()])
        providers = t.find_resources("AWS::Cognito::UserPoolIdentityProvider")
        types = sorted(v["Properties"]["ProviderType"] for v in providers.values())
        assert types == ["OIDC", "SAML"]

    def test_saml_provider_has_attribute_mapping(self):
        """SAML provider carries the configured attribute map."""
        t = _template([_saml_idp()])
        t.has_resource_properties(
            "AWS::Cognito::UserPoolIdentityProvider",
            {
                "ProviderType": "SAML",
                "AttributeMapping": assertions.Match.object_like({"email": "email"}),
            },
        )

    def test_oidc_client_secret_is_ssm_sourced_not_inline(self):
        """OIDC secret comes from SSM, never inline.

        ``ssm.StringParameter.value_for_string_parameter`` resolves the secret via a
        CloudFormation SSM parameter (``{'Ref': 'SsmParameterValue...'}``), so the
        literal secret never appears in source or the template. The security property
        is: the secret value is an SSM-backed reference, and the config-supplied SSM
        path (not a secret) is what's embedded.
        """
        t = _template([_oidc_idp()])
        providers = t.find_resources("AWS::Cognito::UserPoolIdentityProvider")
        oidc = next(v for v in providers.values() if v["Properties"]["ProviderType"] == "OIDC")
        client_secret = oidc["Properties"]["ProviderDetails"]["client_secret"]
        rendered = str(client_secret)
        # SSM-backed reference (CFN parameter Ref or a {{resolve:ssm}} token) — never
        # an inline literal value.
        assert "SsmParameterValue" in rendered or "resolve:ssm" in rendered
        # Also confirm the template's parameter is keyed to the configured SSM path.
        params = t.to_json().get("Parameters", {})
        assert any(
            p.get("Type") == "AWS::SSM::Parameter::Value<String>"
            and "azure-ad/client-secret" in str(p.get("Default", ""))
            for p in params.values()
        )


class TestAppClientSupportedProviders:
    """App client lists COGNITO plus each custom IdP (AC #1)."""

    def test_supported_providers_include_cognito_and_customs(self):
        """COGNITO preserved + each IdP added."""
        t = _template([_saml_idp(), _oidc_idp()])
        clients = t.find_resources("AWS::Cognito::UserPoolClient")
        # The browser app client; the agents machine clients are COGNITO-only
        # client-credentials clients and take no federation.
        (browser,) = [
            c
            for c in clients.values()
            if "client_credentials" not in c["Properties"].get("AllowedOAuthFlows", [])
            and not c["Properties"].get("ClientName", "").endswith("-external-mcp-client")
        ]
        supported = browser["Properties"]["SupportedIdentityProviders"]
        assert "COGNITO" in supported
        assert "okta-corp" in supported
        assert "azure-ad" in supported
        # The external MCP clients' public client takes the same providers.
        (external,) = [
            c
            for c in clients.values()
            if c["Properties"].get("ClientName", "").endswith("-external-mcp-client")
        ]
        assert sorted(external["Properties"]["SupportedIdentityProviders"]) == sorted(supported)


class TestCustomIdpSourceAttribute:
    """custom:idp_source declared on the pool schema (AC #3d)."""

    def test_idp_source_attribute_present(self):
        """custom:idp_source is a mutable string attribute."""
        t = _template([_saml_idp()])
        t.has_resource_properties(
            "AWS::Cognito::UserPool",
            {
                "Schema": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {"Name": "idp_source", "AttributeDataType": "String", "Mutable": True}
                        )
                    ]
                )
            },
        )

    def test_idp_groups_carrier_attribute_present(self):
        """The external-group carrier attribute exists.

        The IdP group assertion only reaches the JIT trigger if attribute_mapping
        lands it in a *declared* pool attribute. custom:idp_groups is that carrier;
        without it, group_mapping is dead in a deployed pool and every federated
        user falls back to default_teams (breaking "mapped teams" / "unmapped group
        grants nothing"). It is a transient input to the platform-owned mapping,
        never an authz output.
        """
        t = _template([_saml_idp()])
        t.has_resource_properties(
            "AWS::Cognito::UserPool",
            {
                "Schema": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {"Name": "idp_groups", "AttributeDataType": "String", "Mutable": True}
                        )
                    ]
                )
            },
        )


class TestJitTriggersAndIam:
    """JIT Lambda wired to both federated triggers with least-privilege IAM."""

    def test_jit_wired_to_post_confirmation_and_post_authentication(self):
        """Both federated triggers are wired.

        PostConfirmation covers first federated login (PostAuthentication does not
        fire then); PostAuthentication covers subsequent logins.
        """
        t = _template([_saml_idp()])
        pools = t.find_resources("AWS::Cognito::UserPool")
        lambda_config = list(pools.values())[0]["Properties"]["LambdaConfig"]
        assert "PostConfirmation" in lambda_config
        assert "PostAuthentication" in lambda_config

    def test_jit_dynamodb_iam_is_scoped_not_wildcard(self):
        """JIT DynamoDB grant is scoped to the users table."""
        t = _template([_saml_idp()])
        policies = t.find_resources("AWS::IAM::Policy")
        # Find a statement granting dynamodb:PutItem — it must target the users table
        # ARN, never a bare "*".
        found_put = False
        for policy in policies.values():
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt.get("Action", [])
                actions = actions if isinstance(actions, list) else [actions]
                if any(a == "dynamodb:PutItem" for a in actions):
                    found_put = True
                    resource = stmt.get("Resource")
                    assert resource != "*", "JIT DynamoDB grant must not be wildcard"
                    assert f"{_CONFIG_PREFIX}-dev-users" in str(resource)
        assert found_put, "Expected a dynamodb:PutItem grant on the JIT Lambda role"

    def test_no_federation_means_no_jit_triggers(self):
        """No configured IdPs → no JIT triggers (no regression)."""
        t = _template(None)
        pools = t.find_resources("AWS::Cognito::UserPool")
        lambda_config = list(pools.values())[0]["Properties"].get("LambdaConfig", {})
        assert "PostConfirmation" not in lambda_config
        assert "PostAuthentication" not in lambda_config

    def test_no_federation_means_single_cognito_provider(self):
        """No IdPs → no provider resources, client default preserved."""
        t = _template(None)
        assert t.find_resources("AWS::Cognito::UserPoolIdentityProvider") == {}


class TestPreTokenLambdaReadOnlyRegression:
    """The pre-token Lambda stays read-only — JIT never added writes to it (1.2/1.3)."""

    def test_pre_token_role_has_no_write_actions(self):
        """MUST-PRESERVE — pre-token IAM remains read-only.

        The pre-token Lambda's DynamoDB grant must contain only read actions
        (GetItem/Query/BatchGetItem) — never PutItem/UpdateItem/DeleteItem. All JIT
        writes live in the separate JIT Lambda role.
        """
        t = _template([_saml_idp()])
        policies = t.find_resources("AWS::IAM::Policy")

        write_actions = {"dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"}
        for policy_id, policy in policies.items():
            # The pre-token policy is the one whose role is the PreTokenGen function role.
            role_refs = str(policy["Properties"].get("Roles", ""))
            if "PreTokenGen" not in role_refs:
                continue
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt.get("Action", [])
                actions = actions if isinstance(actions, list) else [actions]
                ddb_writes = [a for a in actions if a in write_actions]
                assert not ddb_writes, f"Pre-token role must not have write actions: {ddb_writes}"


class TestPreTokenLambdaSignInPath:
    """Every sign-in waits on this trigger, so its sizing and read shape are pinned."""

    def test_it_gets_one_full_vcpu(self):
        """1,769 MB is one vCPU. At 512 MB (~0.29 vCPU) it was measured cold on almost
        every sign-in on a test deployment at ~1.1 s Init + ~0.9 s handler."""
        t = _template()
        functions = t.find_resources("AWS::Lambda::Function")
        pre_token = [
            f
            for f in functions.values()
            if str(f["Properties"].get("FunctionName", "")).endswith("-pre-token-gen")
        ]
        assert len(pre_token) == 1
        assert pre_token[0]["Properties"]["MemorySize"] == 1769

    def test_the_config_table_is_read_by_batch(self):
        """The tenant status is read in the same one BatchGetItem as the grant rows,
        so the config-table grant is BatchGetItem — and only that."""
        t = _template()
        policies = t.find_resources("AWS::IAM::Policy")
        config_actions: list[str] = []
        for policy in policies.values():
            if "PreTokenGen" not in str(policy["Properties"].get("Roles", "")):
                continue
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                if "-dev-config" in str(stmt.get("Resource", "")):
                    actions = stmt.get("Action", [])
                    config_actions += actions if isinstance(actions, list) else [actions]
        assert config_actions == ["dynamodb:BatchGetItem"]

    def test_every_table_in_the_sign_in_batch_grants_batch_get(self):
        """BatchGetItem is denied as a whole if ANY table in it lacks the action.

        The batch reads the config, permissions AND users tables (the membership
        row that confirms the active-tenant pointer). moto does not enforce IAM,
        so only this test catches a missing grant before sign-in breaks.
        """
        t = _template()
        by_table: dict[str, set[str]] = {}
        for policy in t.find_resources("AWS::IAM::Policy").values():
            if "PreTokenGen" not in str(policy["Properties"].get("Roles", "")):
                continue
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt.get("Action", [])
                actions = actions if isinstance(actions, list) else [actions]
                for table in ("-dev-users", "-dev-permissions", "-dev-config"):
                    if table in str(stmt.get("Resource", "")):
                        by_table.setdefault(table, set()).update(actions)
        assert set(by_table) == {"-dev-users", "-dev-permissions", "-dev-config"}, by_table
        for table, actions in by_table.items():
            assert "dynamodb:BatchGetItem" in actions, (table, actions)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class TestAppClientAttributePermissions:
    """The SPA client must not let a user rewrite tenant scope or grants.

    With no explicit attribute lists, a Cognito app client can read and write
    every attribute, so any signed-in user could call UpdateUserAttributes with
    their own access token and set ``custom:tenant_id`` or
    ``custom:permissions``.
    """

    PROTECTED = {"custom:tenant_id", "custom:role", "custom:permissions", "custom:teams"}

    def _client(self, idps=None) -> dict:
        clients = _template(idps).find_resources("AWS::Cognito::UserPoolClient")
        # The web app client: the agents machine clients and the external MCP
        # client (Agent Fabric) are other clients in the same pool.
        (client,) = [
            c
            for c in clients.values()
            if "-agents-" not in str(c["Properties"].get("ClientName", ""))
            and "external-mcp" not in str(c["Properties"].get("ClientName", ""))
        ]
        return client["Properties"]

    @pytest.mark.parametrize("idps", [None, "federated"])
    def test_platform_attributes_are_not_writable(self, idps):
        props = self._client([_saml_idp(), _oidc_idp()] if idps else None)
        writable = set(props["WriteAttributes"])
        assert writable.isdisjoint(self.PROTECTED), writable & self.PROTECTED
        assert {"email", "given_name", "family_name", "name"} <= writable
        # Federation writes the mapped carriers on every sign-in.
        assert {"custom:idp_source", "custom:idp_groups"} <= writable

    def test_platform_attributes_stay_readable(self):
        readable = set(self._client()["ReadAttributes"])
        assert readable >= self.PROTECTED

    @pytest.mark.parametrize(
        "target", ["custom:tenant_id", "custom:permissions", "custom:teams", "custom:role"]
    )
    def test_an_idp_cannot_be_mapped_onto_platform_attributes(self, target):
        idp = _saml_idp()
        idp.attribute_mapping = {"email": "email", target: "anything"}
        with pytest.raises(ValueError, match="may not target"):
            _template([idp])

    def test_unknown_mapping_targets_are_rejected_not_passed_through(self):
        idp = _saml_idp()
        idp.attribute_mapping = {"email": "email", "nickname": "nick"}
        with pytest.raises(ValueError, match="not supported"):
            _template([idp])
