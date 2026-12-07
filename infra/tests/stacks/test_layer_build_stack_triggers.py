"""Every node-attachable layer must be BUILT, not merely have a build project.

``LayerBuildStack`` creates a CodeBuild project per layer and, separately, a
``CodeBuildTriggerConstruct`` per layer it wants built during deployment. Creating the
project without the trigger is not a no-op — it is a layer that never builds, whose SSM ARN
keeps its seeded ``arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1`` value forever.

Nothing complains until a node needs it. The allowlist parameter publishes, the projects
exist, and ``LambdaLayers`` lists the names in both lists the existing parity test checks —
then the Pipelines deploy worker refuses the pipeline with "declares a layer whose ARN could
not be resolved (resolved list: [''])" and the template is uninstantiable.

That is exactly what happened to ``ffmpeg-python`` and ``imaging-python``: both had **zero
builds ever** in a fully deployed environment, and ``shot-detection-pipeline`` could not
deploy because ``extract-frames`` declares ``ffmpeg-python``. Found on a live deployment;
this is the synth-time guard that would have caught it.

**Why a subprocess synth.** Constructing the stack in-process fails with ``Cannot find asset
at infra/layers``: the stack declares asset paths relative to the repo root while pytest runs
from ``infra/``, and a fixture-level ``chdir`` cannot fix it because the jsii child process
inherits its working directory when ``aws_cdk`` is first imported. Same reasoning, and the
same subprocess approach, as ``test_ssm_deploy_order.py``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from constants import LambdaLayers
from tests._app_synth import inherited_env


def _synthesize_app(tmp_path: Path) -> tuple[dict[str, Any], Path]:
    """Synthesize the real app in a subprocess and return (manifest, outdir)."""
    infra_root = Path(__file__).resolve().parent.parent.parent
    outdir = tmp_path / "assembly"
    result = subprocess.run(
        [sys.executable, str(infra_root / "app.py")],
        cwd=infra_root,
        # A naming-only placeholder account, as in test_ssm_deploy_order.py: without it
        # every account-qualified bucket name refuses to synthesize.
        env={
            "MEDIALAKE_SYNTH_ACCOUNT": "111122223333",
            **inherited_env(),
            "CDK_OUTDIR": str(outdir),
            "JSII_DEPRECATED": "quiet",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"synthesizing app.py failed (exit {result.returncode}):\n"
        f"{result.stdout[-4000:]}\n{result.stderr[-4000:]}"
    )
    manifest = outdir / "manifest.json"
    assert manifest.exists(), f"no cloud assembly at {outdir}:\n{result.stdout[-2000:]}"
    return json.loads(manifest.read_text()), outdir


@pytest.fixture(scope="module")
def layer_build_template(tmp_path_factory) -> dict[str, Any]:
    manifest, outdir = _synthesize_app(tmp_path_factory.mktemp("layer_build_triggers"))
    name = next(
        (
            n
            for n, a in manifest["artifacts"].items()
            if a["type"] == "aws:cloudformation:stack" and n.endswith("LayerBuildStack")
        ),
        None,
    )
    assert name, "no LayerBuildStack in the synthesized assembly"
    template_file = manifest["artifacts"][name]["properties"]["templateFile"]
    return json.loads((outdir / template_file).read_text())


def _rendered_trigger_projects(template: dict[str, Any]) -> str:
    """Serialized ``ProjectName`` of every CodeBuild-trigger custom resource.

    Serialized rather than parsed because a project name is an unresolved
    ``Fn::Join``/``Ref`` at synth; a substring match on the rendered JSON is what can
    actually assert "a trigger exists for this project".

    Hyphens are stripped from the haystack because CDK strips them when deriving a logical
    id, so ``ffmpeg-python`` appears as ``...ffmpegpythonpy313arm64Project...``. Matching
    the raw name would fail against a template that is perfectly correct — which is exactly
    what this test did on its first run.
    """
    names = [
        props["ProjectName"]
        for resource in template.get("Resources", {}).values()
        if "ProjectName" in (props := resource.get("Properties", {}))
    ]
    return json.dumps(names).replace("-", "").lower()


@pytest.mark.parametrize("layer_name", sorted(LambdaLayers.NODE_ATTACHABLE_LAYERS))
def test_each_node_attachable_layer_has_a_build_trigger(
    layer_build_template: dict[str, Any], layer_name: str
) -> None:
    """A project with no trigger never runs, so the layer ARN stays a placeholder."""
    rendered = _rendered_trigger_projects(layer_build_template)
    needle = layer_name.replace("-", "").lower()
    assert needle in rendered, (
        f"no CodeBuild trigger references the {layer_name!r} layer build. Its project "
        "exists but nothing runs it, so its SSM ARN keeps the PLACEHOLDER value and every "
        "node declaring that layer fails to deploy with an unresolvable layer ARN."
    )


def test_every_node_attachable_layer_also_has_a_build_project() -> None:
    """The pre-existing parity rule, restated beside the trigger check.

    A name in the allowlist with no build resolves to no ARN; a name built but not
    allowlisted fails seeding. Both lists AND the trigger have to line up — the trigger is
    the part that was missing, and it is invisible to a lists-only check.
    """
    for layer_name in LambdaLayers.NODE_ATTACHABLE_LAYERS:
        assert layer_name in LambdaLayers.LAYER_NAMES, (
            f"{layer_name} is node-attachable but absent from LAYER_NAMES, so no build "
            "project is created for it at all."
        )


@pytest.mark.parametrize("layer_name", sorted(LambdaLayers.SERVICE_DEPS_LAYERS))
def test_each_service_deps_layer_has_a_build_trigger(
    layer_build_template: dict[str, Any], layer_name: str
) -> None:
    """Same failure as above for ``models-runtime``: modelctl-api and deploy_model would
    attach the PLACEHOLDER ARN and CreateFunction rejects it."""
    rendered = _rendered_trigger_projects(layer_build_template)
    needle = layer_name.replace("-", "").lower()
    assert needle in rendered, f"no CodeBuild trigger references the {layer_name!r} layer build"
