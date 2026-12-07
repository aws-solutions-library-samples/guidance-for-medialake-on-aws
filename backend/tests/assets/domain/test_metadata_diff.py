"""Namespace diff document assembly (domain)."""

from __future__ import annotations

import pytest
from domain.metadata_service import diff_namespace_versions


class _FakeRepo:
    def __init__(self, versions):
        self._versions = versions

    def find_meta_core(self, tenant_id, asset_id):  # noqa: ARG002
        return {"asset_id": asset_id}

    def get_meta_version(self, tenant_id, asset_id, namespace, n):  # noqa: ARG002
        return self._versions.get(int(n))


def test_diff_added_removed_modified():
    repo = _FakeRepo(
        {
            1: {"version": 1, "value": {"title": "Boat", "draft": "TODO"}},
            3: {"version": 3, "value": {"title": "Sailboat", "caption": "at sea"}},
        }
    )
    doc = diff_namespace_versions(
        repo, tenant_id="t1", asset_id="a1", namespace="dc", from_version=1, to_version=3
    )
    assert doc["namespace"] == "dc"
    assert doc["fromVersion"] == 1
    assert doc["toVersion"] == 3
    changes = {c["field"]: c for c in doc["changes"]}
    assert changes["title"] == {
        "field": "title",
        "change": "modified",
        "oldValue": "Boat",
        "newValue": "Sailboat",
    }
    assert changes["caption"] == {"field": "caption", "change": "added", "newValue": "at sea"}
    assert changes["draft"] == {"field": "draft", "change": "removed", "oldValue": "TODO"}


def test_diff_unknown_version_raises_not_found():
    repo = _FakeRepo({1: {"version": 1, "value": {"a": 1}}})
    with pytest.raises(ValueError, match="not found"):
        diff_namespace_versions(
            repo, tenant_id="t1", asset_id="a1", namespace="dc", from_version=1, to_version=9
        )


def test_diff_identical_versions_no_changes():
    repo = _FakeRepo({1: {"version": 1, "value": {"a": 1}}, 2: {"version": 2, "value": {"a": 1}}})
    doc = diff_namespace_versions(
        repo, tenant_id="t1", asset_id="a1", namespace="dc", from_version=1, to_version=2
    )
    assert doc["changes"] == []
