"""Cluster centroids are tenant-unique in the shared cluster index.

Cluster ids (``vs_{n}``) come from a per-tenant counter, so two tenants both own a
``vs_1``. The index is shared, so the adapter keys every vector by tenant and cluster:
a put, delete or purge by one tenant never reaches the other tenant's centroid.
"""

from __future__ import annotations

import pytest
from infra import voice_cluster_vectors as vectors


def _vec(*head: float) -> list[float]:
    return [*head, *([0.0] * (256 - len(head)))]


@pytest.fixture()
def index(_voice_registry_isolation):
    return _voice_registry_isolation


def test_two_tenants_with_the_same_cluster_id_keep_their_own_centroids(index):
    vectors.put("t-a", "vs_1", 1, _vec(1.0))
    vectors.put("t-b", "vs_1", 1, _vec(0.0, 1.0))

    assert set(index.vectors) == {"t-a#vs_1", "t-b#vs_1"}
    assert vectors.query("t-a", _vec(1.0)) == [("vs_1", pytest.approx(1.0))]
    assert vectors.query("t-b", _vec(0.0, 1.0)) == [("vs_1", pytest.approx(1.0))]


def test_a_delete_by_one_tenant_leaves_the_other_tenants_cluster(index):
    vectors.put("t-a", "vs_1", 1, _vec(1.0))
    vectors.put("t-b", "vs_1", 1, _vec(1.0))

    vectors.delete_clusters("t-a", ["vs_1"])

    assert set(index.vectors) == {"t-b#vs_1"}


def test_a_tenant_purge_deletes_only_that_tenants_vectors(index):
    vectors.put("t-a", "vs_1", 1, _vec(1.0))
    vectors.put("t-a", "vs_2", 2, _vec(0.0, 1.0))
    vectors.put("t-b", "vs_1", 1, _vec(1.0))

    assert sorted(vectors.tenant_keys("t-a")) == ["t-a#vs_1", "t-a#vs_2"]
    assert vectors.delete_tenant_vectors("t-a") == 2
    assert set(index.vectors) == {"t-b#vs_1"}


def test_a_tenant_id_containing_a_separator_is_refused():
    with pytest.raises(vectors.VoiceClusterVectorError):
        vectors.vector_key("t#a", "vs_1")
