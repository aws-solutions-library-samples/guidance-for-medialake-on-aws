"""Access while a move's path rewrite is still running.

A moved collection is correct at once. Its descendants keep the old ``path`` until the rewrite
reaches them, and until then access is evaluated against that old path: a reader of the old
ancestors still finds them, and the new parent grants nothing yet.
"""

from __future__ import annotations

import pytest
from domain.errors import CollectionNotFoundError
from domain.item_access import Caller as ItemCaller
from domain.item_access import ItemAccess
from domain.models import GrantLevel
from infra.collection_reader import RepositoryCollectionReader

from shared_utilities.collection_access import Level

from .service_support import OWNER, caller, grant_to, make
from .support import TENANT

OLD_READER = caller("u-old")
NEW_READER = caller("u-new")


@pytest.fixture
def tree(service, repo):
    """``old`` > ``moved`` > ``kid`` > ``grandkid``; then ``moved`` goes under ``dest``."""
    old = make(service, "Old")
    dest = make(service, "Dest")
    moved = make(service, "Moved", old.collection_id)
    kid = make(service, "Kid", moved.collection_id)
    grandkid = make(service, "Grandkid", kid.collection_id)
    grant_to(repo, old.collection_id, "u-old", GrantLevel.VIEWER)
    grant_to(repo, dest.collection_id, "u-new", GrantLevel.VIEWER)
    service.move(
        OWNER,
        moved.collection_id,
        parent_id=dest.collection_id,
        expected_version=repo.get(moved.collection_id).version,
    )
    return old, dest, moved, kid, grandkid


def _rewrite(repo, collection_id, path):
    current = repo.get(collection_id)
    assert repo.rewrite_path(
        collection_id,
        expected=current,
        path=path,
        path_version=current.path_version + 1,
        updated_by="rewrite",
    )


class TestServiceWindow:
    def test_the_descendants_still_hold_the_old_path(self, tree, repo):
        old, _, moved, kid, grandkid = tree
        assert repo.get(kid.collection_id).path == [old.collection_id, moved.collection_id]
        assert repo.get(moved.collection_id).parent_id != old.collection_id

    def test_an_old_reader_still_finds_the_descendants(self, tree, service):
        _, _, moved, kid, grandkid = tree
        assert service.get(OLD_READER, kid.collection_id).access.level == Level.VIEWER
        assert service.get(OLD_READER, grandkid.collection_id).access.level == Level.VIEWER

    def test_the_new_parent_grants_nothing_to_descendants_yet(self, tree, service):
        _, _, moved, kid, grandkid = tree
        assert service.get(NEW_READER, moved.collection_id).access.level == Level.VIEWER
        for child in (kid, grandkid):
            with pytest.raises(CollectionNotFoundError):
                service.get(NEW_READER, child.collection_id)

    def test_listing_by_id_keeps_them_readable(self, tree, service):
        _, _, _, kid, grandkid = tree
        ids = [kid.collection_id, grandkid.collection_id]
        assert set(service.resolve_many(OLD_READER, ids)) == set(ids)
        assert service.resolve_many(NEW_READER, ids) == {}

    def test_the_owner_is_unaffected(self, tree, service):
        _, _, _, kid, grandkid = tree
        assert service.get(OWNER, grandkid.collection_id).access.level == Level.OWNER

    def test_the_rewrite_moves_the_decision_to_the_new_parent(self, tree, service, repo):
        old, dest, moved, kid, grandkid = tree
        new_path = [dest.collection_id, moved.collection_id]
        _rewrite(repo, kid.collection_id, new_path)
        _rewrite(repo, grandkid.collection_id, [*new_path, kid.collection_id])
        assert service.get(NEW_READER, grandkid.collection_id).access.level == Level.VIEWER
        with pytest.raises(CollectionNotFoundError):
            service.get(OLD_READER, grandkid.collection_id)

    def test_a_missing_old_ancestor_still_fails_closed(self, tree, service, repo):
        old, _, _, kid, _ = tree
        key = {"PK": f"TENANT#{TENANT}#COLLECTION#{old.collection_id}", "SK": "META#CORE"}
        repo._table.delete_item(Key=key)  # noqa: SLF001
        with pytest.raises(CollectionNotFoundError):
            service.get(OLD_READER, kid.collection_id)

    def test_a_path_that_does_not_end_at_the_parent_fails_closed(self, tree, service, repo):
        _, dest, _, kid, _ = tree
        _rewrite(repo, kid.collection_id, [dest.collection_id])
        with pytest.raises(CollectionNotFoundError):
            service.get(OLD_READER, kid.collection_id)


class TestItemAccessWindow:
    @pytest.fixture
    def access(self, repo):
        return ItemAccess(RepositoryCollectionReader(repo, tenant_wide_allowed=lambda: False))

    @staticmethod
    def _who(user):
        return ItemCaller(user, TENANT)

    def test_old_reader_reads_items_of_a_stale_descendant(self, tree, access):
        _, _, _, kid, grandkid = tree
        for child in (kid, grandkid):
            assert access.require_read(self._who("u-old"), child.collection_id)

    def test_new_parent_reader_is_refused_until_the_rewrite(self, tree, access):
        _, _, _, kid, _ = tree
        with pytest.raises(CollectionNotFoundError):
            access.require_read(self._who("u-new"), kid.collection_id)
