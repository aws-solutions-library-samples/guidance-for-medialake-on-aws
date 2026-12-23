"""The cleanup role may delete the deployer stack on its first attempt.

``{prefix}-deployer`` (cicd/medialake.yaml) holds a CodePipeline and four custom-resource
Lambdas. The cleanup deletes stacks with ``DeleteStack`` and no role, so CloudFormation
acts as the cleanup role: it reads the pipeline (``codepipeline:GetPipeline``) and invokes
each custom-resource function with a Delete request (``lambda:InvokeFunction``). Without
both, the first delete of the deployer stack failed (seen destroying a dev environment,
2026-12-20). The rights are scoped to the names ``cicd/medialake.yaml`` gives the
resources, and these tests read those names from that template.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

import yaml

CICD = Path(__file__).resolve().parents[3] / "cicd"


def _intrinsic(loader, suffix, node):
    """Keep a scalar ``!Sub`` text; a ``!Sub [template, vars]`` keeps its template."""
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode) and suffix == "Sub":
        return loader.construct_sequence(node, deep=True)[0]
    return None


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", _intrinsic)


def _load(name: str) -> dict:
    return yaml.load((CICD / name).read_text(), Loader=_Loader)


def _statements() -> dict[str, dict]:
    role = _load("medialake-cleanup.yaml")["Resources"]["CleanupLambdaRole"]
    return {
        s["Sid"]: s
        for p in role["Properties"]["Policies"]
        for s in p["PolicyDocument"]["Statement"]
        if "Sid" in s
    }


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def _arn_glob(resource: str) -> str:
    """The ARN with the account, Region and partition filled in as a glob would see them."""
    return (
        resource.replace("${AWS::Partition}", "aws")
        .replace("${AWS::Region}", "us-east-1")
        .replace("${AWS::AccountId}", "111111111111")
    )


def _deployer_names(resource_type: str, field: str) -> list[str]:
    """Concrete names the deployer template gives its resources of one type."""
    names = []
    for resource in _load("medialake.yaml")["Resources"].values():
        if resource.get("Type") == resource_type:
            template = resource["Properties"][field]
            assert isinstance(template, str)
            names.append(template.replace("${DeploymentName}", "ml2").replace("${UID}", "751f33a0"))
    return names


def test_get_pipeline_is_granted_on_the_deployer_pipeline_only():
    statement = _statements()["DeployerPipelineRead"]
    assert statement["Effect"] == "Allow"
    assert _as_list(statement["Action"]) == ["codepipeline:GetPipeline"]
    resources = _as_list(statement["Resource"])
    assert all(r != "*" for r in resources)
    names = _deployer_names("AWS::CodePipeline::Pipeline", "Name")
    assert names
    for name in names:
        arn = f"arn:aws:codepipeline:us-east-1:111111111111:{name}"
        assert any(fnmatchcase(arn, _arn_glob(r)) for r in resources), name
    # A pipeline that is not the deployer's is not covered.
    other = "arn:aws:codepipeline:us-east-1:111111111111:ml2-some-other-pipeline"
    assert not any(fnmatchcase(other, _arn_glob(r)) for r in resources)
    # Nor one in another account.
    foreign = f"arn:aws:codepipeline:us-east-1:222222222222:{names[0]}"
    assert not any(fnmatchcase(foreign, _arn_glob(r)) for r in resources)


def test_invoke_function_is_granted_on_each_custom_resource_function_only():
    statement = _statements()["DeployerCustomResourceInvoke"]
    assert statement["Effect"] == "Allow"
    assert _as_list(statement["Action"]) == ["lambda:InvokeFunction"]
    resources = _as_list(statement["Resource"])
    assert all(r != "*" for r in resources)
    assert all(":function:" in r for r in resources)
    names = _deployer_names("AWS::Lambda::Function", "FunctionName")
    assert len(names) == 4
    for name in names:
        arn = f"arn:aws:lambda:us-east-1:111111111111:function:{name}"
        assert any(fnmatchcase(arn, _arn_glob(r)) for r in resources), name
    # One grant per function: nothing wider than the four.
    assert len(resources) == len(names)
    other = "arn:aws:lambda:us-east-1:111111111111:function:ml2-dev-ApiStack-handler"
    assert not any(fnmatchcase(other, _arn_glob(r)) for r in resources)


def test_every_deployer_custom_resource_function_is_the_invoke_target():
    """Each ServiceToken in the deployer template points at one of the four functions."""
    template = _load("medialake.yaml")["Resources"]
    functions = {n for n, r in template.items() if r.get("Type") == "AWS::Lambda::Function"}
    tokens = [
        r["Properties"]["ServiceToken"]
        for r in template.values()
        if str(r.get("Type", "")).startswith("Custom::")
    ]
    assert tokens
    assert {t.split(".")[0] for t in tokens} <= functions
