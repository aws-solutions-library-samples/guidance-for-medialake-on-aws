"""System permission-set definitions — the single source of truth.

This module is the ONE place the immutable system permission sets
(``system-viewer``, ``system-editor``, ``tenant-administrators``, and in the
``default`` tenant only ``platform-operators``), the role → permission-set
assignments, and the tenant-parameterized DynamoDB item-writers are defined.
There are no system teams: a member's role is their baseline access.

It lives in the core ``shared_utilities`` layer — NOT in a feature domain
package — because it must be importable by BOTH:

  * the deploy-time custom resource
    (``infra/custom_resources/seed_permission_sets/handler.py``) that seeds the
    ``default`` tenant, and
  * the runtime provisioning worker
    (``backend/src/permissions/workers/provision_tenant/handler.py``) that seeds
    every non-``default`` tenant on ``TenantCreated``.

Per-domain Lambda layers package ``backend/src/{domain}/domain`` as the bare
``domain`` package, so two domains' ``domain`` modules collide inside a single
Lambda runtime — a feature-domain module therefore CANNOT be shared across
domains. The core ``shared_utilities`` layer, by contrast, is attached to every
Lambda (and can be attached to the infra seed CR), which is why the anti-drift
source of truth lives here.

**The platform plane is a separate, direct grant.** ``tenant-administrators``
carries ``*:*`` in every tenant, ``default`` included, and ``*:*`` never reaches a
``platform.*`` operation (``permission_granted``'s carve-out). Only
``platform-operators`` carries ``platform.*:*``. It exists only in ``default``,
no role or team maps to it, and it is granted directly to a user
(:func:`grant_platform_operator`). So making someone admin of ``default`` does
not make them a platform operator.

This module is pure Python: no ``boto3`` / no AWS SDK import. The item-writers
take an injected DynamoDB ``table`` resource so the module stays adapter-free and
unit-testable.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

# ---------------------------------------------------------------------------
# Well-known IDs (kept in lock-step with permissions.domain.models.
# SystemPermissionSetIds via the anti-drift guardrail).
# ---------------------------------------------------------------------------

SYSTEM_VIEWER_ID = "system-viewer"
SYSTEM_EDITOR_ID = "system-editor"
#: Full authority inside ONE tenant (``*:*``), in every tenant including
#: ``default``. Held through the ``admin`` role, a team or a direct grant.
TENANT_ADMINISTRATORS_ID = "tenant-administrators"
#: The platform plane (``platform.*:*``). Exists only in the ``default`` tenant
#: and is only ever granted DIRECTLY to a user, never through a role or team, so
#: making someone admin of ``default`` does not make them a platform operator.
PLATFORM_OPERATORS_ID = "platform-operators"


# ---------------------------------------------------------------------------
# The tenant-wide (``*:*``) and platform (``platform.*:*``) scopes.
#
# ``*:*`` grants every RESOURCE-plane action but — by the ``permission_granted``
# carve-out — never a ``platform.*`` operation. ``platform.*:*`` is the explicit
# platform-plane grant reserved for the ``default`` tenant's admin.
# ---------------------------------------------------------------------------

TENANT_WILDCARD_SCOPE = "*:*"
PLATFORM_WILDCARD_SCOPE = "platform.*:*"


def admin_permissions() -> dict[str, bool]:
    """The ``tenant-administrators`` permissions: the tenant-wide wildcard only.

    ``*:*`` never reaches the platform plane (the ``permission_granted``
    carve-out); that takes ``platform-operators``.
    """
    return {TENANT_WILDCARD_SCOPE: True}


def platform_operator_permissions() -> dict[str, bool]:
    """The ``platform-operators`` permissions: the platform plane and Console's entry permission."""
    # ``platform.*:*`` matches no entry permission (the platform carve-out), so Console's is
    # granted by name.
    return {PLATFORM_WILDCARD_SCOPE: True, "spaces.console:open": True}


def _viewer_permissions() -> dict[str, bool]:
    return {
        "assets:read": True,
        # Ad-hoc asset discussion: a Viewer can read and participate in comment
        # threads (the "can discuss" capability) without any asset-write grant.
        # Moderation (delete-any) stays Editor+ below.
        "assets.comments:read": True,
        "assets.comments:write": True,
        # Own-inbox notifications. Every role needs these or the notification bell
        # 403s on load — observed live on a test deployment, where an @mentioned Editor/Viewer
        # could be notified but could never READ the notification (QA-005).
        #
        # ``notifications:list`` covers GET /notifications, /unread-count,
        # /preferences and /subscriptions; ``notifications:update`` covers
        # mark-read, read-all, dismiss and preference edits — all own-inbox
        # actions. Writing into ANOTHER member's inbox (``POST /notifications/send``)
        # is ``notifications:send``, held only by tenant administrators (``*:*``);
        # it is deliberately absent from the Viewer and Editor sets.
        "notifications:list": True,
        "notifications:update": True,
        "collections:read": True,
        "collections:list": True,
        # A collection's contents. Items moved to their own noun when collections
        # began holding clips (176342edf) and no system set gained it, so only
        # admins could open a collection's items. The Collections service still
        # checks the caller's role on the collection itself.
        "collections.items:list": True,
        "collections.grants:list": True,
        "search:read": True,
        "teams:read": True,
        "teams:list": True,
        "entities:read": True,
        "entities:list": True,
        # An entity's change history. Rows of a kind the
        # caller may not read (faces, evidence) are filtered out server-side.
        "entities.activity:read": True,
        # Deliberately absent: ``entities.evidence:read``. A Viewer reads the catalogue;
        # identity EVIDENCE is the governance
        # record of what identifies a person — which face template, which voice
        # vector, authorized by whom — and reading it is a curation/audit act, not
        # browsing. It is granted to the Editor (which merges identities and so
        # needs it) and to Admin. Do not add it here to "harmonize" the sets.
        "schemas:read": True,
        "dashboards:read": True,
        "dashboards:create": True,
        "dashboards:update": True,
        "dashboards:delete": True,
        # Reviews: Viewer may read/list reviews; object-level access is
        # then intersected by the participation rule in-handler.
        "reviews:read": True,
        "reviews:list": True,
        "integrations:list": True,
        "integrations:read": True,
        # Prompts: the Viewer may browse the catalog and read a prompt's draft,
        # versions, aliases, usage and executions — every ``prompts:read`` /
        # ``prompts:list`` route in route_permissions.py. Without these the edge
        # authorizer 403s the whole read surface, leaving the prompt catalog
        # invisible to anyone outside the Editor/Admin sets. The authoring verbs
        # (edit/publish/delete) and compile (``prompts:execute``) stay Editor+.
        "prompts:read": True,
        "prompts:list": True,
        # Coarse read capability to reach the pipeline read/list routes. Without
        # these the edge authorizer 403s GET /pipelines BEFORE the fine-grained
        # per-pipeline ``view`` grant (from _viewer_pipeline_grants) can be
        # evaluated in-handler — leaving the Viewer's pipeline grant unreachable.
        # The two gates must agree: coarse capability opens the route, the
        # pipeline_grants filter scopes what's visible on it.
        "pipelines:read": True,
        "pipelines:list": True,
        # Execution status/timing (GET /pipelines/executions*). This is the
        # run-history view — status and timing only, the exact surface the
        # ``pipelines:read`` design comment above describes as safe for a
        # Viewer. Log CONTENT (pipelines:read_logs) and spend
        # (pipelines.costs:read) stay Editor-and-up. Without this the whole
        # /workflows/executions page 403s for Viewers at the edge (observed
        # live), so no role below Admin could see run history at all.
        "pipelines.executions:list": True,
        # Node catalog + node-preset library reads (``GET /nodes*``,
        # ``GET /nodes/presets*``, ``GET /nodes/*/presets*``). The tenant-plane
        # ``nodes`` noun — see the ``nodes`` entry in permissions.py for why
        # presets ride it instead of getting their own sub-resource.
        #
        # Granted in the SAME deploy that still leaves those routes gating on
        # ``pipelines:*``. Re-resolution is asynchronous and access tokens carry
        # pre-resolution claims, so the capability must already be on every
        # principal in every tenant BEFORE enforcement moves onto it; flipping
        # both at once turns one unreconciled tenant into a tenant-wide 403 on
        # the whole nodes and preset surface, admins included.
        #
        # Read-only by design: a Viewer browses the palette and the shared preset
        # library — including ``system``/``platform``-origin presets, which the
        # search gateway's scope predicate always admits — and can apply a preset
        # while reading a pipeline, but authors nothing. Every preset mutation
        # rides ``nodes:update``, which the Editor set adds and this one omits.
        "nodes:read": True,
        # Theme presentation data (``GET /config/theme-runtime``): the app shell
        # resolves the caller's theme on EVERY page load, so every role holds
        # this read. It is a dedicated subresource rather than plain
        # ``config:read`` so theme administration (``config:*``) stays with the
        # Admin wildcard set — this grant conveys presentation data only
        # (effective policy + published themes), never config authority.
        "config.themes:read": True,
        # Agent Fabric: every user can chat and open THEIR OWN runs'
        # content. ``agents:read`` sees the registries/policy/cost; ``agents:invoke``
        # starts and drives chat, sessions, runs and the user's own decisions.
        # Viewer deliberately omits ``agents:read_run_content``, so a
        # Viewer cannot read another user's recorded prompts/results.
        "agents:read": True,
        "agents:invoke": True,
        # Entry permission of a first-party Space (``spaces.<id>:open``). A Viewer opens
        # Library only; Console and Agents are not granted.
        "spaces.library:open": True,
    }


def _editor_permissions() -> dict[str, bool]:
    return {
        "assets:create": True,
        "assets:read": True,
        "assets:update": True,
        "assets:delete": True,
        "assets:download": True,
        # Restoring archived (Glacier / Deep Archive / Intelligent-Tiering archive)
        # bytes so they can be downloaded (asset-downloads plan). Its own capability,
        # not implied by ``assets:download``, because a restore costs money and is
        # shared state — the asset shows "Restoring" to everyone. The Editor already
        # downloads originals, so it can also bring one back; the Viewer set holds
        # neither and sees both actions greyed out.
        "assets:restore": True,
        # Register without starting pipelines (``POST /assets`` ``suppressTriggers``):
        # catalogue-only sample data, back-fills, restores. The Editor already held it
        # through ``pipelines:update``, which the route checked before this capability
        # existed, so moving it here changes who may do it for no one.
        "assets:suppress_triggers": True,
        # Publishing a metadata version (segment lanes, crop plans): repointing
        # ``production`` with promote or rollback. The Editor's metadata grants
        # already carry ``promote`` and ``rollback`` (below), and an
        # Editor's save with ``destination: auto`` already publishes, so without
        # these the edge refused only the explicit promote of a version the Editor
        # could publish by saving. A review hold still restricts both paths.
        "assets.metadata:promote": True,
        "assets.metadata:rollback": True,
        # Asset discussion: Editors participate and MODERATE (delete any
        # comment), the delete-any exception from asset-comments.
        "assets.comments:read": True,
        "assets.comments:write": True,
        "assets.comments:moderate": True,
        # Own-inbox notifications — same rationale as the Viewer set (QA-005).
        "notifications:list": True,
        "notifications:update": True,
        "collections:create": True,
        "collections:read": True,
        "collections:list": True,
        "collections:update": True,
        "collections.grants:list": True,
        "collections.grants:add": True,
        "collections.grants:remove": True,
        # Adding and removing items (assets and clips); see the Viewer set.
        "collections.items:list": True,
        "collections.items:add": True,
        "collections.items:remove": True,
        "pipelines:read": True,
        "pipelines:list": True,
        "pipelines:execute": True,
        # Execution status/timing — same rationale as the Viewer set; an
        # Editor additionally debugs runs, so they also hold read_logs below.
        "pipelines.executions:list": True,
        # Raw execution log CONTENT. An Editor debugs the pipelines they build,
        # so log access is part of the job; the Viewer set deliberately omits it
        # because log lines can disclose payload detail that the status/timing
        # read (``pipelines:read``) never exposes. Action matching is exact, so
        # holding ``pipelines:read`` does not imply this.
        "pipelines:read_logs": True,
        # Cost attribution for the runs an Editor owns — the feedback loop that
        # makes an expensive pipeline fixable by the person who built it. Spend
        # is commercially sensitive in a way run status is not, so this is its own
        # capability and the Viewer set omits it.
        "pipelines.costs:read": True,
        # Coarse capability for the edit routes (PATCH /pipelines/*, enable/
        # disable, alert-ack). The Editor's pipeline_grant includes the ``edit``
        # action, so the coarse gate must open the update routes or the edge
        # 403s before the fine-grained edit grant is evaluated (same class as
        # the Viewer/pipelines:read fix — coarse caps must cover the granted
        # fine actions: view→read/list, edit→update, test/trigger→execute).
        "pipelines:update": True,
        # Node catalog reads + the full tenant node-preset library (same
        # two-deploy rationale as the Viewer's ``nodes:read`` above).
        #
        # ``nodes:update`` is the single write tier for presets: create,
        # save-as-from-instance, copy, patch, publish a version, deprecate,
        # delete and restore all gate on it. That is deliberate and is decision
        # 3a(ii) — the edge cannot see a preset's origin or owner, so the DELETE
        # routes stay on the update tier and the origin/ownership rules are
        # enforced in-handler beside the existing platform carve-out. Gating them
        # on a delete tier instead would have made preset deletion Admin-only,
        # leaving an Editor able to create presets they could never remove.
        #
        # It also opens the node-catalog writes (``POST /nodes``,
        # ``PATCH /nodes/*``, ``POST /nodes/*/versions``) at the edge; those are
        # separately admin-governed in-handler via ``ctx.is_admin``, so the coarse
        # grant does not by itself let an Editor mutate the catalog. Catalog
        # DELETE stays on ``nodes:delete``, which no set below Admin holds.
        "nodes:read": True,
        "nodes:update": True,
        "teams:read": True,
        "teams:list": True,
        "teams.members:list": True,
        "entities:create": True,
        "entities:read": True,
        "entities:list": True,
        "entities.activity:read": True,
        # Trash: see and restore what was deleted. Permanent deletion
        # (``entities:purge``) stays with Admin.
        "entities:restore": True,
        "entities:update": True,
        "entities:link": True,
        # Identity lifecycle. The Editor curates
        # identities, so they must be able to classify a machine-minted
        # ``unknown_recurring_identity`` as a real person, confirm a name, and
        # merge duplicates — none of which ``entities:update`` opens, because the
        # identity fields are systemDefined and the transition routes are their
        # only writers. Without this the Editor can create an identity and then
        # never promote, verify or merge it.
        "entities:transition": True,
        # Identity decisions in the review workspace — naming a candidate
        # cluster, merging two identities, keep-distinct. Separate from
        # ``reviews:decide`` so a reviewer can work ordinary approval queues
        # without gaining the authority to put a person's name onto content.
        "reviews.identity:decide": True,
        # Identity EVIDENCE, READ ONLY. The Editor
        # already holds ``entities:transition`` and ``reviews.identity:decide`` —
        # it promotes, verifies and MERGES identities, and decides identity
        # reviews. "Are these two the same person?" is not answerable without
        # seeing what already identifies each of them: which celebrity id, which
        # voice vector address, attached by whom under which authorization.
        # Withholding the read left the role able to merge two identities while
        # blind to the evidence that says whether it should, which is the worse
        # failure of the two.
        "entities.evidence:read": True,
        # Keep-distinct decisions, READ ONLY. The same
        # reasoning as evidence: an Editor merges identities and decides identity
        # reviews, and must see that a reviewer already said two are different.
        # ``create``/``remove`` stay with the Review Service and Admin, so an
        # Editor cannot reverse a keep-separate decision.
        "entities.match-exclusions:read": True,
        # Deliberately NOT granted here: ``entities.faces:attach`` and
        # ``entities.evidence:attach`` (nor their ``:remove`` twins). Both are
        # governed WRITES that bind
        # identifying evidence to a person. The face case is a biometric write
        # governed by deployment configuration (``faces.enrollment_enabled``)
        # rather than by role; the generic case records a durable claim about who
        # somebody is, and its authorization block (a ``reviewId`` or a
        # ``policyRef`` + run id) only means something if the writers are the
        # review path and the pipeline rather than anyone who may edit an entity.
        # Naming an identity works end to end without either — the identity is
        # created and named, it simply carries no stored binding. Both stay with
        # the Admin wildcard set and ``pipeline-node``.
        #
        # Also absent, and permanently: ``assets.segments:redact``. Rewriting a
        # committed lane version is an erasure obligation carried out by a worker
        # with its own role, never an editing action available to a person.
        # Entity views: the Editor is the "power user" role the
        # AC describes — it AUTHORS views and does not SHIP them.
        #
        # ``publish`` is withheld deliberately and is the whole point of the split:
        # it is the one action that changes what every consumer of a type sees, and
        # the route table's own comment says it — "an editor who can save drafts
        # cannot ship them". ``archive`` and ``rollback`` gate on the same
        # capability, so withholding it withholds the entire lifecycle.
        #
        # ``delete`` IS granted, unlike ``entities:delete``, because the only route
        # it opens is ``DELETE /entity-views/{type}/draft`` — which the handler
        # documents as removing the DRAFT row only, leaving published versions and
        # the ACTIVE pointer untouched. Withholding it would leave an author able to
        # create and edit a draft but needing an admin to discard it. The bare
        # ``DELETE /entity-views/{id}`` route deliberately does not exist (it stays
        # unmapped → fail-closed), so there is no published-view delete to reach.
        #
        # ``list`` and ``read`` are required even though the handler's read check is
        # an any-of over the four management actions: the EDGE gates
        # ``GET /entity-views`` on ``entity-views:list`` specifically, so an
        # author holding only create+update would be 403'd at the authorizer before
        # the handler's any-of ever ran — able to write a view they cannot open.
        # Same "coarse caps must cover every verb" trap as the prompts block below.
        "entity-views:create": True,
        "entity-views:read": True,
        "entity-views:list": True,
        "entity-views:update": True,
        "entity-views:delete": True,
        # Prompts (v2 lifecycle): the Editor owns the full authoring surface, so
        # the coarse capabilities must cover every verb route_permissions.py maps
        # for it — not just create/read/list. ``update`` opens PATCH /prompts/*,
        # the draft full-replace (PUT .../draft), and the draft edit loop
        # (draft/validate + draft/compile); ``publish`` opens the version /
        # alias / deprecate lifecycle; ``execute`` opens the published compile
        # route; ``delete`` opens the soft delete and its mirror, restore.
        # Omitting any of them 403s that step at the edge before the
        # handler's own require_permission() is ever reached, which strands the
        # Editor able to create a prompt but never to draft, publish or use it.
        "prompts:create": True,
        "prompts:read": True,
        "prompts:list": True,
        "prompts:update": True,
        "prompts:publish": True,
        "prompts:execute": True,
        "prompts:delete": True,
        # Webhooks: an Editor builds pipelines, and adding a webhook-trigger node mints
        # that node's endpoint; configuring its auth, testing a sample and replaying a
        # delivery are part of the same authoring loop. The tenant-wide ceiling
        # (``webhooks.settings:*``) stays with the Admin wildcard set only.
        "webhooks:create": True,
        "webhooks:read": True,
        "webhooks:list": True,
        "webhooks:update": True,
        "webhooks:delete": True,
        # Reviews: Editor gets the acting verbs on top of the Viewer's
        # read/list — create/update reviews and assign/decide (submit decisions,
        # reassign, skip). ``reviews:admin`` (type/queue CRUD, admin listings)
        # stays with the Admin wildcard set only.
        "reviews:create": True,
        "reviews:read": True,
        "reviews:list": True,
        "reviews:update": True,
        "reviews:assign": True,
        "reviews:decide": True,
        "templates:read": True,
        "templates:list": True,
        "chat:create": True,
        "chat:read": True,
        # Model catalog, usage and async job reads (``GET /models/jobs/*``,
        # ``/models/selectable``, ``/models/usage*``). The Editor already holds
        # ``assets:create``, which opens ``POST /models/jobs/*/save`` — keeping a
        # generated result as an asset — but could not READ the job it was saving
        # (observed on a test deployment: save 202, get 403), and could not see which models
        # its pipelines reference. Read only: invoking a model (``models:invoke``)
        # and provider/alias/policy writes stay with the Admin wildcard set.
        "models:read": True,
        "search:read": True,
        "dashboards:read": True,
        "dashboards:create": True,
        "dashboards:update": True,
        "dashboards:delete": True,
        # Schema authoring: editors create and change fields and blocks, and move a
        # block major through publish → deprecate → archive. `schemas:delete` (a block
        # never published, a field no published version uses) stays with the Admin
        # wildcard set, so it is not granted by default.
        "schemas:read": True,
        "schemas:list": True,
        "schemas:create": True,
        "schemas:update": True,
        "schemas:publish": True,
        "schemas:deprecate": True,
        "schemas:archive": True,
        # Uploading needs a destination. The upload dialog lists them with
        # ``GET /uploads/targets`` (``uploads:list``) and recalls recent folders with
        # ``GET /uploads/locations`` (``uploads:read``). Holding only ``uploads:create``
        # left an Editor with an Upload button and "No upload destinations
        # available" — verified on a deployed environment.
        "uploads:create": True,
        "uploads:list": True,
        "uploads:read": True,
        "integrations:list": True,
        "integrations:read": True,
        "integrations:create": True,
        "integrations:update": True,
        "integrations:delete": True,
        "integrations:test": True,
        "integrations:rotate": True,
        "integrations.audit:read": True,
        # Theme presentation data (``GET /config/theme-runtime``): the app shell
        # resolves the caller's theme on EVERY page load, so every role holds
        # this read. It is a dedicated subresource rather than plain
        # ``config:read`` so theme administration (``config:*``) stays with the
        # Admin wildcard set — this grant conveys presentation data only
        # (effective policy + published themes), never config authority.
        "config.themes:read": True,
        # Agent Fabric: the Editor chats like the Viewer, and also
        # authors skills, registers/edits/retires its own and team MCP servers,
        # and approves agent-run pauses. ``agents:read_run_content`` lets an Editor read
        # ANOTHER user's recorded run content, the same tier as ``pipelines:read_logs``;
        # the Viewer set omits it. Admin holds all of these through the ``*:*`` wildcard.
        "agents:read": True,
        "agents:invoke": True,
        "agents:read_run_content": True,
        "skills:create": True,
        "skills:edit": True,
        "skills:delete": True,
        "agents.servers:create": True,
        "agents.servers:edit": True,
        "agents.servers:delete": True,
        "agents.actions:approve": True,
        # Entry permissions of the first-party Spaces an Editor opens. One grant per Space:
        # the wildcard ``spaces.*:open`` would also open customer Spaces.
        "spaces.agents:open": True,
        "spaces.console:open": True,
        "spaces.library:open": True,
    }


def _viewer_pipeline_grants() -> list[dict[str, Any]]:
    """Viewer: view every pipeline in the tenant.

    The default sets are what provide INITIAL pipeline visibility — a grant is
    the only path to access (deny-by-default absolute), so no code path ever
    special-cases "no sets configured". The ``"*"`` pipeline-id wildcard is
    tenant-scoped by construction (grants only ever compose with same-tenant
    pipelines).
    """
    return [{"actions": ["view"], "pipeline_ids": ["*"], "tags": []}]


def _editor_pipeline_grants() -> list[dict[str, Any]]:
    """Editor: day-to-day operate rights on every pipeline in the tenant."""
    return [
        {
            "actions": ["view", "edit", "test", "trigger"],
            "pipeline_ids": ["*"],
            "tags": [],
        }
    ]


def _admin_pipeline_grants() -> list[dict[str, Any]]:
    """Admin: every pipeline action on every pipeline in the tenant."""
    return [{"actions": ["*"], "pipeline_ids": ["*"], "tags": []}]


# ---------------------------------------------------------------------------
# Metadata grants (Schema Service) — deny-by-default per the shared
# ``shared_utilities.metadata_grants`` matcher. Grants are strictly tenant-bound
# (the matcher denies cross-tenant regardless of namespaces), so ``["*"]`` here
# means "every namespace in THIS set's own tenant" — never other tenants' data.
# The ``platform-operators`` platform plane (``default`` only) governs the
# system catalog, not other tenants' metadata.
# ---------------------------------------------------------------------------


def _viewer_metadata_grants() -> list[dict[str, Any]]:
    """Viewer: no metadata write/promote/rollback authority."""
    return []


def _editor_metadata_grants() -> list[dict[str, Any]]:
    """Editor: write + promote + rollback on every namespace in the tenant.

    The built-in Editor role gets the full metadata action set on ``["*"]`` by
    default — scopes omitted so it covers every active scope (the
    matcher hard-denies the dormant ``collection`` scope until activation).
    """
    return [{"actions": ["write", "promote", "rollback"], "namespaces": ["*"]}]


def _admin_metadata_grants() -> list[dict[str, Any]]:
    """Admin: every metadata action on every namespace in its own tenant.

    All three actions on ``["*"]`` all scopes — but only within its own tenant
    (the shared matcher's strict tenant binding). Identical shape
    across default and non-default tenants; tenant scoping is enforced by the
    matcher, not by the grant contents.
    """
    return [{"actions": ["write", "promote", "rollback"], "namespaces": ["*"]}]


def build_system_permission_sets(*, is_default: bool) -> dict[str, dict[str, Any]]:
    """Build the system permission-set definitions for a tenant.

    Every tenant gets Viewer, Editor and Tenant administrators. Only the
    ``default`` tenant also gets Platform operators. Each set carries its default
    ``pipeline_grants`` so pipeline visibility is grant-based from the
    first token.
    """
    sets: dict[str, dict[str, Any]] = {
        SYSTEM_VIEWER_ID: {
            "name": "Viewer",
            "description": "Read-only access to core resources",
            "permissions": _viewer_permissions(),
            "pipeline_grants": _viewer_pipeline_grants(),
            "metadata_grants": _viewer_metadata_grants(),
        },
        SYSTEM_EDITOR_ID: {
            "name": "Editor",
            "description": "Create, read, update, and delete access to content resources",
            "permissions": _editor_permissions(),
            "pipeline_grants": _editor_pipeline_grants(),
            "metadata_grants": _editor_metadata_grants(),
        },
        TENANT_ADMINISTRATORS_ID: {
            "name": "Admin",
            "description": "Full administrative access to everything in this organization",
            "permissions": admin_permissions(),
            "pipeline_grants": _admin_pipeline_grants(),
            "metadata_grants": _admin_metadata_grants(),
        },
    }
    if is_default:
        sets[PLATFORM_OPERATORS_ID] = {
            "name": "Platform operator",
            "description": "Operates the platform: tenants, platform users and platform settings",
            "permissions": platform_operator_permissions(),
            "pipeline_grants": [],
            "metadata_grants": [],
        }
    return sets


# The ``default``-tenant definitions, exposed as a module constant so existing
# importers (the deploy-seed handler re-export + the anti-drift guardrail) keep a
# byte-identical view of what the ``default`` tenant is seeded with. Runtime
# provisioning MUST call ``build_system_permission_sets(is_default=False)`` — it
# must NOT read this constant (it carries the platform-operators set).
SYSTEM_PERMISSION_SETS: dict[str, dict[str, Any]] = build_system_permission_sets(is_default=True)


#: Membership role → the system permission set it grants (tenant-independent).
#: A member's role is their baseline access; teams and direct grants add to it.
#: Role ``none`` maps to nothing, so it has no entry here.
ROLE_PERMISSION_SETS: dict[str, str] = {
    "viewer": SYSTEM_VIEWER_ID,
    "editor": SYSTEM_EDITOR_ID,
    "admin": TENANT_ADMINISTRATORS_ID,
}

#: Principal type for role assignments, alongside ``USER`` and ``TEAM``.
PRINCIPAL_ROLE = "ROLE"


def definitions_hash() -> str:
    """Return a stable SHA-256 hex digest of the system permission-set definitions.

    Used as a CustomResource property so CloudFormation detects definition changes
    and re-invokes the seed Lambda on redeploy (fixing the silent-no-update gap).
    The hash covers both the ``is_default=True`` permission sets (the deploy-time
    shape) and the role-assignment mapping. Deterministic: keys are sorted in the
    JSON serialization.
    """
    payload = json.dumps(
        {
            "permission_sets": SYSTEM_PERMISSION_SETS,
            "role_assignments": ROLE_PERMISSION_SETS,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Structural-key helpers (mirror PermissionsRepository so bytes are identical).
# ---------------------------------------------------------------------------


def ps_pk(tenant_id: str, ps_id: str) -> str:
    """Partition key for a permission-set metadata item."""
    return f"TENANT#{tenant_id}#PS#{ps_id}"


def _conditional_check_failed(table: Any) -> type[Exception]:
    return table.meta.client.exceptions.ConditionalCheckFailedException


def seed_system_sets(table: Any, tenant_id: str, *, is_default: bool, force: bool = False) -> None:
    """Seed the three system permission sets for a tenant (idempotent).

    Item shape matches ``PermissionsRepository._ps_to_item``: snake_case business
    attributes, UPPERCASE structural keys, ``permissions`` as a ``{scope: bool}``
    dict, ``status=active``, ``version=1``, ``created_by="system"``.

    Args:
        force: When True, unconditionally overwrite existing items (deploy-time
            upsert). When False (default), skip items that already exist
            (runtime provisioning — safe for new tenants where rows don't exist).
    """
    now = datetime.now(UTC).isoformat()
    definitions = build_system_permission_sets(is_default=is_default)

    for ps_id, definition in definitions.items():
        item = {
            "PK": ps_pk(tenant_id, ps_id),
            "SK": "METADATA",
            "GSI1PK": f"TENANT#{tenant_id}#PERMISSION_SETS",
            "GSI1SK": f"PS#{ps_id}",
            "type": "PERMISSION_SET",
            "permission_set_id": ps_id,
            "tenant_id": tenant_id,
            "name": definition["name"],
            "description": definition["description"],
            "permissions": definition["permissions"],
            "pipeline_grants": definition.get("pipeline_grants", []),
            "metadata_grants": definition.get("metadata_grants", []),
            "status": "active",
            "version": 1,
            "created_by": "system",
            "updated_by": "system",
            "created_at": now,
            "updated_at": now,
        }
        if force:
            table.put_item(Item=item)
        else:
            try:
                table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
            except _conditional_check_failed(table):
                pass


def role_pk(tenant_id: str, role: str) -> str:
    """Partition key for a role principal's assignment / resolved-permission items."""
    return f"TENANT#{tenant_id}#{PRINCIPAL_ROLE}#{role}"


def _put(table: Any, item: dict[str, Any], *, force: bool) -> None:
    if force:
        table.put_item(Item=item)
        return
    try:
        table.put_item(
            Item=item, ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)"
        )
    except _conditional_check_failed(table):
        pass


def seed_role_assignments(table: Any, tenant_id: str, *, force: bool = False) -> None:
    """Assign each role its system permission set (idempotent).

    Same shape as ``PermissionsRepository.assign_principal_permission_set`` for
    ``principal_type="ROLE"``, including the GSI2 reverse-lookup keys, so the
    resolution worker fans a set change out to the role like any principal.
    """
    for role, ps_id in ROLE_PERMISSION_SETS.items():
        _put(
            table,
            {
                "PK": role_pk(tenant_id, role),
                "SK": f"PS_ASSIGNMENT#{ps_id}",
                "GSI2PK": f"TENANT#{tenant_id}#PS#{ps_id}",
                "GSI2SK": f"{PRINCIPAL_ROLE}#{role}",
                "type": f"{PRINCIPAL_ROLE}_PS_ASSIGNMENT",
                "tenant_id": tenant_id,
                "principal_type": PRINCIPAL_ROLE,
                "principal_id": role,
                "permission_set_id": ps_id,
                "assigned_by": "system",
                "assigned_at": datetime.now(UTC).isoformat(),
            },
            force=force,
        )


def seed_role_resolved_permissions(
    table: Any, tenant_id: str, *, is_default: bool, force: bool = False
) -> None:
    """Pre-write each role's RESOLVED_PERMISSIONS (durable, no TTL, idempotent).

    Pre-token reads these on the first token, before the resolution worker has
    run. Later set changes reach them through the worker.
    """
    now = datetime.now(UTC).isoformat()
    definitions = build_system_permission_sets(is_default=is_default)
    for role, ps_id in ROLE_PERMISSION_SETS.items():
        permissions = sorted(k for k, v in definitions[ps_id]["permissions"].items() if v)
        _put(
            table,
            {
                "PK": role_pk(tenant_id, role),
                "SK": "RESOLVED_PERMISSIONS",
                "type": "RESOLVED_PERMISSIONS",
                "tenant_id": tenant_id,
                "principal_type": PRINCIPAL_ROLE,
                "principal_id": role,
                "permissions": permissions,
                "source_permission_sets": [ps_id],
                "resolved_at": now,
            },
            force=force,
        )


def user_pk(tenant_id: str, user_sub: str) -> str:
    """Partition key for a user principal's assignment / resolved-permission items."""
    return f"TENANT#{tenant_id}#USER#{user_sub}"


def seed_user_resolved_permissions(
    table: Any,
    tenant_id: str,
    user_sub: str,
    permissions: list[str],
    source_ps_ids: list[str],
) -> None:
    """Pre-write a USER's RESOLVED_PERMISSIONS item PERMANENTLY (no TTL, idempotent).

    Mirrors how the deploy seed pre-writes the team RESOLVED_PERMISSIONS so the
    pre-token Lambda reads the grant on the principal's FIRST token without
    waiting for the async resolution worker. Written WITHOUT a
    ``ttl`` — a freshly provisioned first tenant admin must never be left without
    authority when a 1 h cache would otherwise expire. The durable
    ``USER_PS_ASSIGNMENT`` record (written separately via the permissions repo)
    means any later permission-set change still fans out to this user through the
    resolution worker.

    Item shape matches ``PermissionsRepository.put_principal_resolved_permissions``
    for ``principal_type="USER"`` minus the ``ttl`` attribute.
    """
    now = datetime.now(UTC).isoformat()
    item = {
        "PK": user_pk(tenant_id, user_sub),
        "SK": "RESOLVED_PERMISSIONS",
        "type": "RESOLVED_PERMISSIONS",
        "tenant_id": tenant_id,
        "principal_type": "USER",
        "principal_id": user_sub,
        "permissions": permissions,
        "source_permission_sets": source_ps_ids,
        "resolved_at": now,
    }
    try:
        table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
        )
    except _conditional_check_failed(table):
        pass


def grant_platform_operator(table: Any, user_sub: str) -> None:
    """Grant ``platform-operators`` directly to a user in ``default`` (idempotent).

    Writes the ``USER`` assignment (shape of
    ``PermissionsRepository.assign_principal_permission_set``) and, when the user
    has no resolved row yet, a durable one carrying ``platform.*:*`` so the very
    first token has it. A user who already has a resolved row gets the new set
    through the resolution worker on their next permission event.
    """
    tenant_id = "default"
    _put(
        table,
        {
            "PK": user_pk(tenant_id, user_sub),
            "SK": f"PS_ASSIGNMENT#{PLATFORM_OPERATORS_ID}",
            "GSI2PK": f"TENANT#{tenant_id}#PS#{PLATFORM_OPERATORS_ID}",
            "GSI2SK": f"USER#{user_sub}",
            "type": "USER_PS_ASSIGNMENT",
            "tenant_id": tenant_id,
            "principal_type": "USER",
            "principal_id": user_sub,
            "permission_set_id": PLATFORM_OPERATORS_ID,
            "assigned_by": "system",
            "assigned_at": datetime.now(UTC).isoformat(),
        },
        force=False,
    )
    seed_user_resolved_permissions(
        table,
        tenant_id,
        user_sub,
        sorted(k for k, v in platform_operator_permissions().items() if v),
        [PLATFORM_OPERATORS_ID],
    )


def seed_tenant_system_sets(
    table: Any, tenant_id: str, *, is_default: bool, force: bool = False
) -> None:
    """Seed the system sets, the role assignments and the role resolved permissions.

    Convenience entry point used by both the deploy-time custom resource
    (``is_default=True, force=True`` for ``default``) and the runtime provisioning
    worker (``is_default=False`` for every new tenant, ``force=False`` to preserve
    create-only idempotency).
    """
    seed_system_sets(table, tenant_id, is_default=is_default, force=force)
    seed_role_assignments(table, tenant_id, force=force)
    seed_role_resolved_permissions(table, tenant_id, is_default=is_default, force=force)
