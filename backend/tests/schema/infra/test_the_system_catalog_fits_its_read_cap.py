"""The seeded catalog fits inside the cap that reads it unpaged.

`_list_with_system` reads the SYSTEM partition **unpaged**, bounded by
`MAX_SYSTEM_CATALOG_SIZE`. That bound is a guard against a runaway seed turning a list read
into a full-partition scan, and it is not a target — but the failure when the catalog outgrows
it is silent in the worst way:

* the list route returns the first `MAX_SYSTEM_CATALOG_SIZE` system records,
* and reports `hasMore: false` — so a client that pages correctly is told there is nothing more,
* while **point reads keep working**, because `get_field` is a direct read.

So a block referencing a truncated field resolves and validates perfectly, and the only symptom
is a field picker missing rows that nobody can explain. When the field catalog grew from 59 to
125 against a cap of 100, exactly 25 fields went invisible.

This turns the next occurrence into a build failure. Headroom rather than an exact bound,
because the cap exists to be slack — a catalog sitting one entry under it is already a problem.

Validates: the catalog growth that found this
"""

from __future__ import annotations

import pytest
from domain.catalog import CANONICAL_FIELDS
from infra.constants import MAX_SYSTEM_CATALOG_SIZE

#: How much slack the cap must retain. A catalog at 90% of it is one story away from silent
#: truncation, which is not a state worth shipping.
_HEADROOM = 0.5


def _canonical_counts() -> dict[str, int]:
    """Every record type the seeder writes into the SYSTEM partition, by count.

    Blocks, profiles and axes are read through the same unpaged path as fields, so each is
    subject to the same cap — fields is simply the one that got there first.
    """
    from domain import catalog

    counts = {"fields": len(CANONICAL_FIELDS)}
    for attr, label in (
        ("_BLOCK_IDS", "blocks"),
        ("_PROFILE_IDS", "profiles"),
    ):
        value = getattr(catalog, attr, None)
        if value is not None:
            counts[label] = len(value)
    return counts


@pytest.mark.parametrize("record_type", sorted(_canonical_counts()))
def test_the_catalog_fits_with_headroom(record_type: str) -> None:
    count = _canonical_counts()[record_type]
    ceiling = int(MAX_SYSTEM_CATALOG_SIZE * _HEADROOM)
    assert count <= ceiling, (
        f"the seeded {record_type} catalog holds {count} records against "
        f"MAX_SYSTEM_CATALOG_SIZE={MAX_SYSTEM_CATALOG_SIZE} (usable ceiling {ceiling} at "
        f"{_HEADROOM:.0%} headroom).\n"
        "The system partition is read UNPAGED, so past the cap the list route returns the first "
        "N and reports hasMore=false. Point reads still work, so the only symptom is a picker "
        "missing rows. Raise MAX_SYSTEM_CATALOG_SIZE in schema/infra/constants.py."
    )


def test_the_cap_is_above_the_field_catalog_at_all() -> None:
    """The bare version of the above, stated separately so the failure message is unambiguous
    when the headroom rule and the hard rule are both broken."""
    assert len(CANONICAL_FIELDS) < MAX_SYSTEM_CATALOG_SIZE, (
        f"{len(CANONICAL_FIELDS)} canonical fields against a cap of {MAX_SYSTEM_CATALOG_SIZE}: "
        f"{len(CANONICAL_FIELDS) - MAX_SYSTEM_CATALOG_SIZE} fields are INVISIBLE to every list "
        "read right now, while resolving correctly on a point read."
    )
