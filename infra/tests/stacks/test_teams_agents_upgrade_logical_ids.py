"""``/teams`` and ``/agents`` keep their resources and logical ids across upgrades.

Replacing ``/teams/{proxy+}`` or ``/agents/{proxy+}`` with explicit trees whose first
level is a variable resource (``/teams/{team_id}``, ``/agents/{agentId}``) breaks every
upgrade. API Gateway allows one variable child per resource, and CloudFormation creates
new resources before it deletes removed ones, so the stack fails with "A sibling
({proxy+}) of this resource already has a variable path part -- only one is allowed".

Both APIs are back to the root plus one ``{proxy+}``, built by
``ApiLambdaConstruct`` at the same construct paths. This test fails if either root
gains another child, or if a root or proxy logical id moves away from the ids a
deployed stack already holds (logical ids depend only on the construct path inside
the stack).
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

_TEAMS_ROOT_ID = "SharedApiteams2B746272"
_TEAMS_PROXY_ID = "SharedApiteamsproxy4B6EBC6D"
_AGENTS_ROOT_ID = "SharedApiagentsE96AA852"
_AGENTS_PROXY_ID = "SharedApiagentsproxyDFF09128"


def _resources(template: Template) -> dict[str, dict]:
    return template.find_resources("AWS::ApiGateway::Resource")


def _children(resources: dict[str, dict], parent_id: str) -> dict[str, str]:
    """``{logical id: PathPart}`` of every resource whose parent is ``parent_id``."""
    return {
        lid: r["Properties"]["PathPart"]
        for lid, r in resources.items()
        if r["Properties"]["ParentId"] == {"Ref": parent_id}
    }


def _root_id(resources: dict[str, dict], path_part: str) -> str:
    """The resource with ``path_part`` whose parent is the imported API root."""
    (lid,) = [
        lid
        for lid, r in resources.items()
        if r["Properties"]["PathPart"] == path_part
        and r["Properties"]["ParentId"].get("Ref") not in resources
    ]
    return lid


@pytest.fixture(scope="module")
def teams_resources() -> dict[str, dict]:
    from tests.stacks.test_teams_service_stack import _create_stack

    stack = _create_stack(App(), Environment(account="123456789012", region="us-east-1"))
    return _resources(Template.from_stack(stack))


@pytest.fixture(scope="module")
def agents_resources() -> dict[str, dict]:
    from tests.unit.test_live_check_fixtures import _synth

    return _resources(_synth(False))


def test_teams_has_exactly_one_child_its_proxy(teams_resources) -> None:
    assert len(teams_resources) == 2, sorted(teams_resources)
    root = _root_id(teams_resources, "teams")
    assert list(_children(teams_resources, root).values()) == ["{proxy+}"]


def test_agents_has_exactly_one_child_its_proxy(agents_resources) -> None:
    assert len(agents_resources) == 2, sorted(agents_resources)
    root = _root_id(agents_resources, "agents")
    assert list(_children(agents_resources, root).values()) == ["{proxy+}"]


def test_the_roots_keep_their_logical_ids(teams_resources, agents_resources) -> None:
    assert _root_id(teams_resources, "teams") == _TEAMS_ROOT_ID
    assert _root_id(agents_resources, "agents") == _AGENTS_ROOT_ID


def test_the_proxies_keep_their_logical_ids(teams_resources, agents_resources) -> None:
    assert _children(teams_resources, _TEAMS_ROOT_ID) == {_TEAMS_PROXY_ID: "{proxy+}"}
    assert _children(agents_resources, _AGENTS_ROOT_ID) == {_AGENTS_PROXY_ID: "{proxy+}"}
