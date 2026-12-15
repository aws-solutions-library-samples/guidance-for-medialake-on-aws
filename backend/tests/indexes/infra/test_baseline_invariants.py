"""The document-shape facts the query paths depend on, held on the content-index baselines.

These were pinned on the shared search projections, whose mappings the baselines were lifted
from. The projections are gone, so the facts are held where the mappings now live: a field
that changed shape here would silently stop matching a clause that still compiles.
"""

from __future__ import annotations

import pytest
from infra import content_index_baselines as baselines

from shared_utilities.content_mapping import Family


def _kind(family: str, kind: str) -> dict:
    return baselines.baseline(family)["kinds"][kind]["mappings"]


def _props(family: str, kind: str) -> dict:
    return _kind(family, kind)["properties"]


_KINDS = [("assets", "asset"), ("assets", "segment"), ("entities", "entity")]


@pytest.mark.parametrize(("family", "kind"), _KINDS + [("entities", "relationship")])
def test_no_kind_is_dynamically_mapped(family, kind):
    assert _kind(family, kind)["dynamic"] is False


@pytest.mark.parametrize(("family", "kind"), _KINDS)
def test_every_kind_carries_tenant_kind_and_the_unique_tiebreak(family, kind):
    props = _props(family, kind)
    for field in ("tenant_id", "document_kind", "doc_id"):
        assert props[field]["type"] == "keyword", field


@pytest.mark.parametrize(("family", "kind"), _KINDS)
def test_metadata_is_an_explicit_non_dynamic_container(family, kind):
    metadata = _props(family, kind)["metadata"]
    assert metadata["dynamic"] is False


def test_the_union_has_one_metadata_root_and_no_conflicting_shared_field():
    """Kinds share one physical index, so a shared field must have one shape."""
    for family in (Family.ASSETS, Family.ENTITIES):
        kinds = baselines.baseline(family)["kinds"]
        seen: dict[str, str] = {}
        for spec in kinds.values():
            for name, field in spec["mappings"]["properties"].items():
                shape = field.get("type") or "object"
                assert seen.setdefault(name, shape) == shape, (family, name)


@pytest.mark.parametrize("kind", ["asset", "segment"])
def test_entity_links_are_bare_keywords(kind):
    props = _props("assets", kind)
    for field in ("entity_ids", "entity_ids_direct", "entity_types", "entity_types_direct"):
        assert props[field] == {"type": "keyword"}, field


def test_representations_are_nested_so_one_track_answers_one_probe():
    assert _props("assets", "asset")["representations"]["type"] == "nested"


def test_a_bare_keyword_and_a_text_field_differ_which_no_rule_can_derive():
    props = _props("assets", "asset")
    assert props["collection_ids"]["type"] == "keyword" and "fields" not in props["collection_ids"]
    assert props["tags"]["type"] == "text"
    assert props["tags"]["fields"]["keyword"]["type"] == "keyword"


def test_entity_identifiers_are_text_plus_keyword():
    """Keyword-only would break `nm0000123` matching `imdb:nm0000123`."""
    props = _props("entities", "entity")
    for name in ("name", "aliases", "external_id_values"):
        assert props[name]["type"] == "text", name
        assert "keyword" in props[name]["fields"], name


def test_entity_lifecycle_and_relationship_facets_are_keywords():
    props = _props("entities", "entity")
    for field in ("lifecycle_state", "identity_kind", "related_edges", "relationship_types"):
        assert props[field]["type"] == "keyword", field
    assert props["metadata_fields"]["type"] == "nested"


def test_segments_carry_status_under_the_asset_plane_name():
    assert _props("assets", "segment")["status"]["type"] == "keyword"
    assert "asset_status" not in _props("assets", "segment")


@pytest.mark.parametrize(("family", "kind"), _KINDS)
def test_no_kind_maps_is_latest_version(family, kind):
    assert "is_latest_version" not in _props(family, kind)


def test_relationship_documents_keep_edge_metadata_off_the_metadata_root():
    props = _props("entities", "relationship")
    assert props["edge_metadata"] == {"enabled": False, "type": "object"}
    assert "metadata" not in props
    assert props["predicates"]["type"] == "flat_object"
    assert props["source_search_text"]["type"] == "text"
