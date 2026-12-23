"""Publish removes the display entries the new version does not carry.

Driven through the route against moto with the real ``RecordRepository``, so what is asserted is
what DynamoDB holds: the block's list and the outbox entries, written in the publish
transaction. Display settings never block a publish; they are pruned.
"""

from __future__ import annotations

import json
from unittest.mock import patch

from domain.records import Block, BlockFieldReference, BlockVersion, Capability, Field, Presentation
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus

from .test_publish_transaction import (
    _BLOCK,
    TENANT,
    _outbox_rows,
    _publish,
    context,
    repo,
)

__all__ = ["context", "repo"]

_FIELD_TITLE = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3302"
_FIELD_NOTES = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3303"
_FIELD_MOOD = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3304"


def _entries(*pairs: tuple[str, str]) -> list[dict]:
    return [{"name": name, "show": show} for name, show in pairs]


def _with_job(entries: list[dict]) -> list[dict]:
    """The entries as an event carries them: the model's dump, ``job`` included."""
    return [{**entry, "job": None} for entry in entries]


def _seed(repo, presentation: Presentation, *, drop_notes: bool = False) -> None:
    for field_id, name in (
        (_FIELD_TITLE, "Title"),
        (_FIELD_NOTES, "Notes"),
        (_FIELD_MOOD, "Mood"),
    ):
        repo.put_field(
            TENANT,
            Field(
                field_id=field_id,
                type="string",
                origin=Origin.TENANT,
                owner_tenant_id=TENANT,
                display_name=name,
                capability_floor=Capability(searchable=True, filterable=True),
            ),
        )
    repo.put_block(
        TENANT,
        Block(
            block_id=_BLOCK,
            namespace="acme.editorial",
            scope=Scope.ASSET,
            plane=Plane.ASSET,
            origin=Origin.TENANT,
            owner_tenant_id=TENANT,
            status=BlockStatus.ACTIVE,
            latest_major=0,
            presentation=presentation,
        ),
    )
    repo.put_draft(
        TENANT,
        BlockVersion(
            block_id=_BLOCK,
            major=0,
            status=VersionStatus.DRAFT,
            fields=[
                BlockFieldReference(field_id=_FIELD_TITLE, name="title"),
                *([] if drop_notes else [BlockFieldReference(field_id=_FIELD_NOTES, name="notes")]),
                BlockFieldReference(field_id=_FIELD_MOOD, name="mood"),
            ],
        ),
        expect_new=True,
    )


def _drop_notes_and_publish_again(repo) -> tuple[int, dict]:
    """Publish 1.0.0 with all fields, then a draft without ``notes`` (a major)."""
    status, body = _publish()
    assert status == 200, body
    draft = repo.get_block_version(TENANT, _BLOCK, 1)
    repo.put_draft(
        TENANT,
        BlockVersion(
            block_id=_BLOCK,
            major=2,
            status=VersionStatus.DRAFT,
            base_version="1.0.0",
            fields=[f for f in draft.fields if f.name != "notes"],
        ),
        expect_new=True,
    )
    return _publish()


def _outbox_details(detail_type: str) -> list[dict]:
    return [row for row in _outbox_rows() if row["detail_type"] == detail_type]


def _detail(row: dict) -> dict:
    return json.loads(row["detail_json"])


def _stored(block: Block) -> list[dict]:
    return [{"name": e.name, "show": str(e.show)} for e in block.presentation.field_display]


def test_publish_removes_a_dropped_field_and_keeps_the_order_of_the_rest(repo, context) -> None:
    _seed(
        repo,
        Presentation(
            icon="pen",
            field_display=_entries(("mood", "hidden"), ("notes", "more"), ("title", "card")),
        ),
    )
    status, body = _drop_notes_and_publish_again(repo)
    assert status == 200, body

    block = repo.get_block(TENANT, _BLOCK)
    assert _stored(block) == _entries(("mood", "hidden"), ("title", "card"))
    assert block.presentation.icon == "pen"
    assert block.latest_major == 2


def test_the_first_publish_prunes_a_name_a_create_accepted_unchecked(repo, context) -> None:
    _seed(
        repo,
        Presentation(field_display=_entries(("notes", "more"), ("neverExisted", "hidden"))),
    )
    status, body = _publish()
    assert status == 200, body
    block = repo.get_block(TENANT, _BLOCK)
    assert _stored(block) == _entries(("notes", "more"))


def test_a_publish_that_drops_nothing_leaves_the_presentation_and_announces_no_update(
    repo, context
) -> None:
    _seed(repo, Presentation(field_display=_entries(("notes", "hidden"), ("title", "card"))))
    before = repo.get_block(TENANT, _BLOCK)
    status, body = _publish()
    assert status == 200, body
    block = repo.get_block(TENANT, _BLOCK)
    assert block.presentation == before.presentation
    assert block.updated_at == before.updated_at
    assert not _outbox_details("BlockPresentationUpdated")


def test_the_pruned_settings_ride_both_events(repo, context) -> None:
    _seed(repo, Presentation(field_display=_entries(("notes", "more"), ("title", "card"))))
    status, body = _drop_notes_and_publish_again(repo)
    assert status == 200, body

    updated = _outbox_details("BlockPresentationUpdated")
    assert updated, "a prune that changed the list announces BlockPresentationUpdated"
    detail = _detail(updated[-1])
    assert detail["presentation"]["field_display"] == _with_job(_entries(("title", "card")))
    assert detail["previous_presentation"]["field_display"] == _with_job(
        _entries(("notes", "more"), ("title", "card"))
    )
    published = _outbox_details("BlockVersionPublished")
    assert len(published) == 2
    assert _detail(published[-1])["presentation"]["field_display"] == _with_job(
        _entries(("title", "card"))
    )


def test_a_prune_does_not_overwrite_a_presentation_patched_after_the_block_was_read(
    repo, context
) -> None:
    """The write is conditioned on the block revision the publish read."""
    _seed(repo, Presentation(field_display=_entries(("gone", "more"))), drop_notes=True)
    stale = repo.get_block(TENANT, _BLOCK)
    # A PATCH lands between the publish's read and its write.
    repo.put_block(
        TENANT,
        stale.model_copy(update={"presentation": Presentation(icon="tv")}),
        expected_revision=stale.revision,
    )
    with patch("api.routes.block_versions._load_block_for_mutation", return_value=stale):
        status, body = _publish()
    assert status == 409, body
    assert repo.get_block(TENANT, _BLOCK).presentation.icon == "tv"
