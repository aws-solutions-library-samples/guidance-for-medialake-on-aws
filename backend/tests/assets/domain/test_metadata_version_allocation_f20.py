"""Version allocation survives a race and self-heals an orphan.

``next_n = alias.latest + 1`` is computed before the write-once append. Two
concurrent writers compute the same ``n``; the loser used to surface the
``ConditionalCheckFailedException`` straight to the client — as a 404. Worse,
a crash between ``put_meta_version`` and ``update_meta_alias`` left an orphan
``VERSION#{N+1}`` with ``alias.latest == N``, so EVERY later write recomputed
``N+1``, collided, and failed — forever.

The append now re-reads the alias and re-allocates on collision (bounded), and
the routes answer 409 for a write conflict.
"""

from __future__ import annotations

import pytest
from domain import metadata_service
from domain.metadata_service import apply_metadata_patch

from tests.assets.domain.metadata_fakes import AcceptingValidator, BindingResolver

from .test_metadata_service import _FakeRepo


class _RacingRepo(_FakeRepo):
    """Simulates another writer landing ``VERSION#n`` + repointing the alias between
    our alias read and our append — exactly once, on the first append attempt."""

    def __init__(self, core):
        super().__init__(core)
        self._raced = False

    def put_meta_version(self, tenant_id, asset_id, namespace, version, *, if_exists_ok=False):
        if not self._raced and namespace in self.aliases:
            self._raced = True
            n = int(version["version"])
            self.versions.setdefault(namespace, {})[n] = {"value": {"other": True}, "version": n}
            self.aliases[namespace].update({"latest": n, "production": n})
        return super().put_meta_version(
            tenant_id, asset_id, namespace, version, if_exists_ok=if_exists_ok
        )


def _seed(repo, ns="core"):
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={ns: {"a": 1}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )


def test_concurrent_writer_landing_first_does_not_fail_the_second():
    repo = _RacingRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    _seed(repo)  # v1

    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"core": {"b": 2}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    assert result.ok
    # The racer took v2; we re-read the alias and landed v3. Nothing was lost.
    assert result.created_versions == {"core": 3}
    assert repo.versions["core"][2]["value"] == {"other": True}
    assert repo.versions["core"][3]["value"] == {"b": 2}
    assert repo.aliases["core"]["latest"] == 3


def test_orphan_version_from_a_crash_no_longer_wedges_the_namespace():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    _seed(repo)  # v1, alias.latest == 1
    # Crash window: VERSION#2 appended, alias never repointed.
    repo.versions["core"][2] = {"value": {"orphan": True}, "version": 2}
    assert repo.aliases["core"]["latest"] == 1

    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"core": {"b": 2}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    assert result.ok
    assert result.created_versions == {"core": 3}
    assert repo.aliases["core"]["latest"] == 3
    # A second write now proceeds normally — the namespace is healed, not wedged.
    again = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"core": {"c": 3}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    assert again.created_versions == {"core": 4}


def test_allocation_gives_up_after_the_retry_budget(monkeypatch):
    class _AlwaysCollides(_FakeRepo):
        def put_meta_version(self, *a, **k):
            raise ValueError("Conflict: metadata version core#99 already exists")

    repo = _AlwaysCollides({"asset_id": "a1", "schemas": [], "metadata": {}})
    monkeypatch.setattr(metadata_service, "_VERSION_ALLOC_ATTEMPTS", 3)

    with pytest.raises(ValueError, match="^Conflict:"):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"core": {"a": 1}},
            user_id="u1",
            write_mode_resolver=BindingResolver(),
            validator=AcceptingValidator(),
        )


def test_non_conflict_value_errors_are_not_retried():
    calls = []

    class _Broken(_FakeRepo):
        def put_meta_version(self, *a, **k):
            calls.append(1)
            raise ValueError("schema mismatch")

    repo = _Broken({"asset_id": "a1", "schemas": [], "metadata": {}})
    with pytest.raises(ValueError, match="schema mismatch"):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"core": {"a": 1}},
            user_id="u1",
            write_mode_resolver=BindingResolver(),
            validator=AcceptingValidator(),
        )
    assert calls == [1]
