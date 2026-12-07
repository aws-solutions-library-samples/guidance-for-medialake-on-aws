"""The cleanup sweep deletes the deploy pipeline cicd/medialake.yaml creates.

cicd/medialake.yaml names its CodePipeline ``{prefix}-pipeline-cdk-{uid}``. Deleting
its stack by prefix normally removes it, but when that stack escalates to
FORCE_DELETE_STACK the pipeline is left behind, and the sweep had no CodePipeline task.
Seen tearing down a pipeline-deployed instance in a dev account (2026-11-24). These
tests execute ``cleanup_codepipelines`` from cicd/medialake-cleanup.yaml against a stub
client.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[3] / "cicd" / "medialake-cleanup.yaml"


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


class _NotFound(Exception):
    pass


class _CodePipeline:
    def __init__(self, names, *, missing=()):
        self._names = list(names)
        self._missing = set(missing)
        self.deleted: list[str] = []

    def get_paginator(self, name):
        assert name == "list_pipelines"
        outer = self

        class _P:
            def paginate(self):
                yield {"pipelines": [{"name": n} for n in outer._names[:2]]}
                yield {"pipelines": [{"name": n} for n in outer._names[2:]]}

        return _P()

    def delete_pipeline(self, *, name):
        if name in self._missing:
            raise _NotFound(f"PipelineNotFoundException: {name} not found")
        self.deleted.append(name)


def _namespace(client: _CodePipeline, tagged: set[str]) -> dict:
    doc = yaml.load(TEMPLATE.read_text(), Loader=_Loader)
    code = doc["Resources"]["CleanupOrphanedResourcesFunction"]["Properties"]["Code"]["ZipFile"]
    fake = types.ModuleType("boto3")
    fake.client = lambda *a, **k: client
    fake.session = types.SimpleNamespace(
        Session=lambda: types.SimpleNamespace(region_name="us-east-1")
    )
    saved = sys.modules.get("boto3")
    sys.modules["boto3"] = fake
    ns: dict = {}
    try:
        exec(compile(code, "cleanup", "exec"), ns)  # noqa: S102
    finally:
        if saved is not None:
            sys.modules["boto3"] = saved
        else:
            sys.modules.pop("boto3", None)
    ns["get_tagged_names"] = lambda prefix, service: (
        set(tagged) if service == "codepipeline" else set()
    )
    ns["make_client"] = lambda service: client
    return ns


def test_prefixed_pipelines_are_deleted_across_pages():
    client = _CodePipeline(["m2p-pipeline-cdk-5a96", "other-app", "m2p-pipeline-cdk-77aa"])
    cleaned, errors = _namespace(client, set())["cleanup_codepipelines"]("m2p")
    assert sorted(client.deleted) == ["m2p-pipeline-cdk-5a96", "m2p-pipeline-cdk-77aa"]
    assert not errors
    assert len(cleaned) == 2


def test_prefix_boundary_is_respected():
    """Prefix m2 must not delete m2p's pipeline or an unrelated m2cv6 one."""
    client = _CodePipeline(["m2p-pipeline-cdk-5a96", "m2cv6-pipeline", "m2-pipeline-cdk-1111"])
    _namespace(client, set())["cleanup_codepipelines"]("m2")
    assert client.deleted == ["m2-pipeline-cdk-1111"]


def test_tagged_pipeline_without_the_prefix_is_deleted():
    client = _CodePipeline(["renamed-deploy-pipeline"])
    _namespace(client, {"renamed-deploy-pipeline"})["cleanup_codepipelines"]("m2p")
    assert client.deleted == ["renamed-deploy-pipeline"]


def test_already_deleted_pipeline_counts_as_cleaned():
    client = _CodePipeline(["m2p-pipeline-cdk-5a96"], missing={"m2p-pipeline-cdk-5a96"})
    cleaned, errors = _namespace(client, set())["cleanup_codepipelines"]("m2p")
    assert not errors
    assert cleaned == ["codepipeline:m2p-pipeline-cdk-5a96 (already deleted)"]


def test_the_sweep_runs_the_task():
    ns_source = yaml.load(TEMPLATE.read_text(), Loader=_Loader)
    code = ns_source["Resources"]["CleanupOrphanedResourcesFunction"]["Properties"]["Code"][
        "ZipFile"
    ]
    assert "('CodePipeline', cleanup_codepipelines)" in code


def test_the_role_may_delete_pipelines():
    role = yaml.load(TEMPLATE.read_text(), Loader=_Loader)["Resources"]["CleanupLambdaRole"]
    actions = {
        action
        for policy in role["Properties"]["Policies"]
        for statement in policy["PolicyDocument"]["Statement"]
        for action in statement["Action"]
    }
    assert {"codepipeline:ListPipelines", "codepipeline:DeletePipeline"} <= actions
