"""POST /entities/import/omc — import an OMC-JSON v2.8 payload into the entity graph.

The body is what an OMC-JSON export already is: a JSON array of OMC objects
(``allCharacters.json`` posted as-is), or one object. Several exports go in one request
by concatenating their arrays — and should, because a relationship is only importable
when both of its ends are in the payload or already in the tenant.

``?dryRun=true`` returns the report and writes nothing: what would be created, what
already exists, which links would land, and what the payload holds that this version
does not import. A dry run executes the same plan the write does, up to the writes.

Idempotent. Every entity's id derives from its first OMC identifier
(``omc:{scope}:{value}``) and every link's from its endpoints, so re-posting a payload
converges: what exists is reported ``existing`` and nothing is written twice. That is
also how a request that ran out of time (``complete: false``) is finished — post the
same payload again. An identifier in the reserved ``medialake`` scope names an existing
entity by its id instead; it is resolved and never minted.

What it does not do:

- Create entity or relationship TYPES. A class whose type the tenant does not publish
  is skipped and reported; installing the ``omc-narrative-package`` template publishes
  the feature, scene and production types this route maps onto.
- Update an entity that already exists. ``existing`` means matched, not merged; edits
  go through the governed metadata route.
- Create assets. References to OMC Assets are counted under ``unmapped``.

Authorization: the edge maps the route to ``entities:create``. A write that links
anything also needs ``entities:link``, checked here, because linking two entities that
already exist is what ``POST /entities/{id}/relationships`` gates on that capability.

The mapping itself is ``domain/omc_import.py``.

"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from domain.edge_metadata import InvalidEdgeMetadataError, validate_edge_metadata
from domain.omc_import import (
    MEDIALAKE_SCOPE,
    Identifier,
    ImportPlan,
    PlannedEntity,
    PlannedLink,
    PlannedReference,
    mint_key_for,
    plan_import,
)
from domain.relationship_types import RelationshipType
from domain.relationships import InvalidEndpointError, apply_pair_edge_values, validate_endpoints
from handler import app, logger, tracer
from infra.repositories import EntityRepository
from pydantic import ValidationError as PydanticValidationError
from routes.create_entity import ORIGIN_IMPORT, entity_id_for, mint_entity
from routes.list_entity_types import entity_type_catalog
from routes.relationship_linker import (
    find_existing_link,
    link_entity,
    relationship_type_catalog,
)

from models import CreateEntityRequest, CreateRelationshipRequest
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import ForbiddenError, MediaLakeError, ValidationError

_repository = EntityRepository()

#: Per-request ceilings. A request runs behind API Gateway's 29-second limit and
#: writes one event per entity and per link, so the bound is what one request can
#: finish; a larger production splits across requests, and references between them
#: resolve against what the earlier requests imported.
MAX_OBJECTS = 250
MAX_ENTITIES = 250
MAX_LINKS = 500

#: When the request stops STARTING writes. Comfortably inside the gateway's limit with
#: a cold start in front of it; whatever is left is reported ``notAttempted`` and the
#: same payload, posted again, finishes it.
TIME_BUDGET_SECONDS = 18.0

_DRY_RUN = "dryRun"
_DELETED = "deleted"

# Outcome vocabulary. A dry run says what WOULD happen; a write says what did.
CREATE = "create"
CREATED = "created"
EXISTING = "existing"
SKIPPED = "skipped"
FAILED = "failed"
NOT_ATTEMPTED = "notAttempted"
RESOLVED = "resolved"
UNRESOLVED = "unresolved"


@app.post("/entities/import/omc")
@tracer.capture_method
def import_omc():
    """Plan the payload, resolve it against the tenant, and (unless a dry run) write it."""
    started = time.monotonic()
    ctx = get_current_context()
    dry_run = _dry_run_requested()
    plan = plan_import(_payload_objects())
    _enforce_limits(plan)
    if not dry_run and plan.links and not ctx.has_permission("entities:link"):
        raise ForbiddenError(
            "this payload links entities, which needs entities:link as well as "
            "entities:create — add ?dryRun=true to preview it without writing"
        )
    run = _OmcImport(ctx, plan, dry_run=dry_run, deadline=started + TIME_BUDGET_SECONDS)
    report = run.report()
    logger.info(
        "OMC import",
        extra={"dry_run": dry_run, "complete": report["complete"], **report["summary"]},
    )
    return json_response(report)


def _dry_run_requested() -> bool:
    """``dryRun`` — and nothing else, so a misspelt flag cannot become a real import."""
    params = app.current_event.query_string_parameters or {}
    unknown = sorted(set(params) - {_DRY_RUN})
    if unknown:
        raise ValidationError(
            f"unknown query parameter {', '.join(unknown)}; the only one is {_DRY_RUN}"
        )
    raw = params.get(_DRY_RUN)
    if raw is None:
        return False
    value = raw.strip().lower()
    if value not in ("true", "false"):
        raise ValidationError(f"{_DRY_RUN} must be true or false, not {raw!r}")
    return value == "true"


def _payload_objects() -> list[Any]:
    try:
        body = app.current_event.json_body
    except ValueError as exc:
        raise ValidationError("the body is not valid JSON") from exc
    if isinstance(body, dict) and "entityType" in body:
        body = [body]
    if not isinstance(body, list) or not body:
        raise ValidationError("the body must be an OMC-JSON array of objects, or one object")
    if len(body) > MAX_OBJECTS:
        raise ValidationError(
            f"{len(body)} objects is more than one request imports ({MAX_OBJECTS}); split "
            "the payload — a later request's references resolve against what earlier "
            "requests imported"
        )
    return body


def _enforce_limits(plan: ImportPlan) -> None:
    if len(plan.entities) > MAX_ENTITIES or len(plan.links) > MAX_LINKS:
        raise ValidationError(
            f"the payload describes {len(plan.entities)} entities and {len(plan.links)} "
            f"links; one request imports at most {MAX_ENTITIES} and {MAX_LINKS} — split it"
        )


@dataclass(frozen=True)
class _Endpoint:
    """A link end the import can write: its id, its type, and its row when known."""

    entity_id: str
    entity_type_id: str
    item: dict[str, Any] | None


class _OmcImport:
    """One request's import: the plan resolved against the tenant, then executed."""

    def __init__(self, ctx: Any, plan: ImportPlan, *, dry_run: bool, deadline: float) -> None:
        self._ctx = ctx
        self._plan = plan
        self._dry_run = dry_run
        self._deadline = deadline
        self._published_types = {t.id for t in entity_type_catalog(ctx.tenant_id)}
        self._contracts = {c.id: c for c in relationship_type_catalog(ctx.tenant_id)}
        # One batched read answers "does this already exist?" for every identifier the
        # payload names — the entities' and the bare references' alike.
        groups: list[PlannedEntity | PlannedReference] = [*plan.entities, *plan.references]
        self._rows = _repository.get_many(
            ctx.tenant_id, [self._id_for(i) for group in groups for i in group.identifiers]
        )
        self._endpoints: dict[Identifier, _Endpoint] = {}
        #: Why a group is not a writable link end — ``(outcome, reason)`` — for the
        #: links that needed it. A link inherits ``notAttempted`` from an end that ran
        #: out of time, so a re-post is known to finish it.
        self._unavailable: dict[Identifier, tuple[str, str]] = {}
        self._timed_out = False

    # --- the report ---------------------------------------------------------

    def report(self) -> dict[str, Any]:
        entities = [self._entity(entity) for entity in self._plan.entities]
        references = [self._reference(reference) for reference in self._plan.references]
        links = [self._link(link) for link in self._plan.links] + [
            {
                "relationship_type": skipped.relationship_type,
                "source": _identifier(skipped.source),
                "target": _identifier(skipped.target),
                "path": skipped.path,
                "outcome": SKIPPED,
                "reason": skipped.reason,
            }
            for skipped in self._plan.skipped_links
        ]
        return {
            "dry_run": self._dry_run,
            "complete": not self._timed_out,
            "summary": {
                "objects": self._plan.objects,
                "entities": _tally(entities),
                "references": _tally(references),
                "links": _tally(links),
            },
            "entities": entities,
            "references": references,
            "links": links,
            "unmapped": [
                {"what": what, "count": count}
                for what, count in sorted(
                    self._plan.unmapped.items(), key=lambda kv: (-kv[1], kv[0])
                )
            ],
            "problems": [{"path": p.path, "message": p.message} for p in self._plan.problems],
        }

    # --- entities -----------------------------------------------------------

    def _entity(self, entity: PlannedEntity) -> dict[str, Any]:
        row: dict[str, Any] = {
            "omc_class": entity.omc_class,
            "identifier": _identifier(entity.key),
            "entity_type_id": entity.entity_type_id,
            "name": entity.name,
            "source_path": entity.source_path,
        }
        warnings = list(entity.warnings)
        if warnings:
            row["warnings"] = warnings

        live = self._live(entity.identifiers)
        if live is not None:
            live_type = str(live.get("entity_type_id") or "")
            self._endpoints[entity.key] = _Endpoint(str(live["entity_id"]), live_type, live)
            if live_type != entity.entity_type_id:
                warnings.append(f"already exists as a {live_type}, which is what it is linked as")
                row["warnings"] = warnings
            return {**row, "entity_id": live["entity_id"], "outcome": EXISTING}

        entity_id = self._id_for(entity.key)
        if entity.key[0] == MEDIALAKE_SCOPE:
            # A reference to an existing entity by its id. Resolved above when it
            # exists; minting one would fabricate an entity named after a dangling id.
            return self._unavailable_entity(
                entity, row, f"no live entity {entity.key[1]} in this tenant"
            )
        if self._rows.get(entity_id) is not None:
            # Its id is taken by a soft-deleted entity. Minting would converge on the
            # deleted row, so the import would report success and nobody could see it.
            return self._unavailable_entity(
                entity, row, "an entity with this identifier was deleted from this tenant"
            )
        if entity.entity_type_id not in self._published_types:
            return self._unavailable_entity(
                entity, row, f"this tenant does not publish the {entity.entity_type_id} type"
            )
        if self._dry_run:
            self._endpoints[entity.key] = _Endpoint(entity_id, entity.entity_type_id, None)
            return {**row, "entity_id": entity_id, "outcome": CREATE}
        if self._out_of_time():
            self._unavailable[entity.key] = (NOT_ATTEMPTED, "was not attempted in this request")
            return {**row, "entity_id": entity_id, "outcome": NOT_ATTEMPTED}

        try:
            request = CreateEntityRequest(
                entity_type_id=entity.entity_type_id,
                name=entity.name,
                aliases=list(entity.aliases),
                external_ids=dict(entity.external_ids),
                metadata=dict(entity.metadata),
                mint_key=entity.mint_key,
            )
            item, status_code = mint_entity(self._ctx, request, origin=ORIGIN_IMPORT)
        except (MediaLakeError, PydanticValidationError) as exc:
            self._unavailable[entity.key] = (SKIPPED, "failed to import")
            return {**row, "entity_id": entity_id, "outcome": FAILED, "reason": _reason(exc)}
        self._endpoints[entity.key] = _Endpoint(
            str(item["entity_id"]), str(item.get("entity_type_id") or ""), item
        )
        outcome = CREATED if status_code == 201 else EXISTING
        return {**row, "entity_id": item["entity_id"], "outcome": outcome}

    def _unavailable_entity(
        self, entity: PlannedEntity, row: dict[str, Any], reason: str
    ) -> dict[str, Any]:
        self._unavailable[entity.key] = (SKIPPED, f"was skipped ({reason})")
        return {**row, "outcome": SKIPPED, "reason": reason}

    def _reference(self, reference: PlannedReference) -> dict[str, Any]:
        row: dict[str, Any] = {
            "omc_class": reference.omc_class,
            "identifier": _identifier(reference.key),
        }
        live = self._live(reference.identifiers)
        if live is None:
            self._unavailable[reference.key] = (SKIPPED, "is not in the payload or in this tenant")
            return {**row, "outcome": UNRESOLVED}
        self._endpoints[reference.key] = _Endpoint(
            str(live["entity_id"]), str(live.get("entity_type_id") or ""), live
        )
        return {
            **row,
            "entity_id": live["entity_id"],
            "entity_type_id": live.get("entity_type_id"),
            "outcome": RESOLVED,
        }

    # --- links --------------------------------------------------------------

    def _link(self, link: PlannedLink) -> dict[str, Any]:
        row: dict[str, Any] = {
            "relationship_type": link.relationship_type,
            "source": _identifier(link.source),
            "target": _identifier(link.target),
            "path": link.path,
        }
        contract = self._contracts.get(link.relationship_type)
        if contract is None:
            return {
                **row,
                "outcome": SKIPPED,
                "reason": f"this tenant does not publish the {link.relationship_type} "
                "relationship type",
            }
        source, target = self._endpoints.get(link.source), self._endpoints.get(link.target)
        if source is None or target is None:
            missing = link.source if source is None else link.target
            outcome, why = self._unavailable.get(missing, (SKIPPED, "was not imported"))
            return {**row, "outcome": outcome, "reason": f"{_label(missing)} {why}"}
        row["source_entity_id"] = source.entity_id
        row["target_entity_id"] = target.entity_id

        try:
            validate_endpoints(contract, source.entity_type_id, target.entity_type_id)
            # The values too, so a dry run reports what the write would refuse.
            validate_edge_metadata(
                contract,
                apply_pair_edge_values(
                    contract, source.entity_type_id, target.entity_type_id, dict(link.metadata)
                ),
            )
        except (InvalidEndpointError, InvalidEdgeMetadataError) as exc:
            return {**row, "outcome": FAILED, "reason": _reason(exc)}
        warning = _depiction_type_warning(link, contract, source, target)
        if warning:
            row["warnings"] = [warning]

        request = CreateRelationshipRequest(
            relationship_type=contract.id,
            target_entity_id=target.entity_id,
            metadata=dict(link.metadata),
        )
        if self._dry_run:
            exists = (
                source.item is not None
                and target.item is not None
                and find_existing_link(
                    self._ctx.tenant_id,
                    source_id=source.entity_id,
                    relationship_type=contract.id,
                    link=request,
                )
                is not None
            )
            return {**row, "outcome": EXISTING if exists else CREATE}
        if self._out_of_time():
            return {**row, "outcome": NOT_ATTEMPTED}
        try:
            _item, created = link_entity(
                self._ctx.tenant_id,
                self._ctx.user_id,
                source_id=source.entity_id,
                source_type=source.entity_type_id,
                link=request,
                source_item=source.item,
                rel_type=contract,
            )
        except MediaLakeError as exc:
            return {**row, "outcome": FAILED, "reason": _reason(exc)}
        return {**row, "outcome": CREATED if created else EXISTING}

    # --- helpers ------------------------------------------------------------

    def _id_for(self, identifier: Identifier) -> str:
        scope, value = identifier
        if scope == MEDIALAKE_SCOPE:
            return value
        return entity_id_for(self._ctx.tenant_id, mint_key_for(identifier))

    def _live(self, identifiers: tuple[Identifier, ...]) -> dict[str, Any] | None:
        """The live entity any of these identifiers already names, canonical first."""
        for identifier in identifiers:
            row = self._rows.get(self._id_for(identifier))
            if row is not None and row.get("status") != _DELETED:
                return row
        return None

    def _out_of_time(self) -> bool:
        if not self._timed_out and time.monotonic() >= self._deadline:
            self._timed_out = True
        return self._timed_out


def _depiction_type_warning(
    link: PlannedLink, contract: RelationshipType, source: _Endpoint, target: _Endpoint
) -> str | None:
    """Say so when the payload's ``depictionType`` disagrees with the pairing's.

    The contract stamps the value from the endpoint pair and refuses a writer that
    contradicts it, so the import never sends the payload's value — it compares it,
    and the platform's value is the one written.
    """
    claimed = link.omc_depiction_type
    if not claimed:
        return None
    stamped = apply_pair_edge_values(contract, source.entity_type_id, target.entity_type_id, {})
    determined = stamped.get("depictionType")
    if determined is None or determined == claimed:
        return None
    return (
        f"the payload calls this a {claimed!r}; a {source.entity_type_id} → "
        f"{target.entity_type_id} depiction is a {determined!r}, which is what is written"
    )


def _tally(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["outcome"]] = counts.get(row["outcome"], 0) + 1
    return counts


def _identifier(identifier: Identifier) -> dict[str, str]:
    return {"scope": identifier[0], "value": identifier[1]}


def _label(identifier: Identifier) -> str:
    return f"{identifier[0]}:{identifier[1]}"


def _reason(exc: Exception) -> str:
    if isinstance(exc, MediaLakeError):
        return f"{exc.error_code}: {exc}"
    return str(exc)
