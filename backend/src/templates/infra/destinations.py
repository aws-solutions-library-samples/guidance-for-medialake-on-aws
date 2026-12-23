"""The ONE cross-domain seam. SigV4 HTTPS to the shared API Gateway, nothing else.

**Templates never invokes another domain's Lambda.** Every destination create,
activate and delete travels as a SigV4-signed HTTPS request through the owning
domain's *public* route, so the platform authorizer runs and the destination's own
creation service, validation and authorization execute unchanged. An import can
therefore never create something the acting user could not have created by hand.

Identity is two-part and both parts are inside the signature:

* ``X-Source-Service: templates-service`` resolves this caller to its seeded
  ``SERVICE#templates-service`` identity, which is the capability ceiling.
* ``X-On-Behalf-Of-User`` (+ ``X-Tenant-ID``, + ``X-On-Behalf-Of-Permissions``)
  carries the **acting user**, and the destination re-authorizes as that actor.
  The authorizer treats an actor header outside ``SignedHeaders`` as absent, so
  these must be applied *before* ``add_auth`` — a header added afterwards is
  silently ignored and the call quietly runs as the bare service principal.

**The adapter owns classification, not the callers.** Every method returns a typed
:class:`DestinationOutcome`, and the HTTP-status → variant mapping is a single
table. A per-destination difference is a *row* in that table, never logic in a
method — otherwise "409 means idempotent hit" and "409 means duplicate-name
refusal" become two readings of the same code in two places, and pipelines and a
schema registry genuinely differ.

**Ambiguity is a first-class outcome.** A duplicate response carrying no id is
``AMBIGUOUS``, never ``REFUSED``: it is the only thing standing between a lost
create response and a permanent orphan. The caller records
``possibly_created = true``, excludes the row from retry, and *includes* it in the
rollback candidate set.

**Every creation carries a deterministic idempotency key** derived from
``(job_id, resource_logical_id)`` in a signature-covered idempotency header — the
``X-Idempotency-Key`` the pre-domains read, or the bare ``Idempotency-Key`` the
agents routes declare (``DestinationSpec.idempotency_header``). Stable across
retries by construction, which is what makes "retry without double-creating"
true rather than hoped.

"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

import botocore.session
import requests
from aws_lambda_powertools import Logger
from botocore.awsrequest import AWSRequest

from shared_utilities.service_signing import sign_platform_request
from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

__all__ = [
    "DESTINATION_SPECS",
    "WORKER_TIMEOUT_SECONDS",
    "Actor",
    "DestinationClient",
    "DestinationOutcome",
    "DestinationSpec",
    "OutcomeKind",
    "carry_identities",
    "classify_create",
    "classify_delete",
    "classify_update",
    "idempotency_key",
]

_SIGV4_SERVICE = "execute-api"

#: Identifies this caller to the shared authorizer's IAM strategy. Must match the
#: registry key seeded in ``infra/stacks/api_stack.py::_seed_service_registry`` —
#: the stack seeds ``templates-service``. The former ``templates-api`` spelling
#: resolved to NO registry entry, so every destination call ran with an empty
#: ceiling and the import engine's first real create was denied at deploy.
SOURCE_SERVICE = "templates-service"

# Endpoint resolution lives in shared_utilities.service_urls.
_ENDPOINT_ENV = "PLATFORM_API_BASE_URL"
_DEFAULT_TIMEOUT_SECONDS = 20.0
#: For the import worker, which runs outside any request and can wait. Longer than API
#: Gateway's 29 s integration timeout, so the worker always gets the gateway's answer
#: (the result, or its 504) instead of giving up first. A pipeline PUT takes 21-28 s on
#: a dev account, and the 20 s default gave up on updates the pipelines service then
#: saved: every such upgrade ended ``partial_failed`` on a change that had landed. The
#: API keeps the default, because it answers inside the same 29 s gateway window.
WORKER_TIMEOUT_SECONDS = 30.0

#: Where the tenant's integrations are read for binding auto-matching. Not in
#: ``DESTINATION_SPECS``: integrations are never *created by* an import, so putting them
#: in the destination table would advertise a create path this service must not have.
_INTEGRATIONS_PATH = "/integrations"
#: The models an import needs: installs each unless one in range exists or is on its way,
#: or answers what it would do on a dry run (runtime-models).
_RUNTIME_REQUIREMENTS_PATH = "/models/runtime/requirements"


# ---------------------------------------------------------------------------
# Actor — an explicit per-call parameter, never derived from the job's creator
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Actor:
    """Who a destination call acts as.

    **Explicit per call, derived from the initiating action**. One delete
    implementation whose actor is caller-supplied is otherwise reachable from the
    recovery path with installer authority — an Editor could roll back deploy-time
    hydration and delete the tenant's default pipelines.

    ``system_installer`` is *not* constructible from a user path: the only factory
    that sets it lives in the hydration entry point, on the same single-module
    custody terms as the task token.
    """

    tenant_id: str
    user_id: str
    permissions: tuple[str, ...] = ()
    system_installer: bool = False

    @classmethod
    def for_user(cls, tenant_id: str, user_id: str, permissions: Any = ()) -> Actor:
        """Build an actor for a real user. Never sets ``system_installer``."""
        return cls(
            tenant_id=tenant_id,
            user_id=user_id,
            permissions=tuple(permissions or ()),
            system_installer=False,
        )

    def headers(self) -> dict[str, str]:
        """Signature-covered identity headers for this actor."""
        headers = {
            "X-Source-Service": SOURCE_SERVICE,
            "X-Tenant-ID": self.tenant_id,
        }
        if self.user_id:
            headers["X-On-Behalf-Of-User"] = self.user_id
        if self.permissions:
            headers["X-On-Behalf-Of-Permissions"] = ",".join(self.permissions)
        return headers


# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------


class OutcomeKind(StrEnum):
    """The closed set of things a destination call can mean."""

    CREATED = "created"
    ALREADY_CREATED = "already_created"
    #: The destination declared, by code, that the identity this body carries (a
    #: tenant-unique name or namespace) is already held. Not a replay: the engine leases
    #: every shared resource before creating it, so the holder is either a resource no
    #: template manages, or an earlier attempt of this same create whose response was
    #: lost — which the create task tells apart by the row's attempt marker.
    IDENTITY_TAKEN = "identity_taken"
    REFUSED = "refused"
    TRANSIENT = "transient"
    AMBIGUOUS = "ambiguous"
    ACTIVATED = "activated"
    DELETED = "deleted"
    ALREADY_DELETED = "already_deleted"
    #: An update landed. Distinct from ``CREATED`` because nothing was minted — the
    #: runtime id is unchanged, which is the entire point of an update.
    UPDATED = "updated"
    #: The resource changed between the preview and the execution, so the plan
    #: describes something that no longer exists in that shape.
    #:
    #: **Never ``TRANSIENT``**. A precondition failure means a tenant
    #: edit arrived during the run; retrying would overwrite exactly the edit the
    #: whole conflict policy exists to protect. The remedy is to re-preview.
    PRECONDITION_FAILED = "precondition_failed"
    #: The resource being updated is not there any more. Terminal for that resource:
    #: an update never re-creates something the tenant deleted, matching the retry
    #: predicate's rule and the planner's ``REFUSED`` disposition.
    GONE = "gone"


@dataclass(frozen=True)
class DestinationOutcome:
    """What a destination call meant. The only thing the adapter returns."""

    kind: str
    runtime_resource_id: str | None = None
    code: str = ""
    #: One short line. Verbose payloads go to correlated logs, never onto the job
    #: item — an unbounded error string is how a 400 KB item budget gets blown in
    #: production rather than in test.
    message: str = ""
    #: The version an update **minted**, where the destination's update verb is
    #: "new version" rather than "mutate in place".
    #:
    #: Read from the response rather than computed, because the destination decides
    #: it: the Schema service auto-bumps MINOR or MAJOR based on its own
    #: breaking-change detection over the resolved contract, so the caller cannot
    #: know the number before asking. The post-update publish is addressed by this
    #: value, which is why it has to travel with the outcome instead of being
    #: rediscovered by a second read (which could observe a different draft).
    minted_version: str = ""

    @property
    def landed(self) -> bool:
        """Whether a resource exists in the tenant as a result of this call."""
        return self.kind in {OutcomeKind.CREATED.value, OutcomeKind.ALREADY_CREATED.value}

    @property
    def removed(self) -> bool:
        """Whether the resource is gone. Not-found on delete counts as gone."""
        return self.kind in {OutcomeKind.DELETED.value, OutcomeKind.ALREADY_DELETED.value}

    @property
    def updated(self) -> bool:
        """Whether an update landed on the existing resource."""
        return self.kind == OutcomeKind.UPDATED.value

    @property
    def retryable(self) -> bool:
        return self.kind == OutcomeKind.TRANSIENT.value


def _truncate(text: str, limit: int = 240) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------------------------------------------------------------------------
# Destination specs — which route owns each kind, and how it differs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DestinationSpec:
    """Where a resource kind is created, activated and deleted.

    Route templates rather than hand-built URLs, because "which path" is adapter
    data: a method that assembles its own URL is a second place the seam lives.

    A template may carry two placeholders. ``{runtime_id}`` is the created
    resource's id. ``{variant}`` is which of the destination's create routes the
    resource targets, for a destination that exposes more than one — the Schema
    service addresses seven sub-collections and derives a schema's scope and grain
    from the URL, so the route is the only thing that records what the schema is.
    """

    name: str
    create_path: str
    #: ``None`` when the destination has no separate activation step — creation is
    #: activation. Declared as ``None`` rather than omitted so a missing activation
    #: is a decision on the record.
    activate_path: str | None
    delete_path: str
    #: Request body the activation call carries, if any. ``None`` sends no body.
    #: Declared because an activation can be a *lifecycle* POST with a payload
    #: rather than a bare trigger — publishing a prompt version records a
    #: release notes, and those notes are import lineage worth stating.
    activate_body: dict[str, Any] | None = None
    #: The HTTP verb the activation call uses. ``POST`` for a lifecycle *trigger*
    #: (publish a prompt version, publish a schema major, publish a view) — the
    #: default, because every activation was a POST until the Agents API introduced two that are
    #: not. Agents make a version the default with ``PUT /agents/{id}/default-version``
    #: and skills with ``PATCH /agents/skills/{id}``, both idempotent writes to a
    #: *pointer* rather than a POST that mints something, so the verb is a per-route
    #: fact. Hardcoding ``POST`` in :meth:`DestinationClient.activate` would have made
    #: an agent's default-version call a ``POST`` the route does not expose.
    activate_method: str = "POST"
    #: The create-body key the activation call carries the **minted version** under.
    #:
    #: ``""`` for every destination whose activation needs no version named in a body:
    #: a prompt/schema/view publish addresses the version in the *path* or is a bare
    #: trigger. Agents and skills are the exception — the entity and its version are
    #: separate resources, so making the version the default is a third call that
    #: has to *name* it: ``PUT .../default-version`` takes ``{version}`` and
    #: ``PATCH .../skills/{id}`` takes ``{defaultVersion}``. The version is
    #: service-minted (``AgentVersion``/``SkillVersion`` ``version`` is ``readOnly``),
    #: so it is read from the publish response rather than known by construction, which
    #: is why it travels on the resource state between the create and activate phases
    #: (``imports_repository.set_resource_state``'s ``seed_version``) rather than being
    #: recomputed. Where this is set and no minted version is available, activation
    #: refuses with ``no_minted_version`` rather than addressing a pointer with an empty
    #: string — the same fail-closed stance :meth:`activate_after_update` takes.
    activate_version_field: str = ""
    #: A second body key that receives the same version (prompts: the template version is
    #: both the published ``version``, and the ``sourceTemplateVersion`` recorded
    #: beside it, so update availability can compare lineage without reading versions).
    activate_version_echo_field: str = ""
    #: Where the version to activate comes from. ``minted`` (default): the publish/seed
    #: response. ``template``: the template resource's own semantic version — the
    #: import-only publish field only the Templates destination may send.
    activate_version_source: str = "minted"
    #: The request header this destination's write routes read the idempotency key
    #: from. ``X-Idempotency-Key`` for the domains addressed before the agents routes; those
    #: routes declare the key under the bare ``Idempotency-Key`` name (the
    #: ``IdempotencyKey`` parameter in ``docs/api/agents.yaml``, which the gateway
    #: interceptor also supplies under that spelling). A header name is addressing,
    #: so it is a row rather than a branch in ``_send``: a destination that read
    #: the key under a name the client never sent would create a duplicate on every
    #: retry, because the route would treat each attempt as a first write.
    idempotency_header: str = "X-Idempotency-Key"
    #: How removal travels. Almost every destination exposes a literal ``DELETE``;
    #: the Schema service deliberately has none ("no destructive deletes") — its removal semantics are a lifecycle ``POST``
    #: (V2: ``…/versions/1/deprecate``). Note that this path does NOT drive the
    #: lineage badge: liveness comes from the destination's own events
    #: (``BlockArchived`` for V2 blocks), and the rollback machine records its
    #: own removals. A method+body pair on the spec keeps that a *row*
    #: difference, not logic in ``delete()``.
    delete_method: str = "DELETE"
    #: Request body the removal call carries, if any.
    delete_body: dict[str, Any] | None = None
    #: Where to list the resource's versions when removal is **per version**. ``None``
    #: everywhere but schemas: there, ``delete_path`` carries ``{version}`` and removal
    #: deprecates every ACTIVE major listed here. A fixed major was wrong twice over —
    #: after a template upgrade minted major 2, an uninstall deprecated the superseded
    #: major 1 and left major 2 governing the namespace.
    delete_versions_path: str | None = None
    #: How a resource this destination ARCHIVED is brought back before a reinstall publishes
    #: onto it (``POST``, no body). ``None`` where publishing alone revives it (schemas: a new
    #: major on the held block) or where removal frees the identity. Prompts need it: an
    #: archived prompt accepts no draft edit, so the reinstall restores it first.
    revive_path: str | None = None
    #: Where ``observe()`` GETs the resource for the rollback modification check.
    #: ``None`` means the delete path doubles as the item path (true wherever
    #: removal is a literal ``DELETE`` on the item). Declared separately because
    #: a destination whose removal is a lifecycle POST (schemas) has a delete
    #: path that is NOT addressable with GET.
    item_path: str | None = None
    #: A SECOND create call, for a destination where creation alone leaves nothing usable.
    #:
    #: ``None`` for every destination but schemas. A V2 block is a container: ``POST
    #: /schemas/blocks`` yields ``latestMajor: 0`` and no fields, and the fields are a
    #: separate ``POST .../versions``. Modelled as a route on the spec rather than a branch
    #: in :meth:`DestinationClient.create` for the same reason ``delete_method`` and
    #: ``delete_body`` are rows: the difference between destinations is *addressing*, and a
    #: method that branched on ``destination ==`` would put it in two places.
    #:
    #: Runs only when the create SUCCEEDED and returned a runtime id. A failure here is
    #: reported as ``FAILED``/``seed_failed`` **carrying the runtime id**, because the block
    #: exists at that point and an import that forgot it would leak an unreferenced block
    #: that also holds the namespace.
    seed_path: str | None = None
    #: Which authored-body keys the seed call carries — and, by omission, which the CREATE
    #: call carries. The two request models both forbid extras, so the body is split rather
    #: than sent whole to each.
    seed_body_fields: tuple[str, ...] = ()
    #: Response fields to read the runtime id from, in order.
    id_fields: tuple[str, ...] = ("id",)
    #: The create-body field that carries the resource's DISPLAY NAME — the
    #: mirror of ``id_fields`` (where the id is read *from*, this is where the
    #: name is written *to*). It is the one field the engine injects rather than
    #: taking from the authored body, because the second substitution surface
    #: lets the importing user name their own copy.
    #:
    #: Declared per destination because the contracts genuinely differ:
    #: ``POST /prompts`` has no ``name`` at all and requires ``displayName``, and
    #: request models forbid extra fields — so sending ``name`` there was refused
    #: outright, which is why **no prompt-kind resource could be imported**.
    #: Everything else in the body still comes from the authored content: the
    #: engine holds one field name per destination, not a per-destination schema.
    name_field: str = "name"
    #: The destination's names are slugs, so the chosen display name is slugged.
    name_slug: bool = False
    #: Error codes that mean, unambiguously, "the identity in this body is already
    #: held" — a tenant-unique name or namespace. A DECLARED code is what makes a 409
    #: decidable: without one the engine must treat it as ``AMBIGUOUS``. There is no
    #: renaming on a collision: a shared resource exists once per tenant, and a holder
    #: the engine does not manage is a refusal the user resolves.
    identity_conflict_codes: frozenset[str] = frozenset()

    #: The destination's own **edit counter**, if it publishes one.
    #:
    #: This is the only signal that reliably answers "has the tenant changed this?", and
    #: it is why the timestamp is a fallback rather than the primary. `updatedAt` moves
    #: for writes that are *ours*: the pipelines service finishes deploying
    #: asynchronously, ~31s after the import's state machine has already finished, so
    #: even a read-back taken at the very end of an import predates the destination's own
    #: last write. For example: created ``17:18:47.104458Z``, read back
    #: ``17:18:47.861550Z``, deploy landed ``17:19:19.398496Z``.
    #:
    #: A revision counter does not move for that write. `update_pipeline` increments
    #: ``current_version`` only when ``configuration`` is among the changed fields
    #: (`pipelines/api/routes/update_pipeline.py`), which is exactly the tenant edit this
    #: gate is trying to detect. Both an untouched hydrated pipeline from yesterday and
    #: one imported minutes ago report ``currentVersion == 1`` while their ``updatedAt``
    #: sits 31s past creation.
    revision_field: str | None = None
    #: What this destination's revision counter reads at creation, before any edit. Lets
    #: the gate judge a resource imported before baselines were recorded: a counter still
    #: at its initial value has not been edited, which is a fact about the counter rather
    #: than an inference about time.
    initial_revision: int = 1

    # -- update ----------------------------
    #
    # **``None`` means this destination cannot be updated**, and every resource of
    # that kind plans as ``REFUSED`` with a stated reason. Fail closed and honestly:
    # a destination with no declared update route is one whose update semantics
    # nobody has established, and inventing one here — "PATCH the item, it usually
    # works" — is how an import engine silently destroys tenant content.
    #
    # Declared as rows rather than a method per destination because the four
    # destinations' version models genuinely differ and the differences
    # are all *addressing*: which route, which verb, what precondition, what has to
    # happen afterwards. A method that branched on ``destination ==`` would put those
    # differences in two places, which is the mistake ``delete_method`` /
    # ``delete_body`` already avoided.

    #: Where an update of an existing resource is sent. May carry ``{runtime_id}``
    #: and ``{variant}``, like every other route template.
    update_path: str | None = None
    update_method: str = "PATCH"
    #: The **request header** through which this destination enforces optimistic
    #: concurrency, if it enforces any.
    #:
    #: ``None`` does not mean "no precondition is checked" — it means *the
    #: destination does not check one*, so the update worker has to pre-flight an
    #: ``observe()`` and compare the plan's recorded revision itself. That check is
    #: read-then-write and therefore **not atomic**: an edit landing between the read
    #: and the write is lost. Stating which destinations are in that position, rather
    #: than pretending all four are equivalent, is the difference between a known
    #: bounded race and an unexamined one.
    update_precondition: str | None = None

    #: Where the precondition VALUE is read from, when that is not the item route.
    #:
    #: ``None`` means the item route's own ``updatedAt``/revision is the value to send —
    #: true wherever the destination guards the same record you read.
    #:
    #: Prompts are the exception, and it is not a subtlety: ``PUT /prompts/{id}/draft``
    #: compares ``If-Unmodified-Since-Version`` against the **draft's** ``updatedAt``,
    #: which is a *different record* from the prompt item's. For one
    #: untouched prompt: item ``…233293Z``, draft ``…233124Z`` — 169 microseconds apart,
    #: and never equal. Reading the value from the item therefore made **every** prompt
    #: update fail ``CONFLICT / Draft was modified by another request``, on the first one
    #: that ever reached the destination.
    #:
    #: A row rather than a branch, and a separate route read rather than reuse of
    #: ``observe()``, for the same reason ``update_identity`` is: the item route does not
    #: carry the value, so the value has to come from where it lives.
    precondition_path: str | None = None
    #: Whether the resource needs a second call to become live after the update:
    #: pipelines must be redeployed, prompts and schemas must publish the version the
    #: update produced. ``False`` where the update is complete on its own (agents).
    post_update_activate: bool = False
    #: The activation route to use **after an update**, when it differs from the
    #: post-create one. ``None`` reuses ``activate_path``.
    #:
    #: Schemas are why this exists: creation publishes the known-by-construction
    #: ``1.0.0``, and that literal is baked into ``activate_path``. An update
    #: publishes whatever version the destination just minted, so the route needs a
    #: ``{version}`` placeholder filled from the update response.
    update_activate_path: str | None = None
    #: A ``DELETE`` sent before the seed and before an update, for a destination whose
    #: update writes into a single per-resource draft (schemas). A leftover draft from an
    #: interrupted import would otherwise refuse the write; ``404`` means there was none.
    discard_draft_path: str | None = None
    #: Destination error codes that, on activation, mean "already current": the update
    #: carried no change, so there is nothing to publish. Reported as activated, and the
    #: draft the update left is discarded.
    activate_noop_codes: frozenset[str] = frozenset()
    #: Response fields to read the minted version from, for a
    #: ``update_activate_path`` carrying ``{version}``. Empty where the update
    #: mutates in place and mints nothing.
    version_fields: tuple[str, ...] = ()
    #: The create-body keys an **update** may carry, where the update route accepts a
    #: narrower body than the create route.
    #:
    #: Empty means "send the whole rendered body", which is right for a destination
    #: whose update contract is a subset-tolerant version of its create contract.
    #:
    #: Declared per destination because the two contracts genuinely differ and the
    #: difference is enforced: ``POST /schemas/{v}/{id}/versions`` takes
    #: ``CreateVersionRequest`` — ``fields``, ``composes``, ``relationship`` — and
    #: forbids extra keys, so sending the create payload's ``name`` is refused with
    #: ``400 name: Extra inputs are not permitted``. A schema update fails on exactly
    #: that, because the rendered body is the *create*
    #: payload and nothing had said which part of it an update is allowed to send.
    #:
    #: A list rather than a per-destination shaping function, for the same reason
    #: ``delete_method`` is a field: it keeps "which fields" a row difference instead of
    #: logic in the executor.
    update_body_fields: tuple[str, ...] = ()

    #: Which sub-object of the rendered create body the update route actually takes.
    #:
    #: Empty means the update takes the payload at the top level (schemas, pipelines,
    #: agents). ``"draft"`` for prompts, whose create payload wraps the editable content
    #: and whose update route takes that content unwrapped — so a top-level narrowing
    #: matched nothing and sent an empty body.
    #:
    #: A field rather than a code path in the executor, same argument as
    #: ``update_body_fields``: the shape difference belongs in the table where all four
    #: destinations' contracts can be read side by side.
    update_body_root: str = ""

    def update_body(self, rendered: dict[str, Any]) -> dict[str, Any]:
        """Narrow a rendered create body to what this destination's update accepts.

        Two reductions, in order, and both are load-bearing:

        1. ``update_body_root`` descends into the sub-object the update route takes. A
           prompt's create payload wraps the editable content in ``draft`` and the update
           route (``PUT /prompts/{id}/draft``) takes that content *unwrapped*. Narrowing
           at the top level found none of the fields and sent ``{}`` — which the service
           correctly refused as ``category: Field required``.
        2. ``update_body_fields`` then drops anything the route does not accept. The names
           must be spelled in **the destination's own dialect**, because that is what the
           rendered body is: a snapshot authored against the destination's contract, never
           case-converted. ``modality_io`` matched nothing; the body says ``modalityIo``.

        Keys absent from ``rendered`` are simply not sent — an update that carried a key
        with a fabricated default would overwrite a tenant value with a guess.
        """
        body = dict(rendered)
        if self.update_body_root:
            nested = body.get(self.update_body_root)
            # A body with no such key is a body this update cannot be built from. Sending
            # the un-narrowed create payload instead would be a guess, and `extra=forbid`
            # at the destination turns a guess into an opaque 400.
            body = dict(nested) if isinstance(nested, dict) else {}
        if not self.update_body_fields:
            return body
        return {key: body[key] for key in self.update_body_fields if key in body}

    #: How to carry the **existing** items' identities into an update body, for a
    #: destination that diffs a keyed collection by an id the template cannot know.
    #:
    #: ``(route, list_field, match_key, carry_key)`` — read ``route``, index its items by
    #: ``match_key``, and stamp ``carry_key`` onto the matching items of the body's
    #: ``list_field``.
    #:
    #: This exists because of a real, measured outcome rather than a hypothetical. A
    #: template's schema body is **identity-free**: the author writes field *names*,
    #: because a field id is minted by the Schema service. Its breaking-change detection
    #: matches fields by ``fieldId``, so an update that sends the authored fields
    #: verbatim looks like *every field removed and every field added* — and the service
    #: correctly bumps **MAJOR**. For example, adding one optional field to
    #: ``review-output-schema`` published ``2.0.0``, not ``1.1.0``.
    #:
    #: The consequence is not cosmetic. A MAJOR bump means consumers pinned to the old
    #: major keep resolving the old contract and **never receive the addition** — so the
    #: update would deliver nothing to the pipeline that reads the schema, while
    #: announcing a breaking change that did not happen. That contradicts the whole
    #: reason schemas are the safest destination to update (additive by
    #: construction).
    #:
    #: A separate route because the *item* route does not carry fields — measured: ``GET
    #: /schemas/asset-schemas/{id}`` returns the definition and its version pointers, and
    #: no field list. The ids live on the versions route, which is therefore where they
    #: have to be read from.
    update_identity: tuple[str, str, str, str] | None = None

    @property
    def updatable(self) -> bool:
        """Whether this destination declares an update route at all."""
        return self.update_path is not None

    #: Whether re-hydrating a changed version of this destination's content is a
    #: **republish** rather than a remove-then-re-import.
    #:
    #: The generic supersede path (``hydration._supersede``) observes the live
    #: resource, decides a modification verdict, deletes it, and re-imports. For a
    #: destination whose own create+activate pair already mints a NEW immutable
    #: version and swaps the live pointer in one transaction, that is both wrong
    #: and destructive: a changed seed is version-bumped "via
    #: publish-new-version (never delete/re-import)", and the delete here would
    #: archive a platform default every tenant resolves at rung 2 — for the
    #: duration of the re-import, every entity page falls back.
    #:
    #: It also cannot be judged: ``modification_verdict`` reads
    #: ``revision_field`` off the TOP LEVEL of the observed payload, and
    #: ``GET /entity-views/{id}`` answers ``{entityTypeId, draft, active}`` — no
    #: top-level revision and no top-level ``updatedAt``, so the verdict would be
    #: decided by a fallback over absent data.
    #:
    #: Where this is ``True``, ``hydrate_entry`` skips ``_supersede`` and
    #: re-submits the import; the destination's create mints a fresh draft and its
    #: activate publishes it as the next version.
    supersede_by_republish: bool = False

    #: The route that updates a resource's MUTABLE METADATA in place, for a
    #: destination whose ``update_path`` mints a new immutable version and
    #: therefore cannot carry it.
    #:
    #: Exists for schemas: ``POST .../versions`` takes fields/relationship/
    #: keyPolicy/granularityPolicy ONLY (``update_body_fields``), while
    #: ``displayName``/``description``/``presentation`` are block attributes
    #: that ``PATCH /schemas/blocks/{id}`` owns. Before this hop existed, a
    #: template update that changed a type's presentation delivered the version
    #: half and SILENTLY dropped the metadata half — the narrowed update body
    #: discarded it, and no route ever received it. Restoring presentation to
    #: the shipped bodies made that loss visible: an existing install could
    #: never be repaired by re-hydration alone.
    metadata_update_path: str | None = None
    metadata_update_method: str = "PATCH"
    #: The authored-body keys the metadata hop carries. Disjoint from
    #: ``update_body_fields`` by construction — both request models forbid
    #: extras, so a key sent to the wrong route is a 400.
    metadata_body_fields: tuple[str, ...] = ()

    #: Error codes on a **409** that mean, unambiguously, "the resource this body
    #: addresses already exists" — for a destination whose addressable id is
    #: carried in the AUTHORED BODY rather than minted by the service.
    #:
    #: Without a declaration, such a 409 is ``AMBIGUOUS`` (the correct default:
    #: "duplicate, refused" and "idempotent hit, already yours" are both readings
    #: of a bare 409, and guessing either way risks an orphan or a duplicate). But
    #: for entity-views the case is nameable: an interrupted deploy that created a
    #: draft and died before publishing leaves exactly that draft, and the id it
    #: is filed under is the ``entityTypeId`` sitting in the body we just sent. So
    #: the outcome is decidable, and deciding it is what lets the next deploy
    #: adopt the draft and publish it instead of parking a reconciliation.
    #:
    #: The id is read from the REQUEST body through the same ``id_fields``
    #: declaration used on responses, so there is one statement per destination of
    #: where its id lives.
    already_exists_codes: frozenset[str] = frozenset()

    #: The query parameter through which a **bodyless** lifecycle call (activate,
    #: delete, observe) selects WHICH PARTITION it addresses — or ``None`` where the
    #: destination has one partition and needs no selector, which is every
    #: destination but entity-views.
    #:
    #: Declared as spec data with the VALUE supplied per call, because the value is a
    #: property of the CONTENT and not of the destination. A constant in the path
    #: template (``…/publish?scope=platform``) is the same mistake one level down: the
    #: entity-views destination serves both platform seeds and ``scope: tenant``
    #: archetypes, so a hardcoded selector publishes a tenant's own imported view into
    #: the reserved partition, and its rollback archives the platform default every
    #: tenant on the deployment resolves.
    #:
    #: The absent case is deliberately the SAFE one: no selector means the caller's own
    #: tenant partition, which is both today's behaviour for every other destination
    #: and the conservative answer when a scope cannot be resolved (a lifecycle call
    #: lands, or fails, inside the caller's own tenant — never in SYSTEM).
    scope_query_param: str | None = None
    #: The AUTHORED-BODY field whose value fills :attr:`scope_query_param`. Stated so
    #: the engine reads the scope from the one place that decides it — the document the
    #: author wrote — rather than from a second declaration that can disagree with it.
    scope_body_field: str | None = None

    @property
    def requires_variant(self) -> bool:
        """Whether this destination's routes need a ``{variant}`` to be addressable."""
        return "{variant}" in self.create_path

    @property
    def selects_partition(self) -> bool:
        """Whether this destination's lifecycle calls carry a partition selector."""
        return bool(self.scope_query_param and self.scope_body_field)

    def route(
        self,
        template: str,
        *,
        runtime_id: str = "",
        variant: str | None = None,
        scope: str | None = None,
        version: str = "",
    ) -> str:
        """Fill a route template. Refuses to send a half-filled path.

        An unfilled ``{variant}`` would produce a literal ``/schemas/{variant}``,
        which 404s — recoverable, but as a confusing destination error rather than
        as the missing-declaration it is. A missing variant is caught here instead,
        and a missing ``{version}`` for the same reason: publishing
        ``/versions//publish`` would 404 in place of saying that the update told us
        no version number.

        ``scope`` appends :attr:`scope_query_param` when the destination declares one
        AND a value is supplied. It is appended rather than templated so the selector
        is one statement on the spec instead of a literal repeated in three path
        templates — and so a destination that does not declare one cannot be handed a
        selector by accident (that is refused, for the same reason a stray variant is:
        a silently ignored partition selector is the failure mode with no symptom).
        """
        if "{variant}" in template and not variant:
            raise ValueError(
                f"destination {self.name!r} addresses several sub-collections and this "
                "call supplied no variant; the plan must carry one"
            )
        if "{variant}" not in template and variant:
            raise ValueError(
                f"destination {self.name!r} has a single route and takes no variant, "
                f"but {variant!r} was supplied"
            )
        if "{version}" in template and not version:
            raise ValueError(
                f"destination {self.name!r} addresses this route by version and the "
                "update reported none; the response carried no "
                f"{' / '.join(self.version_fields) or 'version'} field"
            )
        path = template.format(runtime_id=runtime_id, variant=variant or "", version=version)
        selector = (scope or "").strip()
        if not selector:
            return path
        if not self.scope_query_param:
            raise ValueError(
                f"destination {self.name!r} has a single partition and takes no scope "
                f"selector, but {scope!r} was supplied"
            )
        joiner = "&" if "?" in path else "?"
        return f"{path}{joiner}{self.scope_query_param}={selector}"


DESTINATION_SPECS: dict[str, DestinationSpec] = {
    "pipelines": DestinationSpec(
        name="pipelines",
        create_path="/pipelines",
        activate_path="/pipelines/{runtime_id}/deploy",
        delete_path="/pipelines/{runtime_id}",
        id_fields=("pipelineId", "pipeline_id", "id"),
        identity_conflict_codes=frozenset({"PIPE_003"}),
        # The destination whose activation write is asynchronous, and therefore the one
        # the timestamp comparison cannot judge. See `DestinationSpec.revision_field`.
        # `editRevision`, not `currentVersion`: a rename, a note or a pin is a tenant edit
        # but not a new pipeline version, so `currentVersion`
        # stays put for it and the pipeline would read as untouched. `editRevision` moves
        # for every definition or presentation save, never for a layout-only one.
        revision_field="editRevision",
        # `PATCH /pipelines/{id}` mints a new pipeline version and snapshots the prior
        # one (`update_pipeline.py`: `current_version += 1` then `create_version`), so
        # the update is reversible by redeploying the retained version — which is what
        # earns pipelines a place in stage 2 rather than stage 3.
        #
        # It enforces NO precondition of its own: there is no `If-Match` on the route.
        # So the plan's recorded `currentVersion` is checked by the update worker
        # against a pre-flight `observe()`, and that check is not atomic. Bounded and
        # stated rather than hidden — see `DestinationSpec.update_precondition`.
        update_path="/pipelines/{runtime_id}",
        update_method="PATCH",
        update_precondition=None,
        # `UpdatePipelineRequest`. `templateVersion` is sent so the pipeline's
        # `source_template_version` follows an in-place upgrade instead of naming the
        # first-imported version forever; `templateId` stays create-only (an upgrade
        # never changes which template a pipeline came from) and PATCH refuses it. `name`
        # is deliberately included because a template that renames its pipeline means
        # it, and PATCH treats an omitted field as "leave unchanged".
        update_body_fields=("name", "description", "configuration", "tags", "templateVersion"),
        # A patched pipeline is a new *version*; the live graph only changes when it is
        # deployed. Skipping the redeploy would report an update that had not happened.
        post_update_activate=True,
    ),
    "prompts": DestinationSpec(
        name="prompts",
        create_path="/prompts",
        # A created prompt has a draft and no version, so nothing can resolve it yet.
        # Activation publishes the TEMPLATE's semantic version as the prompt version
        # (`POST /prompts/{id}/versions` with the import-only `version` field —
        # accepted only from this service principal) and records it beside as
        # `sourceTemplateVersion`, so update availability compares lineage only.
        activate_path="/prompts/{runtime_id}/versions",
        activate_body={"release_notes": "Published by template import"},
        activate_version_field="version",
        activate_version_echo_field="sourceTemplateVersion",
        activate_version_source="template",
        # Archive is removal (refused while pipeline bindings exist, restorable); the
        # route is `POST .../archive` (DELETE is gone).
        delete_path="/prompts/{runtime_id}/archive",
        delete_method="POST",
        # The archive path is not GETtable, so the item read `observe()` makes is stated.
        item_path="/prompts/{runtime_id}",
        # Archive is removal; restore is its inverse, and a reinstall of a prompt an
        # uninstall archived runs it before publishing the release as the next version.
        revive_path="/prompts/{runtime_id}/restore",
        id_fields=("promptId", "prompt_id", "id"),
        identity_conflict_codes=frozenset({"PROMPTS-005", "PROMPTS-026"}),
        name_field="name",
        # Prompts update by ADDITION: replace the mutable draft, then publish the template's
        # version. Every prior version stays resolvable, so anything pinned to one is
        # untouched and a revert is re-pointing a label.
        update_path="/prompts/{runtime_id}/draft",
        update_method="PUT",
        # The one destination that enforces its own optimistic lock: `put_draft` reads
        # `If-Unmodified-Since-Version` against the draft's `updatedAt`.
        update_precondition="If-Unmodified-Since-Version",
        precondition_path="/prompts/{runtime_id}/draft",
        # The v3 `ContentRequest` — the `draft` half of the create
        # payload, in the destination's own camelCase spellings. Catalog metadata (`name`,
        # `description`, `tags`) belongs to `PATCH /prompts/{id}` and is refused here.
        update_body_root="draft",
        update_body_fields=(
            "promptType",
            "variables",
            "cache",
            "recommended",
            "body",
            "produces",
            "output",
            "timeSource",
            "instructions",
            "segmentDuration",
            "definitions",
        ),
        # `POST /prompts/{id}/versions` with the template's version — the same route
        # creation uses, so `activate_path` is reused and `update_activate_path` stays `None`.
        post_update_activate=True,
    ),
    "nodes": DestinationSpec(
        name="nodes",
        create_path="/nodes",
        activate_path=None,
        delete_path="/nodes/{runtime_id}",
        id_fields=("nodeId", "node_id", "id"),
        identity_conflict_codes=frozenset({"NODE_007_ALREADY_EXISTS"}),
        # No update route declared. `PATCH /nodes/{id}` exists, but a node is a
        # *catalog definition* other tenants' pipelines are composed against, not a
        # tenant resource an import owns — so what "update the tenant's copy" would
        # even mean here has never been established. Left `None` so every node plans
        # as REFUSED with a reason, rather than being patched on an assumption.
    ),
    "agents": DestinationSpec(
        name="agents",
        # The Agents API splits an agent into three resources, so creation is a three-hop
        # sequence rather than one write. `POST /agents` mints the `Agent` entity from
        # `{ownerScope, displayName}` (+ `capabilities`) — everything the authored body
        # carries that is NOT a version key. The `AgentVersion` keys are the `seed_path`
        # half below, and making the version the default is `activate_path`. This
        # reverses today's single `POST /agents` with a flat body.
        create_path="/agents",
        # Publish the first `AgentVersion` (`POST /agents/{id}/versions`): the
        # instructions and the model choice. `instructions`, `supportedModels` and
        # `defaultModelProfileId` are the version's REQUIRED keys and are refused by
        # `Agent` (which forbids extras), so the body is split here rather than sent
        # whole to the create route. A second create call is exactly what `seed_path`
        # models — the same mechanism schemas use for a block's first major.
        seed_path="/agents/{runtime_id}/versions",
        # `limits` is required at publish (`AgentRegistry._validate_limits`); without it
        # every agent import created the agent and then failed the version with 422.
        seed_body_fields=("instructions", "supportedModels", "defaultModelProfileId", "limits"),
        # Make the published version the default (`PUT /agents/{id}/default-version`,
        # body `DefaultVersion {version}`). A PUT to a pointer, not a POST that mints —
        # so `activate_method` is PUT and no idempotency key is sent (the route declares
        # no `IdempotencyKey`). The version is service-minted and read back from the
        # publish response; `activate_version_field` names where it goes in the body.
        activate_path="/agents/{runtime_id}/default-version",
        activate_method="PUT",
        activate_version_field="version",
        # The Agents routes read the idempotency key under the bare `Idempotency-Key` name.
        idempotency_header="Idempotency-Key",
        delete_path="/agents/{runtime_id}",
        id_fields=("agentId", "agent_id", "id"),
        # `Agent` requires `displayName` and has no `name`; the authored body carries it
        # and the engine injects the importing user's chosen display name there.
        name_field="displayName",
        # The published version is the one just minted. `version` is read back from the
        # `AgentVersion` publish response (`readOnly`), so `version_fields` names it and
        # `_seed` carries it onto the outcome for the activate phase to address.
        version_fields=("version",),
        # An update REPUBLISHES rather than mutating in place, which is what makes it
        # reversible — the prior version stays resolvable and a revert is re-pointing
        # the default. This replaces today's `PATCH /agents/{id}`, the one genuinely
        # irreversible update in the platform. The update publishes a new `AgentVersion`
        # (`update_path` + `update_method` POST) and then makes it the default
        # (`update_activate_path`), carrying only the version keys.
        update_path="/agents/{runtime_id}/versions",
        update_method="POST",
        update_precondition=None,
        update_body_fields=("instructions", "supportedModels", "defaultModelProfileId", "limits"),
        post_update_activate=True,
        update_activate_path="/agents/{runtime_id}/default-version",
    ),
    "schemas": DestinationSpec(
        name="schemas",
        # ONE create route. V1 addressed seven typed sub-collections and derived a schema's
        # scope and grain from the URL segment alone, which is why `{variant}` existed and why
        # a hardcoded route silently mis-filed six of the seven types. A V2 block carries
        # `scope` and `plane` in its BODY, so the route no longer encodes what the schema is
        # and there is nothing left for a variant to select.
        create_path="/schemas/blocks",
        # **A block is not a contract; its MAJORS are.** Creating one yields an empty
        # container at `latestMajor: 0` — so unlike every other destination here, creation
        # alone leaves nothing usable. The fields land in a second call, which is what
        # `seed_path` is: a third hop between create and activate, run inside `create()`.
        seed_path="/schemas/blocks/{runtime_id}/draft",
        # Exactly the version's own keys. The draft create forbids extras and
        # `CreateBlockRequest` forbids these, so the body has to be SPLIT rather than sent
        # twice — sending the whole authored body to either end is a 400.
        seed_body_fields=("fields", "relationship", "keyPolicy", "granularityPolicy", "open"),
        # The draft is published; the schema service picks the bump, so no number is named.
        activate_path="/schemas/blocks/{runtime_id}/draft/publish",
        # An earlier interrupted import can leave the block's one draft behind.
        discard_draft_path="/schemas/blocks/{runtime_id}/draft",
        # An unchanged body publishes nothing: the import is already current.
        activate_noop_codes=frozenset({"SCHEMA-072"}),
        # Still no DELETE and removal is still deprecate. Deprecation is immediate and
        # takes no body.
        delete_path="/schemas/blocks/{runtime_id}/versions/{version}/deprecate",
        delete_method="POST",
        # Every live major, not major 1: an update may mint a new major, and removal has
        # to stop whichever one governs the namespace. `pageSize` at the route's ceiling
        # so one read sees every version a template could have published.
        delete_versions_path="/schemas/blocks/{runtime_id}/versions?pageSize=200",
        item_path="/schemas/blocks/{runtime_id}",
        id_fields=("blockId", "block_id", "id"),
        # `CreateBlockRequest` has no `name`: a block's tenant-unique identity IS its
        # `namespace`, which the authored body carries. So the engine's one injected field
        # (the display name the importing user chose) goes to `displayName`.
        name_field="displayName",
        # SCHEMA-043 is the namespace-collision code, raised by the conditional put on the
        # claim row. Declaring it keeps a bare 409 decidable.
        identity_conflict_codes=frozenset({"SCHEMA-043"}),
        # Schemas update through the block's one draft: create it from the newest live
        # major with the template's content, then publish. `PATCH /schemas/blocks/{id}`
        # edits mutable ATTRIBUTES and cannot carry fields, and a published row is
        # immutable by construction. The server picks major, minor or patch.
        update_path="/schemas/blocks/{runtime_id}/draft",
        update_method="POST",
        update_precondition=None,
        post_update_activate=True,
        # The version's keys only. Metadata lives on the block, which PATCH owns —
        # and which the metadata hop below actually delivers.
        update_body_fields=("fields", "relationship", "keyPolicy", "granularityPolicy", "open"),
        metadata_update_path="/schemas/blocks/{runtime_id}",
        metadata_update_method="PATCH",
        metadata_body_fields=("description", "presentation"),
        # Field ids are AUTHORED in V2, not minted by the service — a body references catalog
        # fields by `fieldId` — but the identity read stays for the same reason it was added:
        # without it every additive change diffs as a full replacement.
        update_identity=(
            "/schemas/blocks/{runtime_id}/versions",
            "fields",
            "name",
            "fieldId",
        ),
    ),
    "entity-views": DestinationSpec(
        name="entity-views",
        # The request body IS the View Definition document (the contracts schema is
        # the request contract) and it carries its own `scope: "platform"`, which
        # is what routes the create into the reserved SYSTEM partition.
        create_path="/entity-views",
        # A created view is a DRAFT — nothing resolves a draft, so a seeded view
        # that is never published leaves every entity page on the generic
        # fallback. Activation is the publish transaction: mint VERSION#n, swap
        # ACTIVE, consume the draft.
        #
        # The bodyless-lifecycle partition selector is NOT in the template: publish
        # takes no definition, so it derives its partition from the CALLER's tenant
        # — which is a real tenant here, because the authorizer refuses a service
        # call naming `SYSTEM`/`PLATFORM` as its tenant (a deliberate fence, story
        # 0.4). It is carried per call from the authored body's `scope`
        # (`scope_query_param`/`scope_body_field` below), because this destination
        # serves BOTH classes of content: five platform seeds and four
        # `scope: tenant` archetypes.
        activate_path="/entity-views/{runtime_id}/publish",
        # There is no DELETE for a published view (delete is draft-only by
        # design). Removal is the archive lifecycle POST — the same shape as
        # `schemas`' deprecate: a difference expressed as spec data, never as a
        # branch in `delete()`.
        delete_path="/entity-views/{runtime_id}/archive",
        delete_method="POST",
        # The archive path is not GETtable, so the item path is stated explicitly
        # (same reason as schemas).
        item_path="/entity-views/{runtime_id}",
        # Decision 1's selector, as spec data with a per-content value. `scope` is
        # the query parameter `definition_gate.partition_for_request` reads, and the
        # authored document's own `scope` field is what decides it — so a platform
        # seed addresses SYSTEM and a tenant archetype addresses the tenant, from ONE
        # spec row.
        scope_query_param="scope",
        scope_body_field="scope",
        # The addressable id IS the entityTypeId, authored in the body. Both
        # spellings because `_extract_id` tries in order and `BaseResponse`
        # serialises snake_case attributes as camelCase.
        id_fields=("entityTypeId", "entity_type_id"),
        # NO display-name field exists on a View Definition, and the document is
        # `additionalProperties: false` at the top level — injecting anything is a
        # 400. The empty string is the explicit "this destination has no
        # display-name surface" declaration that `_build_create_body` branches on.
        name_field="",
        # A changed seed is version-bumped by publishing a new version, not
        # by deleting and re-importing. See `DestinationSpec.supersede_by_republish`.
        supersede_by_republish=True,
        # The edit counter the release gate judges by. `GET /entity-views/{id}` carries
        # no `updatedAt` at all, so without this every release read "could not tell" and
        # kept the view as tenant-owned — which then blocked a reinstall of the very
        # package that had created it (found on a dev account). A view's published
        # `version` moves only when a draft is published over it, which is the tenant
        # edit this gate exists to detect; the import's own create+activate leaves it
        # at 1.
        revision_field="active.version",
        # DELIBERATELY EMPTY, and it used to hold ENTITYVIEW-004.
        #
        # ENTITYVIEW-004 is "a draft already exists for this entity type". Classifying it
        # as `already_created` made the activate step that follows publish WHATEVER draft
        # is there — and a tenant's own unfinished work is a draft. A re-adopt import over
        # an unpublished draft therefore published the tenant's work-in-progress as
        # version N+1, filed under the release's lineage as though the template had
        # shipped it. Nothing distinguishes an import-created draft from a hand-authored
        # one (draft rows carry no `generation_provenance`), so the engine could not tell.
        #
        # The interrupted-import replay this was written for is now handled where it
        # belongs, by the destination itself: `POST /entity-views` returns 200 with the
        # existing draft when the document is IDENTICAL, so a replay is a success rather
        # than a 409 to reclassify. A create that collides with a DIFFERENT document is
        # now a hard failure, which is the fail-closed direction — the import stops and
        # the tenant's draft is untouched.
        already_exists_codes=frozenset(),
    ),
    "skills": DestinationSpec(
        name="skills",
        # The Agents service owns the skills registry: registration goes
        # through its route, and *it* decides enablement and the scope-ceiling
        # check. The Agents API makes a skill the same three resources an agent is —
        # entity, version, default pointer — so creation is the same three-hop
        # sequence. `POST /agents/skills` mints the `Skill` from `{ownerScope, name}`
        # (+ optional `teamId`); the `SkillVersion` keys are the `seed_path` half; and
        # `PATCH /agents/skills/{id}` sets the default. This replaces today's single
        # `POST /agents/skills` with a flat body.
        create_path="/agents/skills",
        # Publish the first `SkillVersion` (`POST /agents/skills/{id}/versions`). Its
        # one required key is `instructions`; the rest of its writable keys travel here
        # too, and `Skill` forbids all of them, so the body is split. A skill's
        # `requestedToolIds` is `readOnly` on `Skill` but writable on `SkillVersion`, so
        # it belongs to the version half — sending it to create would be a 400.
        seed_path="/agents/skills/{runtime_id}/versions",
        seed_body_fields=(
            "description",
            "instructions",
            "references",
            "requestedToolIds",
            "license",
            "compatibility",
            "metadata",
        ),
        # Set the default version (`PATCH /agents/skills/{id}`, body `SkillPatch`
        # `{defaultVersion}`). A PATCH to a pointer, not a POST — so `activate_method`
        # is PATCH, no idempotency key is sent, and the service-minted `SkillVersion`
        # `version` read back from the publish response is carried under `defaultVersion`.
        activate_path="/agents/skills/{runtime_id}",
        activate_method="PATCH",
        activate_version_field="defaultVersion",
        idempotency_header="Idempotency-Key",
        delete_path="/agents/skills/{runtime_id}",
        id_fields=("skillId", "skill_id", "id"),
        # `Skill` requires `name` (not `displayName`); the authored body carries it and
        # the engine injects the importing user's chosen name there, as an
        # Agent Skills name (a slug).
        name_field="name",
        name_slug=True,
        version_fields=("version",),
        # An update REPUBLISHES a new `SkillVersion` and re-points the default, the
        # same reversible shape as agents. This replaces the previous `None` ("REFUSED
        # with a reason until Agents states the update semantics") — it now states them.
        update_path="/agents/skills/{runtime_id}/versions",
        update_method="POST",
        update_precondition=None,
        update_body_fields=(
            "description",
            "instructions",
            "references",
            "requestedToolIds",
            "license",
            "compatibility",
            "metadata",
        ),
        post_update_activate=True,
        update_activate_path="/agents/skills/{runtime_id}",
    ),
}


# ---------------------------------------------------------------------------
# The classification table — one place, for every destination
# ---------------------------------------------------------------------------

#: Statuses that mean "try again later". 429 is included: a throttle is transient
#: by definition, and recording it as a refusal would make the row unretryable.
_TRANSIENT_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


def _extract_id(payload: Any, spec: DestinationSpec) -> str | None:
    """Pull the runtime id out of a response body, tolerating envelope shapes."""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        return None
    for field_name in spec.id_fields:
        value = data.get(field_name)
        if isinstance(value, str) and value:
            return value
    return None


def classify_create(
    status: int,
    payload: Any,
    spec: DestinationSpec,
    *,
    error: str = "",
    body_id: str | None = None,
) -> DestinationOutcome:
    """Map one create response onto an outcome. **The** table.

    ``body_id`` is the id the REQUEST body carried, for a destination whose
    addressable id is authored rather than service-minted. It is used only by the
    ``already_exists_codes`` branch, so a destination that declares no such code
    classifies exactly as it did before this parameter existed.
    """
    if status == 0:
        # No response at all — a network error or timeout. Transient, and the
        # idempotency key is what makes retrying it safe.
        return DestinationOutcome(
            kind=OutcomeKind.TRANSIENT.value,
            code="network_error",
            message=_truncate(error or "no response from destination"),
        )

    runtime_id = _extract_id(payload, spec)

    if 200 <= status < 300:
        if runtime_id:
            return DestinationOutcome(
                kind=OutcomeKind.CREATED.value, runtime_resource_id=runtime_id
            )
        # A success with no id is the lost-create case in its most dangerous form:
        # something probably exists and nothing can address it.
        return DestinationOutcome(
            kind=OutcomeKind.AMBIGUOUS.value,
            code="created_without_id",
            message=f"{spec.name} returned {status} but no resource id",
        )

    if status == 409:
        if runtime_id:
            # An idempotent replay that told us what it already has.
            return DestinationOutcome(
                kind=OutcomeKind.ALREADY_CREATED.value, runtime_resource_id=runtime_id
            )
        detail = _error_message(payload)
        # A DECLARED already-exists code, on a destination whose id is authored
        # rather than minted, is an idempotent replay that simply did not echo the
        # id back — we already know it, because we sent it. Deciding this rather
        # than falling through to AMBIGUOUS is what lets an interrupted deploy be
        # completed by the next one instead of parking a reconciliation.
        if (
            body_id
            and spec.already_exists_codes
            and _error_code(payload) in spec.already_exists_codes
        ):
            return DestinationOutcome(
                kind=OutcomeKind.ALREADY_CREATED.value,
                runtime_resource_id=body_id,
                code=_error_code(payload),
                message=_truncate(detail or f"{spec.name} already holds {body_id}"),
            )
        # A DECLARED collision code makes a bare 409 decidable: this is the name
        # being taken, not an idempotent replay. Only then is retrying under a
        # different machine name safe — guessing it from an undeclared 409 could
        # duplicate a resource that already exists.
        if spec.identity_conflict_codes and _error_code(payload) in spec.identity_conflict_codes:
            return DestinationOutcome(
                kind=OutcomeKind.IDENTITY_TAKEN.value,
                code=_error_code(payload),
                message=_truncate(detail or f"{spec.name} reports that name is already taken"),
            )

        # Genuinely undecidable: "duplicate name, refused" and "idempotent hit,
        # already yours" are both reasonable readings of a bare 409. Treating it
        # as a refusal would abandon a resource that may exist.
        #
        # The destination's own message is carried through, because it is the only
        # thing that says WHICH name collided. Without it the row read
        # "schemas reported a conflict without a resource id" — true, and useless,
        # while the real answer ("Schema name 'sportsReviewOutput'
        # already exists for scope 'asset' grain 'whole'") was sitting in the 409
        # body being discarded, three lines above a transient branch that reads it.
        return DestinationOutcome(
            kind=OutcomeKind.AMBIGUOUS.value,
            code="duplicate_without_id",
            message=_truncate(
                f"{spec.name} reported a conflict without a resource id: {detail}"
                if detail
                else f"{spec.name} reported a conflict without a resource id"
            ),
        )

    if status in _TRANSIENT_STATUSES:
        return DestinationOutcome(
            kind=OutcomeKind.TRANSIENT.value,
            code=f"http_{status}",
            message=_truncate(_error_message(payload) or f"{spec.name} returned {status}"),
        )

    return DestinationOutcome(
        kind=OutcomeKind.REFUSED.value,
        code=_error_code(payload) or f"http_{status}",
        message=_truncate(_error_message(payload) or f"{spec.name} refused the create ({status})"),
    )


def classify_delete(
    status: int, payload: Any, spec: DestinationSpec, *, error: str = ""
) -> DestinationOutcome:
    """Map one delete response onto an outcome.

    Not-found is ``ALREADY_DELETED`` ⇒ removed, deliberately: identical facts must
    not yield ``rolled_back`` from one destination and ``partial_rolled_back`` from
    another.
    """
    if status == 0:
        return DestinationOutcome(
            kind=OutcomeKind.TRANSIENT.value,
            code="network_error",
            message=_truncate(error or "no response from destination"),
        )
    if 200 <= status < 300:
        return DestinationOutcome(kind=OutcomeKind.DELETED.value)
    if status == 404:
        return DestinationOutcome(kind=OutcomeKind.ALREADY_DELETED.value, code="not_found")
    if status in _TRANSIENT_STATUSES:
        return DestinationOutcome(
            kind=OutcomeKind.TRANSIENT.value,
            code=f"http_{status}",
            message=_truncate(_error_message(payload) or f"{spec.name} returned {status}"),
        )
    return DestinationOutcome(
        kind=OutcomeKind.REFUSED.value,
        code=_error_code(payload) or f"http_{status}",
        message=_truncate(_error_message(payload) or f"{spec.name} refused the delete ({status})"),
    )


def _extract_version(payload: Any, spec: DestinationSpec) -> str:
    """Pull the version an update minted out of a response body."""
    if not isinstance(payload, dict) or not spec.version_fields:
        return ""
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        return ""
    for field_name in spec.version_fields:
        value = data.get(field_name)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, int):
            return str(value)
    return ""


def _version_items(payload: Any) -> list[dict[str, Any]]:
    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    items = data.get("items") if isinstance(data, dict) else data
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _active_versions(payload: Any) -> list[str]:
    """The ``major`` of every version listed ``active``, newest first, as path strings."""
    majors = {
        int(item["major"])
        for item in _version_items(payload)
        if str(item.get("status", "")) == "active" and str(item.get("major", "")).isdigit()
    }
    return [str(major) for major in sorted(majors, reverse=True)]


def _has_draft_version(payload: Any) -> bool:
    return any(str(item.get("status", "")) == "draft" for item in _version_items(payload))


def _identity_map(payload: Any, list_field: str, match_key: str, carry_key: str) -> dict[str, str]:
    """``{match value: carry value}`` from the **newest** collection in a response.

    A versions listing carries several generations of the same collection, so which one
    is read matters: the ids to preserve are the ones the *current* contract uses, and
    stamping an older generation's ids onto a body would tell the destination that fields
    it already retired are back. The listing is newest-first by contract, so the first
    entry carrying the collection wins — and a payload shaped as a single item is
    handled by the same walk, because the item *is* its own newest generation.
    """
    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    candidates: list[Any] = []
    if isinstance(data, dict):
        items = data.get("items")
        candidates = list(items) if isinstance(items, list) else [data]
    elif isinstance(data, list):
        candidates = list(data)

    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        rows = candidate.get(list_field)
        if not isinstance(rows, list) or not rows:
            continue
        found = {
            str(row[match_key]): str(row[carry_key])
            for row in rows
            if isinstance(row, dict) and row.get(match_key) and row.get(carry_key)
        }
        if found:
            return found
    return {}


def carry_identities(
    body: dict[str, Any], spec: DestinationSpec, identities: Mapping[str, str]
) -> dict[str, Any]:
    """Stamp existing identities onto the matching items of an update body.

    Pure, and a no-op when there is nothing to carry. Items the destination has never
    seen are left alone: a new field has no id to preserve, and inventing one would
    claim it already existed.
    """
    if spec.update_identity is None or not identities:
        return body
    _, list_field, match_key, carry_key = spec.update_identity
    rows = body.get(list_field)
    if not isinstance(rows, list):
        return body
    return {
        **body,
        list_field: [
            (
                {**row, carry_key: identities[str(row[match_key])]}
                if isinstance(row, dict)
                and row.get(match_key)
                and str(row[match_key]) in identities
                and carry_key not in row
                else row
            )
            for row in rows
        ],
    }


def classify_update(
    status: int, payload: Any, spec: DestinationSpec, *, error: str = ""
) -> DestinationOutcome:
    """Map one update response onto an outcome. The update half of the table.

    Three statuses are read differently here than anywhere else in this module, and
    each difference protects a tenant edit:

    * **404 is ``GONE``, not transient and not already-deleted.** The resource the
      update was planned against is not there, which means the tenant removed it.
      An update must never resurrect that — the same rule the retry predicate
      already applies to a deliberately-deleted resource.
    * **412 / 428 are ``PRECONDITION_FAILED``, never transient**. The
      resource changed between the preview and now, so the plan is stale. Retrying
      would apply a diff computed against a base that no longer describes the
      resource, silently discarding the edit that arrived mid-run. Re-previewing is
      the only correct response, and making this retryable would be the single most
      destructive mistake available in the update path.
    * **409 is ``PRECONDITION_FAILED`` too, not ``AMBIGUOUS``.** On create a 409 is
      undecidable between "idempotent replay" and "name taken", so ambiguity is the
      safe answer. On update there is nothing to be ambiguous about: the resource
      exists and is addressed by id, so a conflict means its *state* is not what the
      plan assumed — a schema with an open tenant draft (``SCHEMA-021``), a prompt
      whose draft moved. Same remedy as a stale ETag, so the same outcome.
    """
    if status == 0:
        return DestinationOutcome(
            kind=OutcomeKind.TRANSIENT.value,
            code="network_error",
            message=_truncate(error or "no response from destination"),
        )
    if 200 <= status < 300:
        return DestinationOutcome(
            kind=OutcomeKind.UPDATED.value,
            runtime_resource_id=_extract_id(payload, spec),
            minted_version=_extract_version(payload, spec),
        )
    if status == 404:
        return DestinationOutcome(
            kind=OutcomeKind.GONE.value,
            code="not_found",
            message=_truncate(
                _error_message(payload)
                or f"{spec.name} no longer has this resource; it was removed in the tenant"
            ),
        )
    if status in {409, 412, 428}:
        return DestinationOutcome(
            kind=OutcomeKind.PRECONDITION_FAILED.value,
            code=_error_code(payload) or f"http_{status}",
            message=_truncate(
                _error_message(payload)
                or f"{spec.name} reports this resource changed since the plan was made"
            ),
        )
    if status in _TRANSIENT_STATUSES:
        return DestinationOutcome(
            kind=OutcomeKind.TRANSIENT.value,
            code=f"http_{status}",
            message=_truncate(_error_message(payload) or f"{spec.name} returned {status}"),
        )
    return DestinationOutcome(
        kind=OutcomeKind.REFUSED.value,
        code=_error_code(payload) or f"http_{status}",
        message=_truncate(_error_message(payload) or f"{spec.name} refused the update ({status})"),
    )


def classify_activate(
    status: int, payload: Any, spec: DestinationSpec, *, error: str = ""
) -> DestinationOutcome:
    """Map one activation response onto an outcome.

    A refused activation is **not** a creation failure: the resource exists,
    it is simply not live. The caller records ``created_inactive`` with the reason
    as the user's remediation instruction, and the job still resolves ``completed``.
    """
    if status == 0:
        return DestinationOutcome(
            kind=OutcomeKind.TRANSIENT.value,
            code="network_error",
            message=_truncate(error or "no response from destination"),
        )
    if 200 <= status < 300:
        return DestinationOutcome(kind=OutcomeKind.ACTIVATED.value)
    if status in _TRANSIENT_STATUSES:
        return DestinationOutcome(
            kind=OutcomeKind.TRANSIENT.value,
            code=f"http_{status}",
            message=_truncate(_error_message(payload) or f"{spec.name} returned {status}"),
        )
    if _error_code(payload) in spec.activate_noop_codes:
        # Nothing changed, so nothing was published: the resource is already live as is.
        return DestinationOutcome(kind=OutcomeKind.ACTIVATED.value, code="already_current")
    return DestinationOutcome(
        kind=OutcomeKind.REFUSED.value,
        code=_error_code(payload) or f"http_{status}",
        message=_truncate(_error_message(payload) or f"{spec.name} refused to activate ({status})"),
    )


def _error_code(payload: Any) -> str:
    """The destination's own error code, tolerating both envelope shapes."""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            return error["code"]
        if isinstance(payload.get("code"), str):
            return payload["code"]
    return ""


def _error_message(payload: Any) -> str:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"]
        if isinstance(payload.get("message"), str):
            return payload["message"]
    return ""


def idempotency_key(job_id: str, resource_logical_id: str) -> str:
    """Deterministic key for one (job, resource) creation.

    Derived rather than generated, so it is identical on every attempt of the same
    logical creation without anything having to remember it. This is what makes
    retry safe — including an in-execution retry, since a retrier on an
    inline ``Map`` re-runs succeeded iterations too.
    """
    return f"{job_id}:{resource_logical_id}"


# ---------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------


@dataclass
class DestinationClient:
    """SigV4 HTTPS client for destination domains. The only one.

    No route module and no task Lambda builds a destination request itself.
    """

    endpoint: str = field(default_factory=lambda: get_base_url() if base_url_configured() else "")
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS
    region: str | None = None

    def __post_init__(self) -> None:
        self.endpoint = (self.endpoint or "").rstrip("/")

    # -- public API ---------------------------------------------------------

    def create(
        self,
        *,
        destination: str,
        body: dict[str, Any],
        actor: Actor,
        job_id: str,
        resource_logical_id: str,
        variant: str | None = None,
    ) -> DestinationOutcome:
        """Create one resource in the destination domain, as ``actor``."""
        spec = self._spec(destination)
        # Split before sending. Both request models forbid extras, so the seed keys must not
        # reach the create route and the create keys must not reach the seed route.
        create_body = {k: v for k, v in body.items() if k not in spec.seed_body_fields}
        status, payload, error = self._send(
            "POST",
            spec.route(spec.create_path, variant=variant),
            actor=actor,
            body=create_body,
            extra_headers={spec.idempotency_header: idempotency_key(job_id, resource_logical_id)},
        )
        # The id the body carried, for a destination whose id is authored rather
        # than service-minted (read through the same `id_fields` declaration used
        # on responses). Only the `already_exists_codes` branch consults it.
        outcome = classify_create(
            status, payload, spec, error=error, body_id=_extract_id(body, spec)
        )
        self._log(spec, "create", outcome, job_id, resource_logical_id, status)

        if (
            spec.seed_path
            and outcome.kind == OutcomeKind.CREATED.value
            and outcome.runtime_resource_id
        ):
            outcome = self._seed(
                spec=spec,
                outcome=outcome,
                body=body,
                actor=actor,
                job_id=job_id,
                resource_logical_id=resource_logical_id,
                variant=variant,
            )
        return outcome

    def _seed(
        self,
        *,
        spec: DestinationSpec,
        outcome: DestinationOutcome,
        body: dict[str, Any],
        actor: Actor,
        job_id: str,
        resource_logical_id: str,
        variant: str | None,
    ) -> DestinationOutcome:
        """The second create call. Only reached for a destination declaring ``seed_path``.

        A block with no major is not half-imported in the harmless sense — it holds its
        namespace, so a retry cannot even re-create it, and nothing can mount it. So a failed
        seed is ``FAILED`` and it **keeps the runtime id**: the rollback path needs it to
        remove the block, and dropping it would leak the namespace permanently.

        On success the seed's **minted version** is carried onto the outcome. For agents and
        skills the publish response is where the version number first exists
        (``AgentVersion``/``SkillVersion`` ``version`` is ``readOnly``), and the later
        ``activate`` phase has to name it to set the default — so it rides out with the
        create outcome rather than being rediscovered by a second read that could observe a
        different draft. ``version_fields`` names where to read it; a destination that does
        not declare them (none today, but the field is per-spec) simply carries ``""``.
        """
        seed_body = {k: v for k, v in body.items() if k in spec.seed_body_fields}
        runtime_resource_id = outcome.runtime_resource_id or ""
        self._discard_draft(spec, runtime_resource_id, actor=actor, variant=variant)
        status, payload, error = self._send(
            "POST",
            spec.route(spec.seed_path or "", runtime_id=runtime_resource_id, variant=variant),
            actor=actor,
            body=seed_body,
            extra_headers={
                spec.idempotency_header: idempotency_key(job_id, f"{resource_logical_id}#seed")
            },
        )
        if 200 <= status < 300:
            self._log(spec, "seed", outcome, job_id, resource_logical_id, status)
            minted = _extract_version(payload, spec)
            # Replace rather than mutate — `DestinationOutcome` is frozen, and the create
            # outcome had no version to carry until the publish answered.
            return (
                replace(outcome, minted_version=minted)
                if minted and not outcome.minted_version
                else outcome
            )
        seeded = DestinationOutcome(
            # AMBIGUOUS, not a terminal refusal, and the choice is a safety property rather
            # than a shade of meaning. The block EXISTS at this point and holds its namespace,
            # so the create cannot be retried and the only way the namespace is ever reclaimed
            # is rollback. `AMBIGUOUS` is the one kind whose handling in the import task sets
            # `possibly_created=True` — which is precisely "retry excludes it, rollback
            # includes it". A `REFUSED` here would read as "nothing was created", rollback
            # would skip the row, and the namespace would leak permanently.
            kind=OutcomeKind.AMBIGUOUS.value,
            code="seed_failed",
            runtime_resource_id=runtime_resource_id,
            message=_truncate(
                f"{spec.name} created {runtime_resource_id} but seeding its first version "
                f"failed ({status}): {error or _error_code(payload) or 'no detail'}. The "
                "resource exists and holds its name."
            ),
        )
        self._log(spec, "seed", seeded, job_id, resource_logical_id, status)
        return seeded

    def activate(
        self,
        *,
        destination: str,
        runtime_resource_id: str,
        actor: Actor,
        job_id: str,
        resource_logical_id: str,
        variant: str | None = None,
        scope: str | None = None,
        minted_version: str = "",
    ) -> DestinationOutcome:
        """Activate a created resource, or report that no activation exists.

        ``scope`` is the partition selector for a destination that declares one
        (:attr:`DestinationSpec.scope_query_param`), read from the authored body's
        scope field by the caller. Absent means the caller's own partition.

        ``minted_version`` is the version the publish (seed) step minted, carried from
        the create outcome through the resource state. A destination that names the
        version in its activation body (:attr:`DestinationSpec.activate_version_field`
        — agents' ``PUT …/default-version`` and skills' ``PATCH …/skills/{id}``)
        **refuses** rather than addressing the pointer without one: a default-version
        call with an empty version would set no default, or worse clear it, and report
        a live resource. The same fail-closed stance as
        :meth:`activate_after_update` on a ``{version}`` route.

        The verb is :attr:`DestinationSpec.activate_method` — ``POST`` for a publish
        trigger, ``PUT``/``PATCH`` for a pointer write — rather than a hardcoded
        ``POST`` that an agent's ``PUT`` route does not expose. The idempotency key is
        sent only on the ``POST`` activations, because the pointer writes are idempotent
        by verb and their routes declare no ``IdempotencyKey`` parameter.
        """
        spec = self._spec(destination)
        if spec.activate_path is None:
            # Creation is activation for this destination. Reported as activated so
            # the caller has one code path rather than a per-destination branch.
            return DestinationOutcome(
                kind=OutcomeKind.ACTIVATED.value, code="no_activation_required"
            )
        if spec.activate_version_field and not minted_version:
            return DestinationOutcome(
                kind=OutcomeKind.REFUSED.value,
                code="no_minted_version",
                message=(
                    f"{spec.name} did not report the version its publish minted, so the "
                    "default-version pointer that makes it live cannot be set"
                ),
            )
        status, payload, error = self._send(
            spec.activate_method,
            spec.route(
                spec.activate_path, runtime_id=runtime_resource_id, variant=variant, scope=scope
            ),
            actor=actor,
            body=self._activation_body(spec, minted_version),
            extra_headers=self._activation_idempotency(
                spec, job_id, f"{resource_logical_id}#activate"
            ),
        )
        outcome = classify_activate(status, payload, spec, error=error)
        if outcome.code == "already_current":
            self._discard_draft(spec, runtime_resource_id, actor=actor, variant=variant)
        self._log(spec, "activate", outcome, job_id, resource_logical_id, status)
        return outcome

    def spec_for(self, destination: str) -> DestinationSpec | None:
        """The declared spec for ``destination``, or ``None`` when unknown."""
        try:
            return self._spec(destination)
        except ValueError:
            return None

    def _discard_draft(
        self, spec: DestinationSpec, runtime_resource_id: str, *, actor: Actor, variant: str | None
    ) -> None:
        """Drop a destination's per-resource draft, if it declares one. Best effort.

        ``404`` is the normal answer (no draft). Any other failure is logged and left to
        the write that follows, which reports it on its own terms.
        """
        if spec.discard_draft_path is None or not runtime_resource_id:
            return
        status, _payload, error = self._send(
            "DELETE",
            spec.route(spec.discard_draft_path, runtime_id=runtime_resource_id, variant=variant),
            actor=actor,
            body=None,
        )
        if not (200 <= status < 300 or status == 404):
            logger.warning(
                "Could not discard a leftover draft before writing a new one",
                extra={"destination": spec.name, "status_code": status, "error": error},
            )

    @staticmethod
    def _activation_body(spec: DestinationSpec, minted_version: str) -> dict[str, Any] | None:
        """The activation request body, with the minted version injected where named.

        ``activate_body`` is the static part (a prompt's release notes). Where
        ``activate_version_field`` is set the minted version is added under that key —
        ``{version}`` for an agent's ``DefaultVersion``, ``{defaultVersion}`` for a
        skill's ``SkillPatch`` — and the two compose, though no destination needs both.
        A destination that names neither sends ``activate_body`` unchanged (``None`` for
        a bare trigger).
        """
        if not spec.activate_version_field:
            return spec.activate_body
        body = dict(spec.activate_body or {})
        body[spec.activate_version_field] = minted_version
        if spec.activate_version_echo_field:
            body[spec.activate_version_echo_field] = minted_version
        return body

    @staticmethod
    def _activation_idempotency(
        spec: DestinationSpec, job_id: str, scope_suffix: str
    ) -> dict[str, str]:
        """Idempotency header for an activation, sent only on a ``POST``.

        A publish (``POST``) mints something and must not double-mint on retry, so it
        carries the key. A pointer write (``PUT``/``PATCH``) is idempotent by its verb
        and its route declares no ``IdempotencyKey`` — sending one would be a header
        the route ignores, so it is simply not sent, keeping the request exactly what
        the contract describes.
        """
        if spec.activate_method != "POST":
            return {}
        return {spec.idempotency_header: idempotency_key(job_id, scope_suffix)}

    def revive(
        self,
        *,
        destination: str,
        runtime_resource_id: str,
        actor: Actor,
        job_id: str,
        resource_logical_id: str,
        variant: str | None = None,
    ) -> DestinationOutcome:
        """Bring back a resource this destination archived, before republishing onto it.

        Reported as ``activated`` when the destination declares no revive route, so the
        caller has one code path. Restore is idempotent at the Prompts service (restoring
        a prompt that is not archived returns it unchanged), so a retry is safe.
        """
        spec = self._spec(destination)
        if spec.revive_path is None:
            return DestinationOutcome(kind=OutcomeKind.ACTIVATED.value, code="no_revive_required")
        status, payload, error = self._send(
            "POST",
            spec.route(spec.revive_path, runtime_id=runtime_resource_id, variant=variant),
            actor=actor,
            body=None,
            extra_headers={
                "X-Idempotency-Key": idempotency_key(job_id, f"{resource_logical_id}#revive")
            },
        )
        outcome = classify_activate(status, payload, spec, error=error)
        self._log(spec, "revive", outcome, job_id, resource_logical_id, status)
        return outcome

    def update(
        self,
        *,
        destination: str,
        runtime_resource_id: str,
        body: dict[str, Any],
        actor: Actor,
        job_id: str,
        resource_logical_id: str,
        variant: str | None = None,
        precondition: str | None = None,
    ) -> DestinationOutcome:
        """Update an existing resource in place, as ``actor``.

        **Refuses rather than improvises when the destination declares no update
        route**: ``REFUSED`` with ``update_unsupported``, so a
        destination whose update semantics nobody has established never gets
        patched on a guess. That is the fail-closed half of the contract, and it is
        checked here rather than only in the planner because the planner's answer is
        advice and this is the last line.

        ``precondition`` is the plan's recorded value — an ETag, a revision, an
        ``updatedAt``, whatever ``update_precondition`` names. It is sent only where
        the destination declares a header for it; where the destination declares
        ``None``, the caller is responsible for its own pre-flight comparison, and
        passing a value here would create the impression of a guarantee the route
        does not offer.

        The idempotency key is derived from ``(job_id, logical_id)`` like every other
        write, so the update job's own id keeps it distinct from the original
        import's while staying stable across retries.
        """
        spec = self._spec(destination)
        if spec.update_path is None:
            return DestinationOutcome(
                kind=OutcomeKind.REFUSED.value,
                code="update_unsupported",
                message=f"{spec.name} declares no update route; this resource cannot be updated",
            )
        headers = {
            spec.idempotency_header: idempotency_key(job_id, f"{resource_logical_id}#update")
        }
        if spec.update_precondition and precondition:
            headers[spec.update_precondition] = precondition
        self._discard_draft(spec, runtime_resource_id, actor=actor, variant=variant)
        status, payload, error = self._send(
            spec.update_method,
            spec.route(spec.update_path, runtime_id=runtime_resource_id, variant=variant),
            actor=actor,
            body=body,
            extra_headers=headers,
        )
        outcome = classify_update(status, payload, spec, error=error)
        self._log(spec, "update", outcome, job_id, resource_logical_id, status)
        return outcome

    def update_metadata(
        self,
        *,
        destination: str,
        runtime_resource_id: str,
        body: dict[str, Any],
        actor: Actor,
        job_id: str,
        resource_logical_id: str,
        variant: str | None = None,
    ) -> DestinationOutcome:
        """PATCH a resource's mutable metadata, for destinations that declare the hop.

        The version-minting ``update`` cannot carry these keys (its request model
        forbids extras), so they need their own request — and their own
        idempotency key, distinct from the version update's, because the two are
        separate writes that retry independently.

        ``ACTIVATED``/no-op when the destination declares no metadata route or
        the body carries none of its keys: "nothing to send" is a success, not a
        refusal — most updates change only fields.
        """
        spec = self._spec(destination)
        if spec.metadata_update_path is None:
            return DestinationOutcome(kind=OutcomeKind.UPDATED.value, code="no_metadata_route")
        metadata_body = {k: body[k] for k in spec.metadata_body_fields if k in body}
        if not metadata_body:
            return DestinationOutcome(kind=OutcomeKind.UPDATED.value, code="no_metadata_change")
        route = spec.route(
            spec.metadata_update_path, runtime_id=runtime_resource_id, variant=variant
        )
        # The destination requires ``If-Match`` on this PATCH, so read the record's current
        # ETag from the same route first. A failed read is classified like any failed update
        # (a 404 is GONE, a 5xx is retryable); the PATCH is never sent without a precondition.
        read_status, read_payload, read_error, read_headers = self._exchange(
            "GET", route, actor=actor, body=None
        )
        if not 200 <= read_status < 300:
            outcome = classify_update(read_status, read_payload, spec, error=read_error)
            self._log(spec, "update-metadata", outcome, job_id, resource_logical_id, read_status)
            return outcome
        etag = _header(read_headers, "ETag")
        if not etag:
            outcome = DestinationOutcome(
                kind=OutcomeKind.REFUSED.value,
                code="no_etag",
                message=f"{spec.name} returned no ETag to condition the metadata update on",
            )
            self._log(spec, "update-metadata", outcome, job_id, resource_logical_id, read_status)
            return outcome
        status, payload, error = self._send(
            spec.metadata_update_method,
            route,
            actor=actor,
            body=metadata_body,
            extra_headers={
                spec.idempotency_header: idempotency_key(job_id, f"{resource_logical_id}#metadata"),
                "If-Match": etag,
            },
        )
        outcome = classify_update(status, payload, spec, error=error)
        self._log(spec, "update-metadata", outcome, job_id, resource_logical_id, status)
        return outcome

    def activate_after_update(
        self,
        *,
        destination: str,
        runtime_resource_id: str,
        actor: Actor,
        job_id: str,
        resource_logical_id: str,
        variant: str | None = None,
        minted_version: str = "",
    ) -> DestinationOutcome:
        """Make an updated resource live — redeploy, or publish the minted version.

        Separate from :meth:`activate` because the post-*create* activation route is
        not always the post-*update* one: a schema's creation publishes the
        known-by-construction ``1.0.0``, while its update publishes whatever version
        the destination just auto-bumped to. Collapsing the two would mean an update
        publishing ``1.0.0`` again — a 404 at best, and at worst republishing the
        version the tenant is already pinned to.

        For agents and skills the route is the same pointer write as on create
        (``PUT …/default-version`` / ``PATCH …/skills/{id}``) and the version the
        update minted travels in the body, not the path — so this path, the verb and
        the idempotency rule are shared with :meth:`activate` through the same helpers.
        """
        spec = self._spec(destination)
        template = spec.update_activate_path or spec.activate_path
        if not spec.post_update_activate or template is None:
            return DestinationOutcome(
                kind=OutcomeKind.ACTIVATED.value, code="no_activation_required"
            )
        # A route that names the minted version — in the PATH (schemas) or in the BODY
        # (agents/skills' ``activate_version_field``) — cannot be addressed without one.
        # Interpolating an empty string built `/schemas/{v}/{id}/versions//publish` — a
        # path that resolves to nothing, or worse to a neighbouring route — and reported
        # the result as an ordinary activation failure. Refused by name instead: the
        # update landed and this says why it is not live, which is a different fact from
        # "the destination declined to publish".
        if ("{version}" in template or spec.activate_version_field) and not minted_version:
            return DestinationOutcome(
                kind=OutcomeKind.REFUSED.value,
                code="no_minted_version",
                message=(
                    f"{spec.name} did not report the version its update minted, so the "
                    "publish that makes it live cannot be addressed"
                ),
            )
        status, payload, error = self._send(
            spec.activate_method,
            spec.route(
                template,
                runtime_id=runtime_resource_id,
                variant=variant,
                version=minted_version,
            ),
            actor=actor,
            body=self._activation_body(spec, minted_version),
            extra_headers=self._activation_idempotency(
                spec, job_id, f"{resource_logical_id}#update-activate"
            ),
        )
        outcome = classify_activate(status, payload, spec, error=error)
        if outcome.code == "already_current":
            self._discard_draft(spec, runtime_resource_id, actor=actor, variant=variant)
        self._log(spec, "activate_after_update", outcome, job_id, resource_logical_id, status)
        return outcome

    def read_identities(
        self,
        *,
        destination: str,
        runtime_resource_id: str,
        actor: Actor,
        variant: str | None = None,
    ) -> dict[str, str]:
        """Existing item identities for an update, keyed by their match field.

        ``{}`` when the destination declares no ``update_identity``, or when the read
        does not succeed. Degrading to an empty map is safe in one direction only, and it
        is the direction that matters: without the ids the destination sees a full
        replacement and bumps a MAJOR, which is over-cautious but never destructive —
        the old major stays published and pinned consumers keep resolving it.
        """
        spec = self._spec(destination)
        if spec.update_identity is None:
            return {}
        route, list_field, match_key, carry_key = spec.update_identity
        status, payload, error = self._send(
            "GET",
            spec.route(route, runtime_id=runtime_resource_id, variant=variant),
            actor=actor,
            body=None,
        )
        if status < 200 or status >= 300:
            logger.warning(
                "Could not read existing item identities; the update may read as a "
                "full replacement",
                extra={"destination": spec.name, "status_code": status, "error": error},
            )
            return {}
        return _identity_map(payload, list_field, match_key, carry_key)

    def read_precondition_source(
        self,
        *,
        destination: str,
        runtime_resource_id: str,
        actor: Actor,
        variant: str | None = None,
    ) -> dict[str, Any] | None:
        """The record whose revision/timestamp this destination's precondition guards.

        ``None`` when the destination declares no ``precondition_path`` — the caller then
        uses the ``observe()`` payload, which is the right answer for three of four
        destinations. Also ``None`` on a failed read, which the caller must treat as "no
        precondition available" rather than "no precondition needed": sending nothing
        where the destination enforces a header is an unguarded write.
        """
        spec = self._spec(destination)
        if not spec.precondition_path:
            return None
        status, payload, error = self._send(
            "GET",
            spec.route(spec.precondition_path, runtime_id=runtime_resource_id, variant=variant),
            actor=actor,
            body=None,
        )
        if status < 200 or status >= 300:
            logger.warning(
                "Could not read the record this destination's precondition guards",
                extra={"destination": spec.name, "status_code": status, "error": error},
            )
            return None
        return payload if isinstance(payload, dict) else None

    def delete(
        self,
        *,
        destination: str,
        runtime_resource_id: str,
        actor: Actor,
        job_id: str,
        resource_logical_id: str,
        variant: str | None = None,
        scope: str | None = None,
    ) -> DestinationOutcome:
        """Delete a resource this job created, as ``actor``.

        "Delete" here means the destination's removal semantics, whatever verb
        carries them — a literal ``DELETE`` everywhere except schemas, where the
        spec routes removal through the deprecate lifecycle POST (the
        difference is spec data, not a branch here).

        ``scope`` selects the partition for a destination that declares a selector.
        Getting it wrong here is the most expensive of the three: a removal aimed at
        the wrong partition archives the platform default rather than the tenant's own
        copy, so the absent case resolves to the caller's own tenant.
        """
        spec = self._spec(destination)
        if spec.delete_versions_path:
            outcome, status = self._delete_each_active_version(
                spec, runtime_resource_id=runtime_resource_id, actor=actor
            )
            self._log(spec, "delete", outcome, job_id, resource_logical_id, status)
            return outcome
        status, payload, error = self._send(
            spec.delete_method,
            spec.route(
                spec.delete_path, runtime_id=runtime_resource_id, variant=variant, scope=scope
            ),
            actor=actor,
            body=spec.delete_body,
        )
        outcome = classify_delete(status, payload, spec, error=error)
        self._log(spec, "delete", outcome, job_id, resource_logical_id, status)
        return outcome

    def _delete_each_active_version(
        self, spec: DestinationSpec, *, runtime_resource_id: str, actor: Actor
    ) -> tuple[DestinationOutcome, int]:
        """Remove every ACTIVE version of one resource. Returns the outcome and last status.

        The listing failing is the listing's outcome (a 404 means the resource is gone,
        anything else is not a removal). No active version left is a removal that already
        happened. The first version the destination refuses stops the walk and is the
        outcome — the caller then puts its consumer back, and a retry deprecates what is
        still active, since a version deprecated by this walk is no longer listed active.
        """
        assert spec.delete_versions_path is not None
        status, payload, error = self._send(
            "GET",
            spec.route(spec.delete_versions_path, runtime_id=runtime_resource_id),
            actor=actor,
            body=None,
        )
        if status < 200 or status >= 300:
            return classify_delete(status, payload, spec, error=error), status
        active = _active_versions(payload)
        if not active:
            if _has_draft_version(payload):
                # Never published: nothing governs, but a draft major cannot be deprecated
                # and blocks the next major's number. The same refusal deprecating a draft
                # always produced, rather than a removal that a reinstall could not undo.
                return (
                    DestinationOutcome(
                        kind=OutcomeKind.REFUSED.value,
                        code="draft_only",
                        message=f"{spec.name} holds only an unpublished draft, which cannot be retired",
                    ),
                    status,
                )
            return DestinationOutcome(kind=OutcomeKind.ALREADY_DELETED.value), status
        outcome = DestinationOutcome(kind=OutcomeKind.DELETED.value)
        for version in active:
            status, payload, error = self._send(
                spec.delete_method,
                spec.route(spec.delete_path, runtime_id=runtime_resource_id, version=version),
                actor=actor,
                body=spec.delete_body,
            )
            outcome = classify_delete(status, payload, spec, error=error)
            if not outcome.removed:
                return outcome, status
        return outcome, status

    def observe(
        self,
        *,
        destination: str,
        runtime_resource_id: str,
        actor: Actor,
        variant: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any] | None:
        """Read a resource as it is *now*, for the rollback modification check.

        Returns ``None`` for **anything that is not a clean 2xx** — including a 404. That
        is deliberate and it is the whole safety property: the caller's only use for this
        is "may I delete it", and ``None`` there means retain. A 404 is the one case where
        returning ``None`` costs something (the resource is already gone, so retaining it
        is a no-op the report will call retained rather than deleted), and the delete call
        that follows would have classified it as already-deleted anyway — so paying that
        small honesty cost is better than teaching this method to distinguish outcomes it
        would then have to be trusted to distinguish correctly.

        Uses the item path the delete uses (or the spec's explicit ``item_path``
        where removal is a lifecycle POST and the delete path is not GETtable), so
        "where does this resource live" is stated once per destination.

        ``scope`` selects the partition, and an absent one reads the caller's own —
        which for a platform resource is a 404 and therefore a ``None``, i.e. retain.
        That is the right way round: a modification verdict computed against the wrong
        resource is what would authorise deleting it.
        """
        spec = self._spec(destination)
        status, payload, error = self._send(
            "GET",
            spec.route(
                spec.item_path or spec.delete_path,
                runtime_id=runtime_resource_id,
                variant=variant,
                scope=scope,
            ),
            actor=actor,
            body=None,
        )
        if status < 200 or status >= 300:
            logger.info(
                "Could not observe a resource before deleting it; it will be retained",
                extra={
                    "destination": spec.name,
                    "runtime_resource_id": runtime_resource_id,
                    "status_code": status,
                    "error": error,
                },
            )
            return None
        return payload if isinstance(payload, dict) else None

    def list_integrations(self, *, actor: Actor) -> list[dict[str, Any]] | None:
        """The tenant's integrations, for binding auto-matching.

        Through the same SigV4 seam and as the same on-behalf-of actor as every other
        cross-domain call — so a user only ever sees the integrations they are
        entitled to, enforced by the owning domain rather than by a filter here.

        Returns ``None``, **never** ``[]``, when the read does not succeed. The
        distinction is the whole reason this returns an optional: an empty list means
        "you have no integrations, create one", and a failed read that reported empty
        would tell a user to create a duplicate of something they already own. It also
        means matching is skipped rather than performed against a set known to be wrong.
        """
        status, payload, error = self._send("GET", _INTEGRATIONS_PATH, actor=actor, body=None)
        if status < 200 or status >= 300:
            logger.warning(
                "Could not read the tenant's integrations; auto-matching is skipped",
                extra={"status_code": status, "error": error},
            )
            return None
        data = payload.get("data") if isinstance(payload, dict) else None
        items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(items, list):
            # A shape we do not recognise is a failed read, not an empty tenant.
            logger.warning("Unrecognised integrations payload; auto-matching is skipped")
            return None
        return [row for row in items if isinstance(row, dict)]

    def ensure_runtime_models(
        self,
        *,
        actor: Actor,
        requirements: Sequence[tuple[str, str]],
        dry_run: bool = False,
    ) -> dict[str, dict[str, Any]] | None:
        """Ask the Models Service about every model an import needs, in one call.

        ``POST /models/runtime/requirements`` on behalf of ``actor``. The Models Service
        decides from the actor's permissions what the call may do: an importer may install
        a missing model on the per-call driver, and an upgrade or an instance-backed
        install answers ``admin_required`` unless the actor holds
        ``platform.models:manage``. Idempotent there: a met or already-installing model
        writes nothing. ``dry_run`` answers the same and writes nothing; the preview and
        the job's checks use it.

        Returns ``model id -> outcome`` (``action``, ``version``, ``installation_id``,
        ``status``, ``detail``). Returns ``None``, **never** ``{}``, when the call gets no
        usable answer, so a failed read is never mistaken for a model that is missing.
        """
        if not requirements:
            return {}
        status, payload, error = self._send(
            "POST",
            _RUNTIME_REQUIREMENTS_PATH,
            actor=actor,
            body={
                "requirements": [
                    {"modelId": model_id, "versionRange": version_range}
                    for model_id, version_range in requirements
                ],
                "dryRun": dry_run,
            },
        )
        data = payload.get("data") if isinstance(payload, dict) else None
        items = data.get("items") if isinstance(data, dict) else None
        if not (200 <= status < 300) or not isinstance(items, list):
            if not error and isinstance(payload, dict):
                error = json.dumps(payload.get("error") or payload.get("message") or "")
            logger.warning(
                "Could not ask the Models Service about model requirements",
                extra={"status_code": status, "error": (error or "")[:300], "dry_run": dry_run},
            )
            return None
        out: dict[str, dict[str, Any]] = {}
        for item in items:
            if not isinstance(item, dict) or not item.get("modelId"):
                continue
            out[str(item["modelId"])] = {
                "action": str(item.get("action") or "failed"),
                "version": item.get("version"),
                "installation_id": item.get("installationId"),
                "status": item.get("status"),
                "detail": item.get("detail"),
            }
        return out

    # -- internals ----------------------------------------------------------

    @staticmethod
    def _spec(destination: str) -> DestinationSpec:
        try:
            return DESTINATION_SPECS[str(destination)]
        except KeyError:
            raise ValueError(
                f"no destination spec for {destination!r}; known: {sorted(DESTINATION_SPECS)}"
            ) from None

    def _send(
        self,
        method: str,
        path: str,
        *,
        actor: Actor,
        body: dict[str, Any] | None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, Any, str]:
        """Sign and send. Returns ``(status, parsed_body, error_text)``.

        ``status == 0`` means no response was received at all. Network failures are
        returned rather than raised so the classification table is the single place
        that decides what a failure *means*.
        """
        status, parsed, error, _headers = self._exchange(
            method, path, actor=actor, body=body, extra_headers=extra_headers
        )
        return status, parsed, error

    def _exchange(
        self,
        method: str,
        path: str,
        *,
        actor: Actor,
        body: dict[str, Any] | None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, Any, str, dict[str, str]]:
        """:meth:`_send` plus the response headers, for a caller that needs an ``ETag``."""
        if not self.endpoint:
            logger.error(
                "Destination endpoint is not configured",
                extra={"env": _ENDPOINT_ENV, "path": path},
            )
            return 0, None, f"{_ENDPOINT_ENV} is not configured", {}

        url = f"{self.endpoint}{path}"
        payload = json.dumps(body) if body is not None else None

        headers = actor.headers()
        headers.update(extra_headers or {})
        headers["Content-Type"] = "application/json"

        region = self.region or os.environ.get("AWS_REGION") or "us-east-1"
        session = botocore.session.Session()
        credentials = session.get_credentials()
        aws_request = AWSRequest(method=method, url=url, data=payload, headers=headers)
        # Signed AFTER every identity header is applied. The authorizer treats an
        # actor header outside SignedHeaders as absent, so signing first would
        # silently downgrade the call to the bare service principal.
        sign_platform_request(aws_request, credentials=credentials, region=region)

        try:
            response = requests.request(
                method,
                url,
                headers=dict(aws_request.headers),
                data=payload,
                timeout=self.timeout_seconds,
            )
        except requests.RequestException as exc:
            return 0, None, str(exc), {}

        try:
            parsed = json.loads(response.text) if response.text else {}
        except ValueError:
            parsed = {"message": _truncate(response.text)}
        return response.status_code, parsed, "", dict(response.headers)

    @staticmethod
    def _log(
        spec: DestinationSpec,
        operation: str,
        outcome: DestinationOutcome,
        job_id: str,
        resource_logical_id: str,
        status: int,
    ) -> None:
        """Correlated structured log — where the verbose detail lives."""
        extra = {
            "destination": spec.name,
            "operation": operation,
            "outcome": outcome.kind,
            "status_code": status,
            "job_id": job_id,
            "resource_logical_id": resource_logical_id,
            "outcome_code": outcome.code,
            "outcome_message": outcome.message,
        }
        if outcome.kind in {OutcomeKind.REFUSED.value, OutcomeKind.AMBIGUOUS.value}:
            logger.error("Destination call did not succeed", extra=extra)
        elif outcome.kind == OutcomeKind.TRANSIENT.value:
            logger.warning("Destination call failed transiently", extra=extra)
        else:
            logger.info("Destination call succeeded", extra=extra)


def _header(headers: dict[str, str], name: str) -> str:
    """A response header by case-insensitive name, ``""`` when absent."""
    wanted = name.lower()
    for key, value in (headers or {}).items():
        if key.lower() == wanted:
            return str(value).strip()
    return ""


_client: DestinationClient | None = None


def get_destination_client() -> DestinationClient:
    """Per-container singleton (warm reuse)."""
    global _client
    if _client is None:
        _client = DestinationClient()
    return _client


def reset_destination_client() -> None:
    """Test isolation seam."""
    global _client
    _client = None
