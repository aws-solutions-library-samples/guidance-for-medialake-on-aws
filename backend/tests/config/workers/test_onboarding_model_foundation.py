"""The onboarding template's ``models`` service.

With ``models`` enabled, the cross-account template creates the foundation deployer role and lets
the trust role run only the foundation stack as it. The copy of the deployer documents in the
generator must equal the models module.
"""

from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
for _p in (_src, _config_src):
    if _p not in sys.path:
        sys.path.insert(0, _p)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("MEDIA_LAKE_ACCOUNT_ID", "111111111111")
    monkeypatch.setenv("TEMPLATE_BUCKET", "ml-dev-cf-templates")
    monkeypatch.setenv("PRIMARY_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "cf-template-generator")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "MediaLake")


def _build(services):
    from workers.cf_template_generator import handler

    return handler.build_cf_template(
        "111111111111", "ml-ext-abc", "222222222222", ["eu-central-1"], services
    )


def _trust_sids(t):
    role = t["Resources"]["MediaLakeTrustRole"]["Properties"]["Policies"][0]
    return {s["Sid"] for s in role["PolicyDocument"]["Statement"]}


def test_without_models_nothing_changes():
    t = _build(["connectors", "pipelines"])
    assert "ModelFoundationDeployer" not in t["Resources"]
    assert not {"ModelFoundationStack", "PassModelFoundationDeployer"} & _trust_sids(t)


def test_with_models_the_deployer_and_stack_grants_exist():
    t = _build(["connectors", "pipelines", "models"])
    role = t["Resources"]["ModelFoundationDeployer"]["Properties"]
    assert role["RoleName"] == "ml-dev-modelctl-foundation-deployer"
    # The onboarding boundary denies CreateRole and PutRolePolicy, so the deployer carries none.
    assert "PermissionsBoundary" not in role
    (trust,) = role["AssumeRolePolicyDocument"]["Statement"]
    assert trust["Principal"] == {"Service": "cloudformation.amazonaws.com"}
    assert trust["Condition"]["StringEquals"]["aws:SourceAccount"] == {
        "Fn::Sub": "${AWS::AccountId}"
    }
    assert {"ModelFoundationStack", "PassModelFoundationDeployer"} <= _trust_sids(t)
    # Every account reference is substituted, never a literal account.
    text = json.dumps(t["Resources"]["ModelFoundationDeployer"])
    assert "222222222222" not in text and "111111111111" not in text


def test_the_generator_copy_equals_the_models_module():
    import importlib.util

    path = Path(_src) / "models" / "runtime" / "foundation" / "deployer.py"
    spec = importlib.util.spec_from_file_location("_models_foundation_deployer", path)
    source = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(source)
    from workers.cf_template_generator import model_foundation as copy

    for name in (
        "foundation_stack_name",
        "deployer_role_name",
        "deployer_trust_policy",
        "deployer_policy",
        "provisioner_statements",
    ):
        assert inspect.getsource(getattr(copy, name)) == inspect.getsource(getattr(source, name)), (
            name
        )
    args = ("ml", "dev", "222222222222")
    assert copy.deployer_policy(*args) == source.deployer_policy(*args)


def test_the_trust_role_can_list_layer_versions_for_decommission():
    """Decommission pages ListLayerVersions before deleting them."""
    t = _build(["connectors", "pipelines"])
    statements = t["Resources"]["MediaLakeTrustRole"]["Properties"]["Policies"][0][
        "PolicyDocument"
    ]["Statement"]
    (lam,) = [s for s in statements if s["Sid"] == "LambdaManagement"]
    assert {"lambda:ListLayerVersions", "lambda:DeleteLayerVersion"} <= set(lam["Action"])


def test_the_trust_role_can_find_the_forwarding_dlq():
    """Without GetQueueUrl, SQS reports the DLQ as missing and decommission leaves it behind."""
    t = _build(["connectors", "pipelines"])
    statements = t["Resources"]["MediaLakeTrustRole"]["Properties"]["Policies"][0][
        "PolicyDocument"
    ]["Statement"]
    (sqs,) = [s for s in statements if s["Sid"] == "SQSManagement"]
    assert {"sqs:GetQueueUrl", "sqs:DeleteQueue"} <= set(sqs["Action"])


def test_decommission_execution_names_are_unique_per_attempt():
    text = (Path(_config_src) / "api" / "routes" / "decommission_satellite.py").read_text()
    assert 'name=f"decommission-{satellite_id}-{uuid.uuid4().hex[:8]}"' in text
