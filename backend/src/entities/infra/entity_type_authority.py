"""The authoritative "does this entity type exist?" answer, for a projection miss.

## Why this exists

The definition gate answers "is this a real entity type" from the entities
domain's own ``ENTITYTYPE#`` projection — rows the ``project_schema_types`` worker
writes when the Schema service publishes an entity-scope version. That projection is
maintained over EventBridge → SQS → Lambda → ``put_item``, and then read with an
eventually-consistent ``Query``. So between "the type exists" and "this service can
see it" there is a window, and inside that window every write bound to the new type is
refused with ``ENTITYVIEW-002 Unknown entity type``.

The window is not theoretical and it is not small in the cases that matter, because
the cases that matter are exactly the ones where the type was **just created**:

* the Schema Builder hand-off offers a page the instant a publish returns,
  and the wizard's create is the very next request;
* the Templates import engine creates a type and a view for it in one run,
  levels apart but seconds apart;
* on a fresh deployment the projection was once **permanently** empty, because the
  system-type seeder published before the projection rule existed and EventBridge
  drops what nothing matches (``infra/app.py`` carries the measured timestamps). A
  deploy-ordering dependency fixed that instance; it did not make the read authoritative.

## What it does, and what it deliberately does not

On a projection MISS only, ask the owner: ``GET /v1/schemas/blocks/by-namespace/{ns}/config``,
a POINT read of the block claiming that namespace. The type id has to be RE-QUALIFIED to get
there — the catalog's ids are bare (``person``) and a block is addressed by its namespace
(``entity.person``) — which is what :func:`domain.schema_events.namespace_for_type_slug` does.

``activeMajor`` is the load-bearing half. A block exists from the moment someone creates it,
while its first major is still a draft; the projection is written on publish and therefore
means "has a published major". Confirming on the block's existence alone would make the
fallback ADMIT MORE than the projection ever would — a view bound to a type that is not yet a
contract — which is not a lag fix, it is a different rule wearing a lag fix's name.

This used to read the V1 typed collection (``GET /v1/schemas/entity-types?status=active``)
and its ``activeMajors`` list. V2 replaced the list with a single ``activeMajor``, and the
collection with a namespace point read — a narrowing, since confirming one type no longer
requires authority to enumerate every type.

Three outcomes, and the third is the point:

``EXISTS``
    The owner says yes. Admit the write. The projection will catch up.
``ABSENT``
    The owner says no. This is a genuinely unknown type — ``ENTITYVIEW-002``, which is
    what the caller would have got anyway, now with the authority behind it.
``UNKNOWN``
    The owner was asked and could not be reached, or answered something unusable.
    **This is not ``ABSENT``.** Saying "unknown entity type" when the truth is "we could
    not check" states a fact this service does not have, and it would be
    indistinguishable from a real typo at exactly the moment an operator needs to tell
    them apart. The gate turns this into ``ENTITYVIEW-038`` (503), which names the seam
    it tried.
``NOT_CONFIGURED``
    There is no seam in this deployment (no shared API base URL). Also not
    ``UNKNOWN``: an absent endpoint is a static posture, not an outage, and the
    projection is then the only answer there is — which is the answer this service gave
    for the whole of Epics 1–4. The gate treats it as ``ABSENT`` (``002``), because
    making a mistyped type id retryable-forever in such a deployment would be a rule
    change wearing a lag fix's name.

## Cost

Nothing on the warm path: the fallback runs only after the projection has already said
no, which on a healthy deployment is only ever a genuine unknown type or a
seconds-wide race. Paged at 100 per call with a hard page cap; exhausting the cap is
``UNKNOWN``, not ``ABSENT``, for the same reason a timeout is.

"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any
from urllib.parse import quote

from domain.schema_events import namespace_for_type_slug

from shared_utilities.service_urls import (
    ServicePaths,
    base_url_configured,
    get_base_url,
    service_url,
)

logger = logging.getLogger(__name__)

#: Shared with the schema artifact resolver — no new env var to plumb.

#: Generous relative to the 5s default: this runs on a miss, never on the warm path.
_TIMEOUT_SECONDS = 10.0

#: The family qualifier an entity-type namespace carries (``entity.person``). Spelled once,
#: because a mismatch between this and the block's actual namespace is invisible: the lookup
#: just 404s and the type reads as ABSENT.
_ENTITY_SCOPE = "entity"

#: Block lineage statuses under which a block with no published major is a type still
#: being created, rather than one whose every major has been retired.
_LIVE_BLOCK_STATUSES = frozenset({"active"})

# No page budget any more: V2 resolves a namespace to its block directly, so this is one
# point read rather than a paged search that could be truncated into a false ABSENT.


class TypeVerdict(Enum):
    """What the authoritative catalog said about one entity type slug."""

    EXISTS = "exists"
    ABSENT = "absent"
    UNKNOWN = "unknown"
    NOT_CONFIGURED = "not_configured"


def _base_url() -> str:
    """The shared API base, or ``""`` when this deployment has no seam.

    Via ``shared_utilities.service_urls`` rather than a SCHEMA_SERVICE_* variable of this
    module's own — one REST API, one variable. Tolerant (``base_url_configured``) because a
    missing seam is a supported state here: the projection is then the only answer.
    """
    return (get_base_url() if base_url_configured() else "").rstrip("/")


def confirm_entity_type(entity_type_id: str, tenant_id: str) -> TypeVerdict:
    """Ask the Schema service whether ``entity_type_id`` is a published entity type.

    Args:
        entity_type_id: The type SLUG — the schema's ``name``, which is what a view
            definition binds and what the projection stores as ``entity_type_id``. In V2 it
            is a block NAMESPACE, which is a block's identity — so this is a point read,
            where V1 had to page a list because schema ids were minted and not derived from
            the name.
        tenant_id: The caller's tenant. Sent as ``X-Tenant-ID``; the route unions this
            partition with SYSTEM itself.

    Returns:
        A :class:`TypeVerdict`. Never raises — a seam that cannot answer is
        ``UNKNOWN``, and the caller decides what to say about that.
    """
    if not entity_type_id:
        return TypeVerdict.ABSENT

    base_url = _base_url()
    if not base_url:
        # NOT a fault, and deliberately not `UNKNOWN`. An absent endpoint is a static
        # deployment posture, not a transient failure: there is no fallback wired here,
        # so the projection is the only answer available and it is the answer this
        # service gave for the whole of Epics 1–4. Reporting a 503 instead would make
        # every genuinely-mistyped type id in such a deployment retryable-forever.
        #
        # The distinction that matters is CONFIGURED-AND-SILENT (a real outage → 503)
        # versus NOT-CONFIGURED (no seam to be silent). Collapsing them was the first
        # version of this and it turned three existing "unknown type is 422" rows into
        # 503s — which was the tests correctly objecting to a rule change dressed up as
        # a lag fix.
        logger.debug(
            "No shared API base URL configured; the projection is the only answer",
            extra={"entity_type_id": entity_type_id},
        )
        return TypeVerdict.NOT_CONFIGURED

    # The catalog's ids are BARE (`person`); a block is addressed by NAMESPACE
    # (`entity.person`). Re-qualified rather than sent as-is, which is what this did and why
    # it answered ABSENT — the one verdict that makes the definition gate REJECT a type — for
    # types that existed and were published.
    #
    # ONE call, because the mapping is exact: an ontology block's namespace is REQUIRED to
    # carry its family qualifier (`ONTOLOGY_SCOPES` on create), so `entity.{id}` is the only
    # namespace this id can belong to. That invariant is what removes the alternative of
    # probing both spellings and doubling this path's cost on every miss.
    namespace = namespace_for_type_slug(entity_type_id, _ENTITY_SCOPE)

    from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy (test seam)

    headers = {"X-Source-Service": "entity-service", "X-Tenant-ID": tenant_id}
    # `service_url`, not a hand-built path: the base already carries the `/v1` stage, so
    # `f"{base_url}/v1/..."` yields `/v1/v1/...` — a 403 from API Gateway BEFORE the
    # authorizer, which a fail-closed caller reads as "unavailable".
    url = service_url(
        ServicePaths.SCHEMAS,
        f"blocks/by-namespace/{quote(namespace, safe='')}/config",
    )

    try:
        response = signed_request("GET", url, headers=headers, timeout=_TIMEOUT_SECONDS)
    except Exception:
        logger.warning(
            "Entity-type confirmation call failed; verdict is UNKNOWN, not ABSENT",
            extra={"entity_type_id": entity_type_id},
            exc_info=True,
        )
        return TypeVerdict.UNKNOWN

    if response.status_code == 404:
        # An authoritative not-found: no block claims this namespace. This is the one
        # response that establishes ABSENT, and it is why the 404 is read explicitly rather
        # than folded into the non-2xx arm below — a 5xx must stay UNKNOWN.
        return TypeVerdict.ABSENT

    if not 200 <= response.status_code < 300:
        logger.warning(
            "Entity-type confirmation returned non-2xx; verdict is UNKNOWN",
            extra={"entity_type_id": entity_type_id, "status_code": response.status_code},
        )
        return TypeVerdict.UNKNOWN

    try:
        payload: Any = response.json() or {}
    except Exception:
        logger.warning(
            "Entity-type confirmation returned an unparseable body; verdict is UNKNOWN",
            extra={"entity_type_id": entity_type_id},
            exc_info=True,
        )
        return TypeVerdict.UNKNOWN

    data = payload.get("data")
    if not isinstance(data, dict):
        # A shape this service does not recognise is not an answer about the type.
        logger.warning(
            "Entity-type confirmation body was not an object; verdict is UNKNOWN",
            extra={"entity_type_id": entity_type_id},
        )
        return TypeVerdict.UNKNOWN

    # The block exists. Whether it is a CONTRACT is a separate question: `activeMajor` is
    # null until a major is published — and null again once every major is deprecated or
    # archived. Those two nulls get different answers.
    if data.get("activeMajor") is not None:
        return TypeVerdict.EXISTS
    if str(data.get("status") or "") in _LIVE_BLOCK_STATUSES:
        # A block this tenant has claimed whose first version is still a draft is a type in
        # creation, and a view bound to it is bound to something real. Admitted on purpose.
        # The Templates import engine creates every resource before it activates any
        # so a type's view is created while the type is a draft a few hundred
        # milliseconds from publish; refusing that failed every first install of a package
        # that ships a type with its page (found on a dev account). Nothing ships early:
        # the view's own publish gate resolves the definition against the catalog and is
        # refused while the type has no published major.
        logger.info(
            "Entity type exists with no published major yet; admitted as a draft type",
            extra={"entity_type_id": entity_type_id},
        )
        return TypeVerdict.EXISTS
    # A deprecated or archived lineage: every major retired. The projection deliberately
    # excludes these, and the fallback must not quietly re-admit them.
    logger.info(
        "Entity type exists but is retired; treated as absent",
        extra={"entity_type_id": entity_type_id, "status": data.get("status")},
    )
    return TypeVerdict.ABSENT


#: The family qualifier a relationship-type namespace carries (``relationship.mentions``).
_RELATIONSHIP_SCOPE = "relationship"


class RelationshipTypeVerdict(Enum):
    """What the authoritative catalog said about one relationship type slug."""

    #: A published contract was read; ``contract`` on the result carries it.
    EXISTS = "exists"
    #: A draft: the block exists, but has no published major yet, so there is no
    #: contract to read -- endpoints and edge metadata are not knowable either way.
    DRAFT = "draft"
    #: No block claims the namespace, or it is retired (every major deprecated or
    #: archived) -- the projection's own exclusion, upheld rather than re-admitted.
    ABSENT = "absent"
    #: The seam could not answer. Not ``ABSENT``: the caller must not report a type
    #: unknown when the truth is "could not check".
    UNKNOWN = "unknown"


@dataclass
class RelationshipTypeConfirmation:
    """The fallback's answer for one relationship type slug."""

    verdict: RelationshipTypeVerdict
    contract: dict[str, Any] | None = None


def confirm_relationship_type(
    relationship_type_id: str, tenant_id: str
) -> RelationshipTypeConfirmation:
    """Ask the Schema service about a relationship type, on a projection miss.

    Same race as :func:`confirm_entity_type`, one level deeper: the Templates import
    engine creates every resource before it activates any -- a relationship-type
    schema and the view that binds it are both CREATED in the same run, but the schema
    is not PUBLISHED until the activation phase that follows, seconds later. A view's
    save during that window used to be refused ENTITYVIEW-010 ("relationship type ...
    is not a published relationship type") for a type that was never going to resolve
    against anything else -- found live: the schema's own publish call landed AFTER the
    view's create had already failed, project_schema_types projection lag included but
    not even the deciding factor.

    Unlike :func:`confirm_entity_type`, a bare existence verdict is not the whole
    answer the validator needs for a PUBLISHED type -- the endpoint contract
    (``sourceTypes``/``targetTypes``/...) is what the relationship rules judge
    against, and the ``RELTYPE#`` projection row is the only place that already
    carries it pre-merged. On an ``EXISTS`` verdict this makes a SECOND call --
    the published major's own version detail
    (``GET /schemas/blocks/{blockId}/versions/{major}``, the same route
    ``resolve_relationship_artifact``'s cold path hits for edge metadata, read here
    for the contract instead of the compiled schema) -- to read it. A ``DRAFT``
    verdict needs no second call: there is no published contract yet, so the
    endpoint and edge-metadata rules have nothing to judge against either way,
    which is exactly the "nothing further is knowable" case ``_relationship_findings``
    already documents for an unresolvable type -- the caller admits the reference
    rather than refusing a page an author cannot yet be wrong about.
    """
    if not relationship_type_id:
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.ABSENT)

    base_url = _base_url()
    if not base_url:
        logger.debug(
            "No shared API base URL configured; the projection is the only answer",
            extra={"relationship_type_id": relationship_type_id},
        )
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.UNKNOWN)

    namespace = namespace_for_type_slug(relationship_type_id, _RELATIONSHIP_SCOPE)

    from infra.sigv4 import signed_request  # noqa: PLC0415 -- lazy (test seam)

    headers = {"X-Source-Service": "entity-service", "X-Tenant-ID": tenant_id}
    config_url = service_url(
        ServicePaths.SCHEMAS,
        f"blocks/by-namespace/{quote(namespace, safe='')}/config",
    )

    try:
        response = signed_request("GET", config_url, headers=headers, timeout=_TIMEOUT_SECONDS)
    except Exception:
        logger.warning(
            "Relationship-type confirmation call failed; verdict is UNKNOWN, not ABSENT",
            extra={"relationship_type_id": relationship_type_id},
            exc_info=True,
        )
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.UNKNOWN)

    if response.status_code == 404:
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.ABSENT)

    if not 200 <= response.status_code < 300:
        logger.warning(
            "Relationship-type confirmation returned non-2xx; verdict is UNKNOWN",
            extra={
                "relationship_type_id": relationship_type_id,
                "status_code": response.status_code,
            },
        )
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.UNKNOWN)

    try:
        payload: Any = response.json() or {}
    except Exception:
        logger.warning(
            "Relationship-type confirmation returned an unparseable body; verdict is UNKNOWN",
            extra={"relationship_type_id": relationship_type_id},
            exc_info=True,
        )
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.UNKNOWN)

    data = payload.get("data")
    if not isinstance(data, dict):
        logger.warning(
            "Relationship-type confirmation body was not an object; verdict is UNKNOWN",
            extra={"relationship_type_id": relationship_type_id},
        )
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.UNKNOWN)

    block_id = data.get("blockId")
    major = data.get("activeMajor")
    status = str(data.get("status") or "")
    if not isinstance(block_id, str) or not block_id:
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.UNKNOWN)

    if major is None:
        if status in _LIVE_BLOCK_STATUSES:
            logger.info(
                "Relationship type exists with no published major yet; admitted as a draft type",
                extra={"relationship_type_id": relationship_type_id},
            )
            return RelationshipTypeConfirmation(RelationshipTypeVerdict.DRAFT)
        # Retired (deprecated/archived): the projection excludes these on purpose.
        logger.info(
            "Relationship type exists but is retired; treated as absent",
            extra={"relationship_type_id": relationship_type_id, "status": status},
        )
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.ABSENT)

    version_url = service_url(
        ServicePaths.SCHEMAS, f"blocks/{quote(block_id, safe='')}/versions/{major}"
    )
    try:
        response = signed_request("GET", version_url, headers=headers, timeout=_TIMEOUT_SECONDS)
    except Exception:
        logger.warning(
            "Relationship-type version read failed; verdict is UNKNOWN",
            extra={"relationship_type_id": relationship_type_id, "block_id": block_id},
            exc_info=True,
        )
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.UNKNOWN)
    if not 200 <= response.status_code < 300:
        logger.warning(
            "Relationship-type version read returned non-2xx; verdict is UNKNOWN",
            extra={
                "relationship_type_id": relationship_type_id,
                "status_code": response.status_code,
            },
        )
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.UNKNOWN)

    try:
        version_payload: Any = response.json() or {}
    except Exception:
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.UNKNOWN)
    version_data = version_payload.get("data")
    if not isinstance(version_data, dict):
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.UNKNOWN)
    relationship = version_data.get("relationship")
    if not isinstance(relationship, dict):
        # A published major with no relationship block is not a relationship-type
        # contract at all -- nothing for these rules to judge against.
        return RelationshipTypeConfirmation(RelationshipTypeVerdict.UNKNOWN)

    logger.info(
        "Relationship type confirmed by the authoritative catalog after a projection miss",
        extra={"relationship_type_id": relationship_type_id, "tenant_id": tenant_id},
    )
    return RelationshipTypeConfirmation(
        RelationshipTypeVerdict.EXISTS,
        contract={
            "source_types": list(relationship.get("sourceTypes") or []),
            "target_types": list(relationship.get("targetTypes") or []),
            "deprecated": False,
            "hierarchy": bool(relationship.get("hierarchy", False)),
            "source_schema_id": block_id,
            "resolvable_major": int(major),
        },
    )
