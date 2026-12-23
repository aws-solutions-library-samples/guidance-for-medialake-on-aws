"""Publish is the authoritative job check: it runs before the display list is pruned.

Driven through the route against moto with the real ``RecordRepository``.
"""

from __future__ import annotations

import json

from domain.presentation import FieldDisplayEntry, FieldJob
from domain.records import (
    Block,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    Presentation,
)
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus

from .test_publish_transaction import _BLOCK, TENANT, _publish, context, repo

__all__ = ["context", "repo"]

_FIELD_NAME = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3311"
_FIELD_ALT = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3313"


def _field(field_id: str, field_type: str) -> Field:
    return Field(
        field_id=field_id,
        type=field_type,
        origin=Origin.TENANT,
        owner_tenant_id=TENANT,
        display_name=field_id[-4:],
        capability_floor=Capability(searchable=True),
    )


def _entity(presentation: Presentation) -> Block:
    return Block(
        block_id=_BLOCK,
        namespace="entity.thing",
        scope=Scope.ENTITY,
        plane=Plane.ASSET,
        origin=Origin.TENANT,
        owner_tenant_id=TENANT,
        status=BlockStatus.ACTIVE,
        latest_major=0,
        presentation=presentation,
    )


def _code(body: dict) -> str:
    return body["error"]["code"]


def _seed_entity(repo, presentation: Presentation, *, name_type: str = "string") -> None:
    repo.put_field(TENANT, _field(_FIELD_NAME, name_type))
    repo.put_field(TENANT, _field(_FIELD_ALT, "string"))
    repo.put_block(TENANT, _entity(presentation))
    repo.put_draft(
        TENANT,
        BlockVersion(
            block_id=_BLOCK,
            major=0,
            status=VersionStatus.DRAFT,
            fields=[
                BlockFieldReference(field_id=_FIELD_NAME, name="name"),
                BlockFieldReference(field_id=_FIELD_ALT, name="alt"),
            ],
        ),
        expect_new=True,
    )


class TestPublish:
    def test_a_job_on_the_wrong_type_refuses_the_publish(self, repo, context):
        _seed_entity(
            repo,
            Presentation(field_display=[FieldDisplayEntry(name="name", job=FieldJob.GEO)]),
        )
        status, body = _publish()
        assert status == 422, body
        assert _code(body) == "SCHEMA-083"

    def test_a_job_held_twice_refuses_the_publish(self, repo, context):
        _seed_entity(
            repo,
            Presentation(
                field_display=[
                    FieldDisplayEntry(name="name", job=FieldJob.TITLE),
                    FieldDisplayEntry(name="alt", job=FieldJob.TITLE),
                ]
            ),
        )
        status, body = _publish()
        assert status == 422, body
        assert _code(body) == "SCHEMA-082"

    def test_a_field_dropped_by_a_version_while_holding_a_job_refuses_the_publish(
        self, repo, context
    ):
        _seed_entity(
            repo,
            Presentation(
                field_display=[
                    FieldDisplayEntry(name="name", job=FieldJob.TITLE),
                    FieldDisplayEntry(name="alt"),
                ]
            ),
        )
        status, body = _publish()
        assert status == 200, body
        first = repo.get_block_version(TENANT, _BLOCK, 1)
        repo.put_draft(
            TENANT,
            BlockVersion(
                block_id=_BLOCK,
                major=2,
                status=VersionStatus.DRAFT,
                base_version="1.0.0",
                fields=[f for f in first.fields if f.name != "name"],
            ),
            expect_new=True,
        )
        status, body = _publish()
        assert status == 422, body
        message = json.dumps(body)
        assert "name" in message and "title" in message
        assert body["error"]["field"] == "presentation.fieldDisplay"
        # Nothing was pruned: the entry that holds a job survived the refusal.
        kept = {e.name: e.job for e in repo.get_block(TENANT, _BLOCK).presentation.field_display}
        assert kept["name"] is FieldJob.TITLE

    def test_a_job_less_entry_is_pruned_when_its_field_is_dropped(self, repo, context):
        _seed_entity(
            repo,
            Presentation(
                field_display=[
                    FieldDisplayEntry(name="name", job=FieldJob.TITLE),
                    FieldDisplayEntry(name="alt"),
                ]
            ),
        )
        assert _publish()[0] == 200
        first = repo.get_block_version(TENANT, _BLOCK, 1)
        repo.put_draft(
            TENANT,
            BlockVersion(
                block_id=_BLOCK,
                major=2,
                status=VersionStatus.DRAFT,
                base_version="1.0.0",
                fields=[f for f in first.fields if f.name != "alt"],
            ),
            expect_new=True,
        )
        status, body = _publish()
        assert status == 200, body
        names = [e.name for e in repo.get_block(TENANT, _BLOCK).presentation.field_display]
        assert names == ["name"]
