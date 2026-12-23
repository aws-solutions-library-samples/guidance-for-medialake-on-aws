"""``fieldDisplay``, ``unnamedKeys`` and the field jobs on a block's display settings.

One ordered list of ``{name, show, job}`` (``card``, ``more``, ``hidden``, and what the field is
for) that the detail cards read, plus what a card does with keys the block does not name. They are display only, so the tests also pin what they must NOT do: change a
read, a write check or a grant.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from domain.records import Block, BlockFieldReference, BlockVersion, Presentation
from domain.vocabulary import Origin, Plane, Scope, VersionStatus

from .test_blocks_routes import _BLOCK, _block, _event, _no_majors_by_default, _resolve, context

__all__ = ["_no_majors_by_default", "context"]

_NAMESPACES = {"entity": "entity.display", "relationship": "relationship.display"}
_PATH = f"/schemas/blocks/{_BLOCK}"


def _version(status: VersionStatus, *names: str, major: int = 1) -> BlockVersion:
    return BlockVersion(
        block_id=_BLOCK,
        major=major,
        status=status,
        fields=[BlockFieldReference(field_id=f"fld-{n}", name=n) for n in names],
    )


def _entries(*pairs: tuple[str, ...]) -> list[dict]:
    """``(name, show)`` or ``(name, show, job)`` tuples as the wire's ``{name, show, job}`` rows."""
    return [
        {"name": name, "show": show, "job": (rest[0] if rest else None)}
        for name, show, *rest in pairs
    ]


def _patch(body: dict, *, stored: Block | None = None, versions=(), headers=None):
    """PATCH the block; return ``(status, body, put_mock)``."""
    with (
        patch("api.routes.blocks._repository.get_block", return_value=stored or _block()),
        patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b) as put,
        patch("api.routes.blocks._repository.list_block_versions", return_value=list(versions)),
        patch("api.routes.blocks.record_event"),
    ):
        status, payload, _ = _resolve(_event("PATCH", _PATH, body, headers=headers))
    return status, payload, put


def _create(presentation: dict, scope: str = "asset"):
    with (
        patch(
            "api.routes.blocks._repository.create_block_with_claim",
            side_effect=lambda ct, bt, b, **_k: b,
        ),
        patch("api.routes.blocks.record_event"),
    ):
        status, payload, _ = _resolve(
            _event(
                "POST",
                "/schemas/blocks",
                {
                    "namespace": _NAMESPACES.get(scope, "acme.display"),
                    "scope": scope,
                    "plane": "asset",
                    "presentation": presentation,
                },
            )
        )
    return status, payload


class TestBoundsOnTheRequest:
    @pytest.mark.parametrize("scope", ["asset", "entity", "collection", "relationship"])
    def test_the_list_round_trips_on_every_scope(self, context, scope):
        status, body = _create(
            {
                "fieldDisplay": _entries(("b", "more"), ("a", "hidden"), ("c", "card")),
                "unnamedKeys": "hidden",
            },
            scope=scope,
        )
        assert status == 201, body
        presentation = body["data"]["presentation"]
        assert presentation["field_display"] == _entries(
            ("b", "more"), ("a", "hidden"), ("c", "card")
        )
        assert presentation["unnamed_keys"] == "hidden"

    def test_show_defaults_to_card(self, context):
        status, body = _create({"fieldDisplay": [{"name": "a"}, {"name": "b", "show": None}]})
        assert status == 201, body
        assert body["data"]["presentation"]["field_display"] == _entries(
            ("a", "card"), ("b", "card")
        )

    def test_257_entries_are_refused(self, context):
        names = [f"fa{chr(97 + i // 26)}{chr(97 + i % 26)}" for i in range(257)]
        assert len(set(names)) == 257
        status, body = _create({"fieldDisplay": [{"name": n} for n in names]})
        assert status == 422, body
        assert "fieldDisplay" in json.dumps(body)

    @pytest.mark.parametrize("bad", ["Upper", "1lead", "has-dash", "has space", "a" * 129, ""])
    def test_a_name_that_breaks_the_rule_is_refused(self, context, bad):
        status, body = _create({"fieldDisplay": [{"name": bad}]})
        assert status == 422, body

    def test_a_name_twice_is_refused(self, context):
        status, body = _create(
            {"fieldDisplay": _entries(("alpha", "card"), ("beta", "more"), ("alpha", "hidden"))}
        )
        assert status == 422, body
        assert "alpha" in json.dumps(body)

    @pytest.mark.parametrize("show", ["shown", "folded", "Card", "", 3])
    def test_an_unknown_show_is_refused(self, context, show):
        status, body = _create({"fieldDisplay": [{"name": "alpha", "show": show}]})
        assert status == 422, body

    @pytest.mark.parametrize("unnamed", ["card", "nope", ""])
    def test_an_unknown_unnamed_keys_is_refused(self, context, unnamed):
        status, body = _create({"unnamedKeys": unnamed})
        assert status == 422, body

    def test_256_entries_are_accepted(self, context):
        names = [f"fld{chr(97 + i // 26)}{chr(97 + i % 26)}" for i in range(256)]
        status, body = _create({"fieldDisplay": [{"name": n} for n in names]})
        assert status == 201, body

    def test_null_means_empty_and_more(self, context):
        status, body = _create({"fieldDisplay": None, "unnamedKeys": None})
        assert status == 201, body
        assert body["data"]["presentation"]["field_display"] == []
        assert body["data"]["presentation"]["unnamed_keys"] == "more"

    def test_a_row_stored_without_the_keys_reads_as_empty_and_more(self):
        presentation = Presentation.model_validate({"icon": "pen"})
        assert presentation.field_display == []
        assert presentation.unnamed_keys == "more"
        assert presentation.derived_pointers() == dict.fromkeys(
            ("title_field", "subtitle_field", "thumbnail_field", "geo_field")
        )
        stored = Presentation.model_validate({"field_display": None, "unnamed_keys": None})
        assert stored.field_display == []
        assert stored.unnamed_keys == "more"

    def test_the_old_keys_are_not_accepted(self, context):
        status, body = _create({"collapsedFields": ["a"]})
        assert status == 422, body
        status, body = _create({"fieldOrder": ["a"]})
        assert status == 422, body

    def test_create_accepts_names_unchecked_because_no_field_exists_yet(self, context):
        status, body = _create({"fieldDisplay": _entries(("notAFieldYet", "hidden"))})
        assert status == 201, body


class TestPatchChecksNamesAgainstTheBlock:
    def test_a_known_name_saves_in_any_state(self, context):
        draft = _version(VersionStatus.DRAFT, "alpha", "beta", "gamma")
        status, body, put = _patch(
            {
                "presentation": {
                    "fieldDisplay": _entries(
                        ("gamma", "hidden"), ("beta", "more"), ("alpha", "card")
                    )
                }
            },
            versions=[draft],
        )
        assert status == 200, body
        assert body["data"]["presentation"]["field_display"] == _entries(
            ("gamma", "hidden"), ("beta", "more"), ("alpha", "card")
        )
        put.assert_called_once()

    def test_an_unknown_name_is_a_422_naming_it(self, context):
        live = _version(VersionStatus.ACTIVE, "alpha")
        status, body, put = _patch(
            {"presentation": {"fieldDisplay": _entries(("alpha", "card"), ("nope", "hidden"))}},
            versions=[live],
        )
        assert status == 422, body
        text = json.dumps(body)
        assert "SCHEMA-081" in text
        assert "nope" in text
        assert "presentation.fieldDisplay" in text
        put.assert_not_called()

    def test_names_resolve_against_the_draft_when_there_is_one(self, context):
        live = _version(VersionStatus.ACTIVE, "alpha")
        draft = _version(VersionStatus.DRAFT, "alpha", "added", major=2)
        status, body, _ = _patch(
            {"presentation": {"fieldDisplay": _entries(("added", "more"))}},
            versions=[live, draft],
        )
        assert status == 200, body

    def test_a_name_only_the_live_version_has_still_saves(self, context):
        live = _version(VersionStatus.ACTIVE, "alpha", "retiring")
        draft = _version(VersionStatus.DRAFT, "alpha", major=2)
        status, body, _ = _patch(
            {"presentation": {"fieldDisplay": _entries(("retiring", "hidden"))}},
            versions=[live, draft],
        )
        assert status == 200, body

    def test_a_block_with_no_version_accepts_the_names(self, context):
        status, body, _ = _patch({"presentation": {"fieldDisplay": _entries(("anything", "card"))}})
        assert status == 200, body

    def test_an_edit_that_does_not_submit_the_list_is_never_refused_over_an_old_entry(
        self, context
    ):
        stored = _block(
            presentation=Presentation(icon="pen", field_display=_entries(("gone", "more")))
        )
        live = _version(VersionStatus.ACTIVE, "alpha")
        status, body, _ = _patch({"presentation": {"icon": "tv"}}, stored=stored, versions=[live])
        assert status == 200, body

    def test_a_submitted_list_replaces_the_stored_one_whole(self, context):
        stored = _block(
            presentation=Presentation(
                icon="pen", field_display=_entries(("alpha", "more")), unnamed_keys="hidden"
            )
        )
        live = _version(VersionStatus.ACTIVE, "alpha", "beta")
        status, body, _ = _patch(
            {"presentation": {"fieldDisplay": _entries(("beta", "card"))}},
            stored=stored,
            versions=[live],
        )
        assert status == 200, body
        presentation = body["data"]["presentation"]
        assert presentation["field_display"] == _entries(("beta", "card"))
        assert presentation["unnamed_keys"] == "hidden"
        assert presentation["icon"] == "pen"

    def test_unnamed_keys_saves_without_a_list(self, context):
        status, body, _ = _patch({"presentation": {"unnamedKeys": "hidden"}})
        assert status == 200, body
        assert body["data"]["presentation"]["unnamed_keys"] == "hidden"

    def test_an_empty_list_clears_it(self, context):
        stored = _block(presentation=Presentation(field_display=_entries(("alpha", "more"))))
        live = _version(VersionStatus.ACTIVE, "alpha")
        status, body, _ = _patch(
            {"presentation": {"fieldDisplay": []}}, stored=stored, versions=[live]
        )
        assert status == 200, body
        assert body["data"]["presentation"]["field_display"] == []

    def test_a_stale_etag_is_a_412(self, context):
        live = _version(VersionStatus.ACTIVE, "alpha")
        status, body, put = _patch(
            {"presentation": {"fieldDisplay": _entries(("alpha", "card"))}},
            versions=[live],
            headers={"If-Match": '"stale00000000000000000000000000"'},
        )
        assert status == 412, body
        put.assert_not_called()

    def test_a_tenant_keeps_the_refusal_on_a_platform_block(self, context):
        stored = _block(origin=Origin.SYSTEM, scope=Scope.ASSET)
        live = _version(VersionStatus.ACTIVE, "alpha")
        with patch("api.routes.blocks.has_platform_schema_authority", return_value=False):
            status, body, put = _patch(
                {"presentation": {"fieldDisplay": _entries(("alpha", "hidden"))}},
                stored=stored,
                versions=[live],
            )
        assert status == 403, body
        put.assert_not_called()

    def test_platform_authority_may_change_a_platform_block(self, context):
        stored = _block(origin=Origin.SYSTEM, scope=Scope.ASSET)
        live = _version(VersionStatus.ACTIVE, "alpha")
        with patch("api.routes.blocks.has_platform_schema_authority", return_value=True):
            status, body, _ = _patch(
                {"presentation": {"fieldDisplay": _entries(("alpha", "hidden"))}},
                stored=stored,
                versions=[live],
            )
        assert status == 200, body

    def test_the_change_announces_the_settings_and_moves_no_version(self, context):
        stored = _block()
        live = _version(VersionStatus.ACTIVE, "alpha", "beta")
        with (
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[live]),
            patch("api.routes.blocks.record_event") as publish,
        ):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    _PATH,
                    {
                        "presentation": {
                            "fieldDisplay": _entries(("beta", "hidden")),
                            "unnamedKeys": "hidden",
                        }
                    },
                )
            )
        assert status == 200, body
        events = [
            c.args[0]
            for c in publish.call_args_list
            if type(c.args[0]).__name__ == "BlockPresentationUpdated"
        ]
        assert len(events) == 1
        assert events[0].presentation["field_display"] == _entries(("beta", "hidden"))
        assert events[0].presentation["unnamed_keys"] == "hidden"
        assert events[0].previous_presentation["field_display"] == []
        assert body["data"]["latestMajor"] == stored.latest_major


class TestHiddenIsNotSecurity:
    def test_a_hidden_field_is_still_in_the_version_the_block_serves(self, context):
        stored = _block(presentation=Presentation(field_display=_entries(("alpha", "hidden"))))
        live = _version(VersionStatus.ACTIVE, "alpha", "beta")
        with (
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.block_versions._repository.get_block_version", return_value=live),
        ):
            status, body, _ = _resolve(_event("GET", f"{_PATH}/versions/1"))
        assert status == 200, body
        assert [f["name"] for f in body["data"]["fields"]] == ["alpha", "beta"]

    def test_a_block_read_returns_the_hidden_entry_as_stored(self, context):
        stored = _block(
            presentation=Presentation(
                field_display=_entries(("alpha", "hidden")), unnamed_keys="hidden"
            )
        )
        with patch("api.routes.blocks._repository.get_block", return_value=stored):
            status, body, _ = _resolve(_event("GET", _PATH))
        assert status == 200, body
        assert body["data"]["presentation"]["field_display"] == _entries(("alpha", "hidden"))
        assert body["data"]["presentation"]["unnamed_keys"] == "hidden"


class TestJobsOnSegmentBlocks:
    """A job rides the display entry: ``title`` is legal on segment blocks, ``confidence`` on
    segment blocks only, and the six old pointer keys are refused."""

    def _segment(self, **presentation) -> Block:
        return _block(plane=Plane.SEGMENT, presentation=Presentation(**presentation))

    def test_a_segment_block_takes_a_title_and_a_confidence_job(self, context):
        live = _version(VersionStatus.ACTIVE, "label", "confidence")
        status, body, put = _patch(
            {
                "presentation": {
                    "fieldDisplay": _entries(
                        ("label", "card", "title"), ("confidence", "card", "confidence")
                    )
                }
            },
            stored=self._segment(),
            versions=[live],
        )
        assert status == 200, body
        rows = body["data"]["presentation"]["field_display"]
        assert [(r["name"], r["job"]) for r in rows] == [
            ("label", "title"),
            ("confidence", "confidence"),
        ]
        put.assert_called_once()

    @pytest.mark.parametrize(
        "key",
        [
            "titleField",
            "subtitleField",
            "thumbnailField",
            "geoField",
            "colorBy",
            "confidenceField",
        ],
    )
    def test_an_old_pointer_key_is_a_422(self, context, key):
        live = _version(VersionStatus.ACTIVE, "label")
        status, body, put = _patch(
            {"presentation": {key: "label"}}, stored=self._segment(), versions=[live]
        )
        assert status == 422, body
        assert key in json.dumps(body)
        put.assert_not_called()

    def test_a_job_on_a_field_the_block_lacks_is_a_422(self, context):
        live = _version(VersionStatus.ACTIVE, "label")
        status, body, put = _patch(
            {"presentation": {"fieldDisplay": _entries(("missing", "card", "title"))}},
            stored=self._segment(),
            versions=[live],
        )
        assert status == 422, body
        assert "SCHEMA-081" in json.dumps(body)
        put.assert_not_called()

    def test_confidence_is_refused_on_an_asset_block(self, context):
        live = _version(VersionStatus.ACTIVE, "confidence")
        status, body, put = _patch(
            {"presentation": {"fieldDisplay": _entries(("confidence", "card", "confidence"))}},
            versions=[live],
        )
        assert status == 422, body
        assert "SCHEMA-026" in json.dumps(body)
        put.assert_not_called()

    def test_confidence_is_refused_on_an_entity_block(self, context):
        stored = _block(scope=Scope.ENTITY, namespace="entity.display")
        live = _version(VersionStatus.ACTIVE, "confidence")
        status, body, _ = _patch(
            {"presentation": {"fieldDisplay": _entries(("confidence", "card", "confidence"))}},
            stored=stored,
            versions=[live],
        )
        assert status == 422, body
        assert "SCHEMA-026" in json.dumps(body)

    def test_title_is_refused_on_an_asset_block(self, context):
        live = _version(VersionStatus.ACTIVE, "label")
        status, body, _ = _patch(
            {"presentation": {"fieldDisplay": _entries(("label", "card", "title"))}},
            versions=[live],
        )
        assert status == 422, body
        assert "SCHEMA-026" in json.dumps(body)

    def test_a_segment_block_refuses_an_entity_only_job(self, context):
        live = _version(VersionStatus.ACTIVE, "label")
        status, body, _ = _patch(
            {"presentation": {"fieldDisplay": _entries(("label", "card", "subtitle"))}},
            stored=self._segment(),
            versions=[live],
        )
        assert status == 422, body
        assert "SCHEMA-026" in json.dumps(body)

    def test_a_segment_block_with_no_version_accepts_the_jobs(self, context):
        status, body, _ = _patch(
            {
                "presentation": {
                    "fieldDisplay": _entries(
                        ("label", "card", "title"), ("confidence", "card", "confidence")
                    )
                }
            },
            stored=self._segment(),
        )
        assert status == 200, body

    def test_an_unknown_job_is_a_422(self, context):
        status, body, _ = _patch(
            {"presentation": {"fieldDisplay": _entries(("label", "card", "banner"))}},
            stored=self._segment(),
        )
        assert status == 422, body

    def test_a_null_job_reads_as_no_job(self, context):
        status, body, _ = _patch(
            {"presentation": {"fieldDisplay": [{"name": "label", "show": "card", "job": None}]}},
            stored=self._segment(),
        )
        assert status == 200, body
        assert body["data"]["presentation"]["field_display"][0]["job"] is None
