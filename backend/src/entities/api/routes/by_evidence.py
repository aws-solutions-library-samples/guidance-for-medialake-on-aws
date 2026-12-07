"""Reverse evidence lookup.

``GET /entities/by-evidence?modality=celebrity&provider=…&celebrity_id=…``

Whose evidence is this — the exact-pointer resolve over the ``EVPTR#`` reverse
row. A GetItem, not a search: the caller already holds the complete pointer (a
recognizer returned it), and the question is only which identity it binds.
Similarity search over evidence (a face crop, a voice clip) is the identify API,
deferred on the vector query path decision (spec follow-on) — this route is
deliberately not a partial step toward it.

Tenant-scoped by construction: the reverse row's partition key is the caller's
tenant, so the lookup cannot cross tenants even by mistake. 404 on no holder —
for a pointer, "nobody holds this" and "not yours" are the same safe answer,
unlike the entity-id case the rollup routes document.

**Registration order matters.** ``/entities/by-evidence`` is a two-segment
literal GET, so this module must be imported before ``get_entity`` or Powertools
routes the request to ``GET /entities/<entity_id>`` and looks up an entity named
``by-evidence`` — the trap ``handler.py`` documents for ``face-collection``.

"""

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.evidence import (
    EvidencePointerError,
    canonical_evidence_key,
    validate_pointer,
)
from handler import app, tracer
from infra.identity_repository import IdentityRepository

from models import EvidenceHolderResponse
from shared_utilities import get_current_context, json_response

_identity = IdentityRepository()


@app.get("/entities/by-evidence")
@tracer.capture_method
def get_entity_by_evidence():
    """Resolve an exact evidence pointer to the identity holding it.

    Query parameters: ``modality`` plus that modality's pointer fields, flat —
    ``?modality=celebrity&provider=aws-rekognition&celebrity_id=…``. Flat rather
    than an encoded blob because the fields are the modality's closed shape and
    the validator refuses extras, so flattening loses nothing and reads in a log.
    """
    ctx = get_current_context()
    params = dict(app.current_event.query_string_parameters or {})
    modality = params.pop("modality", "")
    if not modality:
        raise BadRequestError(
            "the 'modality' query parameter is required, followed by that "
            "modality's pointer fields (e.g. ?modality=celebrity&provider=…"
            "&celebrity_id=…)"
        )
    try:
        pointer = validate_pointer(modality, params)
        evidence_key = canonical_evidence_key(modality, pointer)
    except EvidencePointerError as exc:
        raise BadRequestError(str(exc)) from exc

    holder = _identity.get_evidence_holder(ctx.tenant_id, modality, evidence_key)
    if holder is None:
        raise NotFoundError(f"no identity holds {modality} evidence {evidence_key!r}")
    return json_response(
        EvidenceHolderResponse(
            entity_id=str(holder.get("entity_id") or ""),
            modality=modality,
            evidence_key=evidence_key,
        )
    )
