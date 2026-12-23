"""Unit tests for the source-provenance SSM parameters.

The validation stack is deployed first and unconditionally, so it is where the
deployed branch/commit are published. These tests assert the parameters exist
at the documented paths with the resolved values.

"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment, assertions

from config.source_info import SourceInfo
from constants import SSMPaths
from stacks.pre_deployment_validation_stack import (
    PreDeploymentValidationStack,
    PreDeploymentValidationStackProps,
)

TEST_RESOURCE_PREFIX = "ml2"
TEST_ENVIRONMENT = "dev"

FAKE_SOURCE = SourceInfo(
    branch="feat/example",
    commit="d" * 40,
    dirty=False,
    source="git",
)


@pytest.fixture
def template(monkeypatch: pytest.MonkeyPatch) -> assertions.Template:
    """Synthesized validation stack with source resolution stubbed.

    Stubbed so the assertions describe the stack's behavior rather than
    whatever branch the test runner happens to sit on (in CI, a detached HEAD).
    """
    monkeypatch.setattr(
        "stacks.pre_deployment_validation_stack.resolve_source_info",
        lambda *_args, **_kwargs: FAKE_SOURCE,
    )
    stack = PreDeploymentValidationStack(
        App(),
        f"{TEST_RESOURCE_PREFIX}-{TEST_ENVIRONMENT}-deployment-validation",
        props=PreDeploymentValidationStackProps(
            environment=TEST_ENVIRONMENT,
            resource_prefix=TEST_RESOURCE_PREFIX,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


@pytest.mark.parametrize(
    ("path_fn", "expected_value"),
    [
        (SSMPaths.source_branch, FAKE_SOURCE.branch),
        (SSMPaths.source_commit, FAKE_SOURCE.commit),
        (SSMPaths.source_revision, FAKE_SOURCE.revision),
    ],
)
def test_source_parameter_published(
    template: assertions.Template, path_fn, expected_value: str
) -> None:
    template.has_resource_properties(
        "AWS::SSM::Parameter",
        {
            "Name": path_fn(TEST_RESOURCE_PREFIX, TEST_ENVIRONMENT),
            "Value": expected_value,
            "Type": "String",
        },
    )


def test_paths_are_prefix_and_environment_scoped() -> None:
    """Two environments must never collide on the same parameter."""
    assert SSMPaths.source_branch("ml2", "dev") == "/ml2/dev/source/branch"
    assert SSMPaths.source_branch("other", "uat") == "/other/uat/source/branch"


def test_no_timestamp_parameter_is_published(template: assertions.Template) -> None:
    """A timestamp would churn these parameters on every synth (see module docs)."""
    params = template.find_resources("AWS::SSM::Parameter")
    source_param_names = [
        props["Properties"]["Name"]
        for props in params.values()
        if str(props["Properties"].get("Name", "")).startswith(
            f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/source/"
        )
    ]
    assert sorted(source_param_names) == [
        f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/source/branch",
        f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/source/commit",
        f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/source/external-config",
        f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/source/revision",
    ]


def test_external_config_parameter_names_the_overlay_or_none(
    template: assertions.Template,
) -> None:
    """``none`` without an applied external deploy config, else ``s3://...``."""
    name = f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/source/external-config"
    params = template.find_resources("AWS::SSM::Parameter", {"Properties": {"Name": name}})
    assert len(params) == 1
    value = next(iter(params.values()))["Properties"]["Value"]
    assert value == "none" or str(value).startswith("s3://")
