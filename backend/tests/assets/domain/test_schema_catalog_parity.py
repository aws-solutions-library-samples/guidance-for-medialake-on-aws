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


def test_every_media_type_has_exactly_one_profile() -> None:
    """``AssetCore.asset_type`` is an unconstrained ``str``; the profile axis is what enforces
    the enum, so a drift would let an asset resolve to no profile."""
    profiles = _manifest("profiles.json")["profiles"]
    values = [p["axis_value"] for p in profiles if p["axis"] == "mediaType"]
    assert sorted(values) == sorted(m.value for m in MediaType)


@pytest.mark.parametrize("namespace", sorted(_FACET_TO_PINSET))
def test_each_embedded_facet_has_as_many_fields_as_its_pin_set(namespace: str) -> None:
    """Count rather than names: the pin sets are wire paths and the catalog holds canonical
    names. A count mismatch means a tag was added or dropped on one side only."""
    blocks = {b["namespace"]: b for b in _manifest("blocks.json")["blocks"]}
    pinned = PLATFORM_PIN_SETS[_FACET_TO_PINSET[namespace]]
    assert len(blocks[namespace]["field_ids"]) == len(pinned)
