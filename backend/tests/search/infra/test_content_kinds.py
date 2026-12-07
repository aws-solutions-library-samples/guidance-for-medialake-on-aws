"""Where each search channel reads: one kind of the tenant's content index."""

from __future__ import annotations

from pathlib import Path

import pytest
from infra import content_kinds as ck

from shared_utilities.content_indexes import DocumentKind, Family

_T = "tnt_0000000000000001"
_CONTRACTS = Path(__file__).resolve().parents[4] / "contracts" / "indexes"


@pytest.mark.parametrize(
    ("projection", "family", "kind", "alias"),
    [
        ("asset", Family.ASSETS, DocumentKind.ASSET, f"assets_{_T}_read"),
        ("segment", Family.ASSETS, DocumentKind.SEGMENT, f"segments_{_T}_read"),
        ("entity", Family.ENTITIES, DocumentKind.ENTITY, f"entities_{_T}_read"),
    ],
)
def test_each_channel_reads_one_kind_through_the_tenant_read_alias(
    projection, family, kind, alias
) -> None:
    assert ck.kind_of(projection) == (family, kind)
    assert ck.read_index(projection, _T) == alias
    assert ck.projection_of_index(alias) == projection


def test_a_name_that_is_no_content_read_alias_maps_to_no_channel() -> None:
    assert ck.projection_of_index("asset-search-read") is None
    assert ck.projection_of_index("vectors_default_read") is None


def test_every_kind_has_exactly_one_channel() -> None:
    assert set(ck.PROJECTION_FOR_KIND) == set(ck.DOCUMENT_KINDS)
    assert sorted(ck.PROJECTION_FOR_KIND.values()) == sorted(ck.PROJECTION_IDS)


@pytest.mark.parametrize("family", ["assets", "entities"])
def test_the_bundled_baselines_equal_the_contracts(family: str) -> None:
    bundled = Path(ck.__file__).resolve().parent / "baselines" / f"{family}.baseline.json"
    assert bundled.read_text() == (_CONTRACTS / f"{family}.baseline.json").read_text()


def test_projected_fields_come_from_the_kinds_baseline() -> None:
    assert {"asset_id", "title"} <= ck.projected_fields("asset")
    assert "segment_id" in ck.projected_fields("segment")
    assert "entity_id" in ck.projected_fields("entity")
    # The relationship kind shares the entities index but is no channel's.
    assert "relationship_id" not in ck.projected_fields("entity")


def test_each_channel_id_is_its_document_kind() -> None:
    """The id IS the kind, so a channel id and a document's ``document_kind`` read alike."""
    assert (
        DocumentKind.ASSET.value,
        DocumentKind.SEGMENT.value,
        DocumentKind.ENTITY.value,
    ) == (ck.PROJECTION_ASSET, ck.PROJECTION_SEGMENT, ck.PROJECTION_ENTITY)
    for projection in ck.PROJECTION_IDS:
        assert ck.kind_of(projection)[1].value == projection
