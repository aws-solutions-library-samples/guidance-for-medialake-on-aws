"""Evidence bindings — the pure rules.

One governed record per piece of identifying evidence, attached to the canonical
entity id. The face surface is the template this generalizes:
a closed vocabulary, per-modality pointer shapes validated on write, and a canonical
key so the same pointer compares equal whoever writes it.

Why a CLOSED modality set: an open one accumulates typos the same way an open
``identityKind`` would have, and every modality carries obligations — a write
path, an erasure answer, a reverse-lookup shape — that must exist before a value
does. ``voice`` is in the vocabulary *now*, ahead of the native-diarization branch,
precisely so that branch adds a producer and an enrollment flag without touching
this contract.

Why ``face`` is here but refused by the generic attach route: one pointer grammar
must describe every modality (the reverse-lookup response and any future identify
API speak one shape), but the face write path already exists with stricter
obligations (IndexFaces, the 32-face cap, crop provenance, sweeper reconciliation).
A second write path for the same modality is drift by construction.

Kept pure (no clock, no I/O, no AWS) for the same reason ``identity.py`` is: these
shapes ARE the contract, and asserting them should not require a pipeline.

"""

from __future__ import annotations

from typing import Any, Final

__all__ = [
    "EVIDENCE_MODALITIES",
    "GENERIC_ATTACH_MODALITIES",
    "OPAQUE_POINTER_FIELDS",
    "POINTER_FIELDS",
    "EvidencePointerError",
    "canonical_evidence_key",
    "validate_pointer",
]


class EvidencePointerError(ValueError):
    """A pointer that does not satisfy its modality's shape.

    A ``ValueError`` subclass so route-layer handlers can map it to a 400 without
    importing anything from this module's callers.
    """


#: Every modality the platform can bind to an identity. Adding a value here is a
#: design event, not an edit: the new modality needs a write path, an erasure
#: answer and a reverse-lookup shape before the value means anything.
EVIDENCE_MODALITIES: Final[frozenset[str]] = frozenset(
    {"face", "voice", "celebrity", "knowledge_base"}
)

#: Modalities ``POST /entities/{id}/evidence`` may accept. ``face`` is excluded —
#: its write path is ``POST /entities/{id}/faces`` and only that route holds the
#: IndexFaces obligations. ``voice`` is here but additionally gated at the route on
#: the enrollment flag the native-diarization branch introduces.
GENERIC_ATTACH_MODALITIES: Final[frozenset[str]] = frozenset(
    {"voice", "celebrity", "knowledge_base"}
)

#: Required pointer fields per modality, in canonical-key order. The ORDER is part
#: of the contract: ``canonical_evidence_key`` joins values in this order, so
#: reordering a tuple silently re-keys every stored row of that modality.
POINTER_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    # The same identifiers FACE# rows are keyed on, so the existing face surface
    # is describable by this grammar without migration.
    "face": ("collection_id", "face_id"),
    # The storage ADDRESS, not an embedding — this table stores no vectors, the
    # same way it stores no face crops. The diarization branch owns production.
    "voice": ("vector_index_id", "vector_key"),
    # Provider-qualified so a second recognizer can never collide with
    # Rekognition's id space.
    "celebrity": ("provider", "celebrity_id"),
    # An encyclopedia item that names one person: ``wikidata``
    # with a Q-id, or ``wikipedia`` with ``{language}:{title}``. The reverse row makes it
    # one person per item.
    "knowledge_base": ("provider", "item_id"),
}


#: Pointer fields that are an OPAQUE storage key rather than a delimited identifier,
#: per modality. A voiceprint's S3 Vectors key is ``{hour_asset_id}#seg:{H}:{n}``: the
#: ``#`` is what lets asset deletion find it by prefix (``_s3v_delete_by_asset``), so
#: it cannot be refused. Such a field may carry ``#``; the canonical key escapes it
#: (``%23``, with ``%`` as ``%25``), so the sort keys that embed the canonical key stay
#: ``#``-free and no value can forge a delimiter. The stored pointer keeps the raw
#: value, which is what a delete addresses.
OPAQUE_POINTER_FIELDS: Final[dict[str, frozenset[str]]] = {
    "voice": frozenset({"vector_key"}),
}


def _escape_opaque(value: str) -> str:
    return value.replace("%", "%25").replace("#", "%23")


def validate_pointer(modality: str, pointer: dict[str, Any]) -> dict[str, str]:
    """Validate *pointer* against *modality*'s shape and return it normalized.

    Refusals are by name — the caller can put the message straight on a 400:

    * unknown modality;
    * a missing, empty or non-string required field;
    * an unknown field (``extra="forbid"`` for the same reason the request models
      forbid extras — an unknown property silently dropped is a caller's typo
      stored as truth);
    * ``#`` in any value (every identity sort key is ``#``-delimited, so a value
      carrying one can forge a different key — the same injection rule every key
      builder in ``identity_keys`` enforces), except in an opaque storage-key field
      (``OPAQUE_POINTER_FIELDS``), whose ``#`` the canonical key escapes.
    """
    fields = POINTER_FIELDS.get(modality)
    if fields is None:
        raise EvidencePointerError(
            f"unknown evidence modality {modality!r}; expected one of {sorted(EVIDENCE_MODALITIES)}"
        )
    unknown = sorted(set(pointer) - set(fields))
    if unknown:
        raise EvidencePointerError(
            f"unknown pointer field(s) {unknown} for modality {modality!r}; "
            f"expected exactly {list(fields)}"
        )
    normalized: dict[str, str] = {}
    for field in fields:
        value = pointer.get(field)
        if not isinstance(value, str) or not value:
            raise EvidencePointerError(
                f"pointer field {field!r} for modality {modality!r} must be a non-empty string"
            )
        if "#" in value and field not in OPAQUE_POINTER_FIELDS.get(modality, frozenset()):
            raise EvidencePointerError(
                f"pointer field {field!r} must not contain '#': every identity "
                "sort key is '#'-delimited, so the value could forge a key"
            )
        normalized[field] = value
    return normalized


def canonical_evidence_key(modality: str, pointer: dict[str, Any]) -> str:
    """The canonical key for *pointer* — equal pointers key equal rows.

    Required fields in declared order, ``/``-joined. ``/`` because it is legal in
    none of the delimited positions (`#` is refused above) and reads as a path in
    a console. The key is what ``EVIDENCE#`` and ``EVPTR#`` sort keys embed, so
    two writers producing different keys for the same evidence would store the
    same fact twice — the property under test in ``test_evidence.py``.
    """
    normalized = validate_pointer(modality, pointer)
    opaque = OPAQUE_POINTER_FIELDS.get(modality, frozenset())
    return "/".join(
        _escape_opaque(normalized[field]) if field in opaque else normalized[field]
        for field in POINTER_FIELDS[modality]
    )
