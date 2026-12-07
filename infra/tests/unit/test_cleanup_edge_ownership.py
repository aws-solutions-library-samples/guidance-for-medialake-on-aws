"""The cleanup pipeline must not delete another region's us-east-1 EdgeStack.

EdgeStack lives in us-east-1 for every environment. A us-east-1 teardown of prefix
``m2`` sees ``m2-euw-EdgeStack`` (home region eu-west-1) in its stack list; deleting
it would strip the eu-west-1 environment's WAF. These tests execute the inline Lambda
code from cicd/medialake-cleanup.yaml against a stub CloudFormation client.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest
import yaml

TEMPLATE = Path(__file__).resolve().parents[3] / "cicd" / "medialake-cleanup.yaml"


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _code(function: str) -> str:
    doc = yaml.load(TEMPLATE.read_text(), Loader=_Loader)
    return doc["Resources"][function]["Properties"]["Code"]["ZipFile"]


class _Paginator:
    def __init__(self, summaries):
        self._summaries = summaries

    def paginate(self, **kwargs):
        wanted = set(kwargs.get("StackStatusFilter") or [])
        yield {
            "StackSummaries": [
                s for s in self._summaries if not wanted or s["StackStatus"] in wanted
            ]
        }


class _Cfn:
    def __init__(self, stacks: dict[str, dict]):
        self._stacks = stacks

    def get_paginator(self, _name):
        return _Paginator(
            [{"StackName": n, "StackStatus": s["status"]} for n, s in self._stacks.items()]
        )

    def describe_stacks(self, StackName):  # noqa: N803 — boto3 casing
        tags = self._stacks[StackName].get("tags", {})
        return {"Stacks": [{"Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}]}


def _load(function: str, region: str, stacks: dict[str, dict]) -> dict:
    cfn = _Cfn(stacks)
    fake = types.ModuleType("boto3")
    fake.client = lambda *a, **k: cfn
    fake.session = types.SimpleNamespace(Session=lambda: types.SimpleNamespace(region_name=region))
    namespace: dict = {}
    saved = sys.modules.get("boto3")
    sys.modules["boto3"] = fake
    try:
        exec(compile(_code(function), function, "exec"), namespace)  # noqa: S102
    finally:
        if saved is not None:
            sys.modules["boto3"] = saved
        else:
            sys.modules.pop("boto3", None)
    return namespace


STACKS = {
    "m2-dev-CoreStack": {"status": "CREATE_COMPLETE"},
    "m2-dev-EdgeStack": {
        "status": "CREATE_COMPLETE",
        "tags": {"media_lake_home_region": "us-east-1"},
    },
    "m2-euw-EdgeStack": {
        "status": "CREATE_COMPLETE",
        "tags": {"media_lake_home_region": "eu-west-1"},
    },
    "m2-old-EdgeStack": {"status": "CREATE_COMPLETE"},  # untagged: treat as local
}


@pytest.mark.parametrize("function", ["ListStacksFunction", "CheckDeletionStatusFunction"])
def test_us_east_1_run_skips_foreign_edge(function):
    ns = _load(function, "us-east-1", STACKS)
    result = ns["handler"]({"prefix": "m2"}, None)
    names = (
        {s["stackName"] for s in result["stacks"]}
        if function == "ListStacksFunction"
        else set(result["activeRemaining"])
    )
    assert "m2-euw-EdgeStack" not in names
    assert {"m2-dev-CoreStack", "m2-dev-EdgeStack", "m2-old-EdgeStack"} <= names
