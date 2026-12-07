"""API stack: the custom authorizer's gateway delegated calls.

The authorizer knows the two gateway clients, reads the agents table's run index
(GSI3) only and the tenant config rows by BatchGet, runs pre-warmed at 40, and both of its
failure responses are retryable 503s with Retry-After.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment, assertions

from stacks.api_stack import ApiStack, ApiStackProps


@pytest.fixture(scope="module")
def template() -> assertions.Template:
    stack = ApiStack(
        App(),
        "TestApiStackGateway",
        props=ApiStackProps(
            environment="dev", resource_prefix="ml2", deploy_api=True, use_custom_authorizer=True
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _authorizer(template):
    for lid, fn in template.find_resources("AWS::Lambda::Function").items():
        env = fn["Properties"].get("Environment", {}).get("Variables", {})
        if "API_KEY_HMAC_SECRET_ARN" in env:
            return lid, fn, env
    raise AssertionError("authorizer not found")


def test_the_authorizer_knows_the_gateway_clients(template) -> None:
    _, _, env = _authorizer(template)
    assert "agents-gateway" in json.dumps(env["AGENTS_GATEWAY_CLIENTS"])
    assert "agents-external-gateway" in json.dumps(env["AGENTS_GATEWAY_CLIENTS"])
    assert env["AGENTS_TABLE_NAME"] and env["TENANTS_TABLE_NAME"]


def test_it_reads_the_run_index_only(template) -> None:
    statements = [
        s
        for p in template.find_resources("AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
    ]
    (lookup,) = [s for s in statements if s.get("Sid") == "GatewayRunLookup"]
    assert lookup["Action"] == "dynamodb:Query"
    assert json.dumps(lookup["Resource"]).endswith('/index/GSI3"')
    (reads,) = [s for s in statements if s.get("Sid") == "GatewayAccessReads"]
    assert "dynamodb:BatchGetItem" in reads["Action"]


def test_provisioned_concurrency_40(template) -> None:
    aliases = [
        a["Properties"]
        for a in template.find_resources("AWS::Lambda::Alias").values()
        if "ProvisionedConcurrencyConfig" in a["Properties"]
    ]
    versions = [
        v["Properties"]
        for v in template.find_resources("AWS::Lambda::Version").values()
        if "ProvisionedConcurrencyConfig" in v["Properties"]
    ]
    values = [
        c["ProvisionedConcurrencyConfig"]["ProvisionedConcurrentExecutions"]
        for c in [*aliases, *versions]
    ]
    assert 40 in values


@pytest.mark.parametrize("response_type", ["AUTHORIZER_FAILURE", "AUTHORIZER_CONFIGURATION_ERROR"])
def test_authorizer_failures_are_retryable_503s(template, response_type) -> None:
    (resp,) = [
        r["Properties"]
        for r in template.find_resources("AWS::ApiGateway::GatewayResponse").values()
        if r["Properties"]["ResponseType"] == response_type
    ]
    assert resp["StatusCode"] == "503"
    assert resp["ResponseParameters"]["gatewayresponse.header.Retry-After"] == "'2'"


def test_it_reads_only_the_agent_fields_of_a_run_row(template) -> None:
    """Decided 2026-11-07 (B): the run row names the agent for attribution.

    GetItem on the base table, limited to the three agent fields and the keys,
    with SPECIFIC_ATTRIBUTES, so the authorizer still sees nothing else a run holds.
    """
    statements = [
        s
        for p in template.find_resources("AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
    ]
    (row,) = [s for s in statements if s.get("Sid") == "GatewayRunAgent"]
    assert row["Action"] == "dynamodb:GetItem"
    assert json.dumps(row["Resource"]).endswith('-agents"')
    cond = row["Condition"]
    # ``stream``: the pinned runtime role a runtime caller proof must name
    # (service-caller-proof design, section 3).
    assert sorted(cond["ForAllValues:StringEquals"]["dynamodb:Attributes"]) == [
        "PK",
        "SK",
        "agent_id",
        "agent_version",
        "session_id",
        "stream",
    ]
    assert cond["StringEqualsIfExists"]["dynamodb:Select"] == "SPECIFIC_ATTRIBUTES"


def test_the_authorizer_binds_agents_api_to_its_role_parameter(template) -> None:
    # service-caller-proof design, sections 3 and 5.
    _, _, env = _authorizer(template)
    params = json.loads(env["CALLER_PROOF_ROLE_PARAMS"])
    assert params == {"agents-api": "/ml2/dev/opensearch/roles/agents-role-arn"}
    assert "CALLER_PROOF_REQUIRED" in env
    statements = [
        s
        for p in template.find_resources("AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
    ]
    (read,) = [s for s in statements if s.get("Sid") == "CallerProofRoleParams"]
    assert read["Action"] == "ssm:GetParameter"
    assert json.dumps(read["Resource"]).endswith(
        'parameter/ml2/dev/opensearch/roles/agents-role-arn"'
    )


def test_the_authorizer_reads_platform_and_pipeline_role_tags(template) -> None:
    # service-caller-proof design, section 8: a proven pipeline node's tenant is
    # its pipeline role's IntegrationTenantId tag.
    _, _, env = _authorizer(template)
    assert env["PIPELINE_NODE_ROLE_PREFIX"] == "ml2-dev-pipe-role-"
    assert env["SERVICE_CALLER_ROLE_PREFIX"] == "ml2-dev-"
    statements = [
        s
        for p in template.find_resources("AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
    ]
    (read,) = [s for s in statements if s.get("Sid") == "ServiceCallerRoleTags"]
    assert read["Action"] == "iam:ListRoleTags"
    # Section 9: every platform role is {prefix}-{env}-..., pipeline roles included.
    assert read["Resource"] == "arn:aws:iam::123456789012:role/ml2-dev-*"
