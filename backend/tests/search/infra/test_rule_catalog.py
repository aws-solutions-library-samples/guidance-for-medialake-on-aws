"""The rule field catalog derived from the real content-index baselines."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from domain.rule_document import (
    FieldType,
    LeafOp,
    RuleTarget,
    validate_rule_document,
)
from infra.rule_catalog import rule_catalog

ASSET = rule_catalog(RuleTarget.ASSET)
ENTITY = rule_catalog(RuleTarget.ENTITY)


def test_each_target_has_its_own_catalog():
    assert ASSET.target is RuleTarget.ASSET
    assert ENTITY.target is RuleTarget.ENTITY
    assert "asset_type" in ASSET.fields and "asset_type" not in ENTITY.fields
    assert "entity_type_id" in ENTITY.fields and "entity_type_id" not in ASSET.fields


def _asset_document_fields() -> set[str]:
    """The fields the asset document builder declares, read from its source without importing it
    (the Assets and Search services each have their own ``domain`` and ``infra`` packages)."""
    source = Path(__file__).resolve().parents[3] / "src/assets/workers/index_assets/models.py"
    tree = ast.parse(source.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "AssetIndexDocument":
            return {s.target.id for s in node.body if isinstance(s, ast.AnnAssign)}
    raise AssertionError("AssetIndexDocument not found")


def test_the_asset_catalog_offers_only_fields_the_document_builder_writes():
    # ``doc_seq`` is written by the gateway, not the builder; the system fields are not offered.
    top_level = {field_id.split(".")[0] for field_id in ASSET.fields}
    assert top_level <= _asset_document_fields()


@pytest.mark.parametrize("field_id", ["media_type", "media_format", "editorial_content_type"])
def test_fields_the_builder_never_writes_are_not_offered(field_id):
    assert field_id not in ASSET.fields


@pytest.mark.parametrize(
    ("catalog", "field_id", "path", "type_"),
    [
        (ASSET, "asset_type", "asset_type", FieldType.KEYWORD),
        (ASSET, "format", "format", FieldType.KEYWORD),
        (ASSET, "tags", "tags.keyword", FieldType.KEYWORD),
        (ASSET, "title", "title.keyword", FieldType.KEYWORD),
        (ASSET, "entity_names", "entity_names.keyword", FieldType.KEYWORD),
        (ASSET, "created_at", "created_at", FieldType.DATE),
        (ASSET, "provenance.written_at", "provenance.written_at", FieldType.DATE),
        (ASSET, "audio_dialogue", "audio_dialogue", FieldType.BOOLEAN),
        (ASSET, "hold_count", "hold_count", FieldType.INTEGER),
        (ASSET, "rendition_bit_rates", "rendition_bit_rates", FieldType.INTEGER),
        (
            ASSET,
            "metadata.technical.video.frame_rate",
            "metadata.technical.video.frame_rate",
            FieldType.FLOAT,
        ),
        (
            ASSET,
            "metadata.technical.video.width",
            "metadata.technical.video.width",
            FieldType.INTEGER,
        ),
        (ENTITY, "entity_type_id", "entity_type_id", FieldType.KEYWORD),
        (ENTITY, "name", "name.keyword", FieldType.KEYWORD),
        (ENTITY, "aliases", "aliases.keyword", FieldType.KEYWORD),
        (ENTITY, "confidence", "confidence", FieldType.FLOAT),
        (ENTITY, "asset_count", "asset_count", FieldType.INTEGER),
        (ENTITY, "updated_at", "updated_at", FieldType.DATE),
    ],
)
def test_expected_fields_and_physical_paths(catalog, field_id, path, type_):
    field = catalog.get(field_id)
    assert field is not None, field_id
    assert (field.path, field.type) == (path, type_)


@pytest.mark.parametrize(
    "field_id",
    [
        # system and index plumbing
        "tenant_id",
        "doc_id",
        "doc_seq",
        "rev",
        "indexed_at",
        "document_kind",
        # access envelope and the legacy collection field
        "access.collection_ids",
        "access.project_ids",
        "access.classification",
        "collection_ids",
        # text without an exact subfield
        "description",
        "search_text",
        "extension_text",
        # nested, flat_object and disabled objects
        "representations",
        "representations.video.width",
        "metadata_fields",
        "external_ids",
        "provenance.produced_by",
        "relationships",
        # not indexed
        "proxy_path",
        "thumbnail_path",
        # segment-only
        "segment_id",
    ],
)
def test_hidden_fields_are_not_in_any_catalog(field_id):
    assert ASSET.get(field_id) is None
    assert ENTITY.get(field_id) is None


def test_no_text_field_without_a_keyword_subfield_leaks_in():
    for catalog in (ASSET, ENTITY):
        for field in catalog.fields.values():
            assert field.path == field.field_id or field.path == f"{field.field_id}.keyword"


def test_operators_follow_the_field_type():
    assert ASSET.get("asset_type").operators == {LeafOp.IN, LeafOp.EXISTS}
    assert ASSET.get("created_at").operators == {LeafOp.RANGE, LeafOp.EXISTS}
    assert ASSET.get("hold_count").operators == {LeafOp.IN, LeafOp.RANGE, LeafOp.EXISTS}
    assert ASSET.get("audio_dialogue").operators == {LeafOp.IN, LeafOp.EXISTS}
    assert ENTITY.get("confidence").operators == {LeafOp.RANGE, LeafOp.EXISTS}


def test_catalogs_are_sorted_and_cached():
    assert list(ASSET.fields) == sorted(ASSET.fields)
    assert rule_catalog(RuleTarget.ASSET) is ASSET


def test_a_rule_naming_a_hidden_field_is_rejected_against_the_real_catalog():
    raw = {
        "schemaVersion": 1,
        "target": "asset",
        "match": {"field": "access.collection_ids", "op": "in", "value": ["x"]},
    }
    with pytest.raises(Exception) as exc:
        validate_rule_document(raw, ASSET)
    assert "UNKNOWN_FIELD" in str(exc.value)
