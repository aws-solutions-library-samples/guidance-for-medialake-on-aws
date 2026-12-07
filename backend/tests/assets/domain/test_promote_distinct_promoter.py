"""Self-promote allowed by default; requireDistinctPromoter blocks it.

Also pins the atomic alias+mirror repoint via the ``repoint_alias_and_mirror``
primitive (single transaction, dual-home invariant).
"""

from __future__ import annotations

import pytest
from domain.metadata_service import DistinctPromoterRequired, repoint_production


class _FakeRepo:
    def __init__(self, *, version_author):
        self._core = {"asset_id": "a1", "metadata": {}}
        self._version = {"version": 2, "value": {"title": "cand"}, "created_by": version_author}
        self._alias = {"namespace": "dc", "candidate": 2, "production": 1, "latest": 2}
        self.atomic_calls = []
        self.alias_calls = []
        self.core_calls = []

    def find_meta_core(self, tenant_id, asset_id):  # noqa: ARG002
        return self._core

    def get_meta_version(self, tenant_id, asset_id, namespace, n):  # noqa: ARG002
        return self._version if int(n) == 2 else None

    def get_meta_alias(self, tenant_id, asset_id, namespace):  # noqa: ARG002
        return self._alias

    def repoint_alias_and_mirror(
        self, tenant_id, asset_id, namespace, *, alias_updates, core_updates, **conditions
    ):  # noqa: ARG002
        self.atomic_calls.append((alias_updates, core_updates))
        self.conditions = conditions


def test_self_promote_allowed_by_default():
    """Default (requireDistinctPromoter off): the author may promote their own candidate."""
    repo = _FakeRepo(version_author="u1")
    res = repoint_production(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="dc",
        n=2,
        user_id="u1",  # same as version author
        action="promote",
        require_distinct_promoter=False,
    )
    assert res["to_version"] == 2
    # Atomic single-transaction repoint.
    assert len(repo.atomic_calls) == 1
    alias_updates, core_updates = repo.atomic_calls[0]
    assert alias_updates["production"] == 2
    assert alias_updates["candidate"] is None  # consumed
    assert "metadata" not in core_updates
    assert repo.conditions["mirror_value"] == {"title": "cand"}


def test_require_distinct_promoter_blocks_self_promote():
    repo = _FakeRepo(version_author="u1")
    with pytest.raises(DistinctPromoterRequired):
        repoint_production(
            repo,
            tenant_id="t1",
            asset_id="a1",
            namespace="dc",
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
        tenant_id="t1",
        asset_id="a1",
        namespace="dc",
        n=2,
        user_id="reviewer-2",  # distinct → allowed
        action="promote",
        require_distinct_promoter=True,
    )
    assert res["to_version"] == 2
    assert len(repo.atomic_calls) == 1
