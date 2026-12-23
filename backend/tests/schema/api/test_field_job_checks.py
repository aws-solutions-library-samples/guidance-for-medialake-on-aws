"""The checks on a field job, row by row: ``SCHEMA-026``, ``081``, ``082`` and ``083``.

Driven through the routes. PATCH reads the live major's snapshot and the draft's field records
for the types; publish reads the snapshot it freezes and is authoritative, and runs before the
display list is pruned.
"""

from __future__ import annotations

from unittest.mock import patch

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

from .test_block_field_display_routes import _create, _entries, _patch
from .test_blocks_routes import _no_majors_by_default, context
from .test_publish_transaction import _BLOCK, TENANT

__all__ = ["_no_majors_by_default", "context"]

_FIELD_NAME = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3311"
_FIELD_SCORE = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3312"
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


def _entity(presentation: Presentation | None = None) -> Block:
    return Block(
        block_id=_BLOCK,
        namespace="entity.thing",
        scope=Scope.ENTITY,
        plane=Plane.ASSET,
        origin=Origin.TENANT,
        owner_tenant_id=TENANT,
        status=BlockStatus.ACTIVE,
        latest_major=0,
        presentation=presentation or Presentation(),
    )


def _live(*pairs: tuple[str, str, str]) -> BlockVersion:
    """A live major whose snapshot carries ``(field id, name, type)`` for each pair."""
    return BlockVersion(
        block_id=_BLOCK,
        major=1,
        status=VersionStatus.ACTIVE,
        fields=[BlockFieldReference(field_id=fid, name=name) for fid, name, _t in pairs],
        field_snapshot=[_field(fid, t) for fid, _n, t in pairs],
    )


def _draft(*pairs: tuple[str, str]) -> BlockVersion:
    return BlockVersion(
        block_id=_BLOCK,
        major=2,
        status=VersionStatus.DRAFT,
        fields=[BlockFieldReference(field_id=fid, name=name) for fid, name in pairs],
    )


def _code(body: dict) -> str:
    return body["error"]["code"]


class TestPatch:
    def test_a_job_on_a_field_of_the_right_type_is_saved(self, context):
        live = _live((_FIELD_NAME, "name", "string"))
        status, body, put = _patch(
            {"presentation": {"fieldDisplay": _entries(("name", "card", "title"))}},
            stored=_entity(),
            versions=[live],
        )
        assert status == 200, body
        put.assert_called_once()

    def test_a_job_on_the_wrong_type_is_schema_083_naming_field_type_and_accepted_types(
        self, context
    ):
        live = _live((_FIELD_SCORE, "score", "number"))
        status, body, put = _patch(
            {"presentation": {"fieldDisplay": _entries(("score", "card", "title"))}},
            stored=_entity(),
            versions=[live],
        )
        assert status == 422, body
        assert _code(body) == "SCHEMA-083"
        message = body["error"]["message"]
        assert "score" in message
        assert "'number'" in message
        assert "string" in message and "text" in message and "enum" in message
        put.assert_not_called()

    def test_a_draft_only_field_is_type_checked_through_its_record(self, context):
        draft = _draft((_FIELD_SCORE, "score"))
        with (
            patch("api.routes.blocks._repository.get_draft", return_value=draft),
            patch(
                "api.routes.blocks._repository.get_field",
                side_effect=lambda t, fid: _field(fid, "number"),
            ),
        ):
            status, body, put = _patch(
                {"presentation": {"fieldDisplay": _entries(("score", "card", "title"))}},
                stored=_entity(),
            )
        assert status == 422, body
        assert _code(body) == "SCHEMA-083"
        put.assert_not_called()

    def test_a_name_in_both_majors_must_fit_in_both(self, context):
        live = _live((_FIELD_NAME, "name", "string"))
        draft = _draft((_FIELD_ALT, "name"))
        with (
            patch("api.routes.blocks._repository.get_draft", return_value=draft),
            patch(
                "api.routes.blocks._repository.get_field",
                side_effect=lambda t, fid: _field(fid, "number"),
            ),
        ):
            status, body, put = _patch(
                {"presentation": {"fieldDisplay": _entries(("name", "card", "title"))}},
                stored=_entity(),
                versions=[live],
            )
        assert status == 422, body
        assert _code(body) == "SCHEMA-083"
        put.assert_not_called()

    def test_a_job_held_twice_is_schema_082_naming_both_fields(self, context):
        live = _live((_FIELD_NAME, "name", "string"), (_FIELD_ALT, "alt", "string"))
        status, body, put = _patch(
            {
                "presentation": {
                    "fieldDisplay": _entries(("name", "card", "title"), ("alt", "card", "title"))
                }
            },
            stored=_entity(),
            versions=[live],
        )
        assert status == 422, body
        assert _code(body) == "SCHEMA-082"
        assert "'name'" in body["error"]["message"] and "'alt'" in body["error"]["message"]
        put.assert_not_called()

    def test_a_job_held_twice_is_refused_with_no_version_too(self, context):
        status, body, _ = _patch(
            {
                "presentation": {
                    "fieldDisplay": _entries(("name", "card", "title"), ("alt", "card", "title"))
                }
            },
            stored=_entity(),
        )
        assert status == 422, body
        assert _code(body) == "SCHEMA-082"

    def test_a_job_on_a_scope_that_does_not_use_it_is_schema_026(self, context):
        live = _live((_FIELD_SCORE, "score", "number"))
        status, body, _ = _patch(
            {"presentation": {"fieldDisplay": _entries(("score", "card", "confidence"))}},
            stored=_entity(),
            versions=[live],
        )
        assert status == 422, body
        assert _code(body) == "SCHEMA-026"

    def test_a_name_the_block_lacks_is_schema_081(self, context):
        live = _live((_FIELD_NAME, "name", "string"))
        status, body, _ = _patch(
            {"presentation": {"fieldDisplay": _entries(("ghost", "card", "title"))}},
            stored=_entity(),
            versions=[live],
        )
        assert status == 422, body
        assert _code(body) == "SCHEMA-081"

    def test_an_unrelated_edit_is_not_refused_over_a_stored_job(self, context):
        stored = _entity(
            Presentation(field_display=[FieldDisplayEntry(name="name", job=FieldJob.TITLE)])
        )
        live = _live((_FIELD_NAME, "name", "string"))
        status, body, _ = _patch({"presentation": {"icon": "pen"}}, stored=stored, versions=[live])
        assert status == 200, body

    def test_a_stale_if_match_is_a_412(self, context):
        live = _live((_FIELD_NAME, "name", "string"))
        status, body, put = _patch(
            {"presentation": {"fieldDisplay": _entries(("name", "card", "title"))}},
            stored=_entity(),
            versions=[live],
            headers={"If-Match": '"stale00000000000000000000000000"'},
        )
        assert status == 412, body
        put.assert_not_called()

    def test_a_tenant_on_a_platform_block_keeps_the_refusal(self, context):
        stored = _entity().model_copy(update={"origin": Origin.SYSTEM})
        live = _live((_FIELD_NAME, "name", "string"))
        with patch("api.routes.blocks.has_platform_schema_authority", return_value=False):
            status, body, put = _patch(
                {"presentation": {"fieldDisplay": _entries(("name", "card", "title"))}},
                stored=stored,
                versions=[live],
            )
        assert status == 403, body
        put.assert_not_called()

    def test_a_job_moves_to_another_field_in_one_patch(self, context):
        stored = _entity(
            Presentation(field_display=[FieldDisplayEntry(name="name", job=FieldJob.TITLE)])
        )
        live = _live((_FIELD_NAME, "name", "string"), (_FIELD_ALT, "alt", "string"))
        status, body, _ = _patch(
            {
                "presentation": {
                    "fieldDisplay": _entries(("name", "card"), ("alt", "card", "title"))
                }
            },
            stored=stored,
            versions=[live],
        )
        assert status == 200, body
        assert [(r["name"], r["job"]) for r in body["data"]["presentation"]["field_display"]] == [
            ("name", None),
            ("alt", "title"),
        ]


class TestCreate:
    def test_create_accepts_a_job_on_a_name_it_cannot_resolve_yet(self, context):
        status, body = _create(
            {"fieldDisplay": _entries(("notAFieldYet", "card", "title"))}, scope="entity"
        )
        assert status == 201, body

    def test_create_refuses_a_job_on_a_scope_that_does_not_use_it(self, context):
        status, body = _create({"fieldDisplay": _entries(("x", "card", "title"))}, scope="asset")
        assert status == 422, body
        assert _code(body) == "SCHEMA-026"

    def test_create_refuses_a_job_held_twice(self, context):
        status, body = _create(
            {"fieldDisplay": _entries(("a", "card", "title"), ("b", "card", "title"))},
            scope="entity",
        )
        assert status == 422, body
        assert _code(body) == "SCHEMA-082"
