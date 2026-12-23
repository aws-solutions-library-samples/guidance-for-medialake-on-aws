"""The asset service and the schema catalog agree on two closed vocabularies.

The schema catalog is data (``backend/src/schema/domain/catalog/*.json``), so this suite reads
it as data rather than importing the schema domain: both services claim a top-level
``domain`` package, so one interpreter cannot import both.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.embedded_pinsets import PLATFORM_PIN_SETS
from domain.models import MediaType

_CATALOG = Path(__file__).resolve().parents[3] / "src" / "schema" / "domain" / "catalog"

#: Embedded-standards facet namespace -> the pin-set key it mirrors.
_FACET_TO_PINSET = {
    "embedded.exif": "exif",
    "embedded.iptc": "iptc",
    "embedded.xmp": "xmp",
    "embedded.id3": "id3",
}


def _manifest(name: str) -> dict:
    return json.loads((_CATALOG / name).read_text(encoding="utf-8"))


def test_the_shared_media_type_values_equal_the_asset_enum() -> None:
    """``AssetCore.asset_type`` is an unconstrained ``str``; the schema service validates a
    block's ``applies_to`` against ``shared_utilities.media_types``, so a drift would let a
    block apply to a media type no asset can have, or miss one."""
    from shared_utilities.media_types import MEDIA_TYPE_VALUES

    assert set(MEDIA_TYPE_VALUES) == {m.value for m in MediaType}


def test_every_catalog_applies_to_names_a_real_media_type() -> None:
    values = {m.value for m in MediaType}
    for block in _manifest("blocks.json")["blocks"]:
        stray = set(block.get("applies_to", [])) - values
        assert not stray, (block["namespace"], sorted(stray))


@pytest.mark.parametrize("namespace", sorted(_FACET_TO_PINSET))
def test_each_embedded_facet_has_as_many_fields_as_its_pin_set(namespace: str) -> None:
    """Count rather than names: the pin sets are wire paths and the catalog holds canonical
    names. A count mismatch means a tag was added or dropped on one side only."""
    blocks = {b["namespace"]: b for b in _manifest("blocks.json")["blocks"]}
    pinned = PLATFORM_PIN_SETS[_FACET_TO_PINSET[namespace]]
    assert len(blocks[namespace]["field_refs"]) == len(pinned)
