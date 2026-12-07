"""The cleanup sweep pages through every CodeBuild project.

``ListProjects`` returns at most 100 names per call. One deployment has about 60
projects, so an account with two deployments (or other CodeBuild users) runs past one
page, and the sweep used to read only the first. These tests execute
``cleanup_codebuild`` from cicd/medialake-cleanup.yaml against a stub client.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[3] / "cicd" / "medialake-cleanup.yaml"
PAGE = 100


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


class _CodeBuild:
    def __init__(self, names: list[str]) -> None:
        self._names = names
        self.deleted: list[str] = []

    def get_paginator(self, name: str):
        assert name == "list_projects"
        names = self._names

        class _P:
            def paginate(self):
                for i in range(0, max(len(names), 1), PAGE):
                    yield {"projects": names[i : i + PAGE]}

        return _P()

    def list_projects(self, **kwargs):
        # What the sweep used to call: one page only.
        return {"projects": self._names[:PAGE], "nextToken": "more"}

    def delete_project(self, *, name: str) -> None:
        self.deleted.append(name)


def _namespace(client: _CodeBuild, tagged: set[str] | None = None) -> dict:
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
        set(tagged or ()) if service == "codebuild" else set()
    )
    ns["make_client"] = lambda service: client
    return ns


def _projects(prefix: str, n: int) -> list[str]:
    return [f"{prefix}-dev-build-{i:03d}" for i in range(n)]


def test_projects_on_later_pages_are_deleted():
    # Another deployment's 90 projects sort first, so 'm2v' lands on pages 1 and 2.
    names = sorted(_projects("aaa", 90) + _projects("m2v", 60))
    client = _CodeBuild(names)
    cleaned, errors = _namespace(client)["cleanup_codebuild"]("m2v")
    assert not errors
    assert sorted(client.deleted) == _projects("m2v", 60)
    assert len(cleaned) == 60


def test_other_prefixes_are_left_alone():
    names = sorted(_projects("aaa", 90) + _projects("m2v", 60) + _projects("m2vx", 5))
    client = _CodeBuild(names)
    _namespace(client)["cleanup_codebuild"]("m2v")
    assert all(n.startswith("m2v-") for n in client.deleted)


def test_tagged_projects_are_still_included():
    client = _CodeBuild(_projects("aaa", 3))
    _namespace(client, {"renamed-build"})["cleanup_codebuild"]("m2v")
    assert client.deleted == ["renamed-build"]


def test_empty_account():
    client = _CodeBuild([])
    assert _namespace(client)["cleanup_codebuild"]("m2v") == ([], [])
