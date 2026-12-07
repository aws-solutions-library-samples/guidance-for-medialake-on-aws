"""The face-cluster registry collection id (person-faces)."""

from __future__ import annotations

import pytest
from domain import face_collection as fc


def test_the_registry_id_has_the_default_index_slug_and_hash_under_fc():
    tenant = fc.build_tenant_collection_id("ml2", "dev", "default")
    registry = fc.build_cluster_collection_id("ml2", "dev", "default")
    assert registry == tenant.replace("-t-", "-fc-", 1)
    assert registry.startswith("ml2-dev-fc-default-")


def test_the_registry_id_is_in_no_other_namespace():
    registry = fc.build_cluster_collection_id("ml2", "dev", "default")
    assert not fc.is_tenant_collection_id(registry, "ml2", "dev")
    assert not fc.is_transient_collection_id(registry, "ml2", "dev")
    assert not fc.is_scoped_transient_collection_id(registry, "ml2", "dev")
    assert fc.is_cluster_collection_id(registry, "ml2", "dev")


def test_two_tenants_get_two_ids():
    assert fc.build_cluster_collection_id("ml2", "dev", "a") != fc.build_cluster_collection_id(
        "ml2", "dev", "b"
    )


def test_a_missing_prefix_is_refused():
    with pytest.raises(fc.CollectionIdError):
        fc.build_cluster_collection_id("", "dev", "default")
