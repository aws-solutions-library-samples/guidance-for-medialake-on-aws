"""Shared permission constants and utilities for Media Lake.

Single source of truth for all valid actions, resources, and permission
string parsing/matching. Deployed via the shared-utilities Lambda layer
to all backend services.

Usage:
    from shared_utilities.permissions import (
        ACTIONS,
        RESOURCES,
        SCHEMA_VERSION,
        parse_permission,
        matches_resource,
    )

    resource, action = parse_permission("teams.members:add")
    assert matches_resource("teams.*", "teams.members") is True

Versioning & compatibility bounds
-----------------------------------------------------
This module is the single, versioned capability registry that the engine
(``permission_granted``), the ``GET /permissions/registry`` projection, and the
custom authorizer's route→capability grammar all read from. ``SCHEMA_VERSION``
identifies the registry revision so consumers can pin/interpret it.

What is **stable** (the bounded contract — a change here is breaking):

* The *shape* of a capability string: ``resource[.subresource]:action`` —
  dot-namespaced resource, colon-delimited action, split on the first colon.
* The wildcard/hierarchy semantics (``*`` resource, ``*`` action,
  ``resource.*`` hierarchy) and the platform carve-out (a global ``*`` never
  satisfies a ``platform``-namespaced requirement).

What is **growable** (additive within a schema version):

* The *contents* — which resources and actions exist. New capabilities are
  onboarded by editing ``RESOURCES`` / ``ACTIONS`` here (registering data),
  with **no** change to ``permission_granted`` / ``matches_resource`` /
  ``normalize_scopes`` and **no** data migration.

v2 is greenfield and **additive-only**: removing or renaming a capability is a
breaking change and out of scope. Grow the catalog; do not shrink it. Bump
``SCHEMA_VERSION`` only when the *stable* contract above changes.

**Dual-copy contract:** the authorizer bundles its own byte-identical copy at
``backend/src/auth/custom_authorizer/permissions.py`` (it cannot import this
layer). Any edit to the catalog or ``SCHEMA_VERSION`` here MUST be mirrored
there; the ``test_permissions_dual_copy_in_sync`` guardrail fails on drift.
"""

# ---------------------------------------------------------------------------
# Schema version — see module docstring for the compatibility contract.
# Bump ONLY when the stable string-shape / wildcard / carve-out contract
# changes; additive catalog growth (new resources/actions) does NOT bump this.
# ---------------------------------------------------------------------------

SCHEMA_VERSION: int = 1

# ---------------------------------------------------------------------------
# Action Registry — organised by category
# ---------------------------------------------------------------------------

# ``edit`` gates in-place presentation/definition edits deliberately separable
# from full ``update`` rights: ``assets:edit`` (thumbnail-crop presentation
# edits, imaging spec A-2), ``agents:edit`` (PATCH an agent definition) and
# ``skills:edit`` (append a skill version). Kept distinct from ``update`` —
# routes already enforce the distinction; do not collapse the two.
CRUD_ACTIONS: set[str] = {"create", "read", "list", "update", "delete", "edit"}
# ``promote``/``rollback`` move a metadata-versioning alias (assets.metadata:
# promote/rollback on /assets/*/metadata/*/versions/*/{promote,rollback}) —
# distinct from write per the MV plan (curator action, not editor default).
LIFECYCLE_ACTIONS: set[str] = {
    "publish",
    "archive",
    # ``deprecate`` is NOT ``archive``, and conflating them is why this was missing. A
    # deprecated block major still RESOLVES for mounts that already pin it (that refusal to
    # break existing pins is the entire difference between the two transitions); an archived one
    # does not. The Schema service has had separate routes and separate error codes for them all
    # along, and its own reference table already named ``schemas:deprecate`` — the action was
    # simply never registered here, because V1's route table covered the deprecate route with a
    # `schemas/*/*/deprecate` wildcard mapped to ``schemas:update``. Deleting that wildcard is
    # what surfaced it.
    "deprecate",
    "restore",
    # ``purge`` permanently deletes what Trash kept (entities:purge): its own action so
    # restoring from Trash never implies emptying it.
    "purge",
    # ``promote`` / ``rollback`` move a metadata-versioning alias — a curator
    # action distinct from write.
    "promote",
    "rollback",
    # ``transition`` moves an identity's kind / lifecycle / verification state
    # Those fields are systemDefined, so the dedicated
    # transition routes are their only writers and ``entities:update`` must not
    # imply them.
    "transition",
    # ``import`` materialises a template package release into the tenant.
    "import",
}
# ``import`` materialises a template package release into the tenant
# (templates:import on /templates/packages/*/releases/*/{preview,import}) —
# a lifecycle move (catalog → tenant), deliberately separate from
# ``templates:create`` authoring rights.
# ``deploy`` publishes an agent build/overlay to its runtime (agents:deploy on
# POST /agents/*/actions and the interface-agent overlay route) — distinct from
# ``execute``/``invoke``, which RUN something already deployed.
EXECUTION_ACTIONS: set[str] = {"execute", "pause", "resume", "clone", "deploy"}
# ``link`` connects two entities via a typed relationship (entities:link, used
# by the entity-relationship routes and the system-editor seed).
# ``attach`` binds a stored biometric template to an identity
# (entities.faces:attach). Its own action rather
# than ``update`` because it is the only capability that causes a face vector
# to persist, and a deployment must be able to withhold it from every
# principal that may otherwise edit an entity.
MEMBERSHIP_ACTIONS: set[str] = {"add", "remove", "transfer", "link", "write", "attach"}
# ``manage_metadata_grants`` is the dedicated, delegable escalation-guard action
# for mutating a permission set's ``metadata_grants`` (Schema Service): held by
# ``tenant-administrators`` via its ``*:*`` action wildcard and
# itself grantable to other roles (``permissions:manage_metadata_grants``), so a
# tenant admin can delegate grant administration. Bare ``permissions:update`` is
# never sufficient — the permissions service checks this action separately
# whenever a mutation touches ``metadata_grants``.
ADMIN_ACTIONS: set[str] = {
    "manage",
    "configure",
    "invite",
    "suspend",
    "activate",
    "manage_metadata_grants",
}
# ``tier`` moves an asset's bytes to another storage tier or class (``assets:tier``,
# asset-storage-tiering). Its own capability, Admin by default: moving colder imposes
# a minimum-duration cost tail and a read penalty that ``assets:update`` must not imply.
# Retrieval of offline bytes rides the existing ``restore`` action (``assets:restore``).
CONTENT_ACTIONS: set[str] = {"download", "share", "transcode", "analyze", "tier"}
# ``identify`` answers "who, among the stored biometrics, is this probe"
# (entities.faces:identify on POST /entities/identify).
# Its own action rather than ``read`` because the pipeline principal must hold it
# without being able to ENUMERATE stored templates (entities.faces:read), which a
# node has no reason to do.
# ``scan`` asks for a one-off tenant-wide name-variant scan of persons
# (entities.identity:scan on POST /entities/identity/name-variant-scan, person-faces). It only
# PROPOSES pairs for review, so it is narrower than any write.
QUERY_ACTIONS: set[str] = {"identify", "scan"}
# ``test`` (probe a connection) and ``rotate`` (rotate credentials) are the
# integration lifecycle actions enforced at /integrations/*/test and
# /integrations/*/rotate. ``ensure`` idempotently materialises a registration
# for a resource that already exists in-account (integrations.sfntargets:ensure
# on POST /integrations/sfn-targets/ensure — the deploy worker's implicit
# state-machine registration path) — far narrower than ``create``.
# ``resolve`` exchanges an integration id for its Secrets Manager ARN + status
# (integrations.credentials:resolve on POST /integrations/{id}/resolve — the
# consumer-service credential-resolution path). It never returns the secret
# value, and is deliberately narrower than ``read``, which also grants reading
# and listing whole integration records. ``reveal`` returns the credential VALUE
# in cleartext (integrations.credentials:reveal on POST /integrations/{id}/reveal)
# for external clients that cannot reach Secrets Manager — the strongest action
# in this family, and never implied by read or resolve. Do not grant it where real
# credentials live while gateway data tracing is on: it logs the reveal response
# body.
# ``restore_object`` asks a connector's Worker to copy an older object version back as
# the newest (``POST /connectors/{id}/restore-object``). Held
# by the asset service only; a person restores through the asset's version route.
# ``tier_object`` asks the Worker to tag, restore or copy an object for storage
# tiering (``POST /connectors/{id}/tier-object``); the
# asset service's identity only, like ``restore_object``.
CONNECTOR_ACTIONS: set[str] = {
    "sync",
    "upgrade",
    "replay",
    "discard",
    "test",
    "rotate",
    "ensure",
    "resolve",
    "reveal",
    # ``read-range`` reads a span of a watched live source through the connector's
    # own worker (connectors.sources:read-range on
    # POST /connectors/{id}/sources/{ref}/read). Held by the media-service identity
    # alone: the answer carries presigned store URLs, so it is never implied by
    # ``connectors:read`` and is granted to no human role.
    "read-range",
    "restore_object",
    "tier_object",
}
# ``read_logs`` reads raw execution log CONTENT (not metadata) — a distinct
# capability from ``read`` because log lines can disclose payload detail that a
# status/timing read never exposes. Enforced at
# /pipelines/*/executions/*/steps/*/logs and .../logs/search.
# ``read_run_content`` reads an agent run's recorded content
# (prompts, tool arguments, tool results) of ANOTHER user's run. Exact matching
# means ``agents:read``/``agents:invoke`` never imply it; ``agents:*`` grants it
# only through the wildcard. It sits beside ``read_logs`` and, like it, is in
# the Editor and Admin system sets, never Viewer.
AUDIT_ACTIONS: set[str] = {"export", "read_logs", "read_run_content"}
# ``disable_safety`` turns a provider's safety checker off for one request.
# (``safetyChecker: false`` on invoke/generate). Admin-only in the
# system sets; recorded on the invocation. ``invoke`` never implies it.
MODEL_ACTIONS: set[str] = {"invoke", "disable_safety"}
# Review-service verbs: ``assign`` transfers/assigns reviewers,
# ``decide`` submits a decision (approve/reject/request_changes) or skips, and
# ``admin`` gates review-type/queue CRUD and admin-only listings. CRUD covers
# create/read/list/update/delete for the ``reviews`` resource.
# ``approve`` gates answering an agent run's pause — approving or rejecting a
# RunInterrupt's action (``agents.actions:approve``). A
# distinct verb from ``decide`` so an agent-action approval can be granted
# without granting review-decision authority, and because an agent can never
# answer its own pause.
REVIEW_ACTIONS: set[str] = {"assign", "decide", "admin", "approve"}
# ``redact`` clears a named field from content IN PLACE, across every version of
# a segment namespace — the one deliberate break in the segment plane's
# immutability rule, reserved for the erasure worker.
# Deliberately not ``delete``: no row is removed and no time range changes, so
# segment counts, version identity and the gap-free guarantees of other lanes are
# untouched. Held by no human role and by no pipeline principal; rewriting a
# committed version is an erasure obligation, not an editing action.
PRIVACY_ACTIONS: set[str] = {"redact"}
# ``hold`` places or releases a named hold on an asset (``POST /assets/{id}/holds``).
# A held asset is never purged, so the authority is separate from ``delete``: only
# tenant administrators (``*:*``) hold it by default.
RETENTION_ACTIONS: set[str] = {"hold"}
# ``moderate`` gates deleting ANOTHER user's ad-hoc comment (asset-comments).
# Distinct from ``delete`` so an ordinary participant's own-comment
# delete (``assets.comments:write``) can be granted without granting the
# power to remove other people's comments.
COMMENT_ACTIONS: set[str] = {"moderate"}
# ``send`` gates writing a notification into ANOTHER member's inbox
# (POST /notifications/send). Distinct from ``notifications:update``, which every
# role holds for its own inbox (mark read, dismiss); a role that may manage its
# own bell must not thereby be able to put messages in everyone else's.
NOTIFICATION_ACTIONS: set[str] = {"send"}
# ``open`` is the entry permission of a Space: ``spaces.<id>:open`` lets a user open
# that Space (Spaces, design "Access"). Its own action rather than ``read`` so that no
# data grant opens a screen, and no entry grant reads data. The resource is
# ``spaces.<id>``; the id pattern is validated by the permission-set validator.
SPACE_ACTIONS: set[str] = {"open"}
# Provenance plumbing between services, held by no human role:
# ``declare_provenance`` — a writer that lets a connector register its bytes
# declares their stamp first (``PUT /assets/provenance-declarations``, the Models
# service's save); ``verify_run`` — an owner asks the Agents service whether the
# agent run a gateway write names is live before stamping it ``origin: agent``.
PROVENANCE_ACTIONS: set[str] = {"declare_provenance", "verify_run"}
# ``assets:suppress_triggers`` — register an asset without starting pipelines
# (``POST /assets`` ``suppressTriggers``). An asset capability because the caller
# is registering an asset; separate from ``assets:create`` because a tenant may rely
# on a pipeline (a scan, a policy check) running on every registration.
REGISTRATION_ACTIONS: set[str] = {"suppress_triggers"}
WILDCARD_ACTIONS: set[str] = {"*"}

ACTIONS: set[str] = (
    CRUD_ACTIONS
    | LIFECYCLE_ACTIONS
    | EXECUTION_ACTIONS
    | MEMBERSHIP_ACTIONS
    | ADMIN_ACTIONS
    | CONTENT_ACTIONS
    | QUERY_ACTIONS
    | CONNECTOR_ACTIONS
    | AUDIT_ACTIONS
    | MODEL_ACTIONS
    | REVIEW_ACTIONS
    | PRIVACY_ACTIONS
    | RETENTION_ACTIONS
    | PROVENANCE_ACTIONS
    | REGISTRATION_ACTIONS
    | COMMENT_ACTIONS
    | NOTIFICATION_ACTIONS
    | SPACE_ACTIONS
    | WILDCARD_ACTIONS
)

# ---------------------------------------------------------------------------
# Resource Hierarchy — dotted sub-resources, plural names
# ---------------------------------------------------------------------------

RESOURCES: set[str] = {
    # Assets
    "assets",
    "assets.versions",
    "assets.metadata",
    # One representation of an asset. Its one action, ``remove`` (POST
    # /assets/{id}/representations/{repId}/remove), deletes the representation's
    # catalog rows and managed files for good. Held by Admin (``*:*``) and the
    # pipeline-node service ceiling; no other human role holds it.
    "assets.representations",
    # Timeline segment lanes. Reads and normal writes ride ``assets:read`` /
    # ``assets:update``; this sub-resource exists for ``redact`` alone
    # so erasure can be granted without granting any
    # other segment authority.
    "assets.segments",
    "assets.comments",
    # A live-source asset's media timeline (start / head / end). Its one action,
    # ``write`` (PUT /assets/{id}/media-timeline), is held only by the
    # connector-worker service identity — a connector Worker reports how far its
    # own source has grown. Reads ride ``assets:read``; no human role holds it.
    "assets.media-timeline",
    # A watched source's renditions snapshot (PUT /assets/{id}/source-renditions).
    # Its one action, ``write``, is held only by the connector-worker service
    # identity; no human role holds it.
    "assets.source-renditions",
    # What the connector that copied a file reports about it (PUT
    # /assets/{id}/source-facts): name, path, owner, dates, and whether the source
    # removed or restored it. Its one action, ``write``, is held only by the
    # connector-worker service identity; no human role holds it.
    "assets.source-facts",
    # What a live-source pipeline node may write for the connector it acts for:
    # the media timelines, the renditions snapshot and a derived asset's own
    # store Source. ``write`` only, held only by the live-source-node service
    # identity; every route it opens checks the asset's connector.
    "assets.live-sources",
    # Collections
    "collections",
    "collections.grants",
    "collections.items",
    "collections.rules",
    # Collection types are their own noun; ordinary collection rights never imply them.
    "collection-types",
    # Teams
    "teams",
    "teams.members",
    "teams.invitations",
    "teams.resources",
    "teams.quotas",
    # Pipelines
    "pipelines",
    "pipelines.executions",
    "pipelines.dlq",
    "pipelines.circuits",
    "pipelines.aliases",
    "pipelines.costs",
    # Nodes — the pipeline node catalog and the tenant-scoped node-preset
    # library that hangs off it (``/nodes/*`` and ``/nodes/{id}/presets/*``).
    #
    # The TENANT-plane pair of ``platform.nodes``: this noun governs what a
    # caller may do inside their OWN tenant (browse the catalog, author / copy /
    # publish / retire the presets that tenant owns), while
    # ``platform.nodes:manage`` governs the cross-tenant ``platform``-origin
    # catalog and stays unreachable from a tenant ``*:*`` (platform carve-out).
    # A tenant ``*:*`` DOES satisfy ``nodes:*`` — that is the whole distinction.
    #
    # Presets deliberately get NO ``nodes.presets`` sub-resource. A preset is not
    # separately grantable from the catalog it belongs to: one library, one
    # capability. Preset reads ride ``nodes:read``; every preset mutation
    # (create / copy / update / publish / deprecate / delete / restore) rides
    # ``nodes:update``, so an Editor who may configure a node may also curate
    # that node's presets without being handed ``pipelines:delete``.
    "nodes",
    # Auth
    "auth",
    "auth.idps",
    "auth.apikeys",
    # Connectors
    "connectors",
    "connectors.operations",
    # The sources a live-source connector watches. Listing and watching ride
    # ``connectors:list`` / ``connectors:update``; this sub-resource exists for
    # ``read-range`` alone (service-only, media-service).
    "connectors.sources",
    # The scope a live-source node reports for a watched source after a complete
    # renditions read (PUT /connectors/{id}/sources/{ref}/scope). ``write`` only,
    # held only by the live-source-node service identity.
    "connectors.source-scope",
    # A sync the connector's own worker runs (worker engine): the worker reports its
    # progress, failures and end (POST /connectors/{id}/sync/{syncId}/report).
    # ``write`` only, held only by the connector-worker service identity; the route
    # also refuses any Worker that is not the connector's own.
    "connectors.sync",
    # Integrations — a DISTINCT resource from ``connectors`` (they are enforced
    # at separate route prefixes: /connectors/* and /integrations/*). Kept
    # separate deliberately; do NOT collapse the two.
    "integrations",
    "integrations.audit",
    # Step Functions target registrations. Sub-resource of
    # ``integrations`` so an ``integrations.*`` holder governs it, with ONE
    # narrow action in use: ``integrations.sfntargets:ensure`` lets the pipeline
    # deploy worker idempotently materialise the registration for a state
    # machine already in this account (POST /integrations/sfn-targets/ensure).
    # Explicit registration/listing stays on the parent ``integrations``
    # capability at the same route prefix.
    "integrations.sfntargets",
    # Credential resolution. Sub-resource of ``integrations`` so an
    # ``integrations.*`` holder governs it, with ONE narrow action in use:
    # ``integrations.credentials:resolve`` lets a consumer service exchange an
    # integration id for its Secrets Manager ARN + status
    # (POST /integrations/{id}/resolve) — never the secret value. Deliberately
    # NOT ``integrations:read``, which would also expose reading/listing every
    # tenant integration record to the pipelines deploy worker.
    "integrations.credentials",
    # Webhooks — inbound endpoints (per-endpoint auth policies, secrets, delivery
    # log) and the tenant's webhook settings. ``webhooks.settings`` is separate so
    # a role that manages endpoints need not be able to loosen the tenant's
    # policy ceiling (URL-only auth, required signatures, rate limits).
    "webhooks",
    "webhooks.settings",
    # Minting a single-use callback URL for a parked async job — granted to the
    # pipeline-node service identity, which needs nothing else from webhooks.
    "webhooks.callbacks",
    # Minting and changing a connector's endpoint (webhook-triggered ingest on live
    # TAMS sources) — granted to the connectors-service identity only; the routes also
    # require a service caller, so a role holding it gains nothing.
    "webhooks.connectors",
    # Models (AI model invocation + aliases)
    "models",
    "models.aliases",
    # Agents Service: control plane, sessions/invocations
    # (``agents:invoke``), definition edits (``agents:edit``) and runtime
    # deployment (``agents:deploy``). NOTE: ``agents.costs`` is deliberately
    # NOT registered — ``agents.costs:write`` appends priced billing facts and
    # must not be authorable into a role from the registry UI. Cost facts now
    # arrive through run ingest, so no identity holds it. Do not "fix" that by
    # adding it here.
    "agents",
    # Agent Fabric sub-resources. A dotted sub-capability is NOT
    # implied by its parent, so ``agents:*`` does not grant
    # ``agents.servers:create`` or ``agents.actions:approve`` — each must be
    # registered and granted explicitly.
    #
    # ``agents.servers`` — MCP server registration/edit/retire. Writes
    # need ``agents.servers:{create,edit,delete}`` at the route; retire is the
    # DELETE under ``agents.servers:delete`` plus the owner check.
    "agents.servers",
    # ``agents.actions`` — answering a run's pause. ``agents.actions:approve``
    # approves/rejects a RunInterrupt's action; held by Editor and up,
    # never by the agent that raised it.
    "agents.actions",
    # Service-only run-contract and task-start capabilities; held only
    # by the agents-run-contract and pipeline-node service ceilings, never by a
    # seeded role. ``agents.runs:write`` is POST /agents/runs/{runId}/context
    # and .../events; ``agents.tasks:create`` is POST /agents/tasks.
    "agents.runs",
    "agents.tasks",
    # Agent skills — a top-level resource (not ``agents.skills``) because a
    # skill is a shareable artifact with its own lifecycle: the templates
    # starter-pack import registers/removes skills (``skills:create``/
    # ``skills:delete``) without holding any broader ``agents`` authority.
    "skills",
    # Platform plane (cross-tenant; subject to the platform carve-out in
    # permission_granted — a global "*" resource never satisfies these).
    "platform",
    # The cross-tenant lens on the activity stream (GET /activity with
    # platformScope / an explicit tenantId — one page, one index; the scope is
    # the only difference). Platform-plane dual of ``activity``: a tenant
    # ``*:*`` satisfies ``activity:*`` but never this (carve-out), and the
    # seeded platform admin's ``platform.*:*`` satisfies it by hierarchy.
    "platform.activity",
    # Platform-plane governance of model profiles and platform-owned agent
    # items. ``platform.agents:manage`` is held by the default
    # tenant's Admin (``platform.*:*``) but NOT by a tenant ``*:*`` (carve-out),
    # so operator-only model-profile and platform-assignment work stays
    # cross-tenant. Its tenant-plane pair is ``agents`` above.
    "platform.agents",
    "platform.tenants",
    # ``tenants.display`` — the four presentational fields ``get_tenant_display`` returns, and
    # the batch ``GET /tenants/displays`` behind the tenant switcher.
    #
    # Registered because the route table requires `tenants.display:read`, and
    # `validate_permission_string` refuses a capability whose resource is unregistered.
    # A dotted sub-capability is not implied by its parent — a `tenants.*` hierarchy
    # pattern matches it, but the literal resource still has to exist, exactly as
    # ``integrations.credentials`` and ``assets.segments`` do.
    #
    # It is a TENANT-plane resource, not `platform.tenants.display`: the capability is granted
    # to the `users-service` identity so a user can read the display fields of tenants they belong
    # to, which is deliberately narrower than the cross-tenant `platform.tenants` authority.
    "tenants.display",
    # ``tenants.settings`` — the tenant's per-domain settings (``GET /tenants/{id}/settings``).
    # Tenant-plane, like ``tenants.display``, and granted to ``collections-service`` only.
    "tenants.settings",
    "platform.members",
    # Platform service console (cross-tenant infra ops — service health probes
    # + Neptune/OpenSearch tool/query execution). Gates the ``/platform/*``
    # routes served by the platform_ops Lambda. Held by the platform admin
    # (``platform.*:*`` satisfies ``platform.console:read``/``:execute``) but NOT
    # by a tenant ``*:*`` (platform carve-out). The read scope covers the
    # health/tool GETs; the execute scope covers the query/tool POSTs — the same
    # scopes the platform_ops handler checks in-code (``require_platform_admin``
    # / ``can_mutate``), so the edge and the handler agree.
    "platform.console",
    # Platform-plane governance of permission sets. Gates who may
    # modify (update/archive/restore) a system/platform permission set:
    # ``platform.permissions:manage`` is held by the seeded platform admin
    # (``platform.*:*`` satisfies it by hierarchy+action wildcard) but NOT by a
    # tenant ``*:*`` (the platform carve-out in ``permission_granted``). Distinct
    # from ``permissions`` (tenant-scoped author/CRUD of a set) — this is the
    # cross-tenant platform authority to govern the system catalog.
    "platform.permissions",
    # Cross-tenant GLOBAL user administration. Gates who may
    # administer user identities across ALL tenants (global list/read/create/
    # delete + enable/disable/reset). Held by the platform admin (``platform.*:*``
    # satisfies it) but NOT by a tenant ``*:*`` (platform carve-out) — so a tenant
    # admin cannot reach the global surface. DISTINCT from the flat ``users``
    # resource, which is the tenant-SCOPED user administration surface enforced at the
    # same /users/* routes but scoped to the caller's tenant.
    "platform.users",
    # Platform-plane governance of the shared node-preset catalog. Gates
    # publishing/deprecating ``platform``-origin
    # node presets (immutable, cross-tenant): ``platform.nodes:manage`` is held
    # by the seeded platform admin (``platform.*:*`` satisfies it) but NOT by a
    # tenant ``*:*`` (platform carve-out). Its tenant-plane pair is the ``nodes``
    # resource above, which gates the tenant-scoped catalog + preset CRUD at the
    # same routes; a tenant ``*:*`` satisfies that one and never this one.
    "platform.nodes",
    # Platform-plane governance of the platform default dashboard and widget
    # definitions catalog. Gates ``PUT /dashboards/platform-default``
    # and ``PUT /dashboards/widgets/definitions/{type}``. Tenant ``*:*`` never
    # satisfies this (platform carve-out).
    "platform.dashboards",
    # Platform observability: the failed-message inbox and the health
    # timeline. Gates ``/platform/observability/*``. Deliberately separate from
    # ``platform.console``: the console is an operator shell for running arbitrary
    # OpenSearch/Neptune commands, while this reads and acts on stored customer
    # payloads. Sharing one scope would mean granting shell access to give somebody
    # a DLQ inbox.
    #
    # Three actions, all already in the catalog, so this resource costs nothing
    # beyond its own name: ``read`` (CRUD), ``replay`` and ``discard`` (connector
    # actions). They are separate on purpose — replaying a stored payload back into
    # a live queue and destroying the evidence of a failure are different
    # privileges, and an operator may reasonably hold one without the other.
    #
    # Tenant ``*:*`` never satisfies this (platform carve-out); the seeded
    # platform admin's ``platform.*:*`` satisfies all three by hierarchy + action
    # wildcard, which is why the seed needs no change.
    "platform.observability",
    # Platform-plane governance of the VECTOR INDEX PLANE (vector index registry +
    # routing layer). Gates ``/indexes/vector-indexes/*`` and
    # ``/indexes/vector-routes/*``.
    #
    # Three actions, all already in the catalog, and the split is the whole point:
    # ``read`` lists/gets/resolves; ``write`` writes and deletes VECTOR DATA through
    # a route alias; ``manage`` declares an index, mints a revision, repoints a
    # route's targets, and retires. A pipeline execution role therefore holds
    # ``platform.indexes:write`` and can land vectors while being unable to repoint
    # a route out from under another writer — the least-privilege property that
    # actually matters here is carried by the verb.
    #
    # One resource rather than a second ``platform.vectors`` namespace, so
    # everything about the plane is grantable and auditable in one place. The cost
    # is accepted knowingly: ``platform.indexes:*`` spans configuration AND data, so
    # a role that needs the whole data plane is granted ``read`` + ``write``
    # explicitly rather than by wildcard.
    #
    # Tenant ``*:*`` never satisfies this (platform carve-out); the seeded
    # platform admin's ``platform.*:*`` satisfies all three by hierarchy + action
    # wildcard, so the seed needs no change.
    "platform.indexes",
    # Platform-plane governance of a tenant's FACE INDEXES:
    # the default Rekognition collection plus up to MAX_CUSTOM_FACE_INDEXES custom
    # ones, their entity-type routing and their erasure. Gates
    # ``/entities/platform/tenants/{id}/face-indexes*``. ``read`` lists; ``manage``
    # creates, edits routing, and requests erasure. Platform-namespaced so a tenant
    # ``*:*`` never satisfies it (carve-out) — a tenant administrator may enroll
    # faces but may not decide how a tenant's biometric store is partitioned.
    "platform.faces",
    # Platform-plane governance of deployment-wide RUNTIME MODELS: the driver registry,
    # installs, upgrades and removals served by the
    # ``modelctl-api`` Lambda under ``/models/runtime*``. ``read`` lists and gets;
    # ``manage`` mutates. Distinct from the tenant-plane ``models`` resource (invocation,
    # aliases, providers): a tenant ``*:*`` never satisfies it (carve-out).
    "platform.models",
    # Platform-plane governance of RUNTIME LOCATIONS: ``home``
    # first, satellite locations later. ``read`` lists a location and its
    # health; ``manage`` attaches, enables, disables, probes and decommissions. A tenant
    # ``*:*`` never satisfies it (carve-out).
    "platform.locations",
    # Flat resources
    "users",
    # Tenant-SCOPED membership (a user↔tenant link within the caller's own
    # tenant). Direct-add / list / remove / role-change. This
    # is the TENANT-plane dual of ``platform.members`` (cross-tenant): a tenant
    # admin holding a tenant ``*:*`` satisfies ``members:*`` but NOT
    # ``platform.members:*`` (carve-out), and the ``/tenants/<id>/members`` routes
    # additionally enforce path ``{id} == ctx.tenant_id`` in-handler via
    # ``require_platform_or_tenant_admin`` so a tenant admin can only manage their
    # OWN tenant. Uses the membership actions (add/remove/write) + read.
    "members",
    "permissions",
    # Permission-set → principal assignment. Distinct from
    # ``permissions`` (author/CRUD a set) — this is the route-level capability
    # gating "may this actor assign sets to principals at all in this tenant",
    # orthogonal to the per-set platform self-escalation guard. Uses the
    # existing ``add``/``remove`` membership actions.
    "permissions.assignments",
    "settings",
    "activity",
    "notifications",
    "uploads",
    # Upload aliases — Uploads-owned named upload targets that resolve to a
    # connector + destination prefix server-side (the connector-hiding layer).
    # Sub-resource of ``uploads`` so an ``uploads.*`` holder governs it. CRUD via
    # create/read/list/delete; ``manage`` gates grant/revoke of per-target upload
    # access (the UPLOAD_GRANT#/ALLOWLIST rows the declared-route Cedar permit
    # evaluates).
    "uploads.aliases",
    "search",
    # Entry permissions of Spaces: ``spaces.<id>:open``. The bare resource is catalogued;
    # the per-Space ``spaces.<id>`` form is accepted by the permission-set validator.
    "spaces",
    # Registering a collection rule's saved match with Search
    # (PUT/DELETE /search/saved-matches/{ownerRef}). Its one action, ``write``, is
    # held only by the collections-service identity; no human role holds it.
    "search.saved-matches",
    "dashboards",
    "entities",
    # Entity metadata-versioning alias moves (mirrors assets.metadata):
    # promote/rollback are curator actions, distinct from entities:update.
    "entities.metadata",
    # An entity's Activity (change history).
    "entities.activity",
    # An identity's stored face templates. Separate from ``entities`` so the
    # biometric write is independently grantable and independently auditable —
    # ``entities:update`` must never imply it.
    "entities.faces",
    # The tenant voice registry: global speaker ids from voice clusters.
    # Separate from ``entities.evidence`` so the unattended biometric write
    # (``entities.voices:resolve``, granted to the pipeline-node identity only) is
    # independently grantable and auditable.
    "entities.voices",
    # An identity's evidence bindings — the modality-generic generalization of
    # ``entities.faces``. Separate from ``entities``
    # for the same reason faces are: binding identifying evidence (a celebrity id,
    # a voice vector address) is independently grantable and independently
    # auditable, and ``entities:update`` must never imply it.
    "entities.evidence",
    # Match exclusions: keep-distinct decisions between two identities. Its own resource
    # because it is written by a REVIEW OUTCOME,
    # not by whoever may edit an entity: a reviewer's "these are different people"
    # is a durable instruction to the matcher, and ``entities:update`` must not
    # imply the authority to plant one or lift one. Actions:
    # ``read`` (automation consults them), ``create`` and ``remove`` (Review
    # Service and administrators only). Hyphenated like ``entity-views``, so the
    # same sanitizing rule applies to anything deriving a symbol from it.
    "entities.match-exclusions",
    # Identity resolution operations on persons (person-faces): ``scan`` asks the
    # resolution worker for a one-off name-variant scan. Granted to administrators.
    "entities.identity",
    # Entity View Definitions — the per-entity-type page composition documents
    # (``/entity-views``). Four actions: ``create`` / ``update`` /
    # ``publish`` / ``delete``, already enforced end to end — the edge
    # table maps every route (route_permissions.py) and every handler calls
    # ``views_api/rbac.py``'s ``require_permission``. This entry is what makes the
    # subject AUTHORABLE: ``validate_permission_string`` rejects any capability
    # whose resource is unregistered, so before this line ``entity-views:create``
    # could not be put into a permission set at all and only a ``*:*`` wildcard
    # holder ever satisfied one. Registering it turns six red
    # ``test_registry_superset`` params green.
    #
    # The ONLY hyphenated resource in the catalog, matching the route noun and
    # the capability strings the authorizer and handlers already use. The same
    # hyphen broke AVP's Cedar entity type on a real deployment (a Cedar type is
    # an identifier), so anything deriving a symbol from a resource name must
    # sanitize rather than assume ``[a-z.]+``.
    #
    # ``publish`` is deliberately separable from ``update``: an author who can
    # save a draft cannot ship it to consumers.
    "entity-views",
    "schemas",
    "prompts",
    "reviews",
    # Identity decisions (naming, merging, keep-distinct). A reviewer may hold
    # ``reviews:decide`` for ordinary approvals without gaining the authority to
    # put a person's name onto content.
    "reviews.identity",
    "templates",
    "chat",
    "config",
    # Theme presentation data. A DEDICATED subresource (not plain ``config``)
    # because its read is granted to every role: the app shell resolves the
    # caller's theme on every page load, while ``config:*`` stays restricted to
    # administrators. Keeps the read capability-gated rather than
    # permission-less, so it needs no fail-open allowlist exception.
    "config.themes",
}


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def parse_permission(permission: str) -> tuple[str, str]:
    """Split a permission string into (resource, action).

    The split is performed on the *first* colon only, so dotted
    sub-resources are preserved in the resource part.

    Example::

        >>> parse_permission("teams.members:add")
        ('teams.members', 'add')

    Args:
        permission: A permission string in ``resource:action`` format.

    Returns:
        A ``(resource, action)`` tuple.

    Raises:
        ValueError: If *permission* contains no colon.
    """
    if ":" not in permission:
        raise ValueError(f"Invalid permission string {permission!r}: missing ':' separator")
    resource, action = permission.split(":", 1)
    return resource, action


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


def matches_resource(permission_resource: str, target_resource: str) -> bool:
    """Check if a permission resource pattern matches a target resource.

    Matching rules (evaluated in order):

    1. **Global wildcard** — ``"*"`` matches any target.
    2. **Exact match** — identical strings match.
    3. **Hierarchy wildcard** — a pattern ending with ``".*"`` matches the
       prefix itself *and* any resource that starts with ``prefix.``.
       For example ``"teams.*"`` matches both ``"teams"`` and
       ``"teams.members"``.
    4. Everything else returns ``False``.

    Args:
        permission_resource: The resource pattern from a permission string
            (no colon — resource part only).
        target_resource: The concrete resource to check against.

    Returns:
        ``True`` if the pattern matches, ``False`` otherwise.
    """
    # 1. Global wildcard
    if permission_resource == "*":
        return True

    # 2. Exact match
    if permission_resource == target_resource:
        return True

    # 3. Hierarchy wildcard  (e.g. "teams.*")
    if permission_resource.endswith(".*"):
        prefix = permission_resource[:-2]  # strip trailing ".*"
        if target_resource == prefix:
            return True
        if target_resource.startswith(f"{prefix}."):
            return True

    return False


# ---------------------------------------------------------------------------
# Unified permission check (single source of truth)
# ---------------------------------------------------------------------------


def permission_granted(granted_scopes, required: str) -> bool:
    """Return ``True`` iff *granted_scopes* satisfies *required*.

    Single authority for "does this scope set grant this required permission".
    It encodes the **platform carve-out**: a global tenant wildcard (``"*"`` /
    ``"*:*"``) never grants a permission in the ``platform`` namespace — platform
    scopes must be granted explicitly (``platform.*:*`` or a specific
    ``platform.{domain}:{action}``). This keeps a tenant admin who holds ``*:*``
    from acting cross-tenant.

    There is intentionally **no** ``if "*:*": return True`` shortcut
    — that would bypass the carve-out.

    Args:
        granted_scopes: Iterable of permission strings from ``custom:permissions``.
        required: Required permission in ``resource:action`` form.

    Returns:
        ``True`` if access should be granted, ``False`` otherwise.
    """
    if not required or ":" not in required:
        return False

    required_resource, required_action = required.split(":", 1)
    required_is_platform = required_resource == "platform" or required_resource.startswith(
        "platform."
    )

    for scope in granted_scopes:
        if not scope or ":" not in scope:
            continue
        scope_resource, scope_action = scope.split(":", 1)

        # Platform carve-out: a global "*" resource wildcard must NOT match a
        # platform-namespaced target. Only an explicit platform-prefixed grant
        # (e.g. "platform.*", "platform.tenants") may.
        if required_is_platform and scope_resource == "*":
            continue

        # Action must match exactly or be the action wildcard.
        if scope_action not in (required_action, "*"):
            continue

        if matches_resource(scope_resource, required_resource):
            return True

    return False


def normalize_scopes(scopes) -> list[str]:
    """Collapse a scope set to its minimal equivalent under wildcards.

    Drops any scope already granted by another scope in the set (per
    ``permission_granted``), so e.g. ``assets:read`` is removed when ``assets:*``
    (resource axis) or ``*:read`` (action/"vertical" axis) is present, and a full
    tenant grant collapses to ``["*:*"]``. The result grants exactly the same
    permissions — it is lossless — while keeping the encoded ``custom:permissions``
    claim small.

    Because the platform carve-out lives in ``permission_granted``, a tenant
    ``*:*`` does **not** absorb ``platform.*`` scopes — those are preserved as
    distinct entries.

    Args:
        scopes: Iterable of permission strings.

    Returns:
        Sorted, de-duplicated, minimal list of permission strings.
    """
    uniq = sorted({s for s in scopes if s and ":" in s})
    minimal: list[str] = []
    for scope in uniq:
        others = [s for s in uniq if s != scope]
        if not permission_granted(others, scope):
            minimal.append(scope)
    return minimal
