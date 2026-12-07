"""The ``index_assets`` rule's detail-type list must equal the Asset Service's events.

``constants._services.assets.AssetService.INDEX_DETAIL_TYPES`` is a CDK-side copy of the
detail-types ``backend/src/assets/domain/events.py`` emits (CDK cannot import the domain).
The rule used to match every event on ``media-lake.assets``; narrowing it to a list means
a NEW event the domain starts emitting is silently never indexed unless the list grows
with it. This test parses the domain module and asserts: every emitted detail-type is
either in the rule's list or in the excluded list with its reason, and nothing in either
list is a name the domain does not emit.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_EVENTS = _REPO / "backend" / "src" / "assets" / "domain" / "events.py"
_LAYER = _REPO / "layers" / "shared-utilities" / "python"


@pytest.fixture(scope="module")
def emitted_detail_types() -> frozenset[str]:
    """Every detail-type the assets domain can publish, parsed from its source."""
    sys.path.insert(0, str(_LAYER))
    from shared_utilities.event_constants import EventTypes

    src = _EVENTS.read_text(encoding="utf-8")
    names = set(re.findall(r'detail_type: str = field\(default="(\w+)"', src))
    for const in re.findall(r"detail_type: str = field\(default=EventTypes\.(\w+)", src):
        names.add(getattr(EventTypes, const))
    # make_metadata_event's kind -> detail-type table
    for const in re.findall(r'"\w+": EventTypes\.(\w+),', src):
        names.add(getattr(EventTypes, const))
    # Published with publish_detail rather than a dataclass (the window announcer).
    names.add(EventTypes.MEDIA_WINDOW_READY)
    return frozenset(names)


def test_the_domain_module_resolves() -> None:
    assert _EVENTS.is_file(), _EVENTS


def test_every_emitted_detail_type_is_routed_or_excluded_with_a_reason(
    emitted_detail_types,
) -> None:
    from constants import AssetService

    routed = set(AssetService.INDEX_DETAIL_TYPES)
    excluded = set(AssetService.INDEX_EXCLUDED_DETAIL_TYPES)
    assert not (routed & excluded), routed & excluded
    unrouted = emitted_detail_types - routed - excluded
    assert not unrouted, (
        f"{sorted(unrouted)} are emitted by backend/src/assets/domain/events.py but neither "
        "routed to index_assets nor excluded with a reason in AssetService"
    )
    phantom = (routed | excluded) - emitted_detail_types
    assert not phantom, f"{sorted(phantom)} are listed in AssetService but never emitted"


def test_the_window_and_redaction_events_are_excluded() -> None:
    from constants import AssetService

    assert "MediaWindowReady" in AssetService.INDEX_EXCLUDED_DETAIL_TYPES
    assert "SegmentsRedacted" in AssetService.INDEX_EXCLUDED_DETAIL_TYPES


def test_the_routed_list_is_sorted_and_unique() -> None:
    from constants import AssetService

    routed = list(AssetService.INDEX_DETAIL_TYPES)
    assert routed == sorted(set(routed))
