"""Every shipped link writer sends only metadata keys its relationship type accepts.

The Entity Service refuses a link whose metadata carries a key the relationship type does not
declare (and that is not a platform key): a typo such as ``rol`` for ``role`` used to be stored
silently and show an empty Role cell. The refusal is right, and it means a shipped pipeline,
preset or node that sends an undeclared key would fail at run time, after the work it follows
has been paid for.

This walks every shipped file that configures a link writer (pipeline bodies, node presets,
node fixtures) and checks the keys of each link against the SHIPPED relationship types. A
writer that builds its metadata in code is checked by the test of that code
(``reconcile-live-partition``, ``summarize-live-interview``, ``assign-asset-faces``), which
uses the same helper.
"""

from __future__ import annotations

import pytest
from _link_contract import (
    declared_keys,
    illegal_keys,
    platform_keys,
    shipped_link_writers,
)

_WRITERS = shipped_link_writers()


def test_the_walk_finds_the_writers():
    """Guards the guard: a walk that finds nothing would pass every case below vacuously."""
    with_keys = {(rel, key) for _file, _where, rel, keys in _WRITERS for key in keys}
    assert len(_WRITERS) > 50
    assert ("has-participant", "speakerId") in with_keys
    assert ("mentions", "itemKind") in with_keys
    assert ("contains-scene", "occursAt") in with_keys


def test_the_platform_keys_are_the_anchors_the_platform_reads():
    """The set is small and named; a key added to it is a decision, so it is pinned."""
    assert platform_keys() == {
        "startDate",
        "endDate",
        "startTime",
        "endTime",
        "parts",
        "guestStartTime",
        "positionIdentity",
        "sourceAssetId",
        "hourAssetId",
        "live",
        "confidence",
        "evidenceModality",
    }


def test_no_platform_key_has_a_snake_case_twin():
    """One spelling per key: a ``start_time`` is a typo, not an alias."""
    assert not [key for key in platform_keys() if "_" in key]


@pytest.mark.parametrize(
    ("file", "where", "relationship_type", "keys"),
    [pytest.param(*row, id=f"{row[0]}{row[1]}") for row in _WRITERS],
)
def test_the_link_sends_only_keys_its_type_accepts(file, where, relationship_type, keys):
    assert relationship_type in declared_keys(), (
        f"{file}{where} writes a '{relationship_type}' link, which no shipped relationship "
        "type declares"
    )
    illegal = illegal_keys(relationship_type, keys)
    assert not illegal, (
        f"{file}{where} sends {illegal} on a '{relationship_type}' link; the type accepts "
        f"{sorted(declared_keys()[relationship_type] | platform_keys())}. Declare the field "
        "on the relationship type, or stop sending it."
    )
