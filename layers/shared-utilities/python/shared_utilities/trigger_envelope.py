"""The canonical trigger envelope — one shape, every producer.

``trigger-output/3`` (every subject is a platform ``Ref``)::

    {
      "schema":   "trigger-output/3",
      "subject":  {"kind": "asset", "assetId": "01a0…"},
                  # or {"kind": "entity", "entityId": "entity-…"}
                  # or {"kind": "asset_segment", "assetId": "…", "extent": {…},
                  #     "provenance": [{namespace, version, rowId}], "metadata": {"versions": {…}}}
      "subjects": [{"kind": "asset", "assetId": "…"}, …],
      "params":   { …producer parameters / trigger-form values… },
      "origin":   {"kind": "manual", "triggeredBy": "…", "raw": {…}}
    }

Why this exists
---------------
Two pipelines behaved differently on the same asset because two producers put
different things on the payload. The manual route happened to carry a resolved ``uri``
because its caller supplied one; the run-group route carried only an asset reference,
so ``uri`` was unresolvable and every downstream node fell through to a fabricated
``CONTENT_BUCKET`` path pointing at an object that did not exist.

Three rules follow, and each removes one way that could happen again.

**1. A subject is a REFERENCE, never a location.** A subject is a platform ``Ref``
(``shared_utilities.refs``): ``{kind: "asset", assetId}``, ``{kind: "entity", entityId}`` or
``{kind: "asset_segment", assetId, extent}`` — and, beside it, optional ``provenance`` (the
lane rows a segment was lifted from) and ``metadata`` (which blocks and versions to carry).
Nothing else. An asset segment carries WHERE on the asset (an extent), never a payload.

A subject was asset-only until an entity-subject run needed to exist: a pipeline that
reacts to ``EntityCreated`` has a subject (the entity) but no asset, and an asset-only
schema forced the trigger worker to refuse it. What is NOT relaxed is that a subject
must name SOMETHING: the guard that drops an assetless ``ObjectIngested`` is the same
guard, and it still fires, because such an event names neither an asset nor an entity.

``subject_ids`` still means ASSET ids and nothing else, because every existing caller
reads it that way — an entity subject is read with :func:`subject_entity_ids`. Widening
that function instead would have handed asset-shaped code an entity id.

A URI in a payload is a cached authorization decision and a cached
storage state; both go stale, neither announces it, and the result is a valid-looking
value pointing at the wrong bytes. Locations are minted at the moment of use, by the
identity using them.

**2. The subject is separated from the parameters.** ``detail.input`` used to mean the
subject on the manual path and the trigger form on the run-group path — the same field
with two meanings, decided by producer. That is why reading it needed a twelve-tier
probe. ``subject`` and ``params`` cannot be confused for each other.

**3. ``origin.raw`` is the only place a producer's own envelope survives.** Re-run
needs the byte-faithful original, and nothing else does. It is deliberately NOT copied
onto a node's input: when it was, handlers learned to reach into ``_raw.detail.*`` and
rebuilt exactly the coupling normalisation was meant to remove.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from shared_utilities.refs import (
    AssetRef,
    AssetSegmentRef,
    EntityRef,
    RefError,
    SubjectInput,
    owning_asset_id,
    parse_ref,
    parse_subject_input,
)

__all__ = [
    "SUBJECT_REF_KEYS",
    "TRIGGER_OUTPUT_SCHEMA",
    "OriginKind",
    "TriggerEnvelopeError",
    "build_envelope",
    "parse_envelope",
    "require_subject",
    "subject_asset_ids",
    "subject_entity_ids",
    "subject_ids",
    "subject_inputs",
    "subject_refs",
    "subject_segment_refs",
]

#: Bumped from ``/2``: a subject is now a platform ``Ref`` — ``kind`` plus
#: the reference's own keys — carrying optional ``provenance`` and ``metadata`` beside it.
#: Every producer in this repository emits the new shape; the marker is what makes "has
#: every producer been migrated?" a checkable question instead of a code review.
TRIGGER_OUTPUT_SCHEMA = "trigger-output/3"

#: The reference keys a subject may carry — one per subject KIND. ``assetId`` for an asset
#: AND for an asset segment (which additionally carries ``extent``); ``entityId`` for an
#: entity. Kept for the callers that read "which id does this subject name".
SUBJECT_REF_KEYS: tuple[str, ...] = ("assetId", "entityId")

#: Keys a subject may carry besides its reference. Anything else is a location or a payload
#: leaking onto the subject — the bug this schema exists to prevent — and is refused.
_SUBJECT_SIDE_KEYS: frozenset[str] = frozenset({"provenance", "metadata"})


class OriginKind(StrEnum):
    """Which producer started the run. Recorded, never inferred downstream."""

    MANUAL = "manual"
    RUN_GROUP = "run-group"
    CONNECTOR = "connector"
    SCHEDULE = "schedule"
    AGENT = "agent"
    RERUN = "rerun"
    SPAWNED = "spawned"
    SERVICE_EVENT = "service-event"
    #: An authenticated request to a webhook-trigger node's endpoint (webhooks domain).
    WEBHOOK = "webhook"
    #: A settled batch (every run of a bin action finished) starting a follow-up run
    #: on all its members (``batch-settled-trigger``). ``triggeredBy`` is the creator.
    BATCH = "batch"


class TriggerEnvelopeError(ValueError):
    """An envelope is malformed, or a required subject is absent."""


def _flatten(subject: SubjectInput) -> dict[str, Any]:
    """The wire form of one subject: the ref's keys at the top, side fields beside them.

    Flat rather than ``{"ref": {...}}`` so every existing reader of ``subject["assetId"]``
    — the trigger worker, the SFN context, the node middleware's ``subject_assets`` — keeps
    reading the same key.
    """
    out: dict[str, Any] = subject.ref.model_dump(mode="json", by_alias=True)
    if subject.provenance:
        out["provenance"] = [p.model_dump(mode="json", by_alias=True) for p in subject.provenance]
    if subject.metadata is not None:
        out["metadata"] = subject.metadata.model_dump(mode="json", by_alias=True, exclude_none=True)
    return out


def _unflatten(raw: dict[str, Any]) -> SubjectInput:
    """Parse one wire subject, refusing anything that is not a ref plus its side fields."""
    if not isinstance(raw, dict):
        raise TriggerEnvelopeError(f"a subject must be an object, got {type(raw).__name__}")
    side = {k: raw[k] for k in _SUBJECT_SIDE_KEYS if k in raw}
    ref_part = {k: v for k, v in raw.items() if k not in _SUBJECT_SIDE_KEYS}
    if "kind" not in ref_part:
        # The pre-/3 shape, or a subject naming nothing. Say which, in the words the
        # guard has always used, so the assetless-ObjectIngested drop reads the same.
        present = [key for key in SUBJECT_REF_KEYS if ref_part.get(key)]
        if not present:
            raise TriggerEnvelopeError(
                f"every subject must carry one of {', '.join(SUBJECT_REF_KEYS)}"
            )
        if len(present) > 1:
            raise TriggerEnvelopeError(
                f"subject carries {' and '.join(present)} — a subject names exactly one thing"
            )
        raise TriggerEnvelopeError(
            f"subject names {present[0]} without a kind — a trigger-output/2 producer; "
            f"every producer must emit {TRIGGER_OUTPUT_SCHEMA}"
        )
    try:
        parsed = parse_subject_input({"ref": ref_part, **side})
    except RefError as exc:
        message = str(exc)
        # A location on the subject is the bug this schema exists to prevent, so it is
        # refused rather than ignored: ignoring it would let a producer keep emitting
        # one and let a node keep reading it. Named in the error so the fix is obvious.
        if (
            "unexpected" in message.lower()
            or "extra" in message.lower()
            or "forbid" in message.lower()
        ):
            leaked = sorted(
                k for k in ref_part if k not in {"kind", "assetId", "entityId", "extent"}
            )
            if leaked:
                raise TriggerEnvelopeError(
                    f"subject carries {', '.join(leaked)} — a subject is a REFERENCE. "
                    "Locations are resolved at the moment of use, not carried on the payload"
                ) from exc
        raise TriggerEnvelopeError(f"invalid subject: {message}") from exc
    return parsed


def build_envelope(
    *,
    origin: OriginKind | str,
    subjects: list[SubjectInput | dict[str, Any]] | None = None,
    subject_asset_ids: list[str] | None = None,
    subject_entity_ids: list[str] | None = None,
    params: dict[str, Any] | None = None,
    triggered_by: str = "",
    raw: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a canonical envelope.

    ``subjects`` is the full form: platform ``Ref``s (asset, entity, asset segment) each
    optionally carrying provenance and a metadata selection. ``subject_asset_ids`` /
    ``subject_entity_ids`` are shorthand for the two kinds that have no side fields, kept
    because every shipped connector and node spells its subject that way; they produce
    exactly the same wire shape.

    ``subject`` is the FIRST subject and ``subjects`` the whole list, so a single-subject
    consumer never has to know whether it was handed a fan-out. Order is the order given;
    the shorthand lists follow ``subjects``, assets before entities, so a producer mixing
    forms gets a deterministic first subject.
    """
    collected: list[SubjectInput] = []
    for item in subjects or []:
        collected.append(item if isinstance(item, SubjectInput) else _unflatten(dict(item)))
    for asset_id in subject_asset_ids or []:
        if asset_id:
            collected.append(SubjectInput(ref=AssetRef(kind="asset", assetId=str(asset_id))))
    for entity_id in subject_entity_ids or []:
        if entity_id:
            collected.append(SubjectInput(ref=EntityRef(kind="entity", entityId=str(entity_id))))
    wire = [_flatten(subject) for subject in collected]
    envelope: dict[str, Any] = {
        "schema": TRIGGER_OUTPUT_SCHEMA,
        "subject": wire[0] if wire else None,
        "subjects": wire,
        "params": dict(params or {}),
        "origin": {
            "kind": OriginKind(origin).value,
            "triggeredBy": triggered_by,
        },
    }
    if raw is not None:
        envelope["origin"]["raw"] = raw
    return envelope


def parse_envelope(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate an envelope's shape and return it.

    Raises:
        TriggerEnvelopeError: The schema marker is absent or unrecognised, a subject is not
            a platform ``Ref``, or a location leaked onto a subject.
    """
    if not isinstance(payload, dict):
        raise TriggerEnvelopeError(
            f"trigger envelope must be an object, got {type(payload).__name__}"
        )

    schema = payload.get("schema")
    if schema != TRIGGER_OUTPUT_SCHEMA:
        raise TriggerEnvelopeError(
            f"unsupported trigger envelope schema {schema!r}; expected {TRIGGER_OUTPUT_SCHEMA!r}"
        )
    for subject in _subjects(payload):
        _unflatten(subject)
    return payload


def _subjects(payload: dict[str, Any]) -> list[dict[str, Any]]:
    subjects = payload.get("subjects")
    if isinstance(subjects, list):
        return [item for item in subjects if isinstance(item, dict)]
    subject = payload.get("subject")
    return [subject] if isinstance(subject, dict) else []


def subject_refs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Every subject in the envelope, in order, in its wire form, whatever kind it names."""
    return _subjects(payload)


def subject_inputs(payload: dict[str, Any]) -> list[SubjectInput]:
    """Every subject, parsed. Raises :class:`TriggerEnvelopeError` on a malformed one."""
    return [_unflatten(subject) for subject in _subjects(payload)]


def subject_ids(payload: dict[str, Any]) -> list[str]:
    """Every subject ASSET id in the envelope, in order — assets AND asset segments.

    Asset-shaped consumers (the per-asset execution history, ``consumes.subject`` nodes)
    want the asset a subject belongs to; an asset segment belongs to one. An entity subject
    is not one and is skipped. Use :func:`subject_entity_ids` for those and
    :func:`subject_segment_refs` to tell a segment from a whole asset.
    """
    out: list[str] = []
    for subject in _subjects(payload):
        if subject.get("kind") == "entity":
            continue
        asset_id = subject.get("assetId")
        if asset_id:
            out.append(str(asset_id))
    return out


def subject_asset_ids(payload: dict[str, Any]) -> list[str]:
    """Only WHOLE-asset subjects' ids (``kind == "asset"``)."""
    return [
        str(s["assetId"])
        for s in _subjects(payload)
        if s.get("kind") == "asset" and s.get("assetId")
    ]


def subject_entity_ids(payload: dict[str, Any]) -> list[str]:
    """Every subject ENTITY id in the envelope, in order."""
    return [
        str(s["entityId"])
        for s in _subjects(payload)
        if s.get("kind") == "entity" and s.get("entityId")
    ]


def subject_segment_refs(payload: dict[str, Any]) -> list[AssetSegmentRef]:
    """Every asset-segment subject, parsed, in order."""
    out: list[AssetSegmentRef] = []
    for subject in _subjects(payload):
        if subject.get("kind") != "asset_segment":
            continue
        ref = parse_ref({k: v for k, v in subject.items() if k not in _SUBJECT_SIDE_KEYS})
        if isinstance(ref, AssetSegmentRef):
            out.append(ref)
    return out


def require_subject(payload: dict[str, Any]) -> str:
    """The single subject asset id, refusing when there is none.

    Called by the trigger worker when the graph's entry nodes declare
    ``consumes.subject: required``. An asset SEGMENT satisfies it — the node acts on the
    owning asset's bytes and reads the extent from ``{{subject.segment.*}}``. An entity
    does not. Refusing at start beats a 202 followed by a failure three nodes deep against
    bytes that were never going to be found.
    """
    ids = subject_ids(payload)
    if not ids:
        raise TriggerEnvelopeError(
            "this pipeline's entry nodes require a subject asset and the trigger "
            "supplied none; launch it on an asset"
        )
    return ids[0]


def owning_asset_of(subject: dict[str, Any]) -> str | None:
    """The asset a wire subject belongs to, or ``None`` for an entity."""
    try:
        return owning_asset_id(
            parse_ref({k: v for k, v in subject.items() if k not in _SUBJECT_SIDE_KEYS})
        )
    except RefError:
        return None
