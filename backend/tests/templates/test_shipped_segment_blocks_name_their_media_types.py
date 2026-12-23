"""Every shipped segment-plane schema says which media types its lane applies to.

A segment lane with an empty ``appliesTo`` would show for every media type, including the
ones no pipeline writes it for. The template body carries ``appliesTo`` and the import passes
it to block create (the create body is everything the authored body holds except the version
keys), where it is validated by scope.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCHEMAS = _REPO / "extensions" / "templates" / "resources" / "schemas"
_MEDIA_TYPES = {
    "video", "audio", "image", "timed_text", "document",
    "project", "model", "data", "archive", "other",
}  # fmt: skip


def _segment_bodies() -> list[tuple[str, dict]]:
    found = []
    for path in sorted(_SCHEMAS.glob("*/*/body.json")):
        body = json.loads(path.read_text(encoding="utf-8"))
        if body.get("plane") == "segment":
            found.append((path.parent.parent.name, body))
    return found


_BODIES = _segment_bodies()


def test_the_scan_found_the_shipped_segment_blocks() -> None:
    assert len(_BODIES) >= 20


@pytest.mark.parametrize(("name", "body"), _BODIES, ids=[n for n, _ in _BODIES])
def test_a_segment_block_names_its_media_types(name: str, body: dict) -> None:
    applies_to = body.get("appliesTo")
    assert applies_to, f"{name} declares no appliesTo"
    assert set(applies_to) <= _MEDIA_TYPES, (name, applies_to)


def test_the_import_sends_applies_to_with_the_create_not_the_version() -> None:
    from templates.infra.destinations import DESTINATION_SPECS

    spec = DESTINATION_SPECS["schemas"]
    assert "appliesTo" not in spec.seed_body_fields
    assert "appliesTo" not in spec.update_body_fields
