"""Tests for art_merge — what happens to presentation art on merge and delete.

Two rules are under test, and both are the kind that fail silently if wrong:

* **Newest wins**, with a tie going to the survivor.
* **Adoption copies the object into the survivor's prefix.** Pointing the survivor
  at the loser's key works until someone erases the loser, whose prefix delete
  would then take the survivor's poster too.

"""

import os
from unittest.mock import MagicMock, patch

import pytest

from tests._support.activity import make_test_ctx

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")

from infra import art_merge  # noqa: E402

BUCKET = "ml2-dev-display-1234567-us-east-1"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DISPLAY_BUCKET", BUCKET)
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


def _row(
    entity_id: str,
    *,
    created_at: str,
    slot: str = "poster",
    origin: str = "human",
    key: str | None = None,
) -> dict:
    return {
        "entity_id": entity_id,
        "slot": slot,
        "object_key": key or f"tenant/t1/entity/{entity_id}/{slot}/hash-{entity_id}.png",
        "media_path": f"/media/display/tenant/t1/entity/{entity_id}/{slot}/hash-{entity_id}.png",
        "content_type": "image/png",
        "content_hash": f"hash-{entity_id}" + "0" * 40,
        "size_bytes": 1024,
        "width": 800,
        "height": 1200,
        "origin": origin,
        "created_at": created_at,
        "created_by": "user-1",
    }


def _entities_repo(entity_type: str = "person") -> MagicMock:
    repo = MagicMock()
    repo.get.return_value = {"entity_id": "winner", "entity_type_id": entity_type}
    repo.list_entity_types.return_value = [
        {
            "entity_type_id": "person",
            "source_schema_id": "sch-system-entity-person",
            "thumbnail_field": "keyArt",
        }
    ]
    return repo


def _copied(key: str = "tenant/t1/entity/winner/poster/hash-loser.png") -> MagicMock:
    copied = MagicMock()
    copied.key = key
    copied.media_path = f"/media/display/{key}"
    return copied


class _Seams:
    def __init__(self, stack):
        self.copy = stack.enter_context(patch("infra.art_merge.copy_art_to_owner"))
        self.mark = stack.enter_context(patch("infra.art_merge.mark_superseded"))
        self.patch_metadata = stack.enter_context(patch("infra.art_merge.apply_metadata_patch"))
        stack.enter_context(patch("infra.art_merge.CompiledSchemaValidator"))
        stack.enter_context(patch("infra.art_merge.NamespaceConfigWriteModeResolver"))
        self.copy.return_value = _copied()
        self.mark.return_value = True


@pytest.fixture
def seams():
    from contextlib import ExitStack

    with ExitStack() as stack:
        yield _Seams(stack)


def _merge(art_repo, entities=None, user_id="user-1"):
    return art_merge.merge_key_art(
        tenant_id="t1",
        loser_entity_id="loser",
        winner_entity_id="winner",
        user_id=user_id,
        ctx=make_test_ctx(user_id),
        entities=entities or _entities_repo(),
        art=art_repo,
    )


class TestNewestWins:
    def test_survivor_adopts_newer_art_from_the_loser(self, seams):
        art = MagicMock()
        art.list_for_entity.return_value = [_row("loser", created_at="2026-02-01T00:00:00+00:00")]
        art.get.return_value = _row("winner", created_at="2026-01-01T00:00:00+00:00")
        art.delete_all_for_entity.return_value = []

        result = _merge(art)

        assert result["adopted"] == ["poster"]
        assert seams.copy.called
        art.put.assert_called_once()
        assert art.put.call_args.args[1] == "winner"

    def test_survivor_keeps_its_own_newer_art(self, seams):
        art = MagicMock()
        art.list_for_entity.return_value = [_row("loser", created_at="2026-01-01T00:00:00+00:00")]
        art.get.return_value = _row("winner", created_at="2026-02-01T00:00:00+00:00")
        art.delete_all_for_entity.return_value = []

        result = _merge(art)

        assert result["adopted"] == []
        assert not seams.copy.called
        assert not art.put.called

    def test_a_tie_favours_the_survivor(self, seams):
        """The survivor is the identity that continues to exist, so it wins a tie.

        Without an explicit rule this would depend on string comparison direction
        and change behaviour on a refactor.
        """
        same = "2026-01-01T00:00:00+00:00"
        art = MagicMock()
        art.list_for_entity.return_value = [_row("loser", created_at=same)]
        art.get.return_value = _row("winner", created_at=same)
        art.delete_all_for_entity.return_value = []

        assert _merge(art)["adopted"] == []

    def test_survivor_with_no_art_adopts(self, seams):
        art = MagicMock()
        art.list_for_entity.return_value = [_row("loser", created_at="2026-01-01T00:00:00+00:00")]
        art.get.return_value = None
        art.delete_all_for_entity.return_value = []

        assert _merge(art)["adopted"] == ["poster"]

    def test_each_slot_is_decided_independently(self, seams):
        art = MagicMock()
        art.list_for_entity.return_value = [
            _row("loser", created_at="2026-02-01T00:00:00+00:00", slot="poster"),
            _row("loser", created_at="2026-01-01T00:00:00+00:00", slot="banner"),
        ]

        def winner_for(_tenant, _entity, slot):
            if slot == "poster":
                return _row("winner", created_at="2026-01-01T00:00:00+00:00", slot="poster")
            return _row("winner", created_at="2026-03-01T00:00:00+00:00", slot="banner")

        art.get.side_effect = winner_for
        art.delete_all_for_entity.return_value = []

        assert _merge(art)["adopted"] == ["poster"]


class TestAdoptionMechanics:
    def test_the_object_is_copied_into_the_survivor_s_prefix(self, seams):
        """Not a reference into the loser's prefix.

        Erasing the loser deletes everything under tenant/{t}/entity/{loser}/, so a
        survivor pointing in there would lose its poster to an unrelated erasure.
        """
        art = MagicMock()
        art.list_for_entity.return_value = [_row("loser", created_at="2026-02-01T00:00:00+00:00")]
        art.get.return_value = None
        art.delete_all_for_entity.return_value = []

        _merge(art)

        kwargs = seams.copy.call_args.kwargs
        assert kwargs["owner_id"] == "winner"
        assert kwargs["source_key"].startswith("tenant/t1/entity/loser/")
        # No bytes are read: the destination key is derived from the row's hash.
        assert kwargs["content_hash"].startswith("hash-loser")

    def test_the_governed_metadata_write_moves_the_poster(self, seams):
        art = MagicMock()
        art.list_for_entity.return_value = [_row("loser", created_at="2026-02-01T00:00:00+00:00")]
        art.get.return_value = None
        art.delete_all_for_entity.return_value = []

        _merge(art)

        kwargs = seams.patch_metadata.call_args.kwargs
        assert kwargs["entity_id"] == "winner"
        assert kwargs["patch"] == {"sch-system-entity-person": {"keyArt": _copied().media_path}}
        # The merge itself is the authority — a human confirmed it through a route
        # that checked their transition capability.
        assert kwargs["pipeline_authority"] is True

    def test_a_failed_copy_leaves_the_survivor_alone(self, seams):
        seams.copy.return_value = None
        art = MagicMock()
        art.list_for_entity.return_value = [_row("loser", created_at="2026-02-01T00:00:00+00:00")]
        art.get.return_value = None
        art.delete_all_for_entity.return_value = []

        assert _merge(art)["adopted"] == []
        assert not art.put.called
        assert not seams.patch_metadata.called

    def test_a_survivor_type_that_cannot_carry_art_is_left_alone(self, seams):
        entities = _entities_repo()
        entities.list_entity_types.return_value = [
            {"entity_type_id": "person", "source_schema_id": "sch-x", "thumbnail_field": None}
        ]
        art = MagicMock()
        art.list_for_entity.return_value = [_row("loser", created_at="2026-02-01T00:00:00+00:00")]
        art.get.return_value = None
        art.delete_all_for_entity.return_value = []

        assert _merge(art, entities=entities)["adopted"] == []
        assert not seams.copy.called

    def test_the_survivor_s_replaced_object_is_superseded(self, seams):
        art = MagicMock()
        art.list_for_entity.return_value = [_row("loser", created_at="2026-02-01T00:00:00+00:00")]
        art.get.return_value = _row(
            "winner",
            created_at="2026-01-01T00:00:00+00:00",
            key="tenant/t1/entity/winner/poster/old.png",
        )
        art.delete_all_for_entity.return_value = []

        _merge(art)

        tagged = [c.kwargs["key"] for c in seams.mark.call_args_list]
        assert "tenant/t1/entity/winner/poster/old.png" in tagged


class TestRelease:
    def test_the_loser_s_rows_go_and_its_objects_are_tagged_not_deleted(self, seams):
        """Tag, so a wrong merge stays recoverable for the retention window."""
        art = MagicMock()
        # The survivor's art is newer, so nothing is adopted — but the loser's own
        # art is still released.
        art.list_for_entity.return_value = [_row("loser", created_at="2026-01-01T00:00:00+00:00")]
        art.get.return_value = _row("winner", created_at="2026-02-01T00:00:00+00:00")
        art.delete_all_for_entity.return_value = [
            "tenant/t1/entity/loser/poster/a.png",
            "tenant/t1/entity/loser/banner/b.png",
        ]

        result = _merge(art)

        assert result["adopted"] == []
        assert result["released"] == 2
        art.delete_all_for_entity.assert_called_once_with("t1", "loser")

    def test_release_key_art_is_the_delete_path_entry_point(self, seams):
        art = MagicMock()
        art.delete_all_for_entity.return_value = ["tenant/t1/entity/e-1/poster/a.png"]

        assert art_merge.release_key_art(tenant_id="t1", entity_id="e-1", art=art) == 1
        assert seams.mark.call_args.kwargs["key"] == "tenant/t1/entity/e-1/poster/a.png"

    def test_nothing_is_attempted_without_a_configured_bucket(self, seams, monkeypatch):
        monkeypatch.delenv("DISPLAY_BUCKET", raising=False)
        art = MagicMock()

        assert art_merge.release_key_art(tenant_id="t1", entity_id="e-1", art=art) == 0
        assert not art.delete_all_for_entity.called


class TestFailureIsolation:
    def test_a_raising_slot_does_not_abort_the_merge(self, seams):
        """The merge already happened; art bookkeeping must not fail it.

        A poster that lags by one merge is repaired by the next merge or an
        erasure — a failed merge a human just confirmed is not repairable at all.
        """
        seams.copy.side_effect = RuntimeError("s3 is having a day")
        art = MagicMock()
        art.list_for_entity.return_value = [_row("loser", created_at="2026-02-01T00:00:00+00:00")]
        art.get.return_value = None
        art.delete_all_for_entity.return_value = ["tenant/t1/entity/loser/poster/a.png"]

        result = _merge(art)

        assert result["adopted"] == []
        # The release still runs — the loser's art is still released.
        assert result["released"] == 1

    def test_no_art_on_the_loser_is_a_cheap_no_op(self, seams):
        art = MagicMock()
        art.list_for_entity.return_value = []

        assert _merge(art) == {"adopted": [], "released": 0}
        assert not art.delete_all_for_entity.called
