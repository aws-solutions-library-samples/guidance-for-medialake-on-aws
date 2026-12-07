"""Unit tests for ``domain.request_shaping`` — ``types`` and ``fields`` parsing/projection."""

from __future__ import annotations

import pytest
from domain.request_shaping import (
    ALWAYS_INCLUDED,
    MAX_FIELD_LENGTH,
    MAX_FIELDS,
    MAX_TYPES,
    narrow_targets,
    project_item,
    read_list_param,
    resolve_fields,
    resolve_types,
)

from shared_utilities.exceptions import ValidationError

_KINDS = ("asset", "segment", "entity")
_FIELDS = frozenset({"title", "tags", "created_at", "metadata", "thumbnail_path"})


class TestReadListParam:
    def test_body_list(self):
        assert read_list_param({"types": ["asset", "asset", " segment "]}, {}, "types") == [
            "asset",
            "segment",
        ]

    def test_body_comma_string(self):
        assert read_list_param({"types": "asset,segment"}, None, "types") == ["asset", "segment"]

    def test_query_fallback(self):
        assert read_list_param({}, {"types": "asset"}, "types") == ["asset"]

    def test_body_wins(self):
        assert read_list_param({"types": ["segment"]}, {"types": "asset"}, "types") == ["segment"]

    def test_absent_and_empty_are_none(self):
        assert read_list_param({}, {}, "types") is None
        assert read_list_param({"types": []}, {"types": ""}, "types") is None
        assert read_list_param({"types": " , "}, None, "types") is None

    @pytest.mark.parametrize("raw", [5, {"a": 1}, ["ok", 3]])
    def test_wrong_type_is_refused(self, raw):
        with pytest.raises(ValidationError):
            read_list_param({"types": raw}, None, "types")


class TestResolveTypes:
    def test_none_means_every_kind(self):
        assert resolve_types(None, profile_kinds=_KINDS) is None

    def test_aliases_normalise_and_follow_profile_order(self):
        assert resolve_types(["Segments", "asset"], profile_kinds=_KINDS) == ("asset", "segment")

    def test_unknown_is_refused(self):
        with pytest.raises(ValidationError, match="video"):
            resolve_types(["video"], profile_kinds=_KINDS)

    def test_disjoint_from_profile_is_refused(self):
        with pytest.raises(ValidationError, match="not searched"):
            resolve_types(["entity"], profile_kinds=("asset",))

    def test_partial_overlap_keeps_the_intersection(self):
        assert resolve_types(["asset", "entity"], profile_kinds=("asset",)) == ("asset",)

    def test_too_many_entries_are_refused(self):
        with pytest.raises(ValidationError, match=str(MAX_TYPES)):
            resolve_types(["asset"] * (MAX_TYPES + 1), profile_kinds=_KINDS)

    def test_an_unknown_name_is_echoed_truncated(self):
        with pytest.raises(ValidationError) as exc:
            resolve_types(["x" * 500], profile_kinds=_KINDS)
        assert "x" * 41 not in str(exc.value)


def test_narrow_targets():
    assert narrow_targets(("assets", "segments", "entities"), ("asset",)) == ("assets",)


class TestResolveFields:
    def test_none_means_everything(self):
        assert resolve_fields(None, projected_fields=_FIELDS) is None

    def test_camel_case_and_dotted_paths(self):
        assert resolve_fields(
            ["createdAt", "metadata.technical", "thumbnailPath", "createdAt"],
            projected_fields=_FIELDS,
        ) == ("created_at", "metadata.technical", "thumbnail_path")

    def test_a_natively_camel_case_field_is_matched_as_sent(self):
        """Regression: `shotIndex` is mapped AS camelCase in the segment projection, and was
        refused because it was blindly converted to `shot_index`."""
        mapped = frozenset({"shotIndex", "person_id"})
        assert resolve_fields(["shotIndex", "personId"], projected_fields=mapped) == (
            "shotIndex",
            "person_id",
        )

    def test_always_included_fields_may_be_named_in_camel_case(self):
        assert resolve_fields(
            ["semanticMoment", "matchedBy", "documentKind"], projected_fields=frozenset()
        ) == ("semanticMoment", "matchedBy", "document_kind")

    def test_an_overlong_entry_is_refused(self):
        with pytest.raises(ValidationError, match=str(MAX_FIELD_LENGTH)):
            resolve_fields(["t" * (MAX_FIELD_LENGTH + 1)], projected_fields=_FIELDS)

    def test_identity_fields_are_always_accepted(self):
        assert resolve_fields(["assetId"], projected_fields=frozenset()) == ("asset_id",)

    @pytest.mark.parametrize("bad", ["nope", "metadata..x", ".title"])
    def test_unmapped_or_malformed_is_refused(self, bad):
        with pytest.raises(ValidationError):
            resolve_fields([bad], projected_fields=_FIELDS)

    def test_too_many(self):
        with pytest.raises(ValidationError, match=str(MAX_FIELDS)):
            resolve_fields(["title"] * (MAX_FIELDS + 1), projected_fields=_FIELDS)


class TestProjectItem:
    _ITEM = {
        "document_kind": "asset",
        "asset_id": "a1",
        "doc_id": "t:a1",
        "score": 1.5,
        "title": "Clip",
        "tags": ["x"],
        "metadata": {"technical": {"duration": 3}, "custom": {"k": "v"}},
    }

    def test_none_keeps_everything(self):
        assert project_item(self._ITEM, None) == self._ITEM

    def test_keeps_identity_and_requested(self):
        out = project_item(self._ITEM, ("title",))
        assert out == {
            "document_kind": "asset",
            "asset_id": "a1",
            "doc_id": "t:a1",
            "score": 1.5,
            "title": "Clip",
        }

    def test_nested_path_picks_only_that_branch(self):
        out = project_item(self._ITEM, ("metadata.technical",))
        assert out["metadata"] == {"technical": {"duration": 3}}

    def test_nested_segments_match_the_document_spelling(self):
        """Regression: a camelCase nested segment found nothing in a snake_case document
        (and vice versa), so the requested value was silently omitted."""
        item = {
            "asset_id": "a1",
            "metadata": {
                "technical": {"general": {"duration_seconds": 5}},
                "rights": {"licenceType": "x"},
            },
        }
        out = project_item(
            item, ("metadata.technical.general.durationSeconds", "metadata.rights.licenceType")
        )
        assert out["metadata"] == {
            "technical": {"general": {"duration_seconds": 5}},
            "rights": {"licenceType": "x"},
        }

    def test_missing_paths_are_omitted_not_nulled(self):
        out = project_item(self._ITEM, ("thumbnail_path", "metadata.technical.fps"))
        assert "thumbnail_path" not in out
        assert "metadata" not in out

    def test_does_not_mutate_input(self):
        item = dict(self._ITEM)
        project_item(item, ("title",))
        assert item == self._ITEM

    def test_always_included_covers_moment_identity(self):
        assert {"start_ms", "end_ms", "segment_id", "semanticMoment"} <= ALWAYS_INCLUDED

    def test_a_live_source_timeline_survives_any_field_selection(self):
        """A card's Live badge must not depend on which columns the caller asked for."""
        item = {
            "asset_id": "a1",
            "title": "Studio A",
            "media_timeline": {"liveness": "live", "end": None},
        }
        out = project_item(item, ("title",))
        assert out["media_timeline"] == {"liveness": "live", "end": None}
        assert "media_timeline" not in project_item({"asset_id": "a2", "title": "x"}, ("title",))
