"""The LangGraph specialist's runtime in the agents stack.

A nested stack holds its image repository, image build, IAM-inbound AgentCore
runtime and ``live`` endpoint (the agents stack is near CloudFormation's 500-resource
limit). Its role gets what the Strands IAM-inbound role has for task runs and nothing
wider. The workers and the API that invoke a task runtime may invoke it, the machine
secret's resource policy admits its role, and PlatformSeeder learns its ARN and role.
"""

from __future__ import annotations

import json
import os
from unittest.mock import patch

import pytest
from aws_cdk import App, Environment
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Template

from .test_agents_service_hardening import (
    _REPO_ROOT,
    ENVIRONMENT,
    PREFIX,
    _absolute_from_asset,
)


@pytest.fixture(scope="module")
def templates() -> tuple[Template, Template]:
    from constructs.domain.agents_langgraph_runtime import AgentsLangGraphRuntimeStack
    from stacks.agents_service_stack import AgentsServiceStack, AgentsServiceStackProps
    from stacks.core_stack import CoreStack, CoreStackProps

    previous = os.getcwd()
    os.chdir(_REPO_ROOT)
    try:
        with patch.object(lambda_.Code, "from_asset", side_effect=_absolute_from_asset):
            app = App()
            env = Environment(account="123456789012", region="us-east-1")
            CoreStack(
                app,
                f"Core-{ENVIRONMENT}",
                props=CoreStackProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
                env=env,
            )
            stack = AgentsServiceStack(
                app,
                f"Agents-{ENVIRONMENT}",
                props=AgentsServiceStackProps(
                    environment=ENVIRONMENT,
                    resource_prefix=PREFIX,
                    event_bus_name=f"{PREFIX}-{ENVIRONMENT}-events",
                ),
                env=env,
            )
            (nested,) = [
                c for c in stack.node.find_all() if isinstance(c, AgentsLangGraphRuntimeStack)
            ]
            return Template.from_stack(stack), Template.from_stack(nested)
    finally:
        os.chdir(previous)


def _one(template: Template, kind: str) -> dict:
    (resource,) = template.find_resources(kind).values()
    return resource["Properties"]


def _statements(template: Template) -> list[dict]:
    out = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        out.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return out


def _actions(stmt: dict) -> list[str]:
    a = stmt["Action"]
    return a if isinstance(a, list) else [a]


def _text(value) -> str:
    return json.dumps(value, sort_keys=True)


class TestTheNestedRuntime:
    def test_one_iam_inbound_runtime_with_a_live_endpoint(self, templates) -> None:
        _, nested = templates
        runtime = _one(nested, "AWS::BedrockAgentCore::Runtime")
        assert runtime["AgentRuntimeName"] == f"{PREFIX}_{ENVIRONMENT}_langgraph_specialist"
        # IAM inbound: no JWT authorizer (callers are platform services).
        assert "CustomJWTAuthorizer" not in _text(runtime.get("AuthorizerConfiguration", {}))
        endpoint = _one(nested, "AWS::BedrockAgentCore::RuntimeEndpoint")
        assert endpoint["Name"] == "live"

    def test_the_runtime_reads_only_the_run_contract_environment(self, templates) -> None:
        _, nested = templates
        env = _one(nested, "AWS::BedrockAgentCore::Runtime")["EnvironmentVariables"]
        for key in (
            "API_ENDPOINT",
            "AGENTS_RUNTIME_CLIENT_ID",
            "AGENTS_RUNTIME_CLIENT_SECRET_ARN",
            "AGENTS_TOKEN_URL",
            "AGENTS_RUNTIME_TOKEN_SCOPE",
            "RUN_STORE_BUCKET",
            "RECORD_RUN_CONTENT",
        ):
            assert key in env, key
        # No gateway: the specialist calls no tools, like the Strands task path.
        assert "GATEWAY_MCP_URL" not in env

    def test_its_own_repository_and_image_build(self, templates) -> None:
        _, nested = templates
        repo = _one(nested, "AWS::ECR::Repository")
        assert repo["RepositoryName"] == f"{PREFIX}-{ENVIRONMENT}-langgraph-specialist"
        project = _one(nested, "AWS::CodeBuild::Project")
        assert project["Name"] == f"{PREFIX}-{ENVIRONMENT}-langgraph-specialist-image"

    def test_the_role_holds_the_task_runtime_grants_and_nothing_wider(self, templates) -> None:
        _, nested = templates
        stmts = _statements(nested)
        by_sid = {s.get("Sid"): s for s in stmts if s.get("Sid")}
        # The runtime's routes sit under the CUSTOM /agents/{proxy+}: no IAM grant.
        assert "RunContractInvoke" not in by_sid
        assert "bedrock:Converse" in _actions(by_sid["BedrockInvokeModel"])
        assert _actions(by_sid["ReadMachineClientSecret"]) == ["secretsmanager:GetSecretValue"]
        assert by_sid["PublishAgentMetrics"]["Condition"]
        # No execute-api, no gateway, no memory.
        for s in stmts:
            assert "bedrock-agentcore:InvokeGateway" not in _actions(s)
            assert "execute-api:Invoke" not in _actions(s)


class TestTheParentWiring:
    def test_the_invokers_may_invoke_both_task_runtimes(self, templates) -> None:
        parent, _ = templates
        roles_with_two = 0
        for policy in parent.find_resources("AWS::IAM::Policy").values():
            invokes = [
                s
                for s in policy["Properties"]["PolicyDocument"]["Statement"]
                if "bedrock-agentcore:InvokeAgentRuntime" in _actions(s)
            ]
            targets = {_text(s["Resource"]) for s in invokes}
            if any("LangGraph" in t for t in targets) and len(targets) >= 2:
                roles_with_two += 1
        # The delegation worker, the resume worker and the API.
        assert roles_with_two >= 3

    def test_the_machine_secret_admits_the_langgraph_role(self, templates) -> None:
        parent, _ = templates
        (stmt,) = [
            s
            for policy in parent.find_resources("AWS::SecretsManager::ResourcePolicy").values()
            for s in policy["Properties"]["ResourcePolicy"]["Statement"]
            if s.get("Sid") == "OnlyTheIamInboundRuntimeReads"
        ]
        principals = stmt["Condition"]["StringNotEquals"]["aws:PrincipalArn"]
        assert len(principals) == 3
        assert any("LangGraph" in _text(p) for p in principals)

    def test_the_seeder_learns_the_runtime(self, templates) -> None:
        parent, _ = templates
        fns = parent.find_resources("AWS::Lambda::Function")
        (seeder,) = [
            f
            for f in fns.values()
            if "LANGGRAPH_TASK_RUNTIME_ARN"
            in (f["Properties"].get("Environment", {}).get("Variables") or {})
        ]
        env = seeder["Properties"]["Environment"]["Variables"]
        assert "LANGGRAPH_TASK_RUNTIME_ROLE_ARN" in env
        assert "TASK_RUNTIME_ARN" in env

    def test_the_parent_stays_under_the_resource_limit(self, templates) -> None:
        parent, _ = templates
        assert len(parent.to_json()["Resources"]) < 490


def test_the_nested_stack_is_in_the_agents_domain() -> None:
    from constants._services.observability import PlatformObservability

    assert PlatformObservability.STACK_DOMAINS["AgentsLangGraphRuntimeStack"] == "agents"
