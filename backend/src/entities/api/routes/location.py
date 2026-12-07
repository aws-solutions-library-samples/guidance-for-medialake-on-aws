"""PUT /entities/<entity_id>/location — the atomic location write.

(``address``, the geoPoint, ``country``/``countryCode``/``region``/``locality``/
``postalCode``/``timezone``, and the ``placeId``/``placeProvider`` provenance),
and this route is how the editor writes them: as ONE governed namespace patch,
so they land in one metadata version and can never disagree across two.

## Why a route and not "the client sends a multi-field metadata patch"

The generic ``PATCH /entities/{id}/metadata`` would merge the fields into one
version just as atomically. What it cannot do is apply the location RULES:

* **provenance** — ``domain/geo.py::apply_manual_edit``: a hand-edited address
  or moved pin clears ``placeId``/``placeProvider`` unless the patch asserts a
  place of its own. A client could do this, but a client that forgets ships a
  stored placeId claiming a place the values no longer match — server-side is
  where an invariant lives;
* **the geo field by TYPE, not by name** — the point is written to whichever
  field the namespace's capabilities declare as ``fieldType == "geoPoint"``
  (never field-name guessing). The seeded type calls it
  ``coordinates``; a tenant type may not. The body is canonical
  (``coordinates``); the route maps it;
* **the namespace is the TYPE's, resolved server-side** — from the entity's
  ``entity_type_id`` → type catalog → ``source_schema_id``. The client never
  names a namespace, so it cannot write location fields into the wrong one.

## Enforcement — the same four steps, not a fifth path

After building the patch this route delegates to
``domain/metadata_service.py::apply_metadata_patch`` — validate → editability →
grants → gate — exactly as the generic route does, then emits the same
``EntityMetadataUpdated``. One enforcement implementation.

One correction on the way in: ``POST /entities`` never pins the type's schema
into the row's ``schemas`` bindings, and the compiled-schema validator only
validates PINNED namespaces (``_artifacts_for`` skips the rest as
"unvalidated"). For an API-created entity that meant the type's own fields —
including the geoPoint — were never validated and had no editability floor.
This route pins the type's schema (major 1) on the row before writing when it
is absent: an entity of type X *is* bound to X's schema, so the pin records a
fact rather than changing one. The same gap exists for the generic route on
every other field; it is noted there, not fixed here.

## Body

Every field optional; a key present with ``null`` clears the field. ``source``
says where the values came from so the provenance rule knows whether to trust
a ``placeId`` in the body:

- ``"place"`` — the client applied a suggestion; ``placeId``/``placeProvider``
  are kept as sent;
- ``"manual"`` (default) — the human typed/moved something;
  :func:`apply_manual_edit` decides.

Errors: 404 entity/type unknown; 503 ``ENTITY_SCHEMA_UNAVAILABLE`` when the
type's compiled artifact cannot be resolved (a dependency failure, retryable —
NOT a verdict about the type); 422 ``ENTITY_LOCATION_UNSUPPORTED`` when the
type declares no geoPoint field (this is not a location-bearing type); 422
``ENTITY_VALIDATION_FAILED`` on schema/editability failure or an undeclared
field; 403 on a missing ``write`` grant; 400 ``GEO-003`` on a malformed
coordinate. **Every rejection leaves the row untouched** — the schema pin is
the last thing before the governed write, after the grant has been checked.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.activity import ActivityContext
from domain.events import patch_written_events
from domain.geo import (
    FIELD_COORDINATES,
    FIELD_LOCATION_TYPE,
    FIELD_MAP_VIEW,
    FIELD_PLACE_ID,
    FIELD_PLACE_PROVIDER,
    FIELD_PLACE_TYPE,
    LOCATION_FIELDS,
    GeoPoint,
    InvalidCoordinateError,
    LocationValue,
    apply_manual_edit,
    location_type_for,
)
from domain.metadata_enforcement import MetadataGrantDenied, assert_write_grant
from domain.metadata_models import ComplianceStatus
from domain.metadata_service import apply_metadata_patch
from domain.schema_validator import capabilities_by_name
from handler import app, tracer
from infra.capabilities_gateway import type_capabilities_from_document
from infra.execution_verifier import PipelineExecutionVerifier
from infra.namespace_config_resolver import NamespaceConfigWriteModeResolver
from infra.repositories import EntityRepository
from infra.schema_validator_adapter import CompiledSchemaValidator
from pydantic import ConfigDict, Field
from routes._provenance import activity_context

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.metadata_grants_resolution import resolve_effective_grants
from shared_utilities.models import BaseRequest

logger = Logger(child=True)

_repository = EntityRepository()
_execution_verifier = PipelineExecutionVerifier()
_validator = CompiledSchemaValidator()
_write_mode_resolver = NamespaceConfigWriteModeResolver()

GEO_POINT_TYPE = "geoPoint"


class LocationWriteRequest(BaseRequest):
    """The canonical location body. ``extra="forbid"`` — a stray ``keyArt`` must
    not ride the atomicity guarantee for a different concern."""

    model_config = ConfigDict(extra="forbid")

    address: str | None = Field(default=None, max_length=1000)
    coordinates: dict[str, Any] | None = None
    country: str | None = Field(default=None, max_length=200)
    countryCode: str | None = Field(default=None, max_length=8)  # noqa: N815 — wire name
    region: str | None = Field(default=None, max_length=200)
    locality: str | None = Field(default=None, max_length=200)
    postalCode: str | None = Field(default=None, max_length=32)  # noqa: N815 — wire name
    timezone: str | None = Field(default=None, max_length=64)
    placeId: str | None = Field(default=None, max_length=512)  # noqa: N815 — wire name
    placeProvider: str | None = Field(default=None, max_length=64)  # noqa: N815 — wire name
    #: The provider's grain (``Country`` / ``Locality`` / …) and the place's extent.
    #: Both are what a lookup RETURNS, so both must be accepted here — the model is
    #: ``extra="forbid"``, and omitting them made the route 400 on exactly the body the
    #: geocode route hands the client (caught end-to-end on a test deployment, not by a unit test).
    placeType: str | None = Field(default=None, max_length=64)  # noqa: N815 — wire name
    #: WGS-84 ``[west, south, east, north]``. Length is checked in the domain
    #: (``_bbox``), which also rejects a degenerate or inverted box.
    mapView: list[float] | None = Field(default=None, min_length=4, max_length=4)  # noqa: N815

    #: The node run that produced this location, for an UNATTENDED write
    #: (``resolve-entity-location``). Its presence is a claim, not an
    #: authorization: the route verifies the run against the pipelines domain and
    #: falls back to the caller's own grant when it does not verify. A human's
    #: save never sends it.
    createdByRunId: str | None = Field(default=None, max_length=128)  # noqa: N815 — wire name
    source: Literal["manual", "place"] = "manual"


def _error(status: int, code: str, message: str, **extra: Any) -> Response:
    return Response(
        status_code=status,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"error": {"code": code, "message": message, **extra}}, default=str),
    )


def _type_namespace(tenant_id: str, entity_type_id: str) -> str | None:
    row = _repository.get_entity_type_by_slug(tenant_id, entity_type_id)
    if not row:
        return None
    namespace = row.get("source_schema_id")
    return str(namespace) if namespace else None


def _geo_field(capabilities: dict[str, dict]) -> str | None:
    """The namespace's geoPoint-typed field, by DECLARED type. First in authored
    order wins when a type (oddly) declares two. ``capabilities`` is keyed by
    field name (:func:`_resolve_type_contract` indexes it)."""
    for name, caps in capabilities.items():
        if isinstance(caps, dict) and caps.get("fieldType") == GEO_POINT_TYPE:
            return name
    return None


def _ensure_pinned(
    entity: dict, namespace: str, *, tenant_id: str, write_ctx: ActivityContext
) -> list[dict]:
    """Pin the type's schema on the row if absent (see module doc). Returns the
    bindings the validator should read.

    Called ONLY once every rejection has been ruled out (type resolved, fields
    declared, coordinate well-formed, grant held) and a write is about to happen:
    a 403 or 422 must leave the row byte-identical, which the first cut of this
    route got wrong by pinning before the grant check.
    """
    bindings = _bindings_of(entity)
    if any(b.get("schema_id") == namespace for b in bindings):
        return bindings
    pinned = [*bindings, {"schema_id": namespace, "major": 1}]
    _repository.update(tenant_id, entity["entity_id"], {"schemas": pinned}, ctx=write_ctx)
    entity["schemas"] = pinned
    return pinned


def _bindings_of(entity: dict) -> list[dict]:
    return [b for b in (entity.get("schemas") or []) if isinstance(b, dict)]


def _pinned_major(entity: dict, namespace: str) -> int:
    """The major the row pins for this namespace, else 1 (the publish default and
    what :func:`_ensure_pinned` will write)."""
    for binding in _bindings_of(entity):
        if binding.get("schema_id") == namespace:
            major = binding.get("major")
            return int(major) if major is not None else 1
    return 1


def _resolve_type_contract(
    tenant_id: str, namespace: str, major: int
) -> tuple[dict[str, dict], tuple[str, ...]] | None:
    """The namespace's capabilities indexed by field NAME and its required field
    names, or ``None`` when the artifact cannot be resolved at all.

    A block artifact keys the block by ``"{blockId}:{fieldId}"`` with the field
    name inside each entry, while the patch this route builds — and the payload
    the compiled ``properties`` validate — is keyed by name. Every lookup below
    (declared-field check, geo field, location type, provenance drop, and the
    editability floor in ``apply_metadata_patch``) compares patch keys against
    this map, so it is indexed by name once, here. Comparing the raw ids refused
    every field of a block-backed type as undeclared.

    Resolved by id rather than through ``capabilities_for(bindings, …)`` because
    that accessor returns ``{}`` for BOTH "unpinned/unresolvable" and "declares
    nothing", and the route has to tell them apart: an unresolvable schema is a
    dependency failure to report as such (503), not a verdict that the type is
    not location-bearing (422).

    The required names are the compiled schema's top-level ``required``; see
    :func:`_carry_required` for why the route needs them.
    """
    artifact = _validator.resolve_entity_artifact(tenant_id, namespace, major)
    if artifact is None:
        return None
    compiled = getattr(artifact, "compiled_schema", None)
    raw_required = compiled.get("required") if isinstance(compiled, dict) else None
    required = tuple(name for name in (raw_required or ()) if isinstance(name, str) and name)
    return capabilities_by_name(artifact.capabilities()), required


def _carry_required(
    entity: dict,
    namespace: str,
    required: tuple[str, ...],
    capabilities: dict[str, dict],
    sets: dict[str, Any],
) -> dict[str, Any]:
    """Values for the namespace's required fields this location patch does not set.

    The governed write validates the namespace value it is GIVEN against the type's
    compiled schema, ``required`` included, and this route only ever sends location
    fields. A type whose block requires ``name`` therefore refused every location
    write with "'name' is a required property", even on an entity that has a name.
    An entity created through the entities API holds its name on the entity itself,
    not in the namespace, so the first write had nothing to satisfy it with either.

    Each missing required field is carried unchanged from the namespace's current
    value, else from the entity's own attribute of the same name (the type's
    ``name`` field IS the entity's name). Only declared, editable fields are carried,
    so a carried value can never trip the editability floor; a required field with
    no value anywhere is left out and still fails validation, as it should.
    """
    carried: dict[str, Any] = {}
    for name in required:
        if name in sets:
            continue
        caps = capabilities.get(name)
        if not isinstance(caps, dict) or caps.get("editable") is False:
            continue
        value = _current_field(entity, namespace, name)
        if value is None:
            own = entity.get(name)
            value = own if isinstance(own, str) and own.strip() else None
        if value is not None:
            carried[name] = value
    return carried


def _remap_geo_field(patch: dict[str, Any], geo_field: str) -> dict[str, Any]:
    """Canonical ``coordinates`` → the namespace's actual geoPoint field name."""
    if geo_field == FIELD_COORDINATES or FIELD_COORDINATES not in patch:
        return patch
    out = dict(patch)
    out[geo_field] = out.pop(FIELD_COORDINATES)
    return out


def _current_field(entity: dict, namespace: str, field: str) -> Any:
    """The entity's current production value for ``field`` in ``namespace``, if any."""
    metadata = entity.get("metadata") if isinstance(entity.get("metadata"), dict) else {}
    values = metadata.get(namespace) if isinstance(metadata.get(namespace), dict) else {}
    value = values.get(field)
    return value if value not in (None, "") else None


@app.put("/entities/<entity_id>/location")
@tracer.capture_method
def write_location(entity_id: str):
    ctx = get_current_context()
    req = parse_request_body(app, LocationWriteRequest)

    entity = _repository.get(ctx.tenant_id, entity_id)
    if entity is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    namespace = _type_namespace(ctx.tenant_id, str(entity.get("entity_type_id") or ""))
    if namespace is None:
        raise NotFoundError(
            f"Entity type '{entity.get('entity_type_id')}' has no source schema; "
            "it cannot carry a location"
        )

    # Resolve the TYPE's field map — read-only, nothing pinned yet. Two sources,
    # in order: the compiled artifact (the JSON Schema and capabilities), then the
    # capabilities DOCUMENT (types + editability, no JSON Schema). The second
    # exists because on a deployment where the seeded entity types have no V2
    # block, the artifact route 404s for `sch-system-entity-*` — observed on a test deployment
    # — and the generic metadata route simply writes those namespaces unvalidated.
    # Falling back keeps this route no less strict than its sibling (editability,
    # grants and the declared-field check all still run) instead of refusing
    # every location save on such a platform. See infra/capabilities_gateway.py.
    type_token = str(entity.get("entity_type_id") or "")
    contract = _resolve_type_contract(ctx.tenant_id, namespace, _pinned_major(entity, namespace))
    capabilities, required = contract if contract is not None else (None, ())
    if capabilities is None:
        capabilities = type_capabilities_from_document(ctx.tenant_id, type_token)
        if capabilities is not None:
            logger.info(
                "Location write using capabilities document (no compiled artifact)",
                extra={"namespace": namespace, "entity_type_id": type_token},
            )
    if capabilities is None:
        # Neither source answered. That is a dependency failure, not a statement
        # about the type — say so, and let the client retry, instead of the 422
        # below (which would read as "this type has no location").
        return _error(
            503,
            "ENTITY_SCHEMA_UNAVAILABLE",
            f"The schema '{namespace}' for entity type '{type_token}' "
            "could not be resolved; try again.",
        )
    geo_field = _geo_field(capabilities)
    if geo_field is None:
        return _error(
            422,
            "ENTITY_LOCATION_UNSUPPORTED",
            f"Entity type '{entity.get('entity_type_id')}' declares no geoPoint field; "
            "it is not a location-bearing type.",
        )

    # Only the fields the caller SENT (a null is an explicit clear), as the
    # canonical location value. ``source`` and ``createdByRunId`` describe the
    # WRITE, not the place, so neither reaches the value or the namespace.
    sent = req.model_dump(exclude_unset=True, exclude={"source", "createdByRunId"})
    try:
        value = LocationValue.from_patch(sent)
    except InvalidCoordinateError as exc:
        return _error(400, "GEO-003", str(exc))
    if req.source == "manual":
        value = apply_manual_edit(value)

    patch = _remap_geo_field(value.to_patch(), geo_field)

    # Classify the place when the lookup said what it is and nobody has yet. The
    # type's "Location Type" field is what the card, header badge and list column
    # show, and no lookup sets it, so a resolved Maryland read "Location type —".
    # A value the caller or a person already set is never replaced.
    derived_type = location_type_for(patch.get(FIELD_PLACE_TYPE))
    if (
        derived_type
        and FIELD_LOCATION_TYPE in capabilities
        and FIELD_LOCATION_TYPE not in sent
        and not _current_field(entity, namespace, FIELD_LOCATION_TYPE)
    ):
        patch[FIELD_LOCATION_TYPE] = derived_type

    # The provenance rule may have ADDED ``placeId: null`` / ``placeProvider:
    # null``. On a type that never declared those fields there is nothing to
    # clear, so drop the injected keys rather than flag them below as the
    # caller's mistake. Only what the CALLER sent is held to the declaration.
    for name in (FIELD_PLACE_ID, FIELD_PLACE_PROVIDER, FIELD_PLACE_TYPE, FIELD_MAP_VIEW):
        if name in patch and name not in sent and name not in capabilities:
            patch.pop(name)

    # A field the namespace does not DECLARE is refused rather than silently
    # stored: the compiled schema does not close its shape (no
    # additionalProperties=false), so validation alone would let ``locality``
    # land on a type that never declared it, invisible to the capabilities
    # document and to every reader keyed on it.
    undeclared = sorted(f for f in patch if f not in capabilities)
    if undeclared:
        return _error(
            422,
            "ENTITY_VALIDATION_FAILED",
            "Location fields not declared by this entity type",
            complianceStatus=ComplianceStatus.NON_COMPLIANT.value,
            validationErrors=[
                {
                    "field": f"{namespace}.{name}",
                    "rule": "declared",
                    "message": f"Field '{name}' is not declared on '{namespace}'.",
                }
                for name in undeclared
            ],
        )

    if not patch:
        return json_response({"entityId": entity_id, "namespace": namespace, "results": []})

    # A ``null`` in the canonical patch means CLEAR. The compiled schema rejects
    # JSON null for every declared property, so nulls cannot travel inside the
    # namespace value — they become explicit removals the governed write applies
    # in the same version (``clear_fields``).
    sets = {name: value for name, value in patch.items() if value is not None}
    clears = {name for name, value in patch.items() if value is None}
    sets = {**_carry_required(entity, namespace, required, capabilities, sets), **sets}

    # AUTHORITY before any write, in one of two forms.
    #
    # A human's save clears the CALLER's ``write`` grant for the namespace. An
    # unattended node write instead rides its PIPELINE's authority: the pipeline's
    # declared write targets were grant-checked against the saving principal at
    # pipeline save time, which is what makes a node write legitimate
    # without the node's service principal holding a broad namespace grant. This
    # is the same trust boundary the system-envelope path runs
    # (``routes/versioned_metadata.py``), and the run is verified HERE — against
    # the pipelines domain, never from the body — so a caller cannot mint
    # authority by naming a run id.
    #
    # ``apply_metadata_patch`` re-checks the grant on the caller path (same
    # matcher, same answer); this earlier check exists so the schema pin below
    # cannot be the one thing a 403 caller managed to write.
    grants = resolve_effective_grants(ctx)
    pipeline_authority = False
    # Run-backed authority belongs to the PIPELINE's own IAM-signed call.
    # A human or API-key caller can read any historical production node_run_id
    # off the executions API and replay it; "verified" only says the run exists
    # in this tenant and is not test/draft, so for those callers the run id is
    # provenance only and the caller's own namespace grant still rules.
    caller_is_pipeline = getattr(ctx, "principal_type", "user") == "service"
    if req.createdByRunId:
        verification = _execution_verifier.verify(ctx.tenant_id, req.createdByRunId)
        if verification.verified and not verification.production_eligible:
            # A test or draft run must not move a real entity's location. Refusing
            # beats the versioned path's candidate parking: a location is read as
            # one current value by the map, the card and the geo filters, so a
            # parked candidate would present as "the run did nothing" anyway.
            return _error(
                403,
                "FORBIDDEN",
                f"run {req.createdByRunId} is a test or draft run and may not write "
                "an entity's location",
            )
        pipeline_authority = caller_is_pipeline and verification.production_eligible

    if not pipeline_authority:
        try:
            assert_write_grant(
                grants,
                namespace,
                grant_tenant_id=ctx.tenant_id,
                resource_tenant_id=ctx.tenant_id,
                scope="entity",
            )
        except MetadataGrantDenied as exc:
            return _error(403, "FORBIDDEN", str(exc))

    # Every rejection is ruled out; a write is about to happen. Pin the type's
    # schema so the governed write VALIDATES this namespace (see module doc).
    write_ctx = activity_context(ctx)
    _ensure_pinned(
        entity,
        namespace,
        tenant_id=ctx.tenant_id,
        write_ctx=write_ctx.child(1),
    )

    try:
        result = apply_metadata_patch(
            _repository,
            tenant_id=ctx.tenant_id,
            entity_id=entity_id,
            patch={namespace: sets},
            clear_fields={namespace: clears} if clears else None,
            user_id=ctx.user_id,
            validator=_validator,
            write_mode_resolver=_write_mode_resolver,
            grants=grants,
            resource_tenant_id=ctx.tenant_id,
            grant_tenant_id=ctx.tenant_id,
            capabilities_by_namespace={namespace: capabilities},
            scope="entity",
            pipeline_authority=pipeline_authority,
            ctx=write_ctx.child(2),
            # Same event contract as the generic route, committed with the write.
            events_for=patch_written_events(ctx.tenant_id, entity_id, ctx.user_id),
        )
    except MetadataGrantDenied as exc:
        return _error(403, "FORBIDDEN", str(exc))

    if not result.ok:
        return _error(
            422,
            "ENTITY_VALIDATION_FAILED",
            "Location failed in-process schema validation",
            complianceStatus=ComplianceStatus.NON_COMPLIANT.value,
            validationErrors=result.validation_errors,
        )

    stored = ((result.updated_entity or {}).get("metadata") or {}).get(namespace) or {}
    # Default camelCase conversion, like the generic route: ``results[]`` carry
    # ``write_mode`` from the domain and the client types them as ``writeMode``.
    # Every location field name is already camelCase, so nothing else moves.
    return json_response(
        {
            "entityId": entity_id,
            "namespace": namespace,
            "geoField": geo_field,
            "complianceStatus": result.compliance_status.value,
            "results": result.results,
            "location": _location_view(stored, geo_field),
        }
    )


def _location_view(stored: dict[str, Any], geo_field: str) -> dict[str, Any]:
    """The location fields as the client sent them (canonical ``coordinates``),
    read back from the production mirror so the editor shows what LANDED."""
    out: dict[str, Any] = {}
    for name in LOCATION_FIELDS:
        source = geo_field if name == FIELD_COORDINATES else name
        if source in stored:
            value = stored[source]
            if name == FIELD_COORDINATES and value is not None:
                try:
                    point = GeoPoint.from_value(value)
                    value = point.to_value() if point else None
                except InvalidCoordinateError:
                    value = None
            out[name] = value
    return out
