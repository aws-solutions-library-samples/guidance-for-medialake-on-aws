"""Delete, recover and move: cycle, depth, deleted ancestors and concurrent moves."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from domain.errors import (
    CollectionNotFoundError,
    CollectionStateError,
    HierarchyCycleError,
    MaxDepthExceededError,
    VersionConflictError,
)
from domain.models import MAX_PATH_DEPTH, GrantLevel

from shared_utilities.exceptions import ForbiddenError

from .service_support import (
    NOW,
    OTHER,
    OWNER,
    build_service,
    caller,
    chain_of,
    grant_to,
    make,
)


class TestDeleteAndRecover:
    def test_delete_marks_only_the_root_and_schedules_the_purge(self, service, repo, scheduler):
        a = make(service)
        b = make(service, "B", a.collection_id)
        deleted = service.delete(OWNER, a.collection_id)
        assert deleted.collection.status.value == "deleted"
        assert deleted.collection.deleted_by == "u-owner"
        assert repo.get(b.collection_id).status.value == "active"
        assert scheduler.scheduled == [(a.collection_id, NOW + timedelta(days=30))]
        # Effectively deleted for a reader, still visible to the one who may recover it.
        with pytest.raises(CollectionNotFoundError):
            service.get(caller("u-x"), b.collection_id)
        assert service.get(OWNER, b.collection_id).access.deleted

    def test_delete_needs_the_owner_not_a_granted_admin(self, service, repo):
        a = make(service)
        grant_to(repo, a.collection_id, "u-other", GrantLevel.ADMIN)
        with pytest.raises(ForbiddenError):
            service.delete(OTHER, a.collection_id)

    def test_a_tenant_admin_deletes(self, service):
        a = make(service)
        assert service.delete(caller("u-admin", admin=True), a.collection_id)

    def test_delete_twice(self, service):
        a = make(service)
        service.delete(OWNER, a.collection_id)
        with pytest.raises(CollectionStateError) as err:
            service.delete(OWNER, a.collection_id)
        assert err.value.error_code == "COLLECTION_ALREADY_DELETED"

    def test_a_collection_under_a_deleted_one_reads_and_refuses_as_deleted(self, service):
        """Live, the child read `status: active` while its DELETE said already deleted."""
        from api.presenters import collection_view

        a = make(service)
        b = make(service, "B", a.collection_id)
        service.delete(OWNER, a.collection_id)
        child = service.get(OWNER, b.collection_id)
        view = collection_view(child)
        assert view["status"] == "deleted"
        assert "deleted_at" not in view  # its own row is not the deleted root
        with pytest.raises(CollectionStateError) as err:
            service.delete(OWNER, b.collection_id)
        assert err.value.error_code == "COLLECTION_ALREADY_DELETED"
        assert "above" in str(err.value)

    def test_recover_clears_the_flag_and_cancels_the_schedule(self, service, scheduler):
        a = make(service)
        service.delete(OWNER, a.collection_id)
        recovered = service.recover(OWNER, a.collection_id).collection
        assert recovered.status.value == "active" and recovered.deleted_at is None
        assert scheduler.cancelled == [a.collection_id]

    def test_recover_an_active_collection(self, service):
        a = make(service)
        with pytest.raises(CollectionStateError) as err:
            service.recover(OWNER, a.collection_id)
        assert err.value.error_code == "COLLECTION_NOT_DELETED"

    def test_recover_under_a_deleted_ancestor_is_refused(self, service):
        a = make(service)
        b = make(service, "B", a.collection_id)
        service.delete(OWNER, b.collection_id)
        service.delete(OWNER, a.collection_id)
        with pytest.raises(CollectionStateError) as err:
            service.recover(OWNER, b.collection_id)
        assert err.value.error_code == "PARENT_DELETED"
        service.recover(OWNER, a.collection_id)
        assert service.recover(OWNER, b.collection_id).collection.status.value == "active"

    def test_a_failed_schedule_leaves_the_collection_active(self, service, repo, scheduler):
        a = make(service)

        def boom(*_):
            raise RuntimeError("scheduler down")

        scheduler.schedule = boom
        with pytest.raises(RuntimeError):
            service.delete(OWNER, a.collection_id)
        assert repo.get(a.collection_id).status.value == "active"

    def test_a_cancel_failure_does_not_undo_the_recovery(self, service, scheduler):
        a = make(service)
        service.delete(OWNER, a.collection_id)

        def boom(*_):
            raise RuntimeError("scheduler down")

        scheduler.cancel = boom
        assert service.recover(OWNER, a.collection_id).collection.status.value == "active"

    def test_a_stranger_cannot_recover(self, service):
        a = make(service)
        service.delete(OWNER, a.collection_id)
        with pytest.raises(CollectionNotFoundError):
            service.recover(OTHER, a.collection_id)


class TestMove:
    def tree(self, service):
        root = make(service, "root")
        a = make(service, "A", root.collection_id)
        b = make(service, "B", root.collection_id)
        a1 = make(service, "A1", a.collection_id)
        return root, a, b, a1

    def test_move_changes_parent_path_and_versions(self, service, repo):
        root, a, b, a1 = self.tree(service)
        moved = service.move(OWNER, a.collection_id, parent_id=b.collection_id, expected_version=1)
        c = moved.collection
        assert c.parent_id == b.collection_id
        assert c.path == [root.collection_id, b.collection_id]
        assert (c.version, c.path_version) == (2, 1)
        # No synchronous descendant rewrite.
        assert repo.get(a1.collection_id).path == [root.collection_id, a.collection_id]

    def test_move_to_root(self, service):
        root, a, *_ = self.tree(service)
        moved = service.move(OWNER, a.collection_id, parent_id=None, expected_version=1).collection
        assert moved.parent_id is None and moved.path == []

    def test_same_parent_is_a_no_op(self, service, repo):
        root, a, *_ = self.tree(service)
        service.move(OWNER, a.collection_id, parent_id=root.collection_id, expected_version=1)
        assert repo.get(a.collection_id).version == 1

    def test_stale_version(self, service):
        root, a, b, _ = self.tree(service)
        with pytest.raises(VersionConflictError):
            service.move(OWNER, a.collection_id, parent_id=b.collection_id, expected_version=7)

    def test_cycle_into_a_descendant_or_itself(self, service):
        root, a, b, a1 = self.tree(service)
        with pytest.raises(HierarchyCycleError):
            service.move(OWNER, root.collection_id, parent_id=a1.collection_id, expected_version=1)
        with pytest.raises(HierarchyCycleError):
            service.move(OWNER, a.collection_id, parent_id=a.collection_id, expected_version=1)

    def test_the_cycle_check_walks_parent_id_not_a_stale_path(self, service, repo):
        root, a, b, a1 = self.tree(service)
        repo.rewrite_path(
            a1.collection_id,
            expected=repo.get(a1.collection_id),
            path=["elsewhere"],
            path_version=5,
            updated_by="x",
        )
        with pytest.raises(HierarchyCycleError):
            service.move(OWNER, a.collection_id, parent_id=a1.collection_id, expected_version=1)

    def test_depth_of_the_destination(self, service, repo):
        root, a, *_ = self.tree(service)
        # The last of 99 levels has a path of 99 ids; a move under it would make 100.
        last = chain_of(repo, MAX_PATH_DEPTH - 1)
        with pytest.raises(MaxDepthExceededError):
            service.move(OWNER, a.collection_id, parent_id=last, expected_version=1)

    def test_depth_of_the_moved_subtree(self, service, depth):
        root, a, b, a1 = self.tree(service)
        # A has a path of 1 id and the index says its deepest descendant has 99. Under B the
        # new path of A has 2 ids, so that descendant would have 99 - 1 + 2 = 100.
        depth.value = 99
        with pytest.raises(MaxDepthExceededError):
            service.move(OWNER, a.collection_id, parent_id=b.collection_id, expected_version=1)
        depth.value = 98
        service.move(OWNER, a.collection_id, parent_id=b.collection_id, expected_version=1)

    def test_permissions(self, service, repo):
        root, a, b, _ = self.tree(service)
        grant_to(repo, a.collection_id, "u-other", GrantLevel.EDITOR)
        with pytest.raises(CollectionNotFoundError):
            service.move(OTHER, a.collection_id, parent_id="nope", expected_version=2)
        grant_to(repo, b.collection_id, "u-other", GrantLevel.VIEWER)
        with pytest.raises(ForbiddenError):
            service.move(OTHER, a.collection_id, parent_id=b.collection_id, expected_version=2)
        grant_to(repo, b.collection_id, "u-other", GrantLevel.CONTRIBUTOR)
        assert service.move(OTHER, a.collection_id, parent_id=b.collection_id, expected_version=2)

    def test_needs_edit_on_the_moved_collection(self, service, repo):
        root, a, b, _ = self.tree(service)
        grant_to(repo, a.collection_id, "u-other", GrantLevel.CONTRIBUTOR)
        grant_to(repo, b.collection_id, "u-other", GrantLevel.ADMIN)
        with pytest.raises(ForbiddenError):
            service.move(OTHER, a.collection_id, parent_id=b.collection_id, expected_version=3)

    def test_destination_deleted(self, service):
        root, a, b, _ = self.tree(service)
        service.delete(OWNER, b.collection_id)
        with pytest.raises(CollectionStateError) as err:
            service.move(OWNER, a.collection_id, parent_id=b.collection_id, expected_version=1)
        assert err.value.error_code == "PARENT_DELETED"

    def test_destination_under_a_deleted_ancestor(self, service):
        root, a, *_ = self.tree(service)
        other_root = make(service, "other")
        under = make(service, "under", other_root.collection_id)
        service.delete(OWNER, other_root.collection_id)
        with pytest.raises(CollectionStateError) as err:
            service.move(OWNER, a.collection_id, parent_id=under.collection_id, expected_version=1)
        assert err.value.error_code == "PARENT_DELETED"

    def test_a_deleted_collection_is_not_moved(self, service):
        root, a, b, _ = self.tree(service)
        service.delete(OWNER, a.collection_id)
        with pytest.raises(CollectionStateError):
            service.move(OWNER, a.collection_id, parent_id=b.collection_id, expected_version=2)


class _Interleave:
    """Runs ``action`` once, just before the first move reaches the table."""

    def __init__(self, repo, action):
        self._repo = repo
        self._action = action
        self._done = False

    def __getattr__(self, name):
        return getattr(self._repo, name)

    def move(self, *args, **kwargs):
        if not self._done:
            self._done = True
            self._action()
        return self._repo.move(*args, **kwargs)


class TestConcurrentMoves:
    def racing(self, repo, searcher, depth, scheduler, action):
        return build_service(_Interleave(repo, action), searcher, depth, scheduler)

    def test_a_move_racing_its_mirror_image_meets_a_cycle(self, repo, searcher, depth, scheduler):
        """A under B commits between the other move's read and write: B under A must refuse."""
        plain = build_service(repo, searcher, depth, scheduler)
        a = plain.create(OWNER, name="A").collection
        b = plain.create(OWNER, name="B").collection
        racing = self.racing(
            repo,
            searcher,
            depth,
            scheduler,
            lambda: plain.move(
                OWNER, a.collection_id, parent_id=b.collection_id, expected_version=1
            ),
        )
        with pytest.raises(HierarchyCycleError):
            racing.move(OWNER, b.collection_id, parent_id=a.collection_id, expected_version=1)
        assert repo.get(a.collection_id).parent_id == b.collection_id
        assert repo.get(b.collection_id).parent_id is None

    def test_a_move_racing_a_move_of_its_destinations_ancestor(
        self, repo, searcher, depth, scheduler
    ):
        """C under D (D under X) while X moves under C: the guard on X and D refuses one."""
        plain = build_service(repo, searcher, depth, scheduler)
        x = plain.create(OWNER, name="X").collection
        d = plain.create(OWNER, name="D", parent_id=x.collection_id).collection
        c = plain.create(OWNER, name="C").collection
        racing = self.racing(
            repo,
            searcher,
            depth,
            scheduler,
            lambda: plain.move(
                OWNER, x.collection_id, parent_id=c.collection_id, expected_version=1
            ),
        )
        with pytest.raises(HierarchyCycleError):
            racing.move(OWNER, c.collection_id, parent_id=d.collection_id, expected_version=1)

    def test_an_unrelated_change_of_the_destination_is_retried(
        self, repo, searcher, depth, scheduler
    ):
        plain = build_service(repo, searcher, depth, scheduler)
        a = plain.create(OWNER, name="A").collection
        b = plain.create(OWNER, name="B").collection
        racing = self.racing(
            repo,
            searcher,
            depth,
            scheduler,
            lambda: plain.update(OWNER, b.collection_id, expected_version=1, name="B2"),
        )
        moved = racing.move(OWNER, a.collection_id, parent_id=b.collection_id, expected_version=1)
        assert moved.collection.parent_id == b.collection_id

    def test_the_moved_row_changing_is_a_version_conflict(self, repo, searcher, depth, scheduler):
        plain = build_service(repo, searcher, depth, scheduler)
        a = plain.create(OWNER, name="A").collection
        b = plain.create(OWNER, name="B").collection
        racing = self.racing(
            repo,
            searcher,
            depth,
            scheduler,
            lambda: plain.update(OWNER, a.collection_id, expected_version=1, name="A2"),
        )
        with pytest.raises(VersionConflictError):
            racing.move(OWNER, a.collection_id, parent_id=b.collection_id, expected_version=1)

    def test_two_threads_moving_into_each_other_never_form_a_cycle(
        self, repo, searcher, depth, scheduler
    ):
        svc = build_service(repo, searcher, depth, scheduler)
        for _ in range(8):
            a = svc.create(OWNER, name="A").collection
            b = svc.create(OWNER, name="B").collection
            barrier = threading.Barrier(2)
            outcomes: list[object] = []

            def run(mover, target, svc=svc, barrier=barrier, outcomes=outcomes):
                barrier.wait()
                try:
                    outcomes.append(
                        svc.move(
                            OWNER,
                            mover.collection_id,
                            parent_id=target.collection_id,
                            expected_version=1,
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    outcomes.append(exc)

            threads = [
                threading.Thread(target=run, args=(a, b)),
                threading.Thread(target=run, args=(b, a)),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            pa = repo.get(a.collection_id).parent_id
            pb = repo.get(b.collection_id).parent_id
            assert not (pa == b.collection_id and pb == a.collection_id), outcomes
            failures = [o for o in outcomes if isinstance(o, Exception)]
            assert len(failures) == 1
            assert isinstance(failures[0], HierarchyCycleError | VersionConflictError)
