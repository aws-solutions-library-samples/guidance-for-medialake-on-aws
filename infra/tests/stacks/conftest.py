"""Conftest for CDK stack tests.

Ensures the ``backend`` symlink exists so CDK ``Code.from_asset()`` can resolve
Lambda entry paths like ``backend/src/assets/api`` when tests run from the
``infra/`` directory.

Deliberately does NOT link ``layers`` — ``tests/test_repo_paths.py`` forbids that
alias (``layers/layers`` recurses into itself and can hang anything walking the
tree), and ``infra/repo_paths.py`` documents it as a mistake already made once.
The layer constructs anchor their asset paths with ``repo_paths.repo_path(...)``
instead, which is cwd-independent and needs no link. New asset paths should do the
same rather than adding a symlink here.
"""

import os
from pathlib import Path

import pytest

# infra/ is one level up from tests/stacks/
_INFRA_ROOT = Path(__file__).resolve().parent.parent.parent
_REPO_ROOT = _INFRA_ROOT.parent


@pytest.fixture(autouse=True, scope="session")
def _symlink_backend():
    """Ensure infra/backend exists so Code.from_asset() resolves.

    Create-only, with no teardown, for two reasons.

    ``infra/backend`` is a symlink TRACKED in the repository, so it is normally
    already present and this fixture is a safety net for a checkout that lost it.
    Removing it on teardown would therefore delete a tracked file and leave the
    working tree dirty.

    And ``pytest -n auto`` runs this session fixture once PER worker against one
    shared filesystem. Whichever worker created the link would unlink it when it
    finished, pulling the path out from under workers still synthesizing stacks.
    Leaving it in place is both correct and race-free; ``FileExistsError`` simply
    means someone else got there first.
    """
    link = _INFRA_ROOT / "backend"
    try:
        os.symlink(_REPO_ROOT / "backend", link)
    except FileExistsError:
        pass
    return link


# ---------------------------------------------------------------------------
# Shared agents-stack synth
# ---------------------------------------------------------------------------
#
# Lives here rather than in one test module for two reasons. Structurally, the agents
# stack is now asserted on by more than one file (cost tiering and invocations
# tiering), and importing a fixture across test modules makes every consuming
# parameter look like a redefinition of the import. Practically, session scope means
# the stack is synthesised ONCE for all of them instead of once per file — this synth
# builds two stacks and takes seconds.

_AGENTS_PREFIX = "mlake"
_AGENTS_ENVIRONMENT = "dev"


@pytest.fixture(scope="session")
def agents_template():
    """The synthesised agents service stack, built once per session."""
    import os
    from unittest.mock import patch

    from aws_cdk import App, Environment
    from aws_cdk import aws_lambda as lambda_
    from aws_cdk.assertions import Template

    from stacks.agents_service_stack import AgentsServiceStack, AgentsServiceStackProps
    from stacks.core_stack import CoreStack, CoreStackProps

    real_from_asset = lambda_.Code.from_asset

    def _absolute(path: str, **kwargs):
        # Lambda assets are resolved inside the jsii Node process, whose working
        # directory is fixed when the kernel starts — a Python chdir does NOT move it,
        # so relative asset paths must be made absolute. The OpenAPI spec is a plain
        # open() and needs the chdir below. Doing only one of the two is why
        # test_data_plane_stack.py ended up quarantined rather than fixed.
        if not os.path.isabs(path):
            candidate = _REPO_ROOT / path
            if candidate.exists():
                return real_from_asset(str(candidate), **kwargs)
        return real_from_asset(path, **kwargs)

    previous = os.getcwd()
    os.chdir(_REPO_ROOT)
    try:
        with patch.object(lambda_.Code, "from_asset", side_effect=_absolute):
            app = App()
            env = Environment(account="123456789012", region="us-east-1")
            CoreStack(
                app,
                f"Core-{_AGENTS_ENVIRONMENT}",
                props=CoreStackProps(
                    environment=_AGENTS_ENVIRONMENT, resource_prefix=_AGENTS_PREFIX
                ),
                env=env,
            )
            stack = AgentsServiceStack(
                app,
                f"Agents-{_AGENTS_ENVIRONMENT}",
                props=AgentsServiceStackProps(
                    environment=_AGENTS_ENVIRONMENT,
                    resource_prefix=_AGENTS_PREFIX,
                    event_bus_name=f"{_AGENTS_PREFIX}-{_AGENTS_ENVIRONMENT}-events",
                    cost_fact_ttl_days=7,
                ),
                env=env,
            )
            _AGENTS_STACK.append(stack)
            return Template.from_stack(stack)
    finally:
        os.chdir(previous)


_AGENTS_STACK: list = []


@pytest.fixture(scope="session")
def agents_template_with_nested(agents_template):
    """The agents stack with its nested stacks' resources folded in.

    Main's invocation tiers live in a nested stack (the parent sits near the
    500-resource limit); tests about them read both templates as one.
    """
    import aws_cdk as cdk
    from aws_cdk.assertions import Template

    stack = _AGENTS_STACK[-1]
    merged = agents_template.to_json()
    for child in stack.node.find_all():
        if isinstance(child, cdk.NestedStack):
            merged["Resources"].update(Template.from_stack(child).to_json()["Resources"])
    return Template.from_json(merged)
