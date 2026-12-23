"""Synth-time Lambda layer holding the shared residue sweep code.

Both the validation stack and the deprovision stack run the sweep. The layer is
built from ``backend/src/deployment_residue`` at synth time. It must not use the
CodeBuild-built shared layer: ``LayerBuildStack`` depends on the validation stack,
so that layer does not exist yet when the validation stack runs.
"""

from __future__ import annotations

from pathlib import Path

from aws_cdk import aws_lambda as lambda_

from .._cdk import Construct

# Resolve to the repo-root real ``backend`` dir, not the ``infra/backend`` symlink:
# CodeBuild checks out with core.symlinks=false, turning the symlink into a plain file.
BACKEND_SRC = Path(__file__).parent.parent.parent.parent / "backend" / "src"


def create_residue_layer(scope: Construct, construct_id: str) -> lambda_.LayerVersion:
    """Create the ``deployment_residue`` layer in ``scope``."""
    return lambda_.LayerVersion(
        scope,
        construct_id,
        code=lambda_.Code.from_asset(str(BACKEND_SRC / "deployment_residue")),
        compatible_runtimes=[lambda_.Runtime.PYTHON_3_13],
        description="Residue sweep code shared by the validation and deprovision stacks",
    )
