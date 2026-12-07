"""The reserved access envelope written onto search projection documents.

Plan C.5: these dimensions are WRITTEN and never filtered on in V1, so a future
per-document policy consumer needs neither a mapping change nor a backfill.
``ENFORCED_ACCESS_DIMENSIONS`` in the search domain is the only thing the query
builder consults, which is what stops an always-empty envelope from silently
reading as "authorized".

Lives in the domain layer because BOTH indexers must produce a byte-identical
envelope. ``index_assets`` and ``index_segments`` are packaged as separate Lambdas
from their own directories (``entry="backend/src/assets/workers/index_*"``), so
neither can import the other at runtime — a helper in one worker is unreachable
from the other. They do share the ``domain-assets`` layer, so this is the only
place a single definition can serve both. The alternative, a copy per worker, is
how the two sides drifted into disagreeing about the field in the first place.

Pure Python by construction: no AWS imports, per the domain layer rule.
"""

from __future__ import annotations

__all__ = ["build_access_envelope"]


def build_access_envelope(
    *,
    projects: list | None = None,
    collections: list | None = None,
) -> dict:
    """Build the access envelope, keyed as the content-index MAPPING declares it.

    Keys matter more than they look. ``access`` in ``contracts/indexes/assets.baseline.json``
    declares exactly ``space_ids``, ``project_ids``, ``collection_ids``, ``classification``
    and ``policy_version``, and every kind's root is ``dynamic: false`` — so any OTHER key written
    inside ``access`` lands in ``_source`` and is never indexed. A plausible-looking
    envelope with the wrong names produces a field that exists on the document,
    cannot be queried on any dimension, and looks populated to whoever reads a hit.

    Empty values are omitted rather than written as ``[]``/``None``: an absent
    dimension and an explicitly-empty one are different claims about an asset, and
    only the former is true today.

    ``classification`` is no longer written: assets have no sensitivity level (assets
    redesign decision). ``space_ids``, ``classification`` and ``policy_version`` are never written — no space concept exists
    on an asset and no policy engine stamps a version. They stay mapped-but-absent
    so the day one arrives is a write change, not a mapping migration.
    """
    envelope: dict = {}
    if projects:
        envelope["project_ids"] = list(projects)
    if collections:
        envelope["collection_ids"] = list(collections)
    return envelope
