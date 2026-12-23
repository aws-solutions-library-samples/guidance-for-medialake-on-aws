"""B3.5 — self-promote allowed by default; requireDistinctPromoter blocks it.

Entity-scope mirror of the Asset four-eyes test. Also pins that the repoint is one
``write_metadata`` call carrying the new pointer and production value.
"""

from __future__ import annotations

import pytest
from domain.metadata_service import DistinctPromoterRequired, repoint_production

from tests._support.activity import make_test_ctx


class _FakeRepo:
    def __init__(self, *, version_author):
        self._entity = {"entity_id": "e1", "metadata": {}}
        self._version = {"version": 2, "value": {"name": "cand"}, "created_by": version_author}
        self._alias = {"namespace": "person-core", "candidate": 2, "production": 1, "latest": 2}
        self.atomic_calls = []

    def get(self, tenant_id, entity_id, *, with_metadata=True):  # noqa: ARG002
        return self._entity

    def get_meta_version(self, tenant_id, entity_id, namespace, n):  # noqa: ARG002
        return self._version if int(n) == 2 else None

    def get_meta_alias(self, tenant_id, entity_id, namespace):  # noqa: ARG002
        return self._alias

    def write_metadata(self, tenant_id, entity_id, writes, *, ctx, **_):  # noqa: ARG002
        self.atomic_calls.append(writes)
        return []


def test_self_promote_allowed_by_default():
    """Default (requireDistinctPromoter off): the author may promote their own candidate."""
    repo = _FakeRepo(version_author="u1")
    res = repoint_production(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        namespace="person-core",
        n=2,
        user_id="u1",  # same as version author
        action="promote",
        require_distinct_promoter=False,
    )
    assert res["to_version"] == 2
    # Atomic single-transaction repoint.
    assert len(repo.atomic_calls) == 1
    (write,) = repo.atomic_calls[0]
    assert write.alias["production"] == 2
    assert "candidate" not in write.alias  # consumed
    assert write.alias["production_value"] == {"name": "cand"}
    assert write.kind == "metadata.promoted" and (write.from_version, write.to_version) == (1, 2)


def test_require_distinct_promoter_blocks_self_promote():
    repo = _FakeRepo(version_author="u1")
    with pytest.raises(DistinctPromoterRequired):
        repoint_production(
            repo,
            ctx=make_test_ctx(),
            tenant_id="t1",
            entity_id="e1",
            namespace="person-core",
            n=2,
            user_id="u1",  # author == promoter → blocked under four-eyes
            action="promote",
            require_distinct_promoter=True,
        )
    assert repo.atomic_calls == []  # nothing repointed


def test_require_distinct_promoter_allows_distinct_principal():
    repo = _FakeRepo(version_author="author-1")
    res = repoint_production(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        namespace="person-core",
        n=2,
        user_id="reviewer-2",  # distinct → allowed
        action="promote",
        require_distinct_promoter=True,
    )
    assert res["to_version"] == 2
    assert len(repo.atomic_calls) == 1
