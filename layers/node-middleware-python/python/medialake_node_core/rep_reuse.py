"""Decide whether an identity-addressed derivative already exists and can be reused.

The speech-analysis WAV (``analysis/speech``, 16 kHz mono PCM) is decoded from the
asset's ``source/original`` master — for broadcast material a multi-GB MXF — and it
is identity-addressed: ``rep_identity.role_representation_id(tenant, asset, role)``
names ONE representation per asset and role, so producer and reader can both derive
the id without talking to each other. That makes "does it already exist" an exact
question over one read of the asset tree, and this module answers it.

Four checks, in order, each naming itself in the miss reason: the id is on the
asset; it carries the purpose; its ``technical.profile`` is the one wanted; and,
when the caller pins a source, its ``derived_from`` names that source (a derivative
of an older master version, or of a proxy, is not the same bytes). A hit also needs
an ``s3://`` location to read from.

Two nodes share this: ``ensure-analysis-representation`` (a standalone decision for
pipelines that branch) and ``audio-normalize`` (which reuses in-line so a
producer graph needs no branch and no fan-in). One implementation, so the two can
never disagree about what counts as "already there".

Accepts both the wire shape (``representationId``, ``derivedFrom``) and the stored
shape (``representation_id``, ``derived_from``) of a representation row.
"""

from __future__ import annotations

from typing import Any

__all__ = ["match_existing_representation", "primary_s3_location", "rep_field"]


def rep_field(rep: dict[str, Any], camel: str, snake: str) -> Any:
    """``rep[camel]`` or ``rep[snake]``, whichever is present and non-empty."""
    value = rep.get(camel)
    if value in (None, ""):
        value = rep.get(snake)
    return value


def _derived_from_id(rep: dict[str, Any]) -> str:
    pointer = rep_field(rep, "derivedFrom", "derived_from")
    if not isinstance(pointer, dict):
        return ""
    return str(rep_field(pointer, "representationId", "representation_id") or "")


def primary_s3_location(rep: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """``(uri, component, location)`` of the first component with an ``s3://`` location.

    ``("", {}, {})`` when there is none.
    """
    for component in rep.get("components") or []:
        if not isinstance(component, dict):
            continue
        for location in component.get("locations") or []:
            if isinstance(location, dict) and str(location.get("uri") or "").startswith("s3://"):
                return str(location["uri"]), component, location
    return "", {}, {}


def match_existing_representation(
    reps: list[dict[str, Any]],
    *,
    representation_id: str,
    purpose: str,
    profile: str,
    source_representation_id: str = "",
) -> tuple[dict[str, Any] | None, str]:
    """``(matching representation, "")`` on a hit, ``(None, reason)`` on a miss.

    Pure. ``reps`` is the asset tree's ``representations`` list as the Asset
    Service reports it (``AssetAccessor.list_representations``).
    """
    rep = next(
        (
            r
            for r in reps
            if str(rep_field(r, "representationId", "representation_id") or "") == representation_id
        ),
        None,
    )
    if rep is None:
        return None, f"no representation {representation_id!r} on the asset"
    purposes = [str(p) for p in (rep.get("purposes") or [])]
    if purpose not in purposes:
        return None, f"representation {representation_id!r} lacks purpose {purpose!r} ({purposes})"
    technical = rep.get("technical") if isinstance(rep.get("technical"), dict) else {}
    declared = str(technical.get("profile") or "")
    if declared != profile:
        return None, (
            f"representation {representation_id!r} declares profile {declared or None!r}, "
            f"need {profile!r}"
        )
    if source_representation_id:
        lineage = _derived_from_id(rep)
        if lineage != source_representation_id:
            return None, (
                f"representation {representation_id!r} derives from {lineage or None!r}, "
                f"need {source_representation_id!r}"
            )
    uri, _, _ = primary_s3_location(rep)
    if not uri:
        return None, f"representation {representation_id!r} has no s3 location"
    return rep, ""
