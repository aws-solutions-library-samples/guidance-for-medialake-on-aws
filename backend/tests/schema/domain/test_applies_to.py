"""``appliesTo`` validation by scope, and the shipped template bodies against it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.applies_to import (
    MAX_APPLIES_TO,
    applies_to_media_type,
    is_extension,
    validate_applies_to,
)
from domain.errors import SchemaValidationError
from domain.vocabulary import Scope


class TestValidationByScope:
    def test_an_asset_block_takes_media_types_and_drops_duplicates(self) -> None:
        assert validate_applies_to(Scope.ASSET, ["video", "audio", "video"]) == ["video", "audio"]

    def test_empty_and_none_mean_all(self) -> None:
        assert validate_applies_to(Scope.ASSET, []) == []
        assert validate_applies_to(Scope.ASSET, None) == []

    @pytest.mark.parametrize("bad", [["film"], ["proxy/video"], ["Video"]])
    def test_an_asset_block_refuses_what_is_not_a_media_type(self, bad) -> None:
        with pytest.raises(SchemaValidationError):
            validate_applies_to(Scope.ASSET, bad)

    def test_a_representation_block_takes_media_types_and_purposes(self) -> None:
        got = validate_applies_to(Scope.REPRESENTATION, ["image", "proxy/video"])
        assert got == ["image", "proxy/video"]

    @pytest.mark.parametrize("bad", ["poster/video", "proxy/", "proxy"])
    def test_a_representation_block_refuses_a_bad_purpose(self, bad: str) -> None:
        with pytest.raises(SchemaValidationError):
            validate_applies_to(Scope.REPRESENTATION, [bad])

    def test_an_entity_block_takes_type_ids_not_yet_existing(self) -> None:
        assert validate_applies_to(Scope.ENTITY, ["person", "production-location"]) == [
            "person",
            "production-location",
        ]

    @pytest.mark.parametrize("bad", ["Person", "entity.person", "a b"])
    def test_an_entity_block_refuses_a_malformed_type_id(self, bad: str) -> None:
        with pytest.raises(SchemaValidationError):
            validate_applies_to(Scope.ENTITY, [bad])

    @pytest.mark.parametrize("scope", [Scope.RELATIONSHIP, Scope.COLLECTION])
    def test_relationship_and_collection_blocks_apply_to_nothing(self, scope: Scope) -> None:
        with pytest.raises(SchemaValidationError):
            validate_applies_to(scope, ["video"])
        assert validate_applies_to(scope, []) == []

    def test_the_list_is_bounded(self) -> None:
        with pytest.raises(SchemaValidationError):
            validate_applies_to(Scope.ENTITY, [f"t{i}" for i in range(MAX_APPLIES_TO + 1)])

    def test_a_non_list_is_refused(self) -> None:
        with pytest.raises(SchemaValidationError):
            validate_applies_to(Scope.ASSET, "video")


class TestNarrowing:
    def test_empty_applies_to_shows_for_everything(self) -> None:
        assert applies_to_media_type([], "video")
        assert applies_to_media_type([], "image", "proxy/image")

    def test_without_a_request_every_block_shows(self) -> None:
        assert applies_to_media_type(["video"], None)

    def test_a_media_type_list_narrows_by_media_type(self) -> None:
        assert applies_to_media_type(["audio", "video"], "video")
        assert not applies_to_media_type(["audio", "video"], "image")

    def test_a_purpose_list_narrows_by_purpose_only(self) -> None:
        assert applies_to_media_type(["proxy/video"], "image", "proxy/video")
        assert not applies_to_media_type(["proxy/video"], "image", "master/video")

    def test_an_entity_block_with_types_is_an_extension(self) -> None:
        assert is_extension(Scope.ENTITY, ["person"])
        assert not is_extension(Scope.ENTITY, [])
        assert not is_extension(Scope.ASSET, ["video"])


_SCHEMAS = (
    Path(__file__).resolve().parents[4] / "extensions" / "templates" / "resources" / "schemas"
)


def test_every_shipped_template_segment_block_passes_the_validator() -> None:
    checked = 0
    for path in sorted(_SCHEMAS.glob("*/*/body.json")):
        body = json.loads(path.read_text(encoding="utf-8"))
        if body.get("plane") != "segment":
            continue
        assert validate_applies_to("asset", body["appliesTo"]) == body["appliesTo"], path
        checked += 1
    assert checked >= 20
