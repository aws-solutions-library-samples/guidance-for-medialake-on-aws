"""The real app synthesizes outside us-east-1 without leaking us-east-1 or a foreign Bedrock geography.

Every other synth-backed test deploys to the example config's us-east-1, so a
hardcoded ``us-east-1`` or a ``us.`` inference profile passes them all and only
fails on a customer's first deploy in another Region. This test synthesizes the
real ``app.py`` (in a subprocess, for the reason given in
``test_ssm_deploy_order._synthesize_app``) for an EU and a second US Region, with
``deploy-config.example.yaml`` re-pointed through ``MEDIALAKE_DEPLOY_CONFIG``, and
runs :mod:`tests._regional_leaks` over the cloud assembly.

Each Region costs about two minutes of synth.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from constants import DeployConfig
from tests import _regional_leaks

INFRA_ROOT = Path(__file__).resolve().parent.parent

#: The interface agent's model in each Region: the friendly-name default resolved
#: to the deployment's own geography.
EXPECTED_INTERFACE_MODEL = {
    "eu-west-1": "eu.anthropic.claude-sonnet-5-5",
    "us-west-2": "us.anthropic.claude-sonnet-5-5",
}


def _deploy_config_for(region: str, tmp_dir: Path) -> Path:
    config = yaml.safe_load((INFRA_ROOT / "deploy-config.example.yaml").read_text())
    for environment in config["environments"].values():
        environment["aws_region"] = region
    path = tmp_dir / "deploy-config.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    return path


def _synthesize(region: str, tmp_dir: Path) -> Path:
    outdir = tmp_dir / "assembly"
    result = subprocess.run(
        [sys.executable, str(INFRA_ROOT / "app.py")],
        cwd=INFRA_ROOT,
        env={
            "MEDIALAKE_SYNTH_ACCOUNT": "111122223333",
            **os.environ,
            "CDK_OUTDIR": str(outdir),
            "JSII_DEPRECATED": "quiet",
            "CDK_DEFAULT_REGION": region,
            DeployConfig.PATH_ENV: str(_deploy_config_for(region, tmp_dir)),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"synthesizing app.py for {region} failed (exit {result.returncode}):\n"
        f"{result.stdout[-4000:]}\n{result.stderr[-4000:]}"
    )
    assert (outdir / "manifest.json").exists(), f"no cloud assembly at {outdir}"
    return outdir


@pytest.fixture(scope="module", params=sorted(EXPECTED_INTERFACE_MODEL))
def regional_assembly(request, tmp_path_factory) -> tuple[str, Path]:
    region = request.param
    return region, _synthesize(region, tmp_path_factory.mktemp(f"synth-{region}"))


def _values_of(node: Any, key: str) -> list[Any]:
    if isinstance(node, dict):
        found = [v for k, v in node.items() if k == key]
        for value in node.values():
            found.extend(_values_of(value, key))
        return found
    if isinstance(node, list):
        return [v for item in node for v in _values_of(item, key)]
    return []


def test_assembly_has_no_region_leaks(regional_assembly):
    region, outdir = regional_assembly
    assert _regional_leaks.scan(outdir, region) == []


def test_interface_agent_uses_the_regions_geography(regional_assembly):
    region, outdir = regional_assembly
    (template_path,) = outdir.rglob("*-AgentsServiceStack.template.json")
    template = json.loads(template_path.read_text())

    model_ids = _values_of(template["Resources"], "BEDROCK_MODEL_ID")

    assert model_ids, f"no BEDROCK_MODEL_ID in {template_path.name}"
    assert set(model_ids) == {EXPECTED_INTERFACE_MODEL[region]}


def test_scanner_reports_a_synthetic_leak(tmp_path):
    template = {
        "Resources": {
            "Fn": {
                "Type": "AWS::Lambda::Function",
                "Properties": {
                    "Environment": {
                        "Variables": {
                            "BEDROCK_MODEL_ID": "us.anthropic.claude-sonnet-5-5",
                            "PEER_REGION": "us-east-1",
                        }
                    }
                },
            }
        }
    }
    (tmp_path / "ml-dev-AgentsServiceStack.template.json").write_text(json.dumps(template))

    violations = _regional_leaks.scan(tmp_path, "eu-west-1")

    assert len(violations) == 2, violations
    assert any("us-east-1" in v for v in violations)
    assert any("us.anthropic.claude-sonnet-5-5" in v for v in violations)
