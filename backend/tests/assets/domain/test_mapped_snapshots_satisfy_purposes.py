"""Every snapshot the TAMS mapper builds passes the renditions route's purpose invariants.

The mapper (``shared_utilities.tams.renditions``) and the route's check
(``domain.source_renditions.check_rendition_purposes``) live in different packages; a mapper
that hands a purpose to a descriptive rendition makes the route refuse every refresh with
``RENDITION_PURPOSES_INVALID``. This runs the route's check over each fixture shape.
"""

from __future__ import annotations

import pytest
from domain.source_renditions import check_rendition_purposes

from shared_utilities.tams import rendition_fixtures as fx
from shared_utilities.tams.renditions import read_snapshot

SHAPES = [
    *((name, build, {}) for name, build in fx.ALL_SHAPES.items()),
    ("ingesting_without_media-emptied", fx.ingesting_without_media, {"emptied": True}),
    (
        "ingesting_without_media-beside-stopped",
        fx.ingesting_without_media,
        {"beside_stopped": True},
    ),
    (
        "ingesting_without_media-emptied-beside-stopped",
        fx.ingesting_without_media,
        {"beside_stopped": True, "emptied": True},
    ),
]


@pytest.mark.parametrize(("build", "kwargs"), [s[1:] for s in SHAPES], ids=[s[0] for s in SHAPES])
def test_the_mapped_snapshot_passes_the_route_s_purpose_check(build, kwargs):
    client, w = build(**kwargs)
    snap = read_snapshot(client, w, now=fx.NOW)
    check_rendition_purposes(snap.renditions, snap.playing_external_id)
