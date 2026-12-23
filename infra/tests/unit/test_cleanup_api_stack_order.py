"""The cleanup deletes ApiStack only after the stacks that use its API.

``ApiStack`` owns the REST API and its ``TokenAuthorizer``. Every service stack attaches
methods to that API and gets the authorizer id through SSM, so CloudFormation sees no
export/import edge and the delete order tool treated ApiStack as a leaf. Its first delete
failed with "TokenAuthorizer ... referenced in method POST /users/{proxy+}" (destroying a
dev environment, 2026-12-20). The CDK app orders the same stacks with ``add_dependency``,
which a deploy or ``cdk destroy`` honours and this tool never reads. These tests run
``DeleteStacksFunction`` from cicd/medialake-cleanup.yaml against a stub client.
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


class _Cfn:
    """Stub CloudFormation. ``imports`` maps an exporting stack to the stacks importing it."""

    def __init__(self, imports: dict[str, set[str]]):
        self._imports = imports
        self.deleted: list[str] = []
        self.exceptions = types.SimpleNamespace(ClientError=Exception)

    def get_paginator(self, name):
        outer = self

        class _P:
            def paginate(self, **kwargs):
                if name == "list_exports":
                    yield {
                        "Exports": [
                            {
                                "Name": f"{stack}:out",
                                "ExportingStackId": f"arn:aws:cloudformation:r:a:stack/{stack}/u",
                            }
                            for stack in outer._imports
                        ]
                    }
                    return
                assert name == "list_imports"
                stack = kwargs["ExportName"].removesuffix(":out")
                importing = outer._imports[stack]
                if not importing:
                    raise RuntimeError(f"Export '{stack}:out' is not imported by any stack")
                yield {"Imports": sorted(importing)}

        return _P()

    def delete_stack(self, *, StackName):  # noqa: N803
        self.deleted.append(StackName)


def _handler(client):
    doc = yaml.load(TEMPLATE.read_text(), Loader=_Loader)
    code = doc["Resources"]["DeleteStacksFunction"]["Properties"]["Code"]["ZipFile"]
    fake = types.ModuleType("boto3")
    fake.client = lambda *a, **k: client
    saved = sys.modules.get("boto3")
    sys.modules["boto3"] = fake
    ns: dict = {}
    try:
        exec(compile(code, "delete-stacks", "exec"), ns)  # noqa: S102
    finally:
        if saved is not None:
            sys.modules["boto3"] = saved
        else:
            sys.modules.pop("boto3", None)
    ns["time"] = types.SimpleNamespace(sleep=lambda s: None)
    return ns["handler"]


def _run(imports, names, statuses=None):
    client = _Cfn(imports)
    statuses = statuses or {}
    event = {
        "prefix": "ml2",
        "stacks": [{"stackName": n, "status": statuses.get(n, "CREATE_COMPLETE")} for n in names],
    }
    result = _handler(client)(event, None)
    return client, result


# Core exports to Auth; Auth exports to Api; the service stacks import nothing from Api
# (they read its ids from SSM), which is the shape of the real deployment.
IMPORTS = {
    "ml2-dev-CoreStack": {"ml2-dev-AuthStack", "ml2-dev-UsersServiceStack"},
    "ml2-dev-AuthStack": {"ml2-dev-ApiStack"},
    "ml2-dev-ApiStack": set(),
    "ml2-dev-UsersServiceStack": set(),
    "ml2-dev-AssetServiceStack": set(),
}
ALL = list(IMPORTS)


def test_api_stack_waits_for_the_stacks_that_use_its_api():
    client, result = _run(IMPORTS, ALL)
    assert "ml2-dev-ApiStack" not in client.deleted
    assert set(client.deleted) == {"ml2-dev-UsersServiceStack", "ml2-dev-AssetServiceStack"}
    assert result["deferredForApi"] == ["ml2-dev-ApiStack"]


def test_api_stack_is_deleted_once_those_stacks_are_gone():
    remaining = ["ml2-dev-CoreStack", "ml2-dev-AuthStack", "ml2-dev-ApiStack"]
    client, result = _run({k: IMPORTS[k] for k in remaining}, remaining)
    assert client.deleted == ["ml2-dev-ApiStack"]
    assert result["deferredForApi"] == []


def test_api_stack_does_not_wait_for_the_stacks_it_imports_from():
    """Auth and Core can only be deleted after ApiStack: waiting for them would deadlock."""
    remaining = ["ml2-dev-CoreStack", "ml2-dev-AuthStack", "ml2-dev-ApiStack"]
    imports = {"ml2-dev-CoreStack": {"ml2-dev-AuthStack"}, **{k: IMPORTS[k] for k in remaining[1:]}}
    client, _ = _run(imports, remaining)
    assert client.deleted == ["ml2-dev-ApiStack"]


def test_a_stack_still_deleting_keeps_api_stack_waiting():
    client, result = _run(
        IMPORTS,
        ALL,
        {
            "ml2-dev-UsersServiceStack": "DELETE_IN_PROGRESS",
            "ml2-dev-AssetServiceStack": "DELETE_IN_PROGRESS",
        },
    )
    assert "ml2-dev-ApiStack" not in client.deleted
    assert result["deferredForApi"] == ["ml2-dev-ApiStack"]


def test_another_environments_stacks_do_not_hold_api_stack():
    imports = {**IMPORTS, "ml2-uat-UsersServiceStack": set()}
    remaining = [
        "ml2-dev-CoreStack",
        "ml2-dev-AuthStack",
        "ml2-dev-ApiStack",
        "ml2-uat-UsersServiceStack",
    ]
    client, _ = _run({k: imports[k] for k in remaining}, remaining)
    assert "ml2-dev-ApiStack" in client.deleted
    assert "ml2-uat-UsersServiceStack" in client.deleted


def test_other_stacks_are_ordered_as_before():
    """A stack with a live importer is still deferred, and the rest are untouched."""
    client, result = _run(IMPORTS, ALL)
    assert "ml2-dev-CoreStack" not in client.deleted
    assert "ml2-dev-AuthStack" not in client.deleted
    assert set(result["deferred"]) == {"ml2-dev-CoreStack", "ml2-dev-AuthStack"}
