"""Merge versus purge.

A merge refuses a survivor that is purging (or in Trash) and a loser that is not active.
Purging a survivor marks each absorbed loser's redirect dead before its ``MERGED#`` rows go,
so a read that follows the loser stops at the loser instead of at a missing entity.
"""

from __future__ import annotations

import pytest

from shared_utilities import entity_keys as ek
from tests._support.activity import make_test_ctx
from tests._support.entity_tables import partition
from tests.entities.workers.conftest import T, claim_for_purge, make_entity


def _merge(repo, loser: str, survivor: str):
    return repo.merge_into(
        T,
        loser,
        survivor,
        {"lifecycle_state": "merged", "merged_into": survivor},
        ctx=make_test_ctx(),
    )


@pytest.fixture()
def purge(moto_repo, monkeypatch):
    from infra.identity_repository import IdentityRepository
    from workers.erasure import handler

    monkeypatch.setattr(handler, "publish_event", lambda _event: None)
    monkeypatch.setattr(handler, "_entities", moto_repo)
    monkeypatch.setattr(handler, "_identity", IdentityRepository())
    for name in dir(handler.clients):
        if name.startswith(("delete_", "redact_")) and callable(getattr(handler.clients, name)):
            monkeypatch.setattr(handler.clients, name, lambda *a, **k: 0)
    monkeypatch.setattr(handler.clients, "projections_pending", lambda *_a: [])
    return handler


class TestMergeGuard:
    def test_a_purging_survivor_refuses_the_merge(self, moto_repo):
        from domain.write_errors import ENTITY_PURGING, EntityWriteError

        make_entity(moto_repo, "loser")
        make_entity(moto_repo, "survivor")
        claim_for_purge(moto_repo, "survivor", from_trash=False)

        with pytest.raises(EntityWriteError) as info:
            _merge(moto_repo, "loser", "survivor")
        assert (info.value.code, info.value.entity_id) == (ENTITY_PURGING, "survivor")
        assert moto_repo.get(T, "loser", with_metadata=False).get("lifecycle_state") != "merged"
        assert moto_repo.merged_losers(T, "survivor") == []

    def test_a_trashed_survivor_refuses_the_merge(self, moto_repo):
        from domain.write_errors import ENTITY_TRASHED, EntityWriteError

        make_entity(moto_repo, "loser")
        make_entity(moto_repo, "survivor")
        moto_repo.soft_delete(T, "survivor", ctx=make_test_ctx(), retention_days=1)

        with pytest.raises(EntityWriteError) as info:
            _merge(moto_repo, "loser", "survivor")
        assert info.value.code == ENTITY_TRASHED

    def test_a_purging_loser_is_refused(self, moto_repo):
        from domain.write_errors import ENTITY_PURGING, EntityWriteError

        make_entity(moto_repo, "loser")
        make_entity(moto_repo, "survivor")
        claim_for_purge(moto_repo, "loser", from_trash=False)

        with pytest.raises(EntityWriteError) as info:
            _merge(moto_repo, "loser", "survivor")
        assert (info.value.code, info.value.entity_id) == (ENTITY_PURGING, "loser")

    def test_an_active_pair_still_merges(self, moto_repo):
        make_entity(moto_repo, "loser")
        make_entity(moto_repo, "survivor")
        assert _merge(moto_repo, "loser", "survivor")["merged_into"] == "survivor"
        assert moto_repo.merged_losers(T, "survivor") == ["loser"]


class TestPurgingASurvivor:
    def _merged_pair(self, repo, losers=("l1",)):
        make_entity(repo, "survivor")
        for loser in losers:
            make_entity(repo, loser)
            _merge(repo, loser, "survivor")

    def test_the_losers_redirect_is_dead_after_the_survivor_is_purged(self, moto_repo, purge):
        self._merged_pair(moto_repo, ("l1", "l2"))
        claim_for_purge(moto_repo, "survivor", from_trash=False)

        record = purge.purge_identity(T, "survivor")

        assert record["status"] == "completed"
        assert record["step_counts"]["merge_redirects_retired"] == 2
        assert moto_repo.get(T, "survivor", with_metadata=False) is None
        for loser in ("l1", "l2"):
            core = moto_repo.get(T, loser, with_metadata=False)
            assert core["lifecycle_state"] == "merged"
            assert "merged_into" not in core
            assert core["redirect_purged_at"]
            # A read stops at the loser; it never walks to the missing survivor.
            assert moto_repo.resolve_survivor(T, loser) == loser

    def test_the_survivors_merged_rows_go_with_its_partition(self, moto_repo, purge):
        self._merged_pair(moto_repo)
        claim_for_purge(moto_repo, "survivor", from_trash=False)
        purge.purge_identity(T, "survivor")
        assert partition(moto_repo.tables.data, ek.entity_pk(T, "survivor")) == []

    def test_a_survivor_with_no_losers_retires_nothing(self, moto_repo, purge):
        make_entity(moto_repo, "survivor")
        claim_for_purge(moto_repo, "survivor", from_trash=False)
        record = purge.purge_identity(T, "survivor")
        assert record["step_counts"]["merge_redirects_retired"] == 0

    def test_retiring_a_redirect_twice_is_a_no_op(self, moto_repo):
        self._merged_pair(moto_repo)
        assert moto_repo.retire_merge_redirect(T, "l1", "survivor", ctx=make_test_ctx()) is True
        version = moto_repo.get(T, "l1", with_metadata=False)["core_version"]
        assert moto_repo.retire_merge_redirect(T, "l1", "survivor", ctx=make_test_ctx()) is False
        assert moto_repo.get(T, "l1", with_metadata=False)["core_version"] == version

    def test_a_redirect_to_another_survivor_is_left_alone(self, moto_repo):
        self._merged_pair(moto_repo)
        assert (
            moto_repo.retire_merge_redirect(T, "l1", "someone-else", ctx=make_test_ctx()) is False
        )
        assert moto_repo.get(T, "l1", with_metadata=False)["merged_into"] == "survivor"

    def test_purging_a_loser_still_removes_its_redirect_row(self, moto_repo, purge):
        self._merged_pair(moto_repo)
        claim_for_purge(moto_repo, "l1", from_trash=False)
        purge.purge_identity(T, "l1")
        assert moto_repo.merged_losers(T, "survivor") == []


class TestResolveSurvivorSharedRule:
    """``EntityRepository.resolve_survivor`` uses the shared redirect rule (cap 8, cycle-safe)."""

    @staticmethod
    def _point(repo, entity_id: str, target: str) -> None:
        repo.tables.data.update_item(
            Key={"PK": ek.entity_pk(T, entity_id), "SK": ek.CORE},
            UpdateExpression="SET lifecycle_state = :m, merged_into = :t",
            ExpressionAttributeValues={":m": "merged", ":t": target},
        )

    def test_a_cycle_ends_without_looping(self, moto_repo):
        for name in ("a", "b"):
            make_entity(moto_repo, name)
        self._point(moto_repo, "a", "b")
        self._point(moto_repo, "b", "a")
        assert moto_repo.resolve_survivor(T, "a") == "b"

    def test_a_chain_over_the_cap_stops_at_the_cap(self, moto_repo):
        from shared_utilities.entity_redirects import MAX_REDIRECT_DEPTH

        names = [f"n{i}" for i in range(MAX_REDIRECT_DEPTH + 3)]
        for name in names:
            make_entity(moto_repo, name)
        for here, there in zip(names, names[1:], strict=False):
            self._point(moto_repo, here, there)
        assert moto_repo.resolve_survivor(T, "n0") == f"n{MAX_REDIRECT_DEPTH}"

    def test_the_per_request_cache_is_filled_and_reused(self, moto_repo):
        for name in ("a", "b"):
            make_entity(moto_repo, name)
        self._point(moto_repo, "a", "b")
        cache: dict[str, str] = {}
        assert moto_repo.resolve_survivor(T, "a", cache) == "b"
        assert cache["a"] == "b"
