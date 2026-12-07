"""The agents API is ``/agents`` plus ``/agents/{proxy+}``, all through the custom authorizer.

The explicit agents tree (Agent Fabric) took the variable-child slot under
``/agents`` and broke the upgrade of every environment that had the proxy
(API Gateway allows one variable child per resource, and CloudFormation creates
before it deletes). The tree is gone and its three AWS_IAM service routes are
CUSTOM methods below the proxy: the custom authorizer's IAM strategy authorizes
the runtimes as ``agents-run-contract`` and the agent-task node as
``pipeline-node``, so no role needs ``execute-api:Invoke`` on them. Synthesizes
the agents stack with the live-check fixtures on, the largest shape.
"""

from __future__ import annotations

import json

import pytest

from ..unit.test_live_check_fixtures import _synth

#: Decided by the human on 2026-10-31: the 460 budget is lifted to
#: CloudFormation's 500-per-stack limit.
RESOURCE_BUDGET = 500


@pytest.fixture(scope="module")
def template():
    return _synth(True)


def _tree(template) -> dict[str, dict[str, dict]]:
    resources = template.find_resources("AWS::ApiGateway::Resource")
    paths: dict[str, str] = {}

    def path_of(logical_id: str) -> str:
        if logical_id not in paths:
            props = resources[logical_id]["Properties"]
            parent = props["ParentId"]
            ref = parent.get("Ref") if isinstance(parent, dict) else None
            prefix = path_of(ref) if ref in resources else ""
            paths[logical_id] = f"{prefix}/{props['PathPart']}"
        return paths[logical_id]

    for logical_id in resources:
        path_of(logical_id)
    methods: dict[str, dict[str, dict]] = {p: {} for p in paths.values()}
    for method in template.find_resources("AWS::ApiGateway::Method").values():
        props = method["Properties"]
        if props["HttpMethod"] != "OPTIONS":
            methods[paths[props["ResourceId"]["Ref"]]][props["HttpMethod"]] = props
    return methods


def _statements(template) -> list[dict]:
    return [
        st
        for p in template.find_resources("AWS::IAM::Policy").values()
        for st in p["Properties"]["PolicyDocument"]["Statement"]
    ]


def _actions(statement: dict) -> list[str]:
    action = statement["Action"]
    return action if isinstance(action, list) else [action]


def _api_function(template) -> dict:
    fns = [
        f["Properties"]
        for f in template.find_resources("AWS::Lambda::Function").values()
        if "agents-api" in str(f["Properties"].get("FunctionName"))
    ]
    assert len(fns) == 1
    return fns[0]


def test_agents_has_only_its_proxy_and_every_method_is_custom(template):
    tree = _tree(template)
    assert set(tree) == {"/agents", "/agents/{proxy+}"}
    for path in tree:
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            props = tree[path][method]
            assert props["AuthorizationType"] == "CUSTOM", (path, method)
            assert props.get("AuthorizerId"), (path, method)
    methods = template.find_resources("AWS::ApiGateway::Method").values()
    assert not [m for m in methods if m["Properties"]["AuthorizationType"] == "AWS_IAM"]


def test_no_role_holds_execute_api_on_agents_or_teams_routes(template):
    invokes = [st for st in _statements(template) if "execute-api:Invoke" in _actions(st)]
    for st in invokes:
        text = json.dumps(st["Resource"])
        assert "/agents/" not in text and "/teams/" not in text, (st.get("Sid"), text)
    sids = {st.get("Sid") for st in invokes}
    assert "CallTeamsLookups" not in sids
    assert "RunContractInvoke" not in sids
    (prompts,) = [st for st in invokes if st.get("Sid") == "ReadPromptVersions"]
    assert "/GET/prompts/*/versions/*" in json.dumps(prompts["Resource"])


def test_no_node_role_tag_read_and_no_pipe_prefix(template):
    assert not [st for st in _statements(template) if "iam:ListRoleTags" in _actions(st)]
    env = _api_function(template)["Environment"]["Variables"]
    assert "PIPE_ROLE_NAME_PREFIX" not in env


def test_the_api_keeps_its_base_url_and_service_id(template):
    env = _api_function(template)["Environment"]["Variables"]
    assert "PLATFORM_API_BASE_URL" in env
    assert env["SERVICE_ID"] == "agents-api"


def test_the_deployment_trigger_waits_for_every_method(template):
    methods = set(template.find_resources("AWS::ApiGateway::Method"))
    triggers = [
        r
        for logical_id, r in template.to_json()["Resources"].items()
        if logical_id.startswith(("ApiDeploymentTrigger", "ApiDeploymentDeploy"))
        and r["Type"] == "AWS::CloudFormation::CustomResource"
    ]
    assert triggers, "no API deployment trigger in the agents stack"
    depends = set(triggers[0].get("DependsOn", []))
    assert methods <= depends, sorted(methods - depends)[:5]


def test_the_stack_stays_within_its_resource_budget(template):
    count = len(template.to_json()["Resources"])
    assert count <= RESOURCE_BUDGET, f"{count} resources, budget {RESOURCE_BUDGET}"


def test_the_api_reads_only_team_admin_rows(template):
    """Decided 2026-11-07: team-admin authority is a point read of the
    ADMIN# row, keys only, on the teams table; nothing else of a team is read."""
    (st,) = [st for st in _statements(template) if st.get("Sid") == "ReadTeamAdminRows"]
    assert st["Action"] == "dynamodb:GetItem"
    assert json.dumps(st["Resource"]).rstrip('"]}').endswith(":table/mlake-dev-teams")
    cond = st["Condition"]
    assert cond["ForAllValues:StringEquals"]["dynamodb:Attributes"] == ["PK"]
    assert cond["StringEqualsIfExists"]["dynamodb:Select"] == "SPECIFIC_ATTRIBUTES"
    env = _api_function(template)["Environment"]["Variables"]
    assert json.dumps(env["TEAMS_TABLE_NAME"]).endswith('-teams"')
