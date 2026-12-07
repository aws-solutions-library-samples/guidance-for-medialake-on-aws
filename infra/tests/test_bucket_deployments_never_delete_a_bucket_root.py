"""No BucketDeployment in the app may delete a bucket root on stack delete or rollback.

CDK's BucketDeployment handler, with ``retain_on_delete=False``, runs
``aws s3 rm s3://<bucket>/<destination_key_prefix> --recursive`` when its stack is
deleted OR rolled back. With no key prefix that is the whole bucket. The two agent
gateway spec deployments wrote into the SHARED infrastructure bucket that way, so
every failed first deploy of AgentsServiceStack in a dev account emptied it:
audio-model weights, ONNX artifacts and pipeline packages, which the audio
endpoints then failed to load.

A deployment may let CDK clean up on delete only when it owns a key prefix.
Checked against the synthesized app so a new deployment anywhere is covered.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_ssm_deploy_order import _synthesize_app

TYPE = "Custom::CDKBucketDeployment"


@pytest.fixture(scope="module")
def deployments(tmp_path_factory) -> list[tuple[str, str, dict[str, Any]]]:
    manifest, outdir = _synthesize_app(tmp_path_factory.mktemp("bucket_deployments"))
    found: list[tuple[str, str, dict[str, Any]]] = []
    for name, artifact in manifest["artifacts"].items():
        if artifact["type"] != "aws:cloudformation:stack":
            continue
        template = json.loads((Path(outdir) / artifact["properties"]["templateFile"]).read_text())
        for logical_id, resource in template.get("Resources", {}).items():
            if resource["Type"] == TYPE:
                found.append((name, logical_id, resource["Properties"]))
    return found


def test_the_app_defines_bucket_deployments_at_all(deployments):
    """Guards the guard: an empty scan would make the next test pass vacuously."""
    assert len(deployments) >= 4


def test_no_bucket_deployment_deletes_a_bucket_root(deployments):
    offenders = [
        f"{stack}/{logical_id}"
        for stack, logical_id, props in deployments
        if not props.get("DestinationBucketKeyPrefix")
        and str(props.get("RetainOnDelete", True)).lower() == "false"
    ]
    assert not offenders, (
        "These BucketDeployments would run `s3 rm s3://<bucket>/ --recursive` on stack "
        f"delete or rollback; set retain_on_delete=True or a destination_key_prefix: {offenders}"
    )
