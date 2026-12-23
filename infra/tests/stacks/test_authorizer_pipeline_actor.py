"""The authorizer's reads for "who a pipeline node's collections call acts as" (design
record specs/pipeline-run-as).

Two tables, both read by key, each grant limited to the attributes the decision uses:

* the pipeline executions table: the run's pipeline, its status and who started it;
* the Teams table: the acting person's team ids.

A missing variable is a 503 on every collections call a pipeline makes; a wider grant is the
authorizer able to read more of another domain's table than its decision needs. Both are
invisible until a pipeline runs, so both are pinned here at synth.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.api_stack import ApiStack, ApiStackProps

ENV = Environment(account="123456789012", region="us-east-1")
EXECUTIONS = "mlake-dev-pipeline-executions"
PIPELINES = "mlake-dev-pipelines"
TEAMS = "mlake-dev-teams"


@pytest.fixture(scope="module")
def api() -> Template:
    stack = ApiStack(
        App(),
        "ApiStack-dev",
        props=ApiStackProps(
            environment="dev",
            resource_prefix="mlake",
            deploy_api=True,
            use_custom_authorizer=True,
        ),
        env=ENV,
    )
    return Template.from_stack(stack)


def _as_list(value) -> list:
    return [value] if isinstance(value, str) else list(value)


def _statements_on(template: Template, table: str) -> list[tuple[str, dict]]:
    """``(role logical id, statement)`` for every statement whose resource ends at the table."""
    found = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            resource = json.dumps(statement.get("Resource", ""))
            if f"table/{table}" in resource:
                for role in policy["Properties"]["Roles"]:
                    found.append((role["Ref"], statement))
    return found


def _authorizer_env(api: Template) -> dict:
    (authorizer,) = [
        r
        for r in api.find_resources("AWS::Lambda::Function").values()
        if "AUTHZ_PROJECTION_TABLE_NAME"
        in r["Properties"].get("Environment", {}).get("Variables", {})
    ]
    return authorizer["Properties"]["Environment"]["Variables"]


def test_the_authorizer_is_told_both_tables(api):
    env = _authorizer_env(api)
    assert env["EXECUTIONS_TABLE_NAME"] == EXECUTIONS
    assert env["TEAMS_TABLE_NAME"] == TEAMS


def test_the_authorizer_can_read_the_run_as_off_the_pipelines_row(api):
    """The run-as is read from the pipeline's row on every collections call a node makes.
    Without the table's name or a GetItem on it, each such call is a 503."""
    assert _authorizer_env(api)["PIPELINES_TABLE_NAME"] == PIPELINES
    statements = _statements_on(api, PIPELINES)
    assert statements, "the authorizer has no grant on the pipelines table"
    actions = {action for _, statement in statements for action in _as_list(statement["Action"])}
    assert "dynamodb:GetItem" in actions
    # read only: the row is written by the Pipelines API and nobody else
    assert not {a for a in actions if a.split(":")[1].startswith(("Put", "Update", "Delete"))}
    for _, statement in statements:
        assert statement["Effect"] == "Allow"
        assert "/index/" not in json.dumps(statement["Resource"])


@pytest.mark.parametrize(
    ("table", "attributes"),
    [
        (EXECUTIONS, {"PK", "SK", "pipeline_id", "status", "started_by_user_id"}),
        (TEAMS, {"PK", "SK", "team_ids"}),
    ],
)
def test_each_read_is_one_get_item_on_named_attributes(api, table, attributes):
    statements = _statements_on(api, table)
    assert statements, f"the authorizer has no grant on {table}"
    assert len({role for role, _ in statements}) == 1, "only the authorizer reads it here"
    for _, statement in statements:
        assert statement["Effect"] == "Allow"
        assert _as_list(statement["Action"]) == ["dynamodb:GetItem"]
        resource = json.dumps(statement["Resource"])
        assert "/index/" not in resource and "*" not in resource
        conditions = statement["Condition"]
        allowed = set(conditions["ForAllValues:StringEquals"]["dynamodb:Attributes"])
        assert allowed == attributes
        assert conditions["StringEqualsIfExists"]["dynamodb:Select"] == "SPECIFIC_ATTRIBUTES"


def test_the_attributes_granted_are_the_ones_the_code_asks_for():
    """A projection the grant does not cover is an AccessDenied on every lookup, which the
    authorizer reports as a dependency fault: every pipeline's collections call would 503."""
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[3] / "backend/src/auth/custom_authorizer/pipeline_actor.py"
    ).read_text(encoding="utf-8")
    assert 'ProjectionExpression="pipeline_id, #s, started_by_user_id"' in source
    assert 'ExpressionAttributeNames={"#s": "status"}' in source
    assert 'ProjectionExpression="team_ids"' in source
    assert 'ProjectionExpression="pipeline_id, run_as_kind, run_as_id"' in source
