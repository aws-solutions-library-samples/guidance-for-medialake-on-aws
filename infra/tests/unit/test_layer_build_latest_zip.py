"""The satellite variant of a satellite-synced layer writes ``layers/<name>/latest.zip``.

The satellite manager publishes that ZIP when it provisions a region, and the
layer-sync worker publishes it again after each successful build. Only the
shared-utilities Python 3.13 arm64 build writes it (the redrive Lambda's runtime);
every other project must not, or two builds would race for the same key.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment, Stack
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Template

from constants import LambdaLayers
from constructs.compute.layer_build_config import LayerBuildConfig
from constructs.compute.layer_build_project import (
    LayerBuildProjectConstruct,
    LayerBuildProjectProps,
    _get_layer_buildspec,
)


def _env_vars(layer_name: str, architecture: str) -> dict[str, str]:
    stack = Stack(
        App(), "LatestZipStack", env=Environment(account="123456789012", region="us-east-1")
    )
    LayerBuildProjectConstruct(
        stack,
        "Layer",
        props=LayerBuildProjectProps(
            config=LayerBuildConfig(
                layer_name=layer_name,
                python_version="3.13",
                architecture=architecture,
                environment="dev",
                resource_prefix="ml2",
            ),
            artifact_bucket=s3.Bucket(stack, "Artifacts"),
        ),
    )
    [project] = Template.from_stack(stack).find_resources("AWS::CodeBuild::Project").values()
    return {
        v["Name"]: v["Value"] for v in project["Properties"]["Environment"]["EnvironmentVariables"]
    }


def test_the_satellite_variant_names_the_latest_key():
    env = _env_vars("shared-utilities", "arm64")
    assert env["LATEST_S3_KEY"] == "layers/shared-utilities/latest.zip"


@pytest.mark.parametrize(
    ("layer_name", "architecture"),
    [("shared-utilities", "x86_64"), ("media-processing", "arm64")],
)
def test_other_builds_do_not_write_it(layer_name, architecture):
    assert "LATEST_S3_KEY" not in _env_vars(layer_name, architecture)


def test_the_copy_runs_after_publishing_and_fails_the_build_on_error():
    commands = _get_layer_buildspec()["phases"]["post_build"]["commands"]
    [copy] = [c for c in commands if "LATEST_S3_KEY" in c]
    assert 'aws s3 cp /tmp/layer.zip "s3://${ARTIFACT_BUCKET}/${LATEST_S3_KEY}"' in copy
    assert "|| true" not in copy
    assert commands.index(copy) > next(
        i for i, c in enumerate(commands) if "publish-layer-version" in c
    )


def test_the_constants_agree_with_the_backend():
    """The backend's SATELLITE_LAYER_NAMES must list the same layers (read from source:
    the backend is not importable from the infra test environment)."""
    import ast
    from pathlib import Path

    models = Path(__file__).resolve().parents[3] / "backend/src/config/domain/satellite_models.py"
    [node] = [
        n
        for n in ast.parse(models.read_text()).body
        if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", "") == "SATELLITE_LAYER_NAMES"
    ]
    assert ast.literal_eval(node.value) == LambdaLayers.SATELLITE_SYNCED_LAYERS
    assert LambdaLayers.SATELLITE_LAYER_VARIANT == ("3.13", "arm64")
    assert LambdaLayers.latest_s3_key("shared-utilities") == "layers/shared-utilities/latest.zip"
