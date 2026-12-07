"""Namespace diff document assembly (entity domain), at parity with assets."""

from __future__ import annotations

import pytest
from domain.metadata_service import diff_namespace_versions


class _FakeRepo:
    def __init__(self, versions):
        self._versions = versions

    def get(self, tenant_id, entity_id):  # noqa: ARG002
        return {"entity_id": entity_id}

    def get_meta_version(self, tenant_id, entity_id, namespace, n):  # noqa: ARG002
        return self._versions.get(int(n))


def test_diff_added_removed_modified():
    repo = _FakeRepo(
        {
            1: {"version": 1, "value": {"name": "Jon", "draft": "TODO"}},
            3: {"version": 3, "value": {"name": "Jon Doe", "birthplace": "Oslo"}},
        }
    )
    doc = diff_namespace_versions(
        repo, tenant_id="t1", entity_id="e1", namespace="person-core", from_version=1, to_version=3
    )
    assert doc["namespace"] == "person-core"
    assert doc["fromVersion"] == 1
    assert doc["toVersion"] == 3
    changes = {c["field"]: c for c in doc["changes"]}
    assert changes["name"] == {
        "field": "name",
        "change": "modified",
        "oldValue": "Jon",
        "newValue": "Jon Doe",
    }
    assert changes["birthplace"] == {"field": "birthplace", "change": "added", "newValue": "Oslo"}
    assert changes["draft"] == {"field": "draft", "change": "removed", "oldValue": "TODO"}


def test_diff_unknown_version_raises_not_found():
    repo = _FakeRepo({1: {"version": 1, "value": {"a": 1}}})
    with pytest.raises(ValueError, match="not found"):
        diff_namespace_versions(
            repo,
            tenant_id="t1",
            entity_id="e1",
            namespace="person-core",
            from_version=1,
            to_version=9,
        )


def test_diff_identical_versions_no_changes():
    repo = _FakeRepo({1: {"version": 1, "value": {"a": 1}}, 2: {"version": 2, "value": {"a": 1}}})
    doc = diff_namespace_versions(
        repo, tenant_id="t1", entity_id="e1", namespace="person-core", from_version=1, to_version=2
    )
    assert doc["changes"] == []
