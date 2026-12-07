"""Derive the ⭑ original marker from representation creation provenance.

Pure read-time derivation — nothing is persisted. The rep that "came across from
the connector" is identified by ``produced_by.kind == "connector_run"``, which
``register_new_asset`` has stamped on the intake-minted representation since day
one and which ``reclassify_representation`` never touches. That makes the marker
stable across zero-copy promotes, while ``classifiedAs`` tracks *current*
purposes so a promoted rep reads e.g. "classified as original".

The epic's fallback AC (persisted flag at connector registration) is therefore
moot: rep-level creation provenance IS recorded.

A watched source's first renditions snapshot retires its intake representation and
moves the asset's identity location onto the identity rendition, and a
derived asset's own store Source is a ``derived_source`` rendition: so the anchor falls
back to the rendition holding the identity location, then to a ``derived_source``
rendition, and the marker sits on exactly that representation.
"""

from __future__ import annotations

from domain.purposes import SOURCE_ORIGINAL
from domain.source_renditions import PRODUCED_BY_DERIVED_SOURCE, is_rendition

_CONNECTOR_RUN = "connector_run"


def _identity_location(rep: dict) -> dict | None:
    """The asset's identity location when this representation holds it."""
    for comp in rep.get("components") or []:
        for loc in comp.get("locations") or []:
            if loc.get("identity"):
                return loc
    return None


def _is_anchor_rendition(rep: dict) -> bool:
    """A rendition that stands for the asset's source: the identity rendition, or a
    derived asset's own store Source (``derived_source``)."""
    if not is_rendition(rep):
        return False
    kind = (rep.get("produced_by") or {}).get("kind")
    return _identity_location(rep) is not None or kind == PRODUCED_BY_DERIVED_SOURCE


__all__ = [
    "derive_original_source",
    "select_tier1_representation",
    "tier1_technical",
]


def select_tier1_representation(reps: list[dict]) -> dict | None:
    """The representation that supplies the asset's **Tier 1** technical facts.

    The anchor is **creation provenance** —
    ``produced_by.kind == "connector_run"`` — and nothing else.

    **Why not the ``source_original`` purpose**, which is what the index worker
    used before this change: purposes are **mutable**. They get promoted
    (``source_original`` → ``+original``), there is a
    ``RepresentationPurposesChanged`` event for exactly that, and
    ``assert_reclassify_allowed`` polices which promotions are legal. A
    purpose-anchored Tier 1 would therefore silently change *which representation
    supplies the asset's technical facts* the first time anyone promoted a rep —
    a change nobody asked for, with no event describing it, discovered as "the
    asset's format changed on its own".

    **Why there is no "first representation" fallback**, which the previous
    implementation had: a **derived** representation must never contribute to
    Tier 1. That is the anti-rollup rule from the other end — a proxy downmixed
    to 44.1 kHz must not make the asset appear to *have* 44.1 kHz audio. With a
    first-rep fallback, an asset whose intake rep was somehow absent would take
    its facts from whichever rep happened to sort first, which on a
    pipeline-heavy asset is a proxy.

    Returns ``None`` when no connector-intake representation exists. That is the
    honest answer, and it is safe: a filter on a **missing** field matches
    nothing, so such an asset simply does not appear in a format facet rather
    than appearing under a proxy's format.

    Every representation's own facts live in **Tier 2**, addressed by
    ``(representation_id, component_id, track_type, stream_order)`` — so nothing
    is lost by refusing to roll a derived rep up.
    """
    for rep in reps or []:
        produced_by = rep.get("produced_by") or {}
        if produced_by.get("kind") == _CONNECTOR_RUN:
            return rep
    # After the first renditions snapshot no intake representation exists: the rendition
    # holding the identity location is the source's own media, then (a derived asset)
    # its own store Source. Neither is ever a derived (Media Lake-made) representation.
    for rep in reps or []:
        if is_rendition(rep) and _identity_location(rep) is not None:
            return rep
    for rep in reps or []:
        if is_rendition(rep) and (rep.get("produced_by") or {}).get("kind") == (
            PRODUCED_BY_DERIVED_SOURCE
        ):
            return rep
    return None


def tier1_technical(reps: list[dict]) -> dict:
    """The asset's Tier 1 technical facts: the source original's, as they become known.

    Not "the facts known at registration" — registration writes only ``format``
    (``registration_service.py``) and the probe supplies the rest later. Reading
    this at any moment returns what is known *then*, which is why
    ``provenance.probe`` is unversioned: it records the run, not the content.

    ``{}`` when there is no connector-intake representation, for the reason in
    :func:`select_tier1_representation`.
    """
    rep = select_tier1_representation(reps)
    if rep is None:
        return {}
    return dict(rep.get("technical") or {})


def _classified_as(purposes: list[str]) -> str | None:
    """Display classification: the first non-``source/original`` purpose, else it.

    Purposes are service-ordered by the registry's declaration order (see
    ``domain.purposes.order_purposes``), so "first non-source/original" is the most
    meaningful promoted purpose: a producer-declared ``["master/preservation"]``
    reads ``master/preservation``, while an unpromoted intake rep reads
    ``source/original``.

    Returned raw. The frontend humanizes it for display — the labels live in one
    place there (``shared/utils/purpose.ts``) rather than being invented per field.
    """
    for purpose in purposes:
        if purpose != SOURCE_ORIGINAL:
            return purpose
    return SOURCE_ORIGINAL if SOURCE_ORIGINAL in purposes else None


def derive_original_source(rep: dict, *, asset_connector_id: str | None = None) -> dict | None:
    """Return ``{provider, connector_id, classified_as}`` for the connector-intake rep, else None.

    Also for the rendition that holds the asset's identity location, and a derived
    asset's ``derived_source`` rendition, with ``provider`` and ``connector_id`` from
    the identity location.

    ``provider``/``connector_id`` prefer the intake-stamped location (the only
    location ever written with ``connector_id``, at connector registration);
    legacy rows without it fall back to the first location's provider plus the
    asset-core ``connector_id``.
    """
    produced_by = rep.get("produced_by") or {}
    if produced_by.get("kind") != _CONNECTOR_RUN:
        if not _is_anchor_rendition(rep):
            return None
        identity = _identity_location(rep) or {}
        return {
            "provider": identity.get("provider") or "source",
            "connector_id": identity.get("connector_id")
            or produced_by.get("connector_id")
            or asset_connector_id,
            "classified_as": _classified_as(list(rep.get("purposes", []))),
        }

    provider: str | None = None
    connector_id: str | None = None
    first_provider: str | None = None
    for comp in rep.get("components", []):
        for loc in comp.get("locations", []):
            if first_provider is None and loc.get("provider"):
                first_provider = loc["provider"]
            if loc.get("connector_id"):
                provider = loc.get("provider")
                connector_id = loc["connector_id"]
                break
        if connector_id:
            break

    return {
        "provider": provider or first_provider,
        "connector_id": connector_id or asset_connector_id,
        "classified_as": _classified_as(list(rep.get("purposes", []))),
    }
