"""The ``models-runtime`` service deps layer and its mirrors (runtime-models task 1.1b).

``modelctl-api`` and ``deploy_model`` import PyYAML and jsonschema at cold start (the
runtime driver registry). Nothing builds a layer because its name is in
``LAYER_NAMES``: ``ServiceDepsLayersConstruct`` builds what ``SERVICE_DEPS_LAYERS``
lists, CodeBuild can only ``uv export --package`` a workspace member, and an untriggered
project leaves the SSM ARN on its placeholder. Each check below is one of those links.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from aws_cdk import App, Environment, Stack
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Template

from constants import LambdaLayers

REPO_ROOT = Path(__file__).resolve().parents[3]
LAYERS_ROOT = REPO_ROOT / "layers"


def _pyproject(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def test_models_runtime_is_a_built_service_deps_layer():
    assert "models-runtime" in LambdaLayers.LAYER_NAMES
    assert "models-runtime" in LambdaLayers.ALL_LAYER_NAMES
    assert "models-runtime" in LambdaLayers.SERVICE_DEPS_LAYERS
    # Never node-attachable: a node manifest must not be able to name it.
    assert "models-runtime" not in LambdaLayers.NODE_ATTACHABLE_LAYERS


@pytest.mark.parametrize("name", sorted(LambdaLayers.SERVICE_DEPS_LAYERS))
def test_every_service_deps_layer_is_built_and_described(name):
    assert name in LambdaLayers.LAYER_NAMES
    assert LambdaLayers.SERVICE_DEPS_LAYERS[name].strip()


def test_models_runtime_pyproject_pins_its_dependencies():
    project = _pyproject(LAYERS_ROOT / "models-runtime" / "pyproject.toml")
    assert project["project"]["name"] == "models-runtime"
    assert set(project["project"]["dependencies"]) == {
        "PyYAML>=6.0,<7",
        "jsonschema>=4.17,<5",
        # The Lambda runtime's bundled boto3 rejected the SageMaker ProductionVariant
        # fields the driver sends; the layer pins a new enough one.
        "boto3>=1.43.96,<2",
        # ECDSA P-256 verification of signed location status.
        "cryptography>=44,<51",
    }
    # Deps-only: a [build-system] would make `uv export --package` emit a
    # `./models-runtime` self-reference that pip in CodeBuild cannot build.
    assert "build-system" not in project


def test_the_locked_botocore_knows_the_sagemaker_fields_the_driver_sends():
    lock = (LAYERS_ROOT / "uv.lock").read_text(encoding="utf-8")
    import re

    (version,) = re.findall(r'name = "botocore"\nversion = "([^"]+)"', lock)
    major, minor, patch = (int(x) for x in version.split("."))
    assert (major, minor, patch) >= (1, 43, 96), version


@pytest.mark.parametrize("name", sorted(LambdaLayers.SERVICE_DEPS_LAYERS))
def test_every_service_deps_layer_is_a_locked_workspace_member(name):
    workspace = _pyproject(LAYERS_ROOT / "pyproject.toml")
    assert name in workspace["tool"]["uv"]["workspace"]["members"]
    lock = _pyproject(LAYERS_ROOT / "uv.lock")
    assert name in lock["manifest"]["members"]


def test_construct_builds_and_seeds_each_service_deps_layer():
    from constructs.compute.service_deps_layers import (
        PLACEHOLDER_LAYER_ARN,
        ServiceDepsLayersConstruct,
        ServiceDepsLayersProps,
    )

    stack = Stack(App(), "S", env=Environment(account="123456789012", region="us-east-1"))
    layers = ServiceDepsLayersConstruct(
        stack,
        "ServiceDeps",
        props=ServiceDepsLayersProps(
            environment="dev",
            resource_prefix="ml2",
            artifact_bucket=s3.Bucket(stack, "Artifacts"),
        ),
    )
    template = Template.from_stack(stack).to_json()
    params = {
        v["Properties"]["Name"]: v["Properties"]["Value"]
        for v in template["Resources"].values()
        if v["Type"] == "AWS::SSM::Parameter"
    }
    for name in LambdaLayers.SERVICE_DEPS_LAYERS:
        path = LambdaLayers.SSMPaths.layer_arn("ml2", name, "3.13", "arm64", "dev")
        assert params[path] == PLACEHOLDER_LAYER_ARN
        assert layers.get_build_project(name, "3.13", "arm64") is not None
        assert layers.placeholder_parameters_for(name)
