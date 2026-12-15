"""A shipped entity-view seed must not promise an ordering the section route rejects.

Three platform seeds authored ``relationshipProfile.sort`` on an EDGE field — person and
organization on ``year``, location on ``startDate``. The section route's whitelist is
exactly ``createdAt`` and ``title``, so the client dropped the sort and logged
"relationship sort field is not sortable server-side" on EVERY page load. A default
platform page was warning about itself, and the ordering the design specified (Appearances
& credits by Year desc) was never delivered — the table rendered in ``createdAt`` order.

The client's degrade is CORRECT and stays: passing the authored field would 400 and take
the whole section down, and applying the author's direction to ``createdAt`` instead would
be a fabricated ordering. What was wrong is the promise, not the handling of it.

## Why the fix is removal rather than making the sort work

``predicates`` is mapped ``flat_object`` (chosen so bounded, author-defined edge metadata
is term-filterable on dotted sub-fields without a mapping explosion). That type does not
support SORTING on its sub-fields, and the fields are author-defined, so they cannot be
statically mapped either. Delivering the authored ordering means giving up the property the
mapping was chosen for — a query-plane feature with a re-index, not a seed fix.

## Why this test exists rather than just the corrected bodies

The two halves live in different trees and neither imports the other: the seeds are catalog
resources under ``extensions/templates/``, the whitelist is
``entities/api/routes/section_common.py``. Nothing stopped them disagreeing, which is how
three shipped seeds came to name fields the route had never accepted. This reads BOTH, so
the next seed that authors an unhonourable sort fails here instead of on a deployed page.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from api.routes.section_common import SORT_FIELDS

#: Repo root from this file: backend/tests/entities/api/routes → up five.
_REPO_ROOT = Path(__file__).resolve().parents[5]
_SEED_ROOT = _REPO_ROOT / "extensions" / "templates" / "resources" / "entity-views"


def _seed_bodies() -> list[tuple[str, dict]]:
    """Every shipped entity-view seed body, as ``(resource@version, document)``."""
    bodies: list[tuple[str, dict]] = []
    for path in sorted(_SEED_ROOT.glob("*/*/body.json")):
        label = f"{path.parents[1].name}@{path.parent.name}"
        bodies.append((label, json.loads(path.read_text(encoding="utf-8"))))
    return bodies


def _relationship_sorts(document: dict) -> list[tuple[str, dict]]:
    """``(sectionId, sort)`` for every section that authors a relationship sort."""
    found: list[tuple[str, dict]] = []
    for section in document.get("sections") or []:
        if not isinstance(section, dict):
            continue
        profile = section.get("relationshipProfile")
        if isinstance(profile, dict) and isinstance(profile.get("sort"), dict):
            found.append((str(section.get("id")), profile["sort"]))
    return found


def test_the_seed_directory_was_actually_found():
    """Guards the path arithmetic. Every assertion below is vacuous on an empty glob."""
    bodies = _seed_bodies()
    assert bodies, f"no seed bodies under {_SEED_ROOT}"
    assert any(label.startswith("person-entity-view@") for label, _ in bodies)


@pytest.mark.parametrize(
    ("label", "document"), _seed_bodies(), ids=lambda v: v if isinstance(v, str) else ""
)
def test_every_authored_relationship_sort_names_a_field_the_route_accepts(label, document):
    """The whole point: a seed may only promise an ordering the section route can honor."""
    unhonourable = [
        (section_id, sort.get("field"))
        for section_id, sort in _relationship_sorts(document)
        if sort.get("field") not in SORT_FIELDS
    ]
    assert not unhonourable, (
        f"{label} authors a relationship sort the section route rejects: {unhonourable}. "
        f"parse_sort accepts only {sorted(SORT_FIELDS)}, so the client drops the sort and "
        "logs on every page load. Either widen the route (and this whitelist) or do not "
        "author the sort."
    )


def test_shipped_seeds_that_sort_sort_on_creation_order():
    """What the seeds that DO sort ask for — creation order, the one useful relationship
    sort the route can honour today.

    This file used to pin that no seed authored a sort at all, because the two orderings
    seeds had wanted (``year``, ``startDate``) are edge metadata the route cannot sort on.
    The OMC pages are the first seeds with a sort worth
    expressing inside the whitelist: ``createdAt`` ascending, which is SCRIPT order for
    scenes an import or a parser creates in script order, and calendar order for shoot
    days created as the schedule is. The parametrised test above stays the contract; this
    row records which ordering the seeds rely on, so a change of mind is visible here.
    """
    authored = {
        label: sorted({(sort.get("field"), sort.get("direction")) for _sid, sort in found})
        for label, document in _seed_bodies()
        if (found := _relationship_sorts(document))
    }
    assert authored, "no seed sorts any more; restore the 'no seed sorts' observation"
    for label, orderings in authored.items():
        assert orderings == [("createdAt", "asc")], (label, orderings)
