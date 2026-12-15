"""The publish event fits EventBridge with a maximal presentation — with headroom.

The bounds on :class:`api.models.BlockPresentationRequest` (strings ≤256,
pointer lists ≤32×128) exist for exactly one systemic reason: EventBridge caps
an event detail at 256KB, ``BlockVersionPublished`` already carries the
physical mapping and the field-id map, and ``_announce_publish`` deliberately
swallows emission failures (a publish that succeeded must not 5xx). So an
oversized event does not error anywhere — the type catalog and the search
mapping just silently never refresh, two services away.

This test is the headroom pin for the fields that ARE bounded: a
maximal-bounded presentation plus a generously large major (200 fields with
real mappings) must serialize WELL under the cap. If a future field pushes past
the threshold, this fails the build instead of a tenant's deploy — the same
discipline as the ``MAX_SYSTEM_CATALOG_SIZE`` headroom test, which exists
because an unpaged read bit this codebase once already.

``levels`` is the one field with no per-field bound — ``list[dict[str, Any]]``,
arbitrary values, unlimited depth — so the per-field rules alone never made the
event safe. A whole-presentation BYTE BUDGET
(``domain.presentation.assert_presentation_within_budget``) is the backstop: it is
shape-agnostic, so it bounds ``levels`` today and any field added later. The last
two rows measure what the per-field bounds buy and prove the budget refuses a
payload that would otherwise breach the cap silently.

"""

from __future__ import annotations

import json
from dataclasses import asdict

import pytest
from domain.events import BlockPresentationUpdated, BlockVersionPublished
from domain.field_summary import within_budget

#: EventBridge's hard cap on an event detail.
_EVENTBRIDGE_DETAIL_LIMIT = 256 * 1024

#: The build fails at 75% of the cap, not at 100%: the remaining quarter is the
#: envelope, growth, and the difference between "fits today" and "fits".
_HEADROOM_LIMIT = int(_EVENTBRIDGE_DETAIL_LIMIT * 0.75)


def _maximal_presentation() -> dict:
    """Every field at its bound (the shapes the request model admits)."""
    return {
        "group": "g" * 256,
        "group_order": 2**31,
        "order": 2**31,
        "icon": "i" * 256,
        "color": "c" * 256,
        "levels": [
            {"value": f"level-{i}", "label": "l" * 64, "color": "sky", "order": i}
            for i in range(16)
        ],
        "color_by": "f" * 128,
        "plural_display_name": "p" * 256,
        "title_field": "t" * 128,
        "subtitle_field": "s" * 128,
        "thumbnail_field": "k" * 128,
        "list_columns": [f"{'c' * 120}{i:04d}" for i in range(32)],
        "facet_order": [f"{'f' * 120}{i:04d}" for i in range(32)],
    }


def _large_mapping(field_count: int) -> tuple[dict, list[str], dict[str, str]]:
    """A mapping/queryable/field-id trio far past any shipped block (max is ~30 fields)."""
    names = [f"field{'N' * 40}{i:04d}" for i in range(field_count)]
    mapping = {
        "properties": {
            name: {"type": "text", "fields": {"keyword": {"type": "keyword"}}} for name in names
        }
    }
    return mapping, names, {name: f"fld-{'0' * 28}{i:04d}" for i, name in enumerate(names)}


def _summary_at_budget() -> list[dict]:
    """The largest field summary ``within_budget`` keeps: one entry at a time until the next
    would not fit."""
    summary: list[dict] = []
    for i in range(10_000):
        candidate = summary + [
            {
                "name": f"field{'N' * 40}{i:04d}",
                "display_name": "d" * 128,
                "type": "enum",
                "allowed_values": [f"value-{'v' * 24}{j:02d}" for j in range(16)],
                "required": False,
                "editable": True,
                "system_defined": False,
            }
        ]
        if within_budget(candidate) is None:
            return summary
        summary = candidate
    raise AssertionError("the budget never closed")


def test_a_maximal_publish_event_fits_with_headroom() -> None:
    mapping, queryable, field_ids = _large_mapping(200)
    event = BlockVersionPublished(
        block_id="blk-" + "0" * 36,
        tenant_id="tenant-" + "0" * 36,
        namespace="entity." + "n" * 120,
        major=999,
        plane="asset",
        mapping=mapping,
        queryable_fields=queryable,
        field_ids=field_ids,
        scope="entity",
        display_name="d" * 256,
        presentation=_maximal_presentation(),
        relationship={},
        key_policy=["k" * 128] * 8,
        # The field summary at its byte budget — the most a publish can carry,
        # because a larger one is dropped before emission.
        fields=_summary_at_budget(),
        content_hash="h" * 64,
        updated_at="2026-09-08T00:00:00+00:00",
    )
    size = len(json.dumps(asdict(event)).encode("utf-8"))
    assert size < _HEADROOM_LIMIT, (
        f"a maximal BlockVersionPublished serializes to {size} bytes — past the "
        f"{_HEADROOM_LIMIT}-byte headroom threshold ({_EVENTBRIDGE_DETAIL_LIMIT} hard cap). "
        "Emission failure is swallowed by design, so past the cap the type catalog silently "
        "never refreshes. Tighten the presentation bounds or page the mapping."
    )


def test_a_maximal_presentation_update_event_fits_with_headroom() -> None:
    """The PATCH event carries TWO presentations (previous + new) — both maximal here."""
    event = BlockPresentationUpdated(
        block_id="blk-" + "0" * 36,
        tenant_id="tenant-" + "0" * 36,
        namespace="entity." + "n" * 120,
        scope="entity",
        display_name="d" * 256,
        status="active",
        presentation=_maximal_presentation(),
        previous_presentation=_maximal_presentation(),
        updated_at="2026-09-08T00:00:00+00:00",
        performed_by="u" * 64,
    )
    size = len(json.dumps(asdict(event)).encode("utf-8"))
    assert size < _HEADROOM_LIMIT, (
        f"a maximal BlockPresentationUpdated serializes to {size} bytes — past the "
        f"{_HEADROOM_LIMIT}-byte headroom threshold."
    )


# ---------------------------------------------------------------------------
# The residual: `levels` is NOT bounded, so the guarantee above is conditional
# ---------------------------------------------------------------------------


def test_the_bounded_fields_are_a_small_fraction_of_the_budget() -> None:
    """What the bounds above actually buy, stated as a number rather than implied.

    Every presentation field the request model bounds — strings ≤256, pointer lists
    ≤32×128 — is a fixed, small cost. Pinning it keeps the two rows above meaningful: if a
    future field made the bounded half dominate the budget, this fails first and says so.
    """
    presentation = _maximal_presentation()
    without_levels = {k: v for k, v in presentation.items() if k != "levels"}
    bounded = len(json.dumps(without_levels).encode("utf-8"))
    assert bounded < _EVENTBRIDGE_DETAIL_LIMIT // 8, (
        f"the bounded presentation fields consume {bounded} bytes, more than an eighth of "
        f"the {_EVENTBRIDGE_DETAIL_LIMIT}-byte cap — the bounds are no longer cheap"
    )


def test_levels_cannot_reach_the_cap_because_the_budget_refuses_it_first() -> None:
    """The residual this module used to only *record* is now closed at the edge.

    ``levels`` still has no per-field bound — it is ``list[dict[str, Any]]``, so its
    values are arbitrary and its depth unlimited — and a payload of this size genuinely
    would breach the EventBridge cap, silently, because ``_announce_publish`` swallows
    emission errors so a publish that succeeded cannot 5xx. What changed is that such a
    presentation can no longer be STORED: ``assert_presentation_within_budget`` refuses it
    on create and on the MERGED record at PATCH, so it never reaches an event.

    Both halves are asserted, because either alone is misleading: the payload really is
    over the cap (so the risk was real), and the validator really does refuse it (so the
    risk is handled). Route-level behaviour is pinned by ``TestThePresentationSizeBudget``
    in ``tests/schema/api/test_blocks_routes.py``.
    """
    from domain.errors import SchemaValidationError
    from domain.presentation import (
        MAX_LEVEL_ENTRIES,
        Presentation,
        assert_presentation_within_budget,
    )

    oversized = _maximal_presentation()
    # Deliberately WITHIN the contracted 64-entry ceiling. An earlier form of this test
    # used 1200 entries, which tripped the COUNT bound first — so it raised, passed, and
    # proved nothing about the byte budget it claimed to be testing. Size comes from the
    # entry values instead, which is also the realistic shape: `levels` values are
    # `Any`, so one entry can be arbitrarily large however few there are.
    oversized["levels"] = [
        {"value": f"level-{i}", "label": "l" * 2400, "color": "sky", "order": i}
        for i in range(MAX_LEVEL_ENTRIES)
    ]
    event = BlockPresentationUpdated(presentation=oversized, previous_presentation=oversized)
    size = len(json.dumps(asdict(event)).encode("utf-8"))
    assert size > _EVENTBRIDGE_DETAIL_LIMIT, (
        "the payload must genuinely exceed the cap, or the guard below proves nothing"
    )

    # Matched on the byte bound's wording, so a future edit that pushes this back over the
    # entry ceiling fails here instead of passing for the wrong reason again.
    with pytest.raises(SchemaValidationError, match="serializes to"):
        assert_presentation_within_budget(Presentation(**oversized))
