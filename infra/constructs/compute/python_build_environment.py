"""CodeBuild environment for the Python package builds (layers, domain layers, connectors).

These builds prefer CodeBuild's AWS Lambda compute: it starts faster and its images
are the Lambda runtime's own, so a wheel built there loads in the function. Lambda
compute exists only in some regions (``Regions.CODEBUILD_LAMBDA_COMPUTE``); anywhere
else CodeBuild refuses the project at create time with "LambdaCompute feature is not
supported in region", which rolled back the whole LayerBuildStack in ca-central-1.

Outside those regions the build runs on an EC2 Amazon Linux 2023 standard image of
the same architecture, with the buildspec's ``install`` phase pinned to the target
Python through ``runtime-versions``. The pin is load-bearing, not cosmetic: the
standard images' default Python is 3.11 or 3.14, and ``pip install --target`` under
either produces wheels a 3.13 Lambda cannot import.
"""

from __future__ import annotations

import copy
from pathlib import Path

import yaml
from aws_cdk import Stack, Token
from aws_cdk import aws_codebuild as codebuild

from constants import Regions
from repo_paths import repo_path

from .._cdk import Construct

_LAMBDA_IMAGES: dict[tuple[str, str], codebuild.IBuildImage] = {
    ("3.13", "x86_64"): codebuild.LinuxLambdaBuildImage.AMAZON_LINUX_2023_PYTHON_3_13,
    ("3.13", "arm64"): codebuild.LinuxArmLambdaBuildImage.AMAZON_LINUX_2023_PYTHON_3_13,
}

#: EC2 standard images whose runtime set includes every Python in ``_LAMBDA_IMAGES``.
_EC2_IMAGES: dict[str, codebuild.IBuildImage] = {
    "x86_64": codebuild.LinuxBuildImage.AMAZON_LINUX_2023_5,
    "arm64": codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0,
}


def lambda_compute_available(scope: Construct) -> bool:
    """Whether CodeBuild Lambda compute exists in the scope's stack region.

    An unresolved (environment-agnostic) region keeps Lambda compute — the historical
    behaviour — since every deployed Media Lake stack is synthesized with a region.
    """
    region = Stack.of(scope).region
    if Token.is_unresolved(region):
        return True
    return region in Regions.CODEBUILD_LAMBDA_COMPUTE


def python_build_environment(
    scope: Construct, *, python_version: str, architecture: str
) -> codebuild.BuildEnvironment:
    """The build environment for a Python package build in the scope's region."""
    key = (python_version, architecture)
    if key not in _LAMBDA_IMAGES:
        raise ValueError(
            f"No build image for Python {python_version} on {architecture}. "
            f"Valid combinations: {list(_LAMBDA_IMAGES)}"
        )
    if lambda_compute_available(scope):
        return codebuild.BuildEnvironment(
            build_image=_LAMBDA_IMAGES[key], compute_type=codebuild.ComputeType.LAMBDA_1GB
        )
    return codebuild.BuildEnvironment(
        build_image=_EC2_IMAGES[architecture], compute_type=codebuild.ComputeType.SMALL
    )


def pin_python_runtime(spec: dict, python_version: str) -> dict:
    """``spec`` with its install phase pinned to ``python_version`` (EC2 images only).

    Lambda compute images carry a single runtime and do not accept ``runtime-versions``,
    so this is applied only when :func:`lambda_compute_available` is false.
    """
    pinned = copy.deepcopy(spec)
    phases = pinned.setdefault("phases", {})
    install = phases.setdefault("install", {})
    install.setdefault("runtime-versions", {})["python"] = python_version
    return pinned


def python_build_spec(
    scope: Construct,
    *,
    python_version: str,
    spec: dict | None = None,
    source_filename: str | None = None,
) -> codebuild.BuildSpec:
    """A BuildSpec for an inline ``spec`` or a repo ``source_filename``, fit for the region.

    In a Lambda-compute region nothing changes: an inline spec is ``from_object`` and a
    file stays a source-file reference. Elsewhere the spec (the file read at synth time)
    is inlined with its Python pinned, because a source-file buildspec cannot be amended
    per project.
    """
    if (spec is None) == (source_filename is None):
        raise ValueError("pass exactly one of spec or source_filename")
    if lambda_compute_available(scope):
        if spec is not None:
            return codebuild.BuildSpec.from_object(spec)
        return codebuild.BuildSpec.from_source_filename(source_filename)
    loaded = (
        spec if spec is not None else yaml.safe_load(Path(repo_path(source_filename)).read_text())
    )
    return codebuild.BuildSpec.from_object(pin_python_runtime(loaded, python_version))
