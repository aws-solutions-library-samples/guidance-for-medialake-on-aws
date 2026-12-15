"""Agents stack runtimes: the live endpoints and the runtime grants.

Each runtime's ``live`` endpoint follows the runtime's current version
and no ``production`` endpoint remains. The runtime roles hold the
two runtime-route method ARNs, the run store's ``runs/*``, the metric namespaces, and (the
IAM-inbound runtime only) the machine secret, and nothing wider. Also covered: the
observability settings, the gateway's clients and MCP versions.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk.assertions import Template

from constants import AgentsServiceConstants

from .test_agents_service_hardening import template as _stack_template


@pytest.fixture(scope="module")
def template():
    """The agents stack template, synthesised once (the hardening test's fixture)."""
    return _stack_template.__wrapped__()


def _runtimes(template: Template) -> dict[str, dict]:
    return {
        lid: r["Properties"]
        for lid, r in template.find_resources("AWS::BedrockAgentCore::Runtime").items()
    }


def _runtime_id(template: Template, needle: str) -> str:
    (lid,) = [k for k in _runtimes(template) if needle in k]
    return lid


def _role_statements(template: Template, runtime_lid: str) -> list[dict]:
    role_ref = _runtimes(template)[runtime_lid]["RoleArn"]["Fn::GetAtt"][0]
    out = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        roles = policy["Properties"].get("Roles", [])
        if {"Ref": role_ref} in roles:
            out.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return out


def _actions(stmt: dict) -> list[str]:
    a = stmt["Action"]
    return a if isinstance(a, list) else [a]


def _flat(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and "Fn::Join" in value:
        return "".join(v if isinstance(v, str) else "<t>" for v in value["Fn::Join"][1])
    return "<t>"


@pytest.fixture(scope="module")
def chat(template) -> str:
    return _runtime_id(template, "InterfaceAgentRuntime")


@pytest.fixture(scope="module")
def task(template) -> str:
    return _runtime_id(template, "WorkflowRuntime")


class TestTheLiveEndpoints:
    def test_one_live_endpoint_per_runtime_at_its_current_version(self, template) -> None:
        endpoints = template.find_resources("AWS::BedrockAgentCore::RuntimeEndpoint")
        assert len(endpoints) == 2
        runtimes = set(_runtimes(template))
        for ep in endpoints.values():
            props = ep["Properties"]
            assert props["Name"] == AgentsServiceConstants.RUNTIME_ENDPOINT_NAME == "live"
            runtime_lid = props["AgentRuntimeId"]["Fn::GetAtt"][0]
            assert runtime_lid in runtimes
            assert props["AgentRuntimeVersion"] == {
                "Fn::GetAtt": [runtime_lid, "AgentRuntimeVersion"]
            }

    def test_no_production_endpoint(self, template) -> None:
        names = [
            ep["Properties"]["Name"]
            for ep in template.find_resources("AWS::BedrockAgentCore::RuntimeEndpoint").values()
        ]
        assert "production" not in names


class TestTheRuntimeEnvironment:
    def test_no_table_or_artifact_bucket(self, template) -> None:
        for props in _runtimes(template).values():
            env = props.get("EnvironmentVariables", {})
            assert "AGENTS_TABLE" not in env
            assert "AGENTS_ARTIFACTS_BUCKET" not in env

    def test_both_carry_the_run_inputs_and_observability(self, template) -> None:
        for props in _runtimes(template).values():
            env = props["EnvironmentVariables"]
            for key in (
                "API_ENDPOINT",
                "GATEWAY_MCP_URL",
                "RUN_STORE_BUCKET",
                "RECORD_RUN_CONTENT",
            ):
                assert key in env, key
            assert env["AGENT_OBSERVABILITY_ENABLED"] == "true"
            assert env["POWERTOOLS_METRICS_NAMESPACE"] == "MediaLake/Agents"

    def test_tracing_follows_the_switch(self, template) -> None:
        # agents.runtime_tracing_enabled defaults to true; the stack props carry it.
        logs = template.find_resources("AWS::Logs::Delivery")
        assert logs, "tracing on should deliver runtime traces"

    def test_only_the_iam_inbound_runtime_holds_the_machine_client(
        self, template, chat, task
    ) -> None:
        chat_env = _runtimes(template)[chat]["EnvironmentVariables"]
        task_env = _runtimes(template)[task]["EnvironmentVariables"]
        for key in (
            "AGENTS_RUNTIME_CLIENT_ID",
            "AGENTS_RUNTIME_CLIENT_SECRET_ARN",
            "AGENTS_TOKEN_URL",
            "AGENTS_RUNTIME_TOKEN_SCOPE",
        ):
            assert key in task_env
            assert key not in chat_env
        assert task_env["AGENTS_RUNTIME_TOKEN_SCOPE"] == "mlake-dev-agents/runtime"


class TestTheRuntimeGrants:
    def test_no_registration_read(self, template, chat, task) -> None:
        for lid in (chat, task):
            sids = {s.get("Sid") for s in _role_statements(template, lid)}
            assert "ReadAgentRegistration" not in sids
            assert "InternalApiInvoke" not in sids

    def test_no_execute_api_grant(self, template, chat, task) -> None:
        """The runtime's routes are CUSTOM methods under /agents/{proxy+} (decided
        2026-11-12): the custom authorizer authorizes the runtimes as the
        agents-run-contract service, so no role needs execute-api:Invoke."""
        for lid in (chat, task):
            invokes = [
                s for s in _role_statements(template, lid) if "execute-api:Invoke" in _actions(s)
            ]
            assert invokes == []

    def test_run_store_writes_only_under_runs(self, template, chat, task) -> None:
        for lid in (chat, task):
            (stmt,) = [
                s for s in _role_statements(template, lid) if s.get("Sid") == "RunStoreWrite"
            ]
            assert _actions(stmt) == ["s3:PutObject"]
            assert _flat(stmt["Resource"]).endswith("/agent-runs/*")

    def test_metrics_namespaces(self, template, chat, task) -> None:
        def namespaces(lid):
            out = set()
            for s in _role_statements(template, lid):
                if "cloudwatch:PutMetricData" in _actions(s):
                    # Never unconditioned: every grant names its namespaces.
                    ns = s["Condition"]["StringEquals"]["cloudwatch:namespace"]
                    out.update(ns if isinstance(ns, list) else [ns])
            return out

        # "bedrock-agentcore" is the Runtime construct's own default statement.
        assert namespaces(chat) == {"MediaLake", "MediaLake/Agents", "bedrock-agentcore"}
        assert namespaces(task) == {"MediaLake/Agents", "bedrock-agentcore"}

    def test_only_the_iam_inbound_runtime_reads_the_machine_secret(
        self, template, chat, task
    ) -> None:
        def reads(lid):
            return [
                s
                for s in _role_statements(template, lid)
                if "secretsmanager:GetSecretValue" in _actions(s)
            ]

        assert reads(chat) == []
        (stmt,) = reads(task)
        assert not isinstance(stmt["Resource"], list) or len(stmt["Resource"]) == 1

    def test_the_machine_secret_denies_every_other_reader(self, template, task) -> None:
        (policy,) = [
            p
            for p in template.find_resources("AWS::SecretsManager::ResourcePolicy").values()
            if p["Properties"]["ResourcePolicy"]["Statement"][0].get("Sid")
            == "OnlyTheIamInboundRuntimeReads"
        ]
        (stmt,) = policy["Properties"]["ResourcePolicy"]["Statement"]
        assert stmt["Effect"] == "Deny"
        assert stmt["Action"] == "secretsmanager:GetSecretValue"
        role_ref = _runtimes(template)[task]["RoleArn"]
        readers = stmt["Condition"]["StringNotEquals"]["aws:PrincipalArn"]
        # The IAM-inbound runtime, the LangGraph specialist's runtime,
        # and the health worker for ToolRegistry's gateway reads.
        assert readers[0] == role_ref
        assert len(readers) == 3
        assert "LangGraph" in json.dumps(readers[1])
        assert "DeploymentHealth" in json.dumps(readers[2])


class TestTheGateway:
    def test_two_allowed_clients_and_the_c4_versions(self, template) -> None:
        (gw,) = [
            g
            for lid, g in template.find_resources("AWS::BedrockAgentCore::Gateway").items()
            if "External" not in lid
        ]
        props = gw["Properties"]
        clients = props["AuthorizerConfiguration"]["CustomJWTAuthorizer"]["AllowedClients"]
        assert len(clients) == 2
        versions = props["ProtocolConfiguration"]["Mcp"]["SupportedVersions"]
        assert versions == ["2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"]


def test_the_workflow_runtime_arn_is_in_ssm(template) -> None:
    names = {
        p["Properties"]["Name"] for p in template.find_resources("AWS::SSM::Parameter").values()
    }
    assert "/mlake/dev/agents/workflow-runtime-arn" in names
