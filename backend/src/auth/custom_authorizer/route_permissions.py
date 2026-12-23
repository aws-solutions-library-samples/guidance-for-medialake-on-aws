"""Route-to-permission mapping for the Custom Authorizer.

Maps every (HTTP method, path pattern) to the required permission string
or ``None`` (no permission check needed).  The Custom Authorizer consults
this table after JWT authentication to decide whether the caller is
authorised for the requested route.

Path patterns use ``*`` as a single-segment wildcard (matches one path
segment such as an ID).
"""

from __future__ import annotations

from typing import Literal, NamedTuple


class RouteAuthSpec(NamedTuple):
    """A route's DECLARED Cedar authorization resource.

    Declared-route authorization:
    instead of inferring the AVP resource from the first path segment, a route
    entry here states which Cedar entity the decision is about, which pattern
    wildcard carries its instance id, and (optionally) the true Cedar actionId.

    A ``NamedTuple`` (not a dataclass) deliberately: several guardrail suites
    exec this module via ``spec.loader.exec_module`` WITHOUT registering it in
    ``sys.modules``, and dataclass processing on Python 3.13+ resolves
    ``cls.__module__`` through ``sys.modules`` — a dataclass here breaks their
    collection. NamedTuple has no such dependency.

    Attributes:
        resource_entity: Cedar schema entity type name WITHOUT the namespace
            (e.g. ``"Connector"`` → ``MediaLake::Connector``). Must be declared
            in the STRICT schema (locked by the declared-route guardrail).
        resource_param: zero-based index of the ``*`` wildcard in the route
            pattern that is this entity's instance id, or ``None`` to bind the
            instance ``*`` (a capability-level decision about no one instance: the
            entity's attribute fetch is skipped and its ``tenant_id`` is the
            principal's).
        cedar_action: AVP actionId override (e.g. ``"upload"``). ``None`` keeps
            the legacy HTTP-verb mapping. Must be a schema-declared action whose
            ``appliesTo`` includes ``resource_entity`` (guardrail-locked).
    """

    resource_entity: str
    resource_param: int | None = 0
    cedar_action: str | None = None


# ---------------------------------------------------------------------------
# Route → Permission table
# ---------------------------------------------------------------------------

ROUTE_PERMISSIONS: dict[tuple[str, str], str | None] = {
    # Assets
    # No `GET assets`: assets are listed through `POST search`.
    ("POST", "assets"): "assets:create",
    ("GET", "assets/*"): "assets:read",
    ("PUT", "assets/*"): "assets:update",
    # Lifecycle commands (`backend/src/assets/api/routes/manage_lifecycle.py`). Trash and
    # restore are the same authority, so restore rides `assets:delete`; archive is an
    # edit. Holds are their own capability, held by tenant administrators.
    ("POST", "assets/*/archive"): "assets:update",
    ("POST", "assets/*/unarchive"): "assets:update",
    ("POST", "assets/*/trash"): "assets:delete",
    ("GET", "assets/*/holds"): "assets:read",
    # The entities read plane's asset snapshot for an asset-sourced relationship.
    ("GET", "assets/*/link-snapshot"): "assets:read",
    ("POST", "assets/*/holds"): "assets:hold",
    ("POST", "assets/*/holds/*/release"): "assets:hold",
    # Imaging (spec A-2): presentation edits gate on the dedicated
    # assets:edit scope (assets:* wildcard holders pass automatically).
    ("PUT", "assets/*/thumbnail-crop"): "assets:edit",
    # A writer's provenance stamp for bytes it is about to land in intake (the
    # Models service's save). Service-only: no role grants it; the models-api
    # identity's ceiling does (infra/stacks/api_stack.py).
    ("PUT", "assets/provenance-declarations"): "assets:declare_provenance",
    # Asset identifiers and producer-owned relationship sets. Reading identifiers, or finding assets
    # by them, is a read of assets; replacing an asset's identifiers or a producer's set of
    # its edges is a write to the asset, the same capability as the single-edge POST. A set
    # REMOVES the edges its producer no longer lists without `assets:delete`: it
    # retires only edges that producer derived, never a hand-made one, which is
    # why a pipeline (which must not hold `assets:delete`) may own one.
    ("GET", "assets/*/identifiers"): "assets:read",
    ("PUT", "assets/*/identifiers"): "assets:update",
    ("POST", "assets/identifiers/lookup"): "assets:read",
    ("PUT", "assets/*/relationship-sets"): "assets:update",
    ("DELETE", "assets/*/thumbnail-crop"): "assets:edit",
    # Ad-hoc discussion comments (asset-comments spec R9). Dedicated
    # assets.comments scopes so "can discuss" is grantable without asset
    # write; assets:* wildcard holders pass automatically. Literal comment
    # sub-paths rank above the assets/* id wildcard by specificity, so a
    # comment route resolves here rather than to assets:read/update/delete.
    # Delete-by-non-author additionally requires assets.comments:moderate,
    # enforced in-route (the base DELETE gates on :write here).
    ("GET", "assets/*/comments"): "assets.comments:read",
    ("POST", "assets/*/comments"): "assets.comments:write",
    ("PUT", "assets/*/comments/*"): "assets.comments:write",
    ("DELETE", "assets/*/comments/*"): "assets.comments:write",
    # Universal mentionable-directory picker. Gated on the
    # "can discuss" capability (assets.comments:write), NOT users:list, so a
    # commenter who is not a user admin can still see people to mention —
    # mirrors collections/shareable-principals.
    #
    # The path lives under /assets because the assets Lambda serves it and each
    # API Lambda is exposed as exactly one resource pair; a top-level /directory
    # would never reach the function. Ranked above
    # the assets/* id wildcard by specificity — the literal middle segment
    # "comments" also keeps it disjoint from ("GET","assets/*/comments").
    ("GET", "assets/comments/mentionable"): "assets.comments:write",
    # Collections
    #
    # Resource split (authoritative): ``…/items`` is ITEM membership (assets, asset segments and
    # entities, ``collections.items:*``); ``…/grants`` is PEOPLE access (``collections.grants:*``):
    # a user, team or the tenant plus a level, kept in the core row's ``grants`` map and decided
    # from Auth's projection (``collection_authz.py``). Literal sub-paths are ranked above the
    # ``collections/*`` id wildcard by specificity. ``tests/collections/
    # test_route_permissions_parity.py`` holds these entries equal to the router decorators.
    ("GET", "collections"): "collections:list",
    ("POST", "collections"): "collections:create",
    ("GET", "collections/favorites"): "collections:list",
    ("GET", "collections/*"): "collections:read",
    # Redesigned CRUD: PATCH updates, POST .../move re-parents. The collection-level decision
    # (edit on the collection, contributor on the destination) is the service's.
    ("PATCH", "collections/*"): "collections:update",
    ("POST", "collections/*/move"): "collections:update",
    ("DELETE", "collections/*"): "collections:delete",
    # Cover (``api/routes/cover.py``). collections:update: choosing a cover changes how the
    # collection presents, like the fields PATCH changes; DELETE resets the slot to automatic.
    # The service then decides ``edit`` on the collection before any byte is stored. A pipeline
    # sets a cover on the same route under its service identity.
    ("PUT", "collections/*/cover/*"): "collections:update",
    ("DELETE", "collections/*/cover/*"): "collections:update",
    ("GET", "collections/*/cover/credits"): "collections:read",
    ("GET", "collections/*/cover/*/image"): "collections:read",
    ("GET", "collections/*/cover/*/image-url"): "collections:read",
    ("POST", "collections/*/recover"): "collections:delete",
    # People access (sharing).
    # The share dialog's picker. Deliberately gated on the SHARING capability
    # rather than ``users:list``/``teams:list``: those are administrative, and
    # requiring them would mean a collection owner who is not a user admin could
    # share but could not see anyone to share with. The privileged directory read
    # happens inside the service on its own identity instead.
    ("GET", "collections/shareable-principals"): "collections.grants:add",
    # Redesigned sharing (``backend/src/collections/api/routes/grants.py``). The share, transfer
    # and edit decisions are the service's, made with the one access rule. Transfer and the move
    # preview ride ``collections:update``, like the move they belong to.
    ("GET", "collections/*/grants"): "collections.grants:list",
    ("PUT", "collections/*/grants/*/*"): "collections.grants:add",
    ("DELETE", "collections/*/grants/*/*"): "collections.grants:remove",
    ("PUT", "collections/*/inheritance"): "collections.grants:add",
    ("PUT", "collections/*/owner"): "collections:update",
    ("GET", "collections/*/move-preview"): "collections:update",
    # Item membership (``backend/src/collections/api/routes/manage_items.py``). Bulk writes are
    # POSTs with a body (add, remove). ``items/excluded`` and ``items/remove`` are literal
    # segments and outrank ``items/*``. The access level on the collection is checked by the
    # service on top of these capabilities.
    ("GET", "collections/*/items"): "collections.items:list",
    ("GET", "collections/*/items/excluded"): "collections.items:list",
    ("POST", "collections/*/items"): "collections.items:add",
    ("POST", "collections/*/items/remove"): "collections.items:remove",
    # Reordering and replacing a segment's range are writes to the same resource.
    ("PATCH", "collections/*/items/*"): "collections.items:add",
    # Restoring an excluded rule item re-admits it, so it is a membership write.
    ("POST", "collections/*/items/*/restore"): "collections.items:add",
    # Reverse lookup (``api/routes/by_item.py``). A literal path, so it outranks
    # ``collections/*``. The service filters the result to collections the caller can read.
    ("GET", "collections/by-item"): "collections:list",
    # Orphaned collections (``api/routes/admin.py``): tenant admin only. ``orphaned`` is a literal
    # (``COLLECTION_PATH_LITERALS``) and ``reassign`` names a collection the admin may not own.
    ("GET", "collections/orphaned"): "collections:admin",
    ("POST", "collections/*/reassign"): "collections:admin",
    # Hierarchy + favorites + ownership.
    ("GET", "collections/*/children"): "collections:read",
    ("GET", "collections/*/ancestors"): "collections:read",
    # Moves a collection to a newer major of its type's schema block (``routes/crud.py``).
    ("PUT", "collections/*/favorite"): "collections:read",
    ("DELETE", "collections/*/favorite"): "collections:read",
    # Membership rules. The literal sub-path ``preview`` is ranked above the ``rules/*`` id
    # wildcard by specificity. Preview is a READ (it never mutates membership).
    ("GET", "collections/*/rules"): "collections.rules:list",
    ("POST", "collections/*/rules"): "collections.rules:write",
    ("POST", "collections/*/rules/preview"): "collections.rules:list",
    ("PATCH", "collections/*/rules/*"): "collections.rules:write",
    ("DELETE", "collections/*/rules/*"): "collections.rules:write",
    # "Sync now" (and the retry of a failed rule): a new backfill of the stored saved match.
    ("POST", "collections/*/rules/*/backfill"): "collections.rules:write",
    # Run a type action (``api/routes/actions.py``). The edge asks for read access to the
    # collection; the service checks the action's own ``requires`` and, for item actions,
    # ``collections.items:list`` before it calls Pipelines as the caller.
    ("POST", "collections/*/actions/*/run"): "collections:read",
    # Collection types — tenant-level configuration of type metadata/schema.
    ("GET", "collection-types"): "collection-types:list",
    ("POST", "collection-types"): "collection-types:create",
    ("GET", "collection-types/*"): "collection-types:read",
    # The compiled schema of the type's block, for the metadata form
    # (``routes/collection_types.py``).
    ("GET", "collection-types/*/schema"): "collection-types:read",
    ("PATCH", "collection-types/*"): "collection-types:update",
    ("DELETE", "collection-types/*"): "collection-types:delete",
    # Teams + sub-resources
    ("GET", "teams"): "teams:list",
    ("POST", "teams"): "teams:create",
    ("GET", "teams/*"): "teams:read",
    # The update handler is PATCH (@app.patch("/teams/<team_id>")). A per-team
    # admin dual-path is enforced in-handler on top of this scope.
    ("PATCH", "teams/*"): "teams:update",
    ("DELETE", "teams/*"): "teams:delete",
    ("GET", "teams/*/members"): "teams.members:list",
    ("POST", "teams/*/members"): "teams.members:add",
    ("DELETE", "teams/*/members/*"): "teams.members:remove",
    # Per-team administration grants. Tenant-admin managed
    # (require_tenant_admin in-handler; a per-team admin cannot mint more).
    ("GET", "teams/*/admins"): "teams:read",
    ("POST", "teams/*/admins"): "teams:update",
    ("DELETE", "teams/*/admins/*"): "teams:update",
    ("POST", "teams/*/invitations"): "teams.invitations:create",
    ("GET", "teams/*/quotas"): "teams.quotas:read",
    ("PUT", "teams/*/quotas"): "teams.quotas:update",
    # Teams agents read routes. Service-only routes served by
    # /teams/{proxy+} and authorized here by the custom authorizer's IAM
    # strategy: the caller's seeded ceiling must hold the capability
    # (agents-api: teams:list, teams:read, teams.members:list; collections-service
    # and pipelines-api: teams:read, for admin-check), and the teams Lambda then
    # requires the service identity the authorizer emits (agents_service_guard):
    # agents-api on all three, collections-service and pipelines-api on admin-check
    # alone. The guard also refuses these three on the other teams:read routes.
    ("GET", "teams/*/admin-check"): "teams:read",
    ("POST", "teams/keep-existing"): "teams:list",
    ("GET", "teams/*/member-ids"): "teams.members:list",
    # Pipelines + sub-resources
    ("GET", "pipelines"): "pipelines:list",
    ("POST", "pipelines"): "pipelines:create",
    ("GET", "pipelines/*"): "pipelines:read",
    ("PUT", "pipelines/*"): "pipelines:update",
    ("DELETE", "pipelines/*"): "pipelines:delete",
    ("POST", "pipelines/*/execute"): "pipelines:execute",
    # Agent-launch golden path. ``runnable`` is a discovery query (which
    # workflows can run on these assets) — a read. ``agent-run`` launches a
    # workflow on an asset via the interface agent; the authoritative launch
    # gate is the in-handler ``can_launch_via_agent`` (agent-trigger allowlist
    # or tenant ``pipelines:execute`` fallback, evaluated on the real user),
    # so the route permission is the pipeline-editor read capability the
    # agents-runtime service identity carries. Literal ``runnable`` and the
    # ``agent-run`` suffix both out-rank the ``pipelines/*`` id wildcard.
    ("POST", "pipelines/runnable"): "pipelines:read",
    ("POST", "pipelines/*/agent-run"): "pipelines:read",
    # Display-name timeline (provenance contract): a read of the pipeline's history.
    ("GET", "pipelines/*/name-history"): "pipelines:read",
    ("GET", "pipelines/*/executions"): "pipelines.executions:list",
    # Node-run verification: scope owners (Assets/Entities)
    # resolve a metadata write's TRUE execution mode server-side. A public
    # ``pipelines:read`` route like every other pipelines read; the calling
    # service identities (``asset-service``, ``entity-service``) carry that
    # capability in their seeded ceilings. Replaced a permissionless
    # ``pipelines/internal/…`` row — there is no internal API surface.
    ("GET", "pipelines/node-runs/*/verification"): "pipelines:read",
    # Prompt-reference lookup: which LIVE pipelines bind a prompt. A public
    # ``pipelines:read`` route like every other pipelines read; the prompt detail
    # page calls it as the user. (The Prompt Service no longer calls it: archive
    # reads its own binding rows.)
    ("GET", "pipelines/prompt-references/*"): "pipelines:read",
    # Prompts + sub-resources (prompts v3). Mapped to the ``prompts:*``
    # capability vocabulary the handlers themselves check
    # (``require_permission(ctx, "prompts:...")``): read/create/update/delete +
    # execute (compile, record an applied execution) + publish (versions, labels).
    ("GET", "prompts"): "prompts:read",
    ("POST", "prompts"): "prompts:create",
    ("POST", "prompts/import"): "prompts:create",
    ("POST", "prompts/update-availability"): "prompts:read",
    ("GET", "prompts/*"): "prompts:read",
    ("PATCH", "prompts/*"): "prompts:update",
    # Archive replaces DELETE; restore mirrors it on the same scope.
    ("POST", "prompts/*/archive"): "prompts:delete",
    ("POST", "prompts/*/restore"): "prompts:delete",
    # Binding validation (and the synchronous binding write it carries) and
    # the binding removal a pipeline delete makes: reads of the prompt's contract,
    # so pipelines-api (on the saving user's behalf) and the canvas (as the user)
    # both pass on ``prompts:read``.
    ("POST", "prompts/*/bindings/validate"): "prompts:read",
    ("POST", "prompts/*/bindings/remove"): "prompts:read",
    ("GET", "prompts/followers"): "prompts:read",
    ("GET", "prompts/*/bindings"): "prompts:read",
    ("GET", "prompts/*/draft"): "prompts:read",
    ("GET", "prompts/*/export"): "prompts:read",
    # Display-name timeline (provenance contract).
    ("GET", "prompts/*/name-history"): "prompts:read",
    ("PUT", "prompts/*/draft"): "prompts:update",
    # Draft validate/compile are part of the edit loop — the handlers check
    # ``prompts:update`` (spec: draft endpoints are edit-scoped), so the
    # authorizer must match or a non-admin needs two scopes for one action.
    ("POST", "prompts/*/draft/compile"): "prompts:update",
    ("POST", "prompts/*/draft/validate"): "prompts:update",
    # Compile is ``prompts:execute``; a ``draft: true`` compile additionally checks
    # ``prompts:update`` in the handler and needs a person behind the call.
    ("POST", "prompts/*/compile"): "prompts:execute",
    ("GET", "prompts/*/usage"): "prompts:read",
    ("POST", "prompts/*/duplicate"): "prompts:create",
    ("GET", "prompts/*/versions"): "prompts:read",
    ("POST", "prompts/*/versions"): "prompts:publish",
    ("POST", "prompts/*/versions/preview"): "prompts:publish",
    ("GET", "prompts/*/versions/*"): "prompts:read",
    ("GET", "prompts/*/resolve"): "prompts:read",
    ("GET", "prompts/*/labels"): "prompts:read",
    ("PUT", "prompts/*/labels/*"): "prompts:publish",
    ("DELETE", "prompts/*/labels/*"): "prompts:publish",
    ("GET", "prompts/*/executions"): "prompts:read",
    # One execution, including the compiled prompt it sent. Same capability as the
    # list it drills into — the record carries no more sensitivity than the list
    # row: the prompt text is post-redaction and its media URLs are unsigned.
    ("GET", "prompts/*/executions/*"): "prompts:read",
    # An **Apply** recorded by the Agents service or the interface agent's runtime
    # on the chat user's behalf; the handler refuses user tokens.
    ("POST", "prompts/*/executions"): "prompts:execute",
    # Templates + packages/resources sub-resources. Previously UNMAPPED → 403.
    # Mapped to the ``templates:*`` vocabulary the handlers check
    # (list/read/create/update/delete/import/admin). Static sub-collections
    # (categories, packages, resources) are reads; publish/availability are
    # admin-governed. Literal sub-paths are registered before the id wildcards;
    # the authorizer's exact-match + specificity ranking handles precedence.
    ("GET", "templates"): "templates:list",
    ("POST", "templates"): "templates:create",
    # Export of runtime-authored per-tenant targeting for the migration runbook.
    # ``templates:admin`` because the export names which tenants an entry is
    # withheld from, which is exactly the fact ordinary readers must not see.
    ("GET", "templates/availability"): "templates:admin",
    # Bulk version-currency read. A read over the caller's own
    # lineage plus catalog visibility, so it rides ``templates:read`` — the same
    # capability the catalog listing itself requires, because the answer can
    # disclose no more than browse already would.
    ("POST", "templates/update-availability"): "templates:read",
    # Deploy-time hydration entry point. IAM service principals only
    # — the handler additionally rejects any JWT caller — and ``templates:admin``
    # because hydration instantiates and supersedes tenant resources: exactly the
    # authority the recovery routes demand for acting on a system job.
    ("POST", "templates/hydrate"): "templates:admin",
    ("GET", "templates/catalog"): "templates:list",
    ("GET", "templates/categories"): "templates:read",
    ("GET", "templates/packages"): "templates:read",
    ("POST", "templates/packages/publish"): "templates:admin",
    ("GET", "templates/packages/*"): "templates:read",
    ("PUT", "templates/packages/*/availability"): "templates:admin",
    ("GET", "templates/packages/*/dependencies"): "templates:read",
    ("GET", "templates/packages/*/releases/*"): "templates:read",
    ("POST", "templates/packages/*/releases/*/preview"): "templates:import",
    ("POST", "templates/packages/*/releases/*/import"): "templates:import",
    ("GET", "templates/imports"): "templates:read",
    ("GET", "templates/imports/*"): "templates:read",
    # Recovery actions ride templates:import; a system-actor job additionally requires
    # templates:admin, which the handler enforces.
    ("POST", "templates/imports/*/cancel"): "templates:import",
    ("POST", "templates/imports/*/retry"): "templates:import",
    # Reactivation finishes the import the caller already made — it creates nothing and
    # widens nothing, it only re-attempts activation of resources this job already
    # created. Same capability as the rest of recovery, same admin gate on a
    # system-actor job in the handler.
    ("POST", "templates/imports/*/reactivate"): "templates:import",
    # Resuming a parked job is the same act as submitting it — the answers finish the
    # import the caller already started, so it rides the same capability.
    ("POST", "templates/imports/*/bindings"): "templates:import",
    # Rollback deletes resources, but only the ones *this job* created — so it is the
    # cleanup half of the import the caller already made, not a general delete capability.
    # A system-actor job additionally requires ``templates:admin``, enforced in the
    # handler, or an Editor could remove the tenant's default pipelines.
    ("POST", "templates/imports/*/rollback"): "templates:import",
    # Installations. Reads ride ``templates:read``. Upgrade and
    # uninstall ride ``templates:import``: an upgrade is the install the caller already
    # made, moved forward a version, and an uninstall is its inverse — it removes only
    # resources no other installation uses and the tenant has not modified. An
    # installation made by the deploy installer additionally requires
    # ``templates:admin``, enforced in the handler.
    #
    # The upgrade preview is a POST despite persisting nothing: it reads every affected
    # resource from its destination, and the body carries the target version. It rides
    # the import capability because a reader who cannot import has no business being
    # shown a per-field diff of the tenant's live resources.
    ("GET", "templates/installations"): "templates:read",
    ("GET", "templates/installations/*/*"): "templates:read",
    ("POST", "templates/installations/*/*/upgrade/preview"): "templates:import",
    ("POST", "templates/installations/*/*/upgrade"): "templates:import",
    ("DELETE", "templates/installations/*/*"): "templates:import",
    ("GET", "templates/installed-resources/*/*"): "templates:read",
    # Resolving a parked update's conflicts is the same act as submitting it — the
    # decisions finish the update the caller already started.
    ("POST", "templates/imports/*/conflicts"): "templates:import",
    # Provenance, readable from both ends. Reads, so `templates:read` — an
    # auditor needs no import capability to answer "where did this come from".
    ("GET", "templates/imports/*/mappings"): "templates:read",
    ("GET", "templates/lineage/*/*"): "templates:read",
    ("GET", "templates/resources"): "templates:read",
    ("POST", "templates/resources/publish"): "templates:admin",
    ("GET", "templates/resources/*"): "templates:read",
    ("GET", "templates/resources/*/releases/*"): "templates:read",
    # The authored body of a published release, inline. A read of catalog content
    # the tenant can already see the metadata for, so it rides the same
    # ``templates:read`` as the release metadata — the route re-applies the
    # release read's visibility gate, so the capability is not what protects it.
    ("GET", "templates/resources/*/releases/*/body"): "templates:read",
    ("POST", "templates/resources/*/releases/*/preview"): "templates:import",
    ("POST", "templates/resources/*/releases/*/import"): "templates:import",
    ("PUT", "templates/resources/*/availability"): "templates:admin",
    ("PUT", "templates/*"): "templates:update",
    ("DELETE", "templates/*"): "templates:delete",
    ("GET", "templates/*/versions"): "templates:read",
    ("POST", "templates/*/versions"): "templates:update",
    ("GET", "templates/*/versions/*"): "templates:read",
    ("POST", "templates/*/versions/*/import"): "templates:import",
    ("POST", "templates/*/versions/*/preview"): "templates:import",
    # Reviews (Review Service). One API Lambda owns the ``reviews`` root
    # resource. Edge gating is the COARSE capability that opens each route; the
    # object-level participation rule (NFR-S3 — assignee / creator / mentioned
    # user / reviews:admin) is enforced in-handler on top. Literal sub-paths
    # (queue, queue/next, queues, types) are registered before the ``reviews/*``
    # id wildcard; the authorizer's exact-match + specificity ranking prefers the
    # literal segment over ``*``.
    ("POST", "reviews"): "reviews:create",
    ("GET", "reviews"): "reviews:list",
    # Queue + config collections — literal segments, ranked above ``reviews/*``.
    # The people/teams picker and name labels for review surfaces. reviews:read, NOT
    # users:list: the privileged directory read happens inside the Reviews service on
    # its own identity (reviews-service ceiling, api_stack.py), as for
    # collections/shareable-principals. Literal path; outranks reviews/* by specificity.
    ("GET", "reviews/directory"): "reviews:read",
    # Queues hold every review. Visibility (member or admin)
    # and the claim rules are refined in-handler; the edge opens the capability.
    ("POST", "reviews/queues"): "reviews:admin",
    ("GET", "reviews/queues"): "reviews:read",
    ("GET", "reviews/queues/*"): "reviews:read",
    ("PUT", "reviews/queues/*"): "reviews:admin",
    ("DELETE", "reviews/queues/*"): "reviews:admin",
    ("GET", "reviews/queues/*/reviews"): "reviews:read",
    ("GET", "reviews/queues/*/members"): "reviews:read",
    ("PUT", "reviews/queues/*/members"): "reviews:admin",
    ("POST", "reviews/queues/*/next"): "reviews:decide",
    # Saved filters: private ones belong to their owner (any reader); shared ones need
    # reviews:admin, refined in-handler.
    ("GET", "reviews/filters"): "reviews:read",
    ("POST", "reviews/filters"): "reviews:read",
    ("PUT", "reviews/filters/*"): "reviews:read",
    ("DELETE", "reviews/filters/*"): "reviews:read",
    ("GET", "reviews/filters/*/reviews"): "reviews:read",
    ("POST", "reviews/types"): "reviews:admin",
    ("GET", "reviews/types"): "reviews:read",
    ("PUT", "reviews/types/*"): "reviews:admin",
    ("DELETE", "reviews/types/*"): "reviews:admin",
    # Single-review CRUD (id wildcard).
    ("GET", "reviews/*"): "reviews:read",
    ("PUT", "reviews/*"): "reviews:update",
    # Cancel: PRD permits "creator OR reviews:delete". The edge admits any reader
    # (a creator always holds reviews:read) and the handler refines to
    # creator-or-reviews:delete — same object-ownership pattern as the comment
    # author-edit routes below.
    ("DELETE", "reviews/*"): "reviews:read",
    # Lifecycle actions.
    #
    # Identity reviews (naming / merging a person) share
    # this route and are refined IN-HANDLER: a decision on a review whose
    # ``purpose`` is an identity purpose additionally requires
    # ``reviews.identity:decide``. It cannot be an edge mapping because the edge
    # sees only (method, path) and the purpose lives on the review row. The same
    # pattern as the DELETE refinement above.
    # Erasure redaction. Called ONLY by the identity erasure
    # worker, which is a service principal: the route additionally refuses a non-service
    # caller, so a mis-mapped edge entry is not the only thing between a user token and
    # a bulk redaction of every review on an asset. Registered as a literal path above
    # ``reviews/*/decision`` is irrelevant — the trailing segment differs — but it MUST
    # rank above nothing else, since no other 3-segment POST ends in ``redact``.
    #
    # ``assets.segments:redact`` is the sibling capability on the Asset Service; this one
    # is scoped to the reviews noun because the thing being redacted is review evidence,
    # and a principal permitted to clear a lane has no business clearing a review.
    ("POST", "reviews/identity/redact"): "reviews.identity:redact",
    ("POST", "reviews/*/decision"): "reviews:decide",
    ("POST", "reviews/*/reassign"): "reviews:assign",
    ("POST", "reviews/*/move"): "reviews:assign",
    ("POST", "reviews/*/claim"): "reviews:decide",
    ("POST", "reviews/*/release"): "reviews:decide",
    ("POST", "reviews/*/skip"): "reviews:decide",
    ("POST", "reviews/*/resubmit"): "reviews:create",
    # Checklist state persistence — same capability class as annotation
    # authoring (assignee with reviews:decide, refined in-handler).
    ("PUT", "reviews/*/checklist"): "reviews:decide",
    # Annotations — authoring requires an assignee with reviews:decide (refined
    # in-handler); listing requires participant + reviews:read.
    ("POST", "reviews/*/annotations"): "reviews:decide",
    ("GET", "reviews/*/annotations"): "reviews:read",
    ("PUT", "reviews/*/annotations/*"): "reviews:decide",
    ("DELETE", "reviews/*/annotations/*"): "reviews:decide",
    # Comments — participant + reviews:read (lets mentioned users and the
    # requester reply); authorship on edit/delete is refined in-handler.
    ("POST", "reviews/*/annotations/*/comments"): "reviews:read",
    ("GET", "reviews/*/annotations/*/comments"): "reviews:read",
    ("PUT", "reviews/*/annotations/*/comments/*"): "reviews:read",
    ("DELETE", "reviews/*/annotations/*/comments/*"): "reviews:read",
    # Nodes (pipeline building blocks — the workflow-canvas palette) and the
    # node-preset library that hangs off them. Both gate on the tenant-plane
    # ``nodes`` capability family (decision 8B).
    #
    # They previously reused ``pipelines:*`` on the reasoning that "nodes are
    # pipeline infrastructure, so no new registry noun is needed". That reasoning
    # does not survive presets: the preset library is authored and curated by
    # people who are not necessarily pipeline editors, and every preset delete
    # would have had to ride ``pipelines:delete`` — which no system permission set
    # below Admin grants, so an Editor could have created presets they could never
    # remove. ``nodes`` is the tenant-plane pair of the pre-existing
    # ``platform.nodes``, so the family also lines up with the platform carve-out
    # instead of cutting across it.
    #
    # MIGRATION ORDER IS LOAD-BEARING. This flip is deploy 2 of two.
    # Deploy 1 grants ``nodes:read`` / ``nodes:update`` to the system permission
    # sets while these routes still gate on ``pipelines:*``; only after
    # a rollout check reports every tenant
    # reconciled — and after one access-token lifetime, because tokens carry
    # claims minted before reconciliation — may this table move. Landing both in
    # one deploy makes a single unreconciled tenant a tenant-wide 403 across the
    # entire nodes + preset surface, admins included.
    #
    # Reads are ``nodes:read``. Catalog writes are ``nodes:update`` at the edge
    # and additionally gated in-handler on ``platform.nodes:manage``, so
    # the coarse grant does not by itself authorise a catalog mutation. Catalog DELETE is the
    # one route on ``nodes:delete``, which nothing below the Admin wildcard holds.
    ("GET", "nodes"): "nodes:read",
    ("POST", "nodes"): "nodes:update",
    ("GET", "nodes/field-options"): "nodes:read",
    ("POST", "nodes/check-updates"): "nodes:read",
    ("POST", "nodes/update-availability"): "nodes:read",
    ("GET", "nodes/*"): "nodes:read",
    ("PATCH", "nodes/*"): "nodes:update",
    ("DELETE", "nodes/*"): "nodes:delete",
    ("POST", "nodes/*/validate"): "nodes:read",
    ("GET", "nodes/*/versions"): "nodes:read",
    ("POST", "nodes/*/versions"): "nodes:update",
    ("GET", "nodes/*/versions/*"): "nodes:read",
    # Node presets. Origin rules are enforced in-handler (tenant
    # CRUD self-scopes to the caller's tenant partition; platform
    # publish/deprecate additionally requires ``platform.nodes:manage`` —
    # AR-P2-7); the edge gates on the ``nodes`` capability. There is deliberately
    # no ``nodes.presets`` sub-resource: a preset is not separately grantable from
    # the catalog it belongs to (see the ``nodes`` entry in permissions.py).
    ("GET", "nodes/presets"): "nodes:read",  # cross-node library (static)
    # Distinct-value axes for the library's filter controls. Its own entry because
    # the table matches on path ARITY: this is 3 segments and would otherwise fall to
    # `nodes/*/presets` (also 3), which is a different route entirely.
    ("GET", "nodes/presets/facets"): "nodes:read",
    ("GET", "nodes/*/presets"): "nodes:read",
    ("POST", "nodes/*/presets"): "nodes:update",
    ("POST", "nodes/*/presets/from-instance"): "nodes:update",
    ("GET", "nodes/*/presets/*"): "nodes:read",
    ("PATCH", "nodes/*/presets/*"): "nodes:update",
    ("DELETE", "nodes/*/presets/*"): "nodes:update",
    ("GET", "nodes/*/presets/*/versions"): "nodes:read",
    ("POST", "nodes/*/presets/*/versions"): "nodes:update",
    ("GET", "nodes/*/presets/*/versions/*"): "nodes:read",
    ("POST", "nodes/*/presets/*/copy"): "nodes:update",
    # Restore a soft-deleted tenant preset. Same tier as delete, which is
    # deliberately the UPDATE tier and not ``nodes:delete`` (decision 3a(ii)): the
    # edge cannot see the record's origin or owner, and gating on the delete tier
    # would make preset deletion Admin-only. Origin and ownership are enforced
    # in-handler, beside the platform carve-out check.
    ("POST", "nodes/*/presets/*/restore"): "nodes:update",
    ("GET", "nodes/*/versions/*/presets"): "nodes:read",
    # Blocks — saved subgraphs, a sibling of presets and gated the same way: a
    # block is not separately grantable from the catalog its members belong to.
    # `GET nodes/blocks` (2 segments) already matched `nodes/*`; the 3-segment
    # read-by-id and delete were UNMAPPED → 403, which is how this entry was found.
    # Tenant/system origin is enforced in-handler (system blocks refuse API writes).
    ("GET", "nodes/blocks"): "nodes:read",
    ("POST", "nodes/blocks"): "nodes:update",
    ("GET", "nodes/blocks/*"): "nodes:read",
    ("DELETE", "nodes/blocks/*"): "nodes:update",
    ("PATCH", "nodes/blocks/*"): "nodes:update",
    # Search indexes (tenant-scoped search-index config; Settings surface).
    # Previously UNMAPPED → 403. Handlers self-scope to ``ctx.tenant_id``; gate
    # the edge on the ``search`` capability (read for GETs, update for writes).
    ("GET", "indexes/search-indexes"): "search:read",
    ("POST", "indexes/search-indexes"): "search:update",
    ("GET", "indexes/search-indexes/*"): "search:read",
    ("PUT", "indexes/search-indexes/*"): "search:update",
    ("DELETE", "indexes/search-indexes/*"): "search:update",
    ("POST", "indexes/search-indexes/*/activate"): "search:update",
    ("POST", "indexes/search-indexes/*/deactivate"): "search:update",
    # Per-path readiness of one block namespace in the tenant's content index, read from the
    # reconcile row. The block settings screen reads it beside ``schemas:read``.
    ("GET", "indexes/content-indexes/*/paths"): "search:read",
    # ── Vector index plane ──────────────────────────────────────────────────
    #
    # Gated on `platform.indexes:*`, not `search:*`. Mapped explicitly because an
    # unmapped route fails closed — which is how the first live embedding run
    # ended, with the store step reporting "Access denied [FORBIDDEN]" from a
    # route that had simply never been listed.
    #
    # The action carries the config/data split inside the one namespace: `manage`
    # declares an index, mints a revision and repoints a route; `write` lands
    # vectors and nothing else. A pipeline execution role therefore holds `write`
    # and cannot repoint a route out from under another writer.
    #
    # `resolve` needs its own entry even though ("GET", "indexes/vector-routes/*")
    # exists: the wildcard is matched against a concrete route id, and relying on
    # it to also cover a literal path segment would silently make a future
    # `/{routeId}` route inherit resolve's gate.
    ("GET", "indexes/vector-indexes"): "platform.indexes:read",
    ("POST", "indexes/vector-indexes"): "platform.indexes:manage",
    ("GET", "indexes/vector-indexes/*"): "platform.indexes:read",
    ("PATCH", "indexes/vector-indexes/*"): "platform.indexes:manage",
    ("POST", "indexes/vector-indexes/*/revisions"): "platform.indexes:manage",
    ("DELETE", "indexes/vector-indexes/*"): "platform.indexes:manage",
    ("GET", "indexes/vector-routes"): "platform.indexes:read",
    ("POST", "indexes/vector-routes"): "platform.indexes:manage",
    ("GET", "indexes/vector-routes/resolve"): "platform.indexes:read",
    ("GET", "indexes/vector-routes/*"): "platform.indexes:read",
    ("PUT", "indexes/vector-routes/*/targets"): "platform.indexes:manage",
    ("DELETE", "indexes/vector-routes/*"): "platform.indexes:manage",
    # Data plane — embedding VECTORS, not configuration.
    ("POST", "indexes/vector-routes/*/vectors"): "platform.indexes:write",
    ("DELETE", "indexes/vector-routes/*/vectors"): "platform.indexes:write",
    # A k-NN query is a READ that has to be a POST, because its body carries the
    # query vector — 512 floats do not fit a query string. Mapped to
    # `platform.indexes:read` so a search-only principal never needs write standing
    # to search. An UNMAPPED route here fails closed with a hard 403 that looks
    # exactly like a missing capability, which is the trap this table exists to
    # avoid.
    ("POST", "indexes/vector-routes/*/query"): "platform.indexes:read",
    # Media session (tenant-scoped CloudFront cookie / signed-URL minting). Self-
    # service like /me: the handler scopes strictly to ``ctx.tenant_id`` (a caller
    # can never mint another tenant's bytes), so no coarse capability applies —
    # permission-less at the edge (added to the reviewed allowlist). Previously
    # UNMAPPED → 403, which broke media playback for every authenticated user.
    ("POST", "media/access-session"): None,
    # Sign-out: expires the caller's own media cookies; carries no grant.
    ("DELETE", "media/access-session"): None,
    ("POST", "media/sign-url"): None,
    # Native TAMS playback of a live-source asset (live-source-tams-playback): the
    # Omakase player reads the asset's flows and segments as TAMS. A read of the
    # asset's media, so ``assets:read``; the media handler re-reads the asset with
    # the viewer's token per request and bounds flows and time by it.
    ("GET", "media/tams/*/sources/*"): "assets:read",
    ("GET", "media/tams/*/flows"): "assets:read",
    ("GET", "media/tams/*/flows/*"): "assets:read",
    ("GET", "media/tams/*/flows/*/segments"): "assets:read",
    # One bounded window of the asset as a flat segment list, read by the assets
    # service's ``get_playback`` route for the MCP Apps viewer. The same read of the
    # asset's media as the four routes above, with the same per-request asset check.
    ("GET", "media/tams/*/window"): "assets:read",
    # Preview a TAMS store Source before a connector exists: whoever may create a connector may read
    # the store it would watch, so
    # ``connectors:create``; the media handler checks it again per request and resolves
    # the integration in the caller's tenant only.
    ("GET", "media/tams/preview/*/sources"): "connectors:create",
    ("GET", "media/tams/preview/*/*/window"): "connectors:create",
    ("GET", "media/tams/preview/*/*/sources/*"): "connectors:create",
    ("GET", "media/tams/preview/*/*/flows"): "connectors:create",
    ("GET", "media/tams/preview/*/*/flows/*"): "connectors:create",
    ("GET", "media/tams/preview/*/*/flows/*/segments"): "connectors:create",
    # Auth sub-resources
    ("GET", "auth/idps"): "auth.idps:list",
    ("POST", "auth/idps"): "auth.idps:create",
    ("DELETE", "auth/idps/*"): "auth.idps:delete",
    # API keys — dot-namespaced capabilities (consistent with teams.members:add
    # etc.). The management API issues and the authorizer requires the SAME
    # strings, so a key's allowedActions must use this dot form to be granted.
    ("POST", "auth/api-keys"): "auth.apikeys:create",
    ("GET", "auth/api-keys"): "auth.apikeys:list",
    ("GET", "auth/api-keys/*"): "auth.apikeys:read",
    ("DELETE", "auth/api-keys/*"): "auth.apikeys:delete",
    ("POST", "auth/api-keys/*/rotate"): "auth.apikeys:update",
    # Connectors + sub-resources
    ("GET", "connectors"): "connectors:list",
    ("GET", "connectors/catalog"): "connectors:list",
    ("POST", "connectors"): "connectors:create",
    ("GET", "connectors/*"): "connectors:read",
    ("PUT", "connectors/*"): "connectors:update",
    ("DELETE", "connectors/*"): "connectors:delete",
    ("POST", "connectors/*/sync"): "connectors:sync",
    # The customer-side setup of a connector (``setup`` types): the view, and the check
    # that activates an awaiting_setup connector. The handler reads the connector in the
    # caller's tenant, so another tenant's connector is a 404.
    ("GET", "connectors/*/setup"): "connectors:read",
    ("GET", "connectors/*/setup/template"): "connectors:read",
    ("POST", "connectors/*/setup/check"): "connectors:update",
    # Makes a NEW setup key and answers it once (design A.10). It writes the connector's key
    # secret through the worker, so it is an update, not a read.
    ("POST", "connectors/*/setup/secret"): "connectors:update",
    # One watched source of a connector whose own worker runs its sync (Box folder).
    ("POST", "connectors/*/sources/*/sync"): "connectors:sync",
    # A connector Worker reports its own sync's progress, failures and end.
    # Service-only: granted to the connector-worker identity alone, and the handler
    # refuses any caller that is not the connector's own Worker
    # (``callerConnectorId`` from the authorizer context).
    ("POST", "connectors/*/sync/*/report"): "connectors.sync:write",
    ("GET", "connectors/*/operations"): "connectors.operations:list",
    # Live-source connectors: the sources a connector watches. Listing rides the
    # list capability; watching / unwatching and browsing the store's available
    # sources ride update. ``sources/available`` (1 wildcard) out-ranks the
    # ``sources/*`` patterns (2 wildcards) in the matcher, and there is no GET
    # ``sources/*`` route, so ``available`` is never read as a source ref.
    ("GET", "connectors/*/sources"): "connectors:list",
    ("GET", "connectors/*/sources/available"): "connectors:update",
    ("PUT", "connectors/*/sources/*"): "connectors:update",
    ("DELETE", "connectors/*/sources/*"): "connectors:update",
    # Reading a source range returns presigned store URLs; only the media
    # service (playlists) holds this service capability.
    ("POST", "connectors/*/sources/*/read"): "connectors.sources:read-range",
    # The scope a complete renditions snapshot read:
    # reported by the TAMS pipelines' live-source nodes only; the handler checks the
    # source is watched by a connector of the caller's tenant.
    ("PUT", "connectors/*/sources/*/scope"): "connectors.source-scope:write",
    # "Process again from": an administrator's re-run of
    # a source's derived ranges, through the connector's worker.
    ("POST", "connectors/*/sources/*/republish"): "connectors:update",
    # Users — GLOBAL (cross-tenant) administration. Platform plane; a tenant
    # ``*:*`` never satisfies these (platform carve-out).
    # Registered before the tenant-scoped ``users/*`` wildcard by specificity
    # (the matcher prefers the literal ``global`` over ``*``).
    ("GET", "users/global"): "platform.users:list",
    # Users — TENANT-SCOPED administration. The service scopes
    # every list/read/write to the caller's tenant. Previously most of these were
    # UNMAPPED → fail-closed DENY at the edge (the whole admin surface 500/403'd);
    # mapping them to the tenant ``users:*`` capability restores the surface.
    ("GET", "users"): "users:list",
    ("POST", "users"): "users:create",
    # Static admin collections (before the ``users/*`` id wildcard by specificity).
    # Every active tenant, for the PLATFORM create-user picker. Platform plane:
    # a tenant admin (``*:*``) must not enumerate other tenants. The handler
    # checks the same scope.
    ("GET", "users/available-tenants"): "platform.users:create",
    ("POST", "users/batch/enable"): "users:update",
    ("POST", "users/batch/disable"): "users:update",
    ("POST", "users/batch/delete"): "users:delete",
    ("GET", "users/*"): "users:read",
    # The update route is PATCH (``@app.patch("/users/<user_id>")``).
    ("PATCH", "users/*"): "users:update",
    ("DELETE", "users/*"): "users:delete",
    ("POST", "users/*/enable"): "users:update",
    ("POST", "users/*/disable"): "users:update",
    ("POST", "users/*/reset-password"): "users:update",
    # Tenant-admin management of a user's team memberships.
    # NOTE: the per-user self-service routes (users/*/profile,
    # /settings, /favorites, /account/change-password) were REMOVED — `/me/*` is
    # the sole canonical self-service surface. Their route-table + allowlist
    # entries are gone with them, so they now correctly resolve to NOT_FOUND
    # (fail-closed) if any stale client calls them.
    # Tenants (PLATFORM PLANE — cross-tenant; dotted platform.* scopes).
    # Member writes require the platform scope today; the tenant-admin dual-path
    # (require_tenant_admin via custom:tenant_role) is added with.
    ("GET", "tenants"): "platform.tenants:read",
    ("POST", "tenants"): "platform.tenants:create",
    ("GET", "tenants/*"): "platform.tenants:read",
    ("GET", "tenants/*/summary"): "platform.tenants:read",
    # Tenant DISPLAY identity (name + default flag + branding) — deliberately NOT
    # ``platform.tenants:read``. A surface that renders a tenant (the ``/me`` switcher
    # chip and its rows) needs the name and logo for every tenant the signed-in user
    # belongs to, and must not hold authority over the platform tenant plane to get
    # them: ``platform.tenants:read`` also unlocks ``GET /tenants`` (enumerate every
    # tenant), ``GET /tenants/*`` (status, limits, feature flags) and the delegation
    # reads. This dotted sub-capability is granted to the ``users-service`` identity (which
    # serves the /me tenant routes) in ``_seed_service_registry`` (api_stack.py), so its
    # blast radius is the presentational fields ``get_tenant_display`` returns and nothing
    # more — the same narrowing as ``integrations.credentials:resolve`` and
    # ``assets.segments:redact``.
    #
    # ``tenants/displays`` (plural, no id) is the BATCH form of the same read, for the
    # switcher: one round trip for a user's whole membership list rather than one per
    # row. It is an EXACT key, and ``get_required_permission`` tries exact matches
    # before widening segments to ``*``, so it does not inherit ``platform.tenants:read``
    # from ``tenants/*``. Same capability because it is the same data — batching is a
    # transport concern, not an authority one.
    ("GET", "tenants/displays"): "tenants.display:read",
    ("GET", "tenants/*/display"): "tenants.display:read",
    # The signed-in member's own tenant's on/off settings (``apiKeysEnabled``), so a screen can
    # hide an entry point. Permission-less on purpose, like ``me/*``: the route takes no tenant
    # id, answers for the ACTIVE tenant in the request context the authorizer built, and returns
    # two fields about it. It is an EXACT key, and ``get_required_permission`` tries exact
    # matches before widening segments to ``*``, so it does not fall through to
    # ``tenants/*`` (``platform.tenants:read``). Listed in
    # ``backend/tests/guardrails/test_permissionless_routes_allowlist.py``.
    ("GET", "tenants/member-settings"): None,
    # The tenant's per-domain settings (``collections.tenant_wide_grants_enabled`` and
    # ``collections.max_per_tenant``), so a domain reads a setting through the Tenants API
    # instead of the tenant's config row. Not ``platform.tenants:read``, which would also hand
    # out status, limits and delegation. Granted to ``collections-service``
    # (``_seed_service_registry``, api_stack.py).
    ("GET", "tenants/*/settings"): "tenants.settings:read",
    ("PATCH", "tenants/*"): "platform.tenants:update",
    ("DELETE", "tenants/*"): "platform.tenants:delete",
    ("POST", "tenants/*/erasure/redrive"): "platform.tenants:delete",
    ("POST", "tenants/*/deactivate"): "platform.tenants:update",
    ("POST", "tenants/*/suspend"): "platform.tenants:update",
    ("POST", "tenants/*/reactivate"): "platform.tenants:update",
    ("PATCH", "tenants/*/limits"): "platform.tenants:update",
    ("PATCH", "tenants/*/settings"): "platform.tenants:update",
    ("PATCH", "tenants/*/branding"): "platform.tenants:update",
    # Tenant membership — DUAL-PATH. Mapped to the
    # TENANT-scoped ``members:*`` capability so BOTH a platform admin (holds
    # ``*:*`` alongside ``platform.*:*``) and a tenant admin (holds tenant
    # ``*:*``) pass the edge. The handler then calls
    # ``require_platform_or_tenant_admin`` which lets a platform actor manage
    # any tenant but fences a tenant admin to their OWN tenant (path {id} ==
    # ctx.tenant_id). A tenant ``*:*`` never satisfies ``platform.members:*``
    # (carve-out), so cross-tenant membership stays platform-only via that gate.
    ("GET", "tenants/*/members"): "members:read",
    ("POST", "tenants/*/members"): "members:write",
    ("PATCH", "tenants/*/members/*/role"): "members:write",
    ("POST", "tenants/*/members/*/suspend"): "members:write",
    ("POST", "tenants/*/members/*/reactivate"): "members:write",
    ("DELETE", "tenants/*/members/*"): "members:write",
    # Tenant invitations — DUAL-PATH. Same edge/handler split
    # as members: a tenant admin's *:* satisfies members:* at the edge, and the
    # handler's require_platform_or_tenant_admin fences them to their own tenant.
    ("GET", "tenants/*/invitations"): "members:read",
    ("POST", "tenants/*/invitations"): "members:write",
    ("POST", "tenants/*/invitations/*/resend"): "members:write",
    ("DELETE", "tenants/*/invitations/*"): "members:write",
    # Per-capability delegation posture. The delegation
    # control itself is hard platform-only (never delegatable), so both routes
    # require the platform tenant-update scope — a tenant *:* never satisfies it
    # (platform carve-out). Reading/enforcing postures gates the tenant-config
    # routes above (features/branding/limits) in the tenants service.
    ("GET", "tenants/*/delegation"): "platform.tenants:read",
    ("PUT", "tenants/*/delegation/*"): "platform.tenants:update",
    # Platform service console (PLATFORM PLANE — cross-tenant infra ops served by
    # the platform_ops Lambda). Previously UNMAPPED → get_required_permission
    # returned NOT_FOUND → fail-closed DENY (403) at the edge for EVERY caller,
    # so the whole Platform Config surface 403'd (the health page retry-looped)
    # even for a platform admin — the in-code ``require_platform_admin`` gate was
    # never reached. Mapped to the ``platform.console`` scopes the handler itself
    # checks (auth.py): read for the health/tool GETs, execute for the query/tool
    # POSTs. A tenant ``*:*`` never satisfies ``platform.*`` (carve-out),
    # so the platform plane stays platform-only; the platform admin's
    # ``platform.*:*`` satisfies both by hierarchy+action wildcard.
    # NOTE: there is deliberately no ``platform/health`` entry. That route was an
    # aggregate of two hardcoded service summaries (OpenSearch + Neptune) presented
    # as "platform health", which is a misleading name for a two-item list — it
    # reported nothing about the 22 domains that do the actual work. It has been
    # replaced by ``platform/observability/health``, where OpenSearch and Neptune are
    # two components reported alongside everything else rather than being the whole
    # model. The per-service summaries below are still reachable directly.
    ("GET", "platform/services/neptune/health"): "platform.console:read",
    ("GET", "platform/services/neptune/tools"): "platform.console:read",
    ("POST", "platform/services/neptune/tools/*"): "platform.console:execute",
    ("POST", "platform/services/neptune/query"): "platform.console:execute",
    ("GET", "platform/services/opensearch/health"): "platform.console:read",
    ("GET", "platform/services/opensearch/tools"): "platform.console:read",
    ("POST", "platform/services/opensearch/tools/*"): "platform.console:execute",
    ("POST", "platform/services/opensearch/query"): "platform.console:execute",
    # S3 Vectors — the other half of the vector plane (the vec-s3-* indexes).
    # Same scopes as its OpenSearch sibling: reads list/describe, and the execute
    # scope covers running a preset or a nearest-neighbour query. Both are reads
    # of vector data — this service exposes no mutating operation at all — but
    # they stay on :execute so the console's "run something" privilege remains one
    # grant across all three backing services rather than three different rules.
    ("GET", "platform/services/s3vectors/health"): "platform.console:read",
    ("GET", "platform/services/s3vectors/tools"): "platform.console:read",
    # The index list and per-index geometry the console page navigates. Reads, so
    # :read — an operator who may look at the vector plane does not need the
    # execute grant merely to see which indexes exist.
    ("GET", "platform/services/s3vectors/indexes"): "platform.console:read",
    ("GET", "platform/services/s3vectors/indexes/*"): "platform.console:read",
    ("POST", "platform/services/s3vectors/tools/*"): "platform.console:execute",
    ("POST", "platform/services/s3vectors/query"): "platform.console:execute",
    # Platform observability — the failed-message inbox (PLATFORM PLANE, served by
    # the same platform_ops Lambda). Gated on ``platform.observability`` rather than
    # ``platform.console``: the console runs arbitrary OpenSearch/Neptune commands,
    # while these routes read and act on stored customer payloads, and nobody should
    # need shell access to be given a DLQ inbox.
    #
    # Reads are ``:read``. Note that the detail endpoint returns the original message
    # body, so it is a data-exposure surface on a par with the Neptune console — it
    # is a read, but not a cheap one to grant.
    ("GET", "platform/observability/dlq/groups"): "platform.observability:read",
    ("GET", "platform/observability/dlq/events"): "platform.observability:read",
    ("GET", "platform/observability/dlq/events/*"): "platform.observability:read",
    # Replay pushes a stored payload back into a live queue; discard destroys the
    # only remaining record that the work existed. Separately grantable on purpose —
    # they are different privileges and an operator may hold one without the other.
    ("POST", "platform/observability/dlq/events/*/replay"): "platform.observability:replay",
    (
        "POST",
        "platform/observability/dlq/events/*/replay-modified",
    ): "platform.observability:replay",
    ("POST", "platform/observability/dlq/events/*/discard"): "platform.observability:discard",
    # Group actions are two routes, not one ``/action`` endpoint taking a verb in the
    # body. A single endpoint could only be mapped to one scope, so it would either
    # let a ``:replay`` holder discard or block a ``:discard`` holder from bulk
    # discarding — defeating the point of having the two scopes separate. The edge
    # cannot read a request body, so the verb has to be in the path.
    ("POST", "platform/observability/dlq/groups/*/replay"): "platform.observability:replay",
    ("POST", "platform/observability/dlq/groups/*/discard"): "platform.observability:discard",
    # Platform observability — the health read path. All reads, all
    # ``:read``. Every one of these composes from CloudWatch on request and writes
    # nothing, unlike the connectors health GET they replace, which persisted a
    # computed band as a side effect of being queried.
    ("GET", "platform/observability/timeline"): "platform.observability:read",
    # Deploy and alarm markers — the timeline's annotations, split onto their own
    # request so the bands do not wait on CloudFormation's throttled history APIs.
    # Same scope as the timeline it annotates: it reads stack-event and alarm history
    # for this deployment and writes nothing.
    ("GET", "platform/observability/markers"): "platform.observability:read",
    ("GET", "platform/observability/health"): "platform.observability:read",
    ("GET", "platform/observability/health/*"): "platform.observability:read",
    # The per-service drill-down: per-function and per-queue time series for one
    # domain. Same read scope as the rest of the health path — it composes the same
    # CloudWatch metrics, only fanned out to one domain's functions and queues.
    ("GET", "platform/observability/service/*"): "platform.observability:read",
    ("GET", "platform/observability/metrics"): "platform.observability:read",
    ("GET", "platform/observability/queues"): "platform.observability:read",
    # Cross-domain cost attribution (PLATFORM PLANE, same platform_ops Lambda).
    # Mapped to ``platform.observability:read`` because that is precisely what the
    # handlers gate on in code (``require_observability_access`` in
    # platform_ops/api/auth.py) — the edge and the code agree by construction
    # rather than by coincidence. Cost belongs to the observability plane and not
    # to ``platform.console``: these routes read settled spend, they do not run
    # arbitrary commands against a datastore.
    #
    # Reads only, and both are account-scoped rather than tenant-scoped reads of
    # money, so ``:read`` here is not a cheap grant — it discloses total spend and
    # its breakdown by domain. There is no write route to map: nothing in this
    # feature mutates cost data through the API (the aggregates are written by the
    # publisher/reconciler workers, off the request path).
    ("GET", "platform/cost"): "platform.observability:read",
    ("GET", "platform/cost/reconciliation"): "platform.observability:read",
    # Triggering a run SPENDS money (a Cost Explorer request per run), so it is
    # gated on the console scope rather than the observability read that guards
    # the two GETs; the handler additionally requires a platform admin.
    ("POST", "platform/cost/reconciliation"): "platform.console:execute",
    # A POST because it makes real calls into a domain's dependencies — it is the
    # one endpoint here with a cost per invocation, and it is never fired on page
    # load. Still only ``:read``: it reads a domain's own health and changes nothing.
    # Requiring ``:replay`` would mean an operator could not verify a deploy without
    # also being able to re-inject customer messages onto live queues.
    ("POST", "platform/observability/selftest/*"): "platform.observability:read",
    # ------------------------------------------------------------------
    # Per-domain deep dependency self-tests
    # ------------------------------------------------------------------
    # ``GET /{path}/health`` on every domain, each running real probes against
    # that domain's own dependencies from inside its own function. They replace
    # a hardcoded ``{"dynamodb": "ok"}`` in pipelines and a bare
    # ``{"status": "ok"}`` in reviews, neither of which touched anything.
    #
    # Gated on ``platform.observability:read``, NOT on each domain's own
    # ``:read``. Two reasons. Reading whether a deploy is broken is an operator
    # concern, not a per-domain one — an operator diagnosing an outage would
    # otherwise need twenty-two separate capabilities. And these are the routes
    # the self-test sweep calls over SigV4 as ``platform-observability``, whose
    # seeded service identity (api_stack ``_seed_service_registry``) holds
    # exactly this one capability.
    #
    # Deliberately NOT ``None``. A permission-less health route would let any
    # authenticated caller enumerate every domain's dependency topology, which
    # is the open-oracle problem that kept ``GET /health`` from being re-added.
    #
    # Four paths differ from their domain name (``schemas``, ``dashboards``,
    # audit's ``activity``, and connectors' per-connector route below); the
    # self-test resolves those from ``OBSERVABILITY_DOMAIN_API_PATHS``.
    ("GET", "agents/health"): "platform.observability:read",
    ("GET", "assets/health"): "platform.observability:read",
    ("GET", "activity/health"): "platform.observability:read",
    ("GET", "collections/health"): "platform.observability:read",
    ("GET", "config/health"): "platform.observability:read",
    ("GET", "connectors/health"): "platform.observability:read",
    ("GET", "dashboards/health"): "platform.observability:read",
    ("GET", "downloads/health"): "platform.observability:read",
    ("GET", "entities/health"): "platform.observability:read",
    ("GET", "entity-views/health"): "platform.observability:read",
    ("GET", "indexes/health"): "platform.observability:read",
    ("GET", "integrations/health"): "platform.observability:read",
    ("GET", "me/health"): "platform.observability:read",
    ("GET", "media/health"): "platform.observability:read",
    # ``models`` is Node.js and ships no Python domain layer, so it was missing here
    # for the same structural reason it was missing from OBSERVABILITY_DOMAINS:
    # everything that enumerated domains derived from the layer names. The symptom was
    # a 403 rather than a 404 — the request reached the authorizer, found no entry, and
    # fail-closed DENY'd, so the domain could never be scored by the platform console.
    ("GET", "models/health"): "platform.observability:read",
    # The runtime admin API (``modelctl-api``, Python) has its own self-test under its
    # own mount, ``/models/runtime`` (runtime-models-huggingface correction 148).
    ("GET", "models/runtime/health"): "platform.observability:read",
    ("GET", "nodes/health"): "platform.observability:read",
    ("GET", "permissions/health"): "platform.observability:read",
    ("GET", "pipelines/health"): "platform.observability:read",
    ("GET", "prompts/health"): "platform.observability:read",
    ("GET", "reviews/health"): "platform.observability:read",
    ("GET", "schemas/health"): "platform.observability:read",
    ("GET", "search/health"): "platform.observability:read",
    ("GET", "teams/health"): "platform.observability:read",
    ("GET", "templates/health"): "platform.observability:read",
    ("GET", "tenants/health"): "platform.observability:read",
    ("GET", "users/health"): "platform.observability:read",
    ("GET", "webhooks/health"): "platform.observability:read",
    # Permissions
    ("GET", "permissions"): "permissions:list",
    ("POST", "permissions"): "permissions:create",
    # The tenant's active administrators (user ids). Read by the notifications
    # bridges to address a notice to them; a list of people, not a permission set,
    # so it rides ``permissions:list`` rather than the per-set ``permissions:read``.
    ("GET", "permissions/tenant-admins"): "permissions:list",
    ("GET", "permissions/*"): "permissions:read",
    ("PATCH", "permissions/*"): "permissions:update",
    ("DELETE", "permissions/*"): "permissions:delete",
    ("PUT", "permissions/*/restore"): "permissions:restore",
    # A permission set's own resolved/effective scopes — a read of the set.
    ("GET", "permissions/*/effective"): "permissions:read",
    # Permission-set → principal assignment. A dedicated route-level
    # capability ("may assign sets at all in this tenant"), distinct from and
    # additional to the per-set platform self-escalation guard enforced in the
    # service. Previously UNMAPPED → fail-closed DENY at the edge, so wiring both
    # the user and team assign/unassign routes here is additive and also unblocks
    # team assignment. List routes reuse the permission-set read capability.
    ("POST", "permissions/*/users"): "permissions.assignments:add",
    ("DELETE", "permissions/*/users/*"): "permissions.assignments:remove",
    ("GET", "permissions/*/users"): "permissions:read",
    ("POST", "permissions/*/teams"): "permissions.assignments:add",
    ("DELETE", "permissions/*/teams/*"): "permissions.assignments:remove",
    ("GET", "permissions/*/teams"): "permissions:read",
    # Authoritative reverse lookup: permission sets assigned to a team.
    ("GET", "permissions/teams/*/sets"): "permissions:read",
    # Schemas. The collection-level `GET`/`POST /schemas`, `PUT`/`PATCH`/`DELETE /schemas/*`
    # and `POST /schemas/update-availability` rows went with the legacy schema routes; every
    # row left must match a declared route (guardrail test_schema_route_rows_have_routes.py).
    ("GET", "schemas/*"): "schemas:read",
    # Entities
    ("GET", "entities"): "entities:list",
    ("POST", "entities"): "entities:create",
    # Batch writes. The edge needs entities:update; each
    # operation then needs its own single route's permission, checked in the
    # handler from the shared registry (entities/domain/operations.py), so a batch
    # never grants more than the routes it stands in for.
    ("POST", "entities/batch"): "entities:update",
    ("POST", "entities/batch-get"): "entities:read",
    # Entity-type catalog — gated by the entity-domain read permission (NOT
    # schemas:list) so entity readers can load the type catalog without Schema
    # Service access. Must precede the "entities/*" wildcard conceptually; the
    # authorizer's exact-match lookup handles precedence regardless of order.
    ("GET", "entities/types"): "entities:read",
    ("GET", "entities/facets"): "entities:read",
    ("GET", "entities/relationship-types"): "entities:read",
    # The tenant's graph schema for query planners (agent graph search).
    ("GET", "entities/graph/model"): "entities:read",
    ("GET", "entities/search/semantic"): "entities:read",
    # OMC-JSON import. It MINTS, so the edge gate is entities:create, the same as
    # POST /entities, whose inline relationships[] it generalises. A write that links also
    # needs entities:link; the handler checks that, because one edge mapping can name only
    # one capability.
    ("POST", "entities/import/omc"): "entities:create",
    # Entity-view basemap proxy. Literal ``maps``
    # segment ranks above the ``entities/*`` id wildcard by specificity, so these
    # are never treated as an entity id. Read-only, gated on entities:read — the
    # same grant that lets a principal see the entity page the map belongs to.
    ("GET", "entities/maps/style-descriptor"): "entities:read",
    ("GET", "entities/maps/tiles/*/*/*"): "entities:read",
    ("GET", "entities/maps/sprites/*"): "entities:read",
    ("GET", "entities/maps/glyphs/*/*"): "entities:read",
    # Static basemap render for entity-card map art (geo-maps GetStaticMap).
    # Same grant as the tile routes: the map is the entity's own display art.
    ("GET", "entities/maps/static"): "entities:read",
    # Location lookup proxy. Literal ``geo``
    # segment, like ``maps`` above, so it never reads as an entity id. Read-only
    # Places calls (typeahead, resolve a suggestion, geocode, reverse-geocode) and
    # the pure coordinate parser, gated on entities:read: they exist to fill the
    # editor a reader can already open, and they persist nothing themselves. The
    # WRITE is the location route below, on entities:update — the same capability
    # as the governed metadata patch it delegates to, because it IS one.
    #
    # Found on first deploy to a test deployment: the routes shipped, the Lambda registered
    # them, and every call 403'd at the edge because this catalog is fail-closed
    # and nothing local exercises it. Unit tests cannot see this table.
    ("GET", "entities/geo/suggest"): "entities:read",
    ("GET", "entities/geo/geocode"): "entities:read",
    ("GET", "entities/geo/reverse"): "entities:read",
    ("GET", "entities/geo/places/*"): "entities:read",
    ("POST", "entities/geo/parse"): "entities:read",
    ("PUT", "entities/*/location"): "entities:update",
    # Identity lifecycle. identityKind / lifecycleState /
    # verificationState are systemDefined, so SCHEMA-007 makes them
    # non-editable and these are the ONLY writers. ``transition`` is its own
    # capability rather than ``entities:update`` for the reason the fields are
    # locked in the first place: a user hand-setting verificationState to
    # human_confirmed is the audit hole they exist to close.
    #
    # ``merge`` is deliberately mapped to the same capability but is withheld
    # from pipeline principals in the service registry — a pipeline may classify
    # an identity it minted, never collapse two identities a human curated.
    #
    # Literal sub-paths, so they win over ("PATCH"|"GET", "entities/*") on
    # wildcard-count precedence.
    ("POST", "entities/*/promote"): "entities:transition",
    ("POST", "entities/*/verify"): "entities:transition",
    ("POST", "entities/*/merge"): "entities:transition",
    # Retire an identity from browse (lifecycleState ``archived``). Allowed to a
    # pipeline principal: it classifies an identity, it collapses nothing.
    ("POST", "entities/*/archive"): "entities:transition",
    # An identity's stored face templates. The route
    # exists only where ``faces.enrollment_enabled`` is set, and it enforces that
    # gate independently of the capability — a granted capability against a
    # deployment that stores no biometrics is still refused.
    ("POST", "entities/*/faces"): "entities.faces:attach",
    # Search-else-mint-and-enroll as ONE serialized step (the unattended face-resolve
    # path). Mapped to ``attach`` because every outcome that writes ends in an
    # enrollment; the route additionally requires ``entities:create`` (it mints), a
    # SERVICE principal and a policyRef, so the single-capability edge mapping is not
    # the only thing standing between a caller and a mint.
    ("POST", "entities/faces/resolve"): "entities.faces:attach",
    # Entities-owned transient face collections (person-faces): a pipeline node opens
    # an hour- or run-scoped collection the entities domain creates and registers for
    # teardown, and deletes it at the end. Service principals only (the route checks).
    ("POST", "entities/faces/transient-collections"): "entities.faces:resolve",
    ("DELETE", "entities/faces/transient-collections/*"): "entities.faces:resolve",
    # Person resolution: decides and, on a miss, creates the
    # person, so it needs what a create needs. The route checks it again.
    ("POST", "entities/resolve"): "entities:create",
    ("GET", "entities/*/observations"): "entities:read",
    # Splitting a person: an identity transition, like merge.
    ("POST", "entities/*/observations/move"): "entities:transition",
    ("GET", "entities/*/affiliations"): "entities:read",
    ("GET", "entities/*/faces"): "entities.faces:read",
    # Deactivation: its own action, granted wherever attach is, so the
    # authority to withdraw a biometric is as auditable as the authority to store one.
    ("DELETE", "entities/*/faces/*"): "entities.faces:remove",
    # Evidence bindings — the modality-generic generalization of the face surface
    # ``attach`` is a governed write recording the
    # authorizing evidence (a reviewId or a policyRef + run id); the read returns
    # the identity's omnidirectional evidence view. The exact-pointer reverse
    # lookup is a plain entity read: it resolves a pointer the caller already
    # holds to an id, tenant-scoped by the partition key.
    ("POST", "entities/*/evidence"): "entities.evidence:attach",
    ("GET", "entities/*/evidence"): "entities.evidence:read",
    ("DELETE", "entities/*/evidence/*/*"): "entities.evidence:remove",
    ("GET", "entities/by-evidence"): "entities:read",
    # "Remove voice data": detaches a person's voice
    # bindings and deletes their vectors. An edit of the person, per the design.
    ("DELETE", "entities/*/evidence/voice"): "entities:update",
    # The tenant voiceprint switch. Reading it is an entity read (pipelines read it
    # to choose their speaker mode); setting it decides whether voiceprints are
    # stored at all, the same governed decision as binding one.
    ("GET", "entities/settings/voiceprints"): "entities:read",
    ("PUT", "entities/settings/voiceprints"): "entities.evidence:attach",
    # The tenant face switch (person-faces): the same capabilities as the voice switch.
    ("GET", "entities/settings/faces"): "entities:read",
    ("PUT", "entities/settings/faces"): "entities.evidence:attach",
    # A one-off name-variant scan of persons (person-faces): proposes only.
    ("POST", "entities/identity/name-variant-scan"): "entities.identity:scan",
    # The tenant voice registry. Resolve and bind are the unattended
    # pipeline path: their own capability, held by the pipeline-node service identity
    # only, and the routes also demand a service principal, a policyRef + runId and the
    # tenant switch `persistent`. The labels read names nobody beyond what the asset's
    # turn rows already reference, so it is an entity read. Merging, splitting, binding
    # a person and deciding proposals are identity review.
    ("POST", "entities/voices/resolve"): "entities.voices:resolve",
    ("POST", "entities/voices/bind"): "entities.voices:resolve",
    ("GET", "entities/voices/labels"): "entities:read",
    ("GET", "entities/voices/proposals"): "reviews.identity:decide",
    ("POST", "entities/voices/proposals/*/decide"): "reviews.identity:decide",
    ("POST", "entities/voices/*/merge"): "reviews.identity:decide",
    ("POST", "entities/voices/*/split"): "reviews.identity:decide",
    ("POST", "entities/voices/*/person"): "reviews.identity:decide",
    # The voice clusters bound to one person, with where each voice was heard: a read
    # of the person, like the labels read. No vectors, no scores.
    ("GET", "entities/*/voices"): "entities:read",
    # The face-cluster registry (person-faces): the same split as the voice registry.
    # resolve, bind, retire and face.match proposals are the unattended pipeline path
    # (service principal, policyRef + runId, switch `persistent`, checked in the route);
    # the labels read is an entity read; merge, split, person and the proposal list are
    # identity review.
    ("POST", "entities/faces/clusters/resolve"): "entities.faces:resolve",
    ("POST", "entities/faces/clusters/bind"): "entities.faces:resolve",
    ("POST", "entities/faces/clusters/retire"): "entities.faces:resolve",
    ("POST", "entities/faces/proposals"): "entities.faces:resolve",
    ("GET", "entities/faces/labels"): "entities:read",
    # Where a person's face was seen, the global faces bound to them and each stored
    # face's source (person-faces): a read of the person, like GET entities/*/voices.
    ("GET", "entities/*/faces/appearances"): "entities:read",
    ("GET", "entities/faces/proposals"): "reviews.identity:decide",
    ("POST", "entities/faces/clusters/*/merge"): "reviews.identity:decide",
    ("POST", "entities/faces/clusters/*/split"): "reviews.identity:decide",
    ("POST", "entities/faces/clusters/*/person"): "reviews.identity:decide",
    # "Remove face data": enrolled faces and bound face clusters of one person.
    ("DELETE", "entities/*/evidence/face"): "entities:update",
    # Evidence conflicts and the human decisions the assign nodes read (person-faces). The route
    # also demands a service principal and a policyRef + runId, and
    # entities.faces:resolve or entities.voices:resolve.
    ("POST", "entities/identity/conflicts"): "entities.faces:resolve",
    # Card and biometric evidence agreeing on two name-variant persons (person-faces): the route
    # records the agreement and may merge the pair itself, so it has the
    # same gate as conflicts (service principal, policyRef + runId, checked in the route).
    ("POST", "entities/identity/evidence-agreements"): "entities.faces:resolve",
    ("GET", "entities/identity/human-decisions"): "entities:read",
    # Identification by face probe (person-evidence-bindings F3, face half;
    # it is tenant-WIDE across every searchable index).
    # Its own capability — ``identify`` — rather than ``entities.faces:read``: the
    # pipeline principal (``face-suggest``) needs to ask "who is this" without
    # being able to ENUMERATE an identity's stored templates, which a node has no
    # reason to do. The route itself is tenant-scoped by the caller's context.
    ("POST", "entities/identify"): "entities.faces:identify",
    # Collection + negative-constraint lookups the face nodes make instead of
    # reading a table they have no grant for.
    ("GET", "entities/face-collection"): "entities:read",
    # Platform management of a TARGET tenant's face indexes.
    # Under the entities root (API Gateway mounts each service at /{root}/{proxy+},
    # and /platform/* is the console service's) — but the capability is
    # platform-namespaced, and that is what the carve-out keys on: a tenant ``*:*``
    # is refused. The handler re-asserts the capability and takes the tenant from
    # the PATH, not the caller's context.
    ("GET", "entities/platform/tenants/*/face-indexes"): "platform.faces:read",
    ("POST", "entities/platform/tenants/*/face-indexes"): "platform.faces:manage",
    ("PATCH", "entities/platform/tenants/*/face-indexes/*"): "platform.faces:manage",
    ("POST", "entities/platform/tenants/*/face-indexes/*/erasure"): "platform.faces:manage",
    ("GET", "entities/platform/tenants/*/face-indexes/*/erasure"): "platform.faces:read",
    # Match exclusions. Written and lifted by a review OUTCOME
    # only. Their own resource so each grant is independently
    # auditable: automation consults exclusions and must never plant or lift one,
    # which is the whole point of the row.
    ("GET", "entities/match-exclusions"): "entities.match-exclusions:read",
    ("POST", "entities/match-exclusions"): "entities.match-exclusions:create",
    ("DELETE", "entities/match-exclusions/*/*"): "entities.match-exclusions:remove",
    # Appearance rollups — the folded contribution ledger. Plain reads: an
    # aggregate is derived from the appearances lane, which the caller can already
    # read, so this confers no visibility they did not have. It is a route rather
    # than a client-side sum because deriving it on demand is a scan whose cost grows
    # with the library.
    ("GET", "entities/*/rollups"): "entities:read",
    ("GET", "entities/*"): "entities:read",
    ("GET", "entities/*/graph"): "entities:read",
    # Context summary: the page-open aggregation read —
    # counts + ancestry + actions + view echo. A read of the entity page, so
    # the entity-domain read capability (unmapped would be fail-closed 403).
    ("GET", "entities/*/context-summary"): "entities:read",
    # Section reads: the grouped one-hop relationship rows
    # and the asset-section rows — read-plane reads of the entity page, so
    # the same entity-domain read capability as the summary that opens them
    # (unmapped would be fail-closed 403).
    ("GET", "entities/*/sections/relationships"): "entities:read",
    ("GET", "entities/*/sections/assets"): "entities:read",
    ("PATCH", "entities/*"): "entities:update",
    # Bulk deletion is the same authority as deleting one entity. Keep this exact
    # literal mapping beside the wildcard route so the authorizer fails closed if
    # either contract changes.
    ("POST", "entities/bulk/delete"): "entities:delete",
    # Trash. Literal /entities/trash* routes outrank the
    # entity-id wildcards. Restoring and listing Trash is an Editor act; anything
    # permanent is entities:purge, which only Admin holds.
    ("GET", "entities/trash"): "entities:restore",
    ("POST", "entities/*/restore"): "entities:restore",
    ("POST", "entities/*/purge"): "entities:purge",
    ("GET", "entities/*/purge"): "entities:purge",
    # Erasure: a purge that bypasses Trash, from any state.
    ("POST", "entities/*/erase"): "entities:purge",
    ("POST", "entities/trash/empty/preview"): "entities:purge",
    ("POST", "entities/trash/empty"): "entities:purge",
    ("DELETE", "entities/*"): "entities:delete",
    # Primary asset designation (entity cards): a presentation-curation write,
    # gated like the key-art metadata write it sits beside (entities:update).
    ("PUT", "entities/*/primary-asset"): "entities:update",
    # Curated presentation art (presentation-art). Mapped to entities:update
    # rather than a new capability on purpose: choosing an entity's poster is an
    # edit to how the entity presents, exactly like the key-art metadata write it
    # replaces, and every role that may already do that (Editors and above) should
    # be able to do it the new way without a permission-set reseed. The DELETE is
    # entities:update too, not entities:delete — clearing a poster edits the
    # entity, it does not remove it.
    ("PUT", "entities/*/key-art/*"): "entities:update",
    ("DELETE", "entities/*/key-art/*"): "entities:update",
    ("GET", "entities/*/key-art"): "entities:read",
    # The tenant-wide credits surface. A LITERAL path, so it wins over
    # ("GET", "entities/*") on wildcard-count precedence. Plain entities:read: it
    # lists art the caller can already see on the entities it can already read,
    # and attribution is an obligation to DISPLAY, not a secret.
    ("GET", "entities/art-credits"): "entities:read",
    # Entity relationships (entity↔entity typed links). Linking/unlinking needs
    # the dedicated entities:link permission (Admins via *:*, Editors granted);
    # listing an entity's relationships is a read.
    ("GET", "entities/*/relationships"): "entities:read",
    # Asset→entity links (asset-detail): the asset is the source.
    ("POST", "entities/assets/*/relationships"): "entities:link",
    ("GET", "entities/assets/*/relationships"): "entities:read",
    ("GET", "entities/assets/*/graph"): "entities:read",
    # Who appears in this asset — the reverse view of the same rollups.
    ("GET", "entities/assets/*/rollups"): "entities:read",
    ("POST", "entities/*/relationships"): "entities:link",
    ("DELETE", "entities/*/relationships/*"): "entities:link",
    # Versioned entity metadata (E1 shape, mirrors the asset path): PATCH is
    # the Entity scope-owner write (namespace in the body); GET lists the
    # immutable versions.
    ("PATCH", "entities/*/metadata"): "entities:update",
    ("GET", "entities/*/metadata/*/versions"): "entities:read",
    # Core version history: the entity's own snapshots and
    # field diffs between two of them. A read of state the detail read already shows.
    ("GET", "entities/*/activity"): "entities.activity:read",
    ("GET", "entities/*/versions"): "entities:read",
    ("GET", "entities/*/versions/diff"): "entities:read",
    # Metadata-versioning diff + alias moves (mirrors the asset family below).
    # The promote/rollback handlers ALSO enforce fine-grained metadata grants
    # server-side; the edge gate is the curator capability. Previously
    # UNMAPPED → hard 403 for every caller.
    ("GET", "entities/*/metadata/*/diff"): "entities:read",
    ("POST", "entities/*/metadata/*/versions/*/promote"): "entities.metadata:promote",
    ("POST", "entities/*/metadata/*/versions/*/rollback"): "entities.metadata:rollback",
    # Provenance read — gated coarse on assets:read here; the
    # route re-checks asset-read on the keyed representation's asset and
    # per consumed input (unreadable inputs → opaque redacted stubs).
    ("GET", "entities/representations/*/provenance"): "assets:read",
    # Derivation-tree traversal — same coarse gate as
    # the provenance read; the route independently access-checks every
    # traversed vertex (asset-read / pipeline view; redacted stubs).
    ("GET", "entities/lineage/traverse"): "assets:read",
    # Entity views (``/entity-views`` draft CRUD, its own API-profile
    # Lambda per one-Lambda-per-root-resource; shares the entities domain layer).
    # Previously UNMAPPED → NOT_FOUND → fail-closed DENY (403) for the whole
    # deployed surface. Writes map to the ``entity-views`` capability vocabulary
    # the handlers check (views_api/rbac.py): create / update / delete — DELETE
    # gates on :delete, matching the handler. The GETs follow the
    # sibling :list/:read split (templates/collections/uploads precedent): the
    # edge gates coarse and the handler's any-of read refinement runs on top.
    # The literal ``entity-views/health`` entry lives in the per-domain health
    # block above and out-ranks the ``entity-views/*`` id wildcard by specificity.
    # Downloads (asset-downloads plan). Every route rides ``assets:download`` — the
    # capability the Editor set already holds and the Viewer set deliberately does
    # not — and the handler scopes each job to its owner (another user's job reads
    # as 404). Confirming a restore is its own capability because restores cost
    # money: ``assets:restore``. A single-asset download is ``POST /downloads`` with
    # one item: it lives here rather than under ``/assets`` because these responses
    # carry presigned URLs and only a resource of its own can turn off API Gateway
    # body logging (``ApiGateway.NO_DATA_TRACE_RESOURCE_PATHS``).
    ("POST", "downloads"): "assets:download",
    ("GET", "downloads"): "assets:download",
    ("GET", "downloads/*"): "assets:download",
    ("POST", "downloads/*/url"): "assets:download",
    ("POST", "downloads/*/restore"): "assets:restore",
    ("DELETE", "downloads/*"): "assets:download",
    ("GET", "entity-views"): "entity-views:list",
    ("POST", "entity-views"): "entity-views:create",
    # The management surface's read model: one row per entity type
    # with status, resolution truth, lineage and drift flags folded in. A LITERAL entry
    # even though the ``entity-views/*`` wildcard below would resolve it to the same
    # capability — this path is not an entity-type id, and naming it stops a later
    # narrowing of that wildcard from silently taking the surface offline.
    ("GET", "entity-views/overview"): "entity-views:list",
    ("GET", "entity-views/*"): "entity-views:read",
    # Version history behind the side panel's rollback affordance. A
    # READ of the same management vocabulary — rollback itself is the publish capability,
    # mapped below, because re-promoting a version changes what every reader gets.
    ("GET", "entity-views/*/versions"): "entity-views:read",
    # Drift against the source template's current release. A READ: it
    # reports what re-adopting WOULD change and never performs it — the re-adopt
    # itself is a Templates import the user submits with their own token, gated by
    # ``templates:import`` plus the entity-view write capabilities over there.
    ("GET", "entity-views/*/template-diff"): "entity-views:read",
    ("PUT", "entity-views/*/draft"): "entity-views:update",
    ("DELETE", "entity-views/*/draft"): "entity-views:delete",
    # Lifecycle verbs (POST subresources per spine conventions).
    # All three gate on the dedicated ``entity-views:publish`` capability the
    # handlers check (views_api/rbac.py PERM_PUBLISH): publish mints the
    # immutable version + swaps ACTIVE, archive removes ACTIVE, rollback
    # re-promotes a prior version — one lifecycle authority, deliberately
    # distinct from :update (an editor who can save drafts cannot ship them).
    ("POST", "entity-views/*/publish"): "entity-views:publish",
    ("POST", "entity-views/*/archive"): "entity-views:publish",
    ("POST", "entity-views/*/rollback"): "entity-views:publish",
    # Resolution: consumers are entity READERS, not view managers
    # — every principal who can open an entity page resolves its view, so the
    # gate is ``entities:read`` (the in-Lambda check is the matching
    # ``rbac.PERM_RESOLVE``), deliberately NOT the ``entity-views`` management
    # vocabulary. This literal path out-ranks the ``("GET", "entity-views/*")``
    # id wildcard by exact-match specificity — the same mechanism that keeps
    # the ``entity-views/health`` literal above ahead of it.
    ("GET", "entity-views/resolve"): "entities:read",
    # The guided-creation wizard. ALL SIX gate on
    # ``entity-views:create``, including the DELETE, and that is deliberate: the
    # WIZARD row holds saved ANSWERS, not a view — discarding it destroys no view,
    # no version and no draft. Gating it on ``entity-views:delete`` would make
    # "abandon this wizard" require a lifecycle-destructive capability, so an author
    # who can start one could not walk away from it. The plan route writes nothing
    # and still gates on :create rather than :read, because "what draft would the
    # platform build me" is a question only a principal who may build one should be
    # answered — and it is the exact entry point that gates on ``create``.
    # The three literal ``wizard/...`` paths out-rank ``entity-views/*`` by
    # specificity (0 wildcards), the same mechanism as ``overview``/``resolve``.
    #
    # ``generate`` is :create for the same reason the draft
    # route is: what it produces is a DRAFT, and the author's authority over drafts is
    # what governs it. A capability of its own would gate a TECHNIQUE rather than an
    # outcome, and would have to be granted separately to every role that may already
    # create views by hand. The one thing it needs more — replacing an existing draft —
    # is checked in the handler against :delete, exactly as the draft route does, because
    # a coarse route permission cannot see a request field.
    ("POST", "entity-views/wizard/plan"): "entity-views:create",
    ("POST", "entity-views/wizard/draft"): "entity-views:create",
    ("POST", "entity-views/wizard/generate"): "entity-views:create",
    ("GET", "entity-views/*/wizard"): "entity-views:create",
    ("PUT", "entity-views/*/wizard"): "entity-views:create",
    ("DELETE", "entity-views/*/wizard"): "entity-views:create",
    # Whole-draft regeneration. All four on ``entity-views:create``, and
    # the argument is the wizard row's: a REBUILD candidate is create-path scratch. It is not a
    # view, not a version and not a draft — it destroys nothing while it sits there, and
    # discarding one is "I looked and I do not want it", which must not need a
    # lifecycle-destructive capability.
    #
    # ``accept`` is the one that WRITES a draft, and it re-checks ``entity-views:update`` in the
    # handler when a draft already exists, because a coarse route permission cannot see whether
    # there is one to overwrite. Gating the ROUTE on :update instead would lock out an author who
    # may create a view and has none yet — the ordinary first-rebuild case.
    #
    # Both literal shapes out-rank ``entity-views/*`` by specificity, the same mechanism as the
    # wizard sub-resource above. ``rebuild/accept`` is four segments and cannot collide with any
    # three-segment lifecycle verb.
    ("POST", "entity-views/*/rebuild"): "entity-views:create",
    ("GET", "entity-views/*/rebuild"): "entity-views:create",
    ("DELETE", "entity-views/*/rebuild"): "entity-views:create",
    ("POST", "entity-views/*/rebuild/accept"): "entity-views:create",
    # Self-service — resource IS the caller (no coarse capability needed).
    # Auth: JWT is still validated; Cedar SelfAccessPolicyV2 scopes to the
    # principal's own resource; handlers self-scope via ctx.user_id and
    # re-authorize where needed (e.g. set_active_tenant checks membership).
    ("GET", "me"): None,
    ("GET", "me/assistant-context"): None,
    ("PATCH", "me"): None,
    ("GET", "me/favorites"): None,
    ("POST", "me/favorites"): None,
    ("DELETE", "me/favorites/*/*"): None,
    # Recent assets — self-service view-tracking ring buffer; handlers scope
    # every read/write to ctx.user_id (backs the My Recent Assets widget).
    ("GET", "me/recent-assets"): None,
    ("POST", "me/recent-assets"): None,
    ("DELETE", "me/recent-assets"): None,
    ("DELETE", "me/recent-assets/*"): None,
    ("GET", "me/settings"): None,
    ("PATCH", "me/settings"): None,
    # Per-user search state — preferences, history and saved searches.
    # Self-service like the rest of /me: the routes take the user from
    # get_current_context() and never accept a user id from the request, so the
    # caller can only ever reach their own partition.
    ("GET", "me/search/history"): None,
    ("POST", "me/search/history"): None,
    ("DELETE", "me/search/history"): None,
    ("DELETE", "me/search/history/*"): None,
    ("GET", "me/saved-searches"): None,
    ("POST", "me/saved-searches"): None,
    ("DELETE", "me/saved-searches/*"): None,
    # Per-user, per-Space preference items. Same shape: the handler takes the tenant and
    # user from the authorizer context; the Space id only picks a sort-key range.
    ("GET", "me/spaces/*/prefs"): None,
    ("GET", "me/spaces/*/prefs/*"): None,
    ("PUT", "me/spaces/*/prefs/*"): None,
    ("DELETE", "me/spaces/*/prefs/*"): None,
    ("GET", "me/tenants"): None,
    ("GET", "me/active-tenant"): None,
    ("PUT", "me/active-tenant"): None,
    ("GET", "me/account"): None,
    ("POST", "me/account/change-password"): None,
    # Invitation accept — self-service: the authenticated invitee
    # acts on their OWN invite via its token. Permission-less at the edge (they
    # are not yet a member of the tenant, so no tenant capability applies); the
    # handler validates the token + branch (expired/accepted/revoked) and the
    # JIT membership is scoped to the caller (ctx.user_id).
    ("POST", "invitations/accept"): None,
    # Uploads
    ("POST", "uploads"): "uploads:create",
    ("GET", "uploads"): "uploads:list",
    ("GET", "uploads/*"): "uploads:read",
    # Uploads — connector/alias-targeted presign (declared-route authorization:
    # ROUTE_AUTH_SPECS below declares the Cedar resource entity + the 'upload'
    # action for these two, so AVP authorizes the CONNECTOR/ALIAS instance, not
    # the 'uploads' noun).
    ("POST", "uploads/connectors/*/presigned-url"): "uploads:create",
    ("POST", "uploads/aliases/*/presigned-url"): "uploads:create",
    # Uploads — targets a caller may upload to (grant-filtered in the handler).
    ("GET", "uploads/targets"): "uploads:list",
    # Uploads — alias CRUD + grant management (uploads.aliases capability).
    ("GET", "uploads/aliases"): "uploads.aliases:list",
    ("POST", "uploads/aliases"): "uploads.aliases:create",
    ("GET", "uploads/aliases/*"): "uploads.aliases:read",
    ("DELETE", "uploads/aliases/*"): "uploads.aliases:delete",
    ("POST", "uploads/targets/*/*/grants"): "uploads.aliases:manage",
    ("DELETE", "uploads/targets/*/*/grants"): "uploads.aliases:manage",
    # A target's access mode: open (default) / restricted / closed.
    ("GET", "uploads/targets/*/*/access"): "uploads.aliases:manage",
    ("PUT", "uploads/targets/*/*/access"): "uploads.aliases:manage",
    # Uploads — personal location memory (recents + favorites). Reads/writes are
    # scoped to the caller inside the handler (tenant+user-partitioned rows).
    ("GET", "uploads/locations"): "uploads:read",
    ("POST", "uploads/locations/favorites"): "uploads:create",
    ("DELETE", "uploads/locations/favorites"): "uploads:create",
    # Config
    ("GET", "config"): "config:read",
    ("PUT", "config"): "config:update",
    # Config — system-setup onboarding. Reads are open to any authenticated
    # user (client gates the admin walkthrough); writes are gated in-code to
    # platform operators (platform.onboarding:update).
    ("GET", "config/onboarding"): None,
    ("PATCH", "config/onboarding"): None,
    ("POST", "config/onboarding/reset"): None,
    # Per-tenant onboarding policy: readable by every user of the tenant (the app
    # shell decides whether to greet them); written with the tenant admin's
    # ordinary config capability, scoped in-handler to the CALLER's tenant.
    ("GET", "config/onboarding/tenant"): None,
    ("PUT", "config/onboarding/tenant"): "config:update",
    # Per-tenant feature policy: the reference-library flags
    # and the cost-confirmation setting, readable by every user of the tenant (a flag
    # is for the tenant's users; the Tenants record needs platform.tenants:read) and
    # written with the tenant admin's config capability, scoped in-handler.
    ("GET", "config/policy"): None,
    ("PUT", "config/policy"): "config:update",
    # Config — system settings and satellite/region config.
    # Previously UNMAPPED → NOT_FOUND → fail-closed 403 (broke the Settings
    # General/Regions surfaces). Handlers self-scope via ctx; gate the edge on
    # the ``config`` capability (read for GETs, update for writes).
    ("GET", "config/system"): "config:read",
    # The tenant-default catalog is shared by the whole deployment: the handler
    # requires ``platform.config:update`` (platform operators). Not gated on
    # ``config:update`` here, which every tenant admin holds, and an operator
    # need not hold it in their active tenant (same as config/onboarding).
    ("PATCH", "config/system"): None,
    # Config — release flags. OFREP bulk evaluation: the answer is the same for every
    # caller and holds no tenant data, so any signed-in user and any service (SigV4) may
    # read it. No gate anywhere; the handler never looks at the caller.
    ("POST", "config/ofrep/v1/evaluate/flags"): None,
    # The admin list and write: the real gate is in the handler,
    # ``_require_platform_admin`` (``platform.config:update``), shared with
    # ``PATCH /config/system``. A tenant admin's ``*:*`` does not pass it.
    ("GET", "config/release-flags"): None,
    ("PATCH", "config/release-flags"): None,
    # Config — theme administration. Managing themes and the org theme policy
    # is a config concern: capability-gated, and writes additionally require a
    # platform administrator in-code.
    ("GET", "config/theme-policy"): "config:read",
    ("PUT", "config/theme-policy"): "config:update",
    # Config — resolved theme context for the CALLING USER. Self-scoped
    # read-only projection (effective policy + published themes only, tenant
    # taken from the token). Gated on a DEDICATED capability that every role
    # holds — the app shell resolves a theme on every page load — rather than
    # being permission-less, so no fail-open allowlist exception is needed and
    # the read can still be revoked per role. Ordinary users call ONLY this
    # route; the capability-gated admin routes above manage themes.
    ("GET", "config/theme-runtime"): "config.themes:read",
    ("GET", "config/settings/regions"): "config:read",
    ("POST", "config/settings/regions"): "config:update",
    ("GET", "config/settings/regions/health"): "config:read",
    ("POST", "config/settings/regions/generate-template"): "config:update",
    ("POST", "config/settings/regions/update-template"): "config:update",
    ("POST", "config/settings/regions/validate-trust"): "config:update",
    ("GET", "config/settings/regions/registrations/*"): "config:read",
    ("GET", "config/settings/regions/*"): "config:read",
    ("PATCH", "config/settings/regions/*"): "config:update",
    ("DELETE", "config/settings/regions/*"): "config:update",
    ("GET", "config/settings/regions/*/health"): "config:read",
    ("POST", "config/settings/regions/*/sync"): "config:update",
    # Search — query surface. Reading is `search:read`; a profile additionally
    # gates SELECTION through its own `availability.selectionPermission`, checked
    # in the handler (a coarse route grant must not imply access to every profile).
    #
    # ONE entry for the whole query surface. `POST /search` returns assets AND the
    # timeline moments inside them, and both need exactly `search:read`: a moment is
    # never more visible than the asset carrying it, because the projection copies the
    # asset's access envelope. The former `GET search`, `POST search/query` and
    # `POST search/segments` grants are gone with their routes — a grant outliving its
    # route is how a deleted endpoint looks authorized when it is resurrected.
    ("POST", "search"): "search:read",
    # Multi-hop graph search (agent graph search): read-only, same grant as search.
    ("POST", "search/graph"): "search:read",
    # `POST /search` limited to the collection in the path (the Gateway's search_collection
    # tool). The same `search:read` as the search it wraps; Search reads the collection filter.
    ("POST", "search/collections/*"): "search:read",
    ("GET", "search/profiles"): "search:read",
    ("GET", "search/capabilities"): "search:read",
    # The catalog a collection rule is authored against. Static, tenant-independent mapping
    # facts; `search:read` like the rest of the query surface, no new permission.
    ("GET", "search/rule-fields"): "search:read",
    # Collections registers and removes a rule's saved match with its service identity.
    # Service-only: `search.saved-matches:write` is in the collections-service ceiling and in
    # no human role, and the handler refuses a caller that is not a service.
    ("PUT", "search/saved-matches/*"): "search.saved-matches:write",
    ("DELETE", "search/saved-matches/*"): "search.saved-matches:write",
    # Starts a new backfill of a registered saved match ("Sync now" and the retry of a failed
    # one). The same capability as the registration routes: Collections is the only caller.
    ("POST", "search/saved-matches/*/backfill"): "search.saved-matches:write",
    # A count of what a rule matches now, for the rule editor (Collections forwards to it). No
    # row is written; the same service-only capability as the registration.
    ("POST", "search/saved-matches/preview"): "search.saved-matches:write",
    ("POST", "search/suggestions"): "search:read",
    # Telemetry is `search:read` — the same grant as running the search it reports on,
    # deliberately not a narrower write permission. Anyone who could see the results can
    # report what they saw, and there is nothing here another grant would protect: the
    # route accepts no field the server does not overwrite (tenant and user come from the
    # request context, the clock is server-stamped), so a caller cannot use it to write
    # anything about anyone else.
    #
    # It must be listed at all because an unlisted route is DENIED, and the write is
    # fire-and-forget — a 403 here is swallowed by the client and the entire stream is
    # silently lost. Which is exactly what happened: this entry was missing until a deploy
    # to a real environment produced a 403 that no test could see.
    ("POST", "search/telemetry"): "search:read",
    # Search PROVIDERS (the per-tenant Bedrock managed Knowledge Base). Adding one
    # provisions an account-level, billed AWS resource and changes what every
    # semantic search in the tenant can retrieve, so it is `search:update` like
    # profile authoring. Listing is `search:read` because the profile editor needs
    # to offer READY providers to anyone who may author a channel.
    ("GET", "search/providers"): "search:read",
    ("POST", "search/providers"): "search:update",
    ("GET", "search/providers/*"): "search:read",
    ("DELETE", "search/providers/*"): "search:update",
    ("POST", "search/providers/*/sync"): "search:update",
    # Search profile administration. Authoring a profile changes what every user
    # of that profile can search, so it is an update-level action, not
    # `search:read`. Mounted under the search Lambda's own root resource
    # (`search/settings/...`) because one Lambda owns one API Gateway root path.
    # The bindable-field catalog backing the profile editor's pickers. Read-only
    # metadata about the projection, so it shares profiles' read permission.
    ("GET", "config/settings/search/fields"): "search:read",
    ("GET", "config/settings/search/vector-indexes"): "search:read",
    ("GET", "config/settings/search/profiles"): "search:read",
    ("POST", "config/settings/search/profiles"): "search:update",
    ("GET", "config/settings/search/profiles/*"): "search:read",
    ("PUT", "config/settings/search/profiles/*"): "search:update",
    ("DELETE", "config/settings/search/profiles/*"): "search:update",
    ("POST", "config/settings/search/profiles/*/validate"): "search:read",
    ("POST", "config/settings/search/profiles/*/publish"): "search:update",
    ("POST", "config/settings/search/profiles/*/archive"): "search:update",
    ("GET", "config/settings/search/profiles/*/dependencies"): "search:read",
    ("GET", "config/settings/search/default-profile"): "search:read",
    ("PUT", "config/settings/search/default-profile"): "search:update",
    # Activity (the audit domain's user-facing name; the API mounts on /activity).
    # The facet and export rows are exact paths, matched before the ``activity/*``
    # wildcard. Export is a distinct verb: handing someone the list is not the
    # same decision as handing them a 50k-row file of it.
    ("GET", "activity"): "activity:list",
    ("GET", "activity/facets"): "activity:list",
    ("POST", "activity/export"): "activity:export",
    ("GET", "activity/export/*"): "activity:export",
    ("GET", "activity/*"): "activity:read",
    # Notifications — per-recipient self-service. A notification is delivered
    # only to its recipient (the router persists to recipient_user_id) and every
    # handler self-scopes to ctx.user_id, so seeing / acking / dismissing your
    # OWN notifications needs no coarse capability (same shape as /me/*). Sending
    # to OTHERS (POST notifications/send) and subscription management stay gated.
    #
    # There is deliberately NO ("PUT", "notifications/*") entry. Nothing serves
    # PUT — the service registers @app.patch for read, @app.delete for dismiss
    # and @app.post for retry, and no client calls PUT either. Because
    # ApiLambdaConstruct attaches PUT to the /{proxy+} resource, a None entry
    # here would be a live, pre-authorized, capability-free permit waiting for
    # whoever eventually adds an @app.put handler to inherit without review —
    # the same hole the stale ("GET", "health") entry was removed for. With no
    # entry the authorizer denies, which is the correct answer for a route
    # nobody serves.
    ("GET", "notifications"): None,
    # Integrations + sub-resources
    ("GET", "integrations"): "integrations:list",
    ("POST", "integrations"): "integrations:create",
    ("GET", "integrations/*"): "integrations:read",
    # No PUT: update_integration registers @app.patch, so the PUT entry that used
    # to sit here mapped a route the service never served.
    ("DELETE", "integrations/*"): "integrations:delete",
    ("POST", "integrations/*/test"): "integrations:test",
    ("POST", "integrations/*/rotate"): "integrations:rotate",
    # OAuth sign-in of an integration (authorization-code flow). Both steps are
    # made by a logged-in user from the web app, never by the provider, and both
    # change the integration's stored credential, so both need the update right.
    ("POST", "integrations/*/oauth/authorize"): "integrations:update",
    ("POST", "integrations/oauth/complete"): "integrations:update",
    ("GET", "integrations/*/audit"): "integrations.audit:read",
    ("GET", "integrations/audit"): "integrations.audit:list",
    # External SFN target registry. Reads serve the
    # node-config picker (non-admins get id/name only — ARNs stripped
    # in-handler); mutations are admin-governed in-handler (ctx.is_admin) on
    # top of the integrations write scopes at the edge.
    ("GET", "integrations/sfn-targets"): "integrations:list",
    # Discovery for the admin "connect a state machine" screen. Listed BEFORE the
    # wildcard entry below so it is not read as a target id; admin is enforced
    # in-handler on top of this scope.
    ("GET", "integrations/sfn-targets/candidates"): "integrations:list",
    ("POST", "integrations/sfn-targets"): "integrations:create",
    # Implicit registration: a pipeline save materialises the registration for a
    # state machine already in THIS account, and an admin revokes afterwards.
    #
    # Its own capability rather than ``integrations:create`` on purpose. The primary
    # caller is the pipelines deploy worker, and ``integrations:create`` also unlocks
    # ``POST /integrations`` — creating an arbitrary third-party credential binding —
    # which is far more than the deploy worker should be able to do. This string
    # unlocks exactly one route. Admins reach the same outcome through the explicit
    # ``POST /integrations/sfn-targets`` above; a wildcard holder (``*:*``) satisfies
    # this too.
    ("POST", "integrations/sfn-targets/ensure"): "integrations.sfntargets:ensure",
    ("GET", "integrations/sfn-targets/*"): "integrations:read",
    ("DELETE", "integrations/sfn-targets/*"): "integrations:delete",
    # Credential resolution for service-to-service callers (IAM SigV4). Replaces
    # the former permissionless ``/integrations/internal/*`` routes. A narrow,
    # single-route capability on purpose — like ``integrations.sfntargets:ensure``
    # above — because the primary caller is the pipelines deploy worker and it must
    # NOT gain ``integrations:read`` (which would let it read/list every tenant
    # integration). Returns the secret ARN + status only, never the secret value.
    ("POST", "integrations/*/resolve"): "integrations.credentials:resolve",
    # Webhooks management (the INBOUND hooks API is a separate gateway with no
    # authorizer; these are the authenticated admin routes on the shared API).
    # Static paths before the ``webhooks/*`` wildcards. ``test`` and ``replay`` ride
    # ``update``: the test console reads the endpoint's own secrets to verify a sample,
    # and a replay starts a run — neither belongs to a read-only role.
    ("GET", "webhooks"): "webhooks:list",
    ("POST", "webhooks"): "webhooks:create",
    # Single-use callback URL for one parked async job. Its own capability so the
    # pipeline-node service identity can mint callbacks without being able to create,
    # read or reconfigure any other endpoint.
    ("POST", "webhooks/callbacks"): "webhooks.callbacks:create",
    # Connector endpoints (webhook-triggered ingest on live TAMS sources). Minted and
    # changed only by the connectors service (the route also requires the service
    # identity): the ingress trusts the record's queue, secret and policy. Listed before
    # the ``webhooks/*`` wildcards so they never resolve as an endpoint id.
    ("POST", "webhooks/connector-endpoints"): "webhooks.connectors:create",
    ("PATCH", "webhooks/connector-endpoints/*"): "webhooks.connectors:update",
    ("DELETE", "webhooks/connector-endpoints/*"): "webhooks.connectors:delete",
    ("GET", "webhooks/settings"): "webhooks.settings:read",
    ("PUT", "webhooks/settings"): "webhooks.settings:update",
    ("GET", "webhooks/*"): "webhooks:read",
    ("PATCH", "webhooks/*"): "webhooks:update",
    ("DELETE", "webhooks/*"): "webhooks:delete",
    ("POST", "webhooks/*/rotate"): "webhooks:update",
    ("POST", "webhooks/*/test"): "webhooks:update",
    ("GET", "webhooks/*/deliveries"): "webhooks:read",
    ("POST", "webhooks/*/deliveries/*/replay"): "webhooks:update",
    # Name-keyed counterpart (replaces the former POST /integrations/internal/resolve).
    # Listed as its own two-segment literal so it is never read as an integration id.
    ("POST", "integrations/resolve"): "integrations.credentials:resolve",
    # Cleartext credential retrieval for external clients that cannot reach
    # Secrets Manager. Its OWN capability, strictly stronger than :resolve (an
    # ARN) and integrations:read (a masked record) — holding either must never
    # imply the ability to exfiltrate a secret value.
    #
    # DO NOT GRANT THIS IN AN ENVIRONMENT HOLDING REAL CREDENTIALS while the shared
    # API Gateway stage has data tracing on (data_trace_enabled=True): the gateway
    # logs the response body, so a reveal writes the plaintext secret into
    # CloudWatch. It is granted to no principal today, and that is deliberately the
    # control keeping this latent.
    ("POST", "integrations/*/reveal"): "integrations.credentials:reveal",
    # -----------------------------------------------------------------------
    # Sub-resource and action routes. An unmapped route makes
    # get_required_permission return NOT_FOUND, which fails closed (403). Each
    # entry below is mapped to its domain's established capability vocabulary
    # (matching the primary routes above and, where present, the handler's own
    # require_permission() call):
    # GET → :read/:list, create → :create, mutate → :update, delete → :delete,
    # execute/deploy → :execute, sync → :sync, dlq actions → *.dlq:replay. The
    # test_route_table_covers_all_app_routes guardrail pins completeness so this
    # class of gap cannot silently return.
    ("DELETE", "assets/*/relationships/*"): "assets:delete",
    ("DELETE", "assets/*/representations/*/components/*"): "assets:delete",
    ("DELETE", "assets/*/share-links/*"): "assets:delete",
    # `schemas:delete` is held by admins only (the `*:*` set). It covers a block that was never
    # published and a field no published version uses; the routes refuse anything else.
    ("DELETE", "schemas/blocks/*"): "schemas:delete",
    ("DELETE", "schemas/fields/*"): "schemas:delete",
    ("DELETE", "notifications"): None,
    ("DELETE", "notifications/*"): None,
    ("DELETE", "notifications/subscriptions/*"): "notifications:update",
    # Duplicate Review (Assets domain) — literal collection sub-paths.
    # assets/duplicate-review itself matches ("GET", "assets/*"); the deeper
    # detail + resolve routes need explicit entries (unmapped → fail-closed 403).
    ("GET", "assets/duplicate-review/*"): "assets:read",
    ("POST", "assets/duplicate-review/*/resolve"): "assets:update",
    # Asset reclassification (corrects the closed ``mediaType`` axis on the asset
    # core and emits AssetReclassified so the search index reprojects). A write to
    # the asset itself, so ``assets:update`` — same capability as the sibling
    # segment writes below. Previously UNMAPPED → NOT_FOUND → fail-closed DENY
    # (403) for every caller including a platform admin, so the route and its
    # ``asset-reclassify`` pipeline node were unusable.
    ("PATCH", "assets/*/classification"): "assets:update",
    ("GET", "assets/*/editions"): "assets:read",
    ("GET", "assets/*/editions/*"): "assets:read",
    ("GET", "assets/*/metadata"): "assets:read",
    # Versioned metadata history (E1: namespace rides the body on writes; the
    # ONLY namespaced GET is the version history).
    ("GET", "assets/*/metadata/*/versions"): "assets:read",
    # Namespace diff between two metadata versions. Previously UNMAPPED →
    # hard 403 for every caller.
    ("GET", "assets/*/metadata/*/diff"): "assets:read",
    ("GET", "assets/*/embedded"): "assets:read",
    ("GET", "assets/*/representations/*/embedded"): "assets:read",
    # One file's named values (technical / embedded namespaces) and raw-tag counts. The same
    # permission as the two embedded reads: it shows nothing they do not.
    ("GET", "assets/*/representations/*/metadata"): "assets:read",
    # Segment plane (timeline-metadata-model). The namespace rides the BODY or
    # query string, never the path, so every route here is a fixed-arity
    # pattern (the matcher requires equal segment counts). The old per-segment
    # boundary edits, layer versions/restore and the 5-part per-segment
    # metadata family are DELETED with their routes, not left mapped.
    ("GET", "assets/*/segments"): "assets:read",
    # The marker-bar projection is the same segment data, re-shaped for the
    # player and the metadata tab, so it reads under the same capability. It
    # exposes no field the paginated segment read does not.
    ("GET", "assets/*/marker-bars"): "assets:read",
    ("POST", "assets/*/segments"): "assets:update",
    ("POST", "assets/*/segments/edit"): "assets:update",
    ("POST", "assets/*/segments/commit"): "assets:update",
    ("GET", "assets/*/segments/versions"): "assets:read",
    ("GET", "assets/*/segments/pending"): "assets:read",
    ("GET", "assets/*/segments/diff"): "assets:read",
    ("GET", "assets/*/segments/compare"): "assets:read",
    # Moving production on the chunk-keyed lane (live-source-read-efficiency):
    # promote applies pending versions and reject drops one — both the curator's
    # review decision, under the promote capability. revert and restore write a new
    # version from history — the rollback capability, which the unranged rollback
    # route (removed: on a live lane it erased every window since) used to carry.
    ("POST", "assets/*/segments/promote"): "assets.metadata:promote",
    ("POST", "assets/*/segments/reject"): "assets.metadata:promote",
    ("POST", "assets/*/segments/revert"): "assets.metadata:rollback",
    ("POST", "assets/*/segments/restore"): "assets.metadata:rollback",
    # Hold a lane for a review. Restricts who can publish the lane, so the
    # asset editor's permission suffices; the hold's version comes from the review.
    ("POST", "assets/*/segments/review-hold"): "assets:update",
    # Erasure redaction. Clears a NAMED FIELD across every
    # version of one namespace — the single deliberate break in the plane's
    # immutability rule, which is why it carries its own capability instead of
    # riding assets:update. Rewriting the lane as a new version would not be
    # erasure: version n would stay intact and readable through /versions and
    # /diff. No row is deleted and no time range moves, so the deleted
    # per-segment PATCH/DELETE routes stay deleted (see the assertion in
    # backend/tests/auth/test_authorizer_segment_metadata_routes.py).
    #
    # Granted to the erasure worker's principal and to no human role and no
    # pipeline principal.
    ("POST", "assets/*/segments/redact"): "assets.segments:redact",
    # Live-source media timeline (live-source-connector design): a connector Worker
    # reports where its source's media starts, how far it has grown and whether it
    # has ended. Service-only — granted to the connector-worker identity, and the
    # handler further refuses any caller that is not the asset's own connector
    # (``callerConnectorId`` from the authorizer context).
    ("PUT", "assets/*/media-timeline"): "assets.media-timeline:write",
    # Source renditions: a provider's complete
    # snapshot of the renditions it observed for a watched source. Service-only —
    # granted to the connector-worker identity (and, through
    # ROUTE_ALTERNATIVE_PERMISSIONS, to a live-source node); the handler refuses any
    # caller that is not acting for the asset's own connector.
    ("PUT", "assets/*/source-renditions"): "assets.source-renditions:write",
    # Source facts: the connector that copied a file into a bucket reports what the
    # source system knows about it (name, path, owner, dates, removed or restored).
    # Service-only — granted to the connector-worker identity alone; the handler
    # refuses any caller that is not the connector recorded as the asset's source
    # (``callerConnectorId`` from the authorizer context). Writes fail closed.
    ("PUT", "assets/*/source-facts"): "assets.source-facts:write",
    # EmbeddingSet provenance. Registration + the single
    # readiness transition are pipeline-node writes (SigV4 +
    # X-Source-Service: pipeline-node) gated as asset updates; list/detail
    # are asset-detail reads. Mapped on introduction — an unmapped route
    # fails closed with a hard 403.
    ("GET", "assets/*/embedding-sets"): "assets:read",
    ("GET", "assets/*/embedding-sets/*"): "assets:read",
    ("POST", "assets/*/embedding-sets"): "assets:update",
    ("POST", "assets/*/embedding-sets/*/finalize"): "assets:update",
    ("GET", "assets/*/relationships"): "assets:read",
    ("GET", "assets/*/representations/*/components"): "assets:read",
    ("GET", "assets/*/representations/*/versions"): "assets:read",
    ("GET", "assets/*/representations/*/versions/*"): "assets:read",
    ("GET", "assets/*/share-links"): "assets:read",
    # A player link for an assistant (get_playback). Read-only: it writes nothing and
    # carries no media access; the player re-authenticates the viewer.
    ("POST", "assets/*/playback-link"): "assets:read",
    # A few assets as cards for an assistant (show_assets). Read-only; each asset is
    # read in the caller's tenant.
    ("POST", "assets/previews"): "assets:read",
    ("GET", "assets/*/upload-url"): "assets:read",
    ("GET", "assets/*/versions"): "assets:read",
    ("GET", "assets/*/versions/*"): "assets:read",
    ("GET", "connectors/*/debug/invocations"): "connectors:read",
    ("GET", "connectors/*/debug/trace"): "connectors:read",
    ("GET", "connectors/*/dlq/summary"): "connectors:read",
    ("GET", "connectors/*/explorer/objects"): "connectors:read",
    ("GET", "connectors/*/explorer/registration"): "connectors:read",
    ("GET", "connectors/*/health"): "connectors:read",
    ("GET", "connectors/*/metrics"): "connectors:read",
    ("GET", "connectors/*/stats"): "connectors:read",
    ("GET", "connectors/*/sync"): "connectors:read",
    ("GET", "connectors/*/sync/*"): "connectors:read",
    ("GET", "connectors/*/sync/*/batch"): "connectors:read",
    # Sync live view: one sync's stages and drain estimate, and its recent logs.
    ("GET", "connectors/*/sync/*/pipeline"): "connectors:read",
    ("GET", "connectors/*/sync/*/logs"): "connectors:read",
    # A sync's failed objects; retrying them queues work, so it is a sync.
    ("GET", "connectors/*/sync/*/failures"): "connectors:read",
    ("GET", "connectors/*/sync/*/failures/summary"): "connectors:read",
    ("POST", "connectors/*/sync/*/failures/retry"): "connectors:sync",
    # A worker retries the asset updates it gave up on: queued work, so it is a sync.
    ("POST", "connectors/*/asset-updates/retry"): "connectors:sync",
    # The shared sync consumer (sets the pace of every tenant's syncs). Reading it is
    # a connector read; changing it is a platform operation, so a tenant *:* never
    # reaches it (platform carve-out). Exact entries, ahead of connectors/* .
    ("GET", "connectors/sync-consumer"): "connectors:read",
    ("PUT", "connectors/sync-consumer"): "platform.console:execute",
    ("GET", "connectors/*/version-status"): "connectors:read",
    ("GET", "connectors/metrics/summary"): "connectors:read",
    # Storage-root snapshots (the assets domain repairs its root projection from these).
    ("GET", "connectors/storage-roots"): "connectors:list",
    ("GET", "connectors/*/storage-root"): "connectors:read",
    ("GET", "notifications/preferences"): None,
    ("GET", "notifications/summary"): None,
    ("GET", "notifications/subscriptions"): "notifications:list",
    ("GET", "notifications/unread-count"): None,
    ("GET", "pipelines/*/alerts"): "pipelines:read",
    ("GET", "pipelines/*/aliases"): "pipelines:read",
    # Canvas drafts: list/read are viewer-facing; creating a
    # draft is a canvas edit; a draft "test" run is an execution.
    ("GET", "pipelines/*/drafts"): "pipelines:read",
    ("GET", "pipelines/*/drafts/*"): "pipelines:read",
    ("POST", "pipelines/*/drafts"): "pipelines:update",
    ("POST", "pipelines/*/drafts/*/test"): "pipelines:execute",
    ("GET", "pipelines/*/environments"): "pipelines:read",
    # The server-composed promotion preview. Edge-gated on
    # pipelines:read; the handler additionally enforces the SAME
    # authorize('promote', pipeline) decision as the alias-move operation, so
    # the preview never shows more than the caller could act on.
    ("GET", "pipelines/*/environments/*/promotion-preview"): "pipelines:read",
    # Execution-scoped node preview delivery. Edge-gated on
    # pipelines:read; the handler additionally enforces authorize('view',
    # pipeline) (one decision point) and verifies the artifact belongs
    # to the execution's persisted I/O (no path traversal).
    ("GET", "pipelines/*/executions/*/nodes/*/preview"): "pipelines:read",
    # Scoped per-step log reads. Gated on the dedicated log-content capability
    # rather than pipelines:read — log lines can disclose payload detail that a
    # status/timing read never exposes, so the two are grantable separately.
    ("GET", "pipelines/*/executions/*/steps/*/logs"): "pipelines:read_logs",
    # Per-step document list (output / config / error / artifacts). Edge-gated on
    # pipelines:read; the handler additionally enforces authorize('view',
    # pipeline) and verifies every key lives under the execution's own prefix.
    ("GET", "pipelines/*/executions/*/steps/*/artifacts"): "pipelines:read",
    # Read-only pipeline-state inspection: one
    # pipeline's state rows, and one overflow document. Edge-gated on
    # pipelines:read; the handler additionally enforces authorize('view',
    # pipeline), confines the cursor and overflow key to the pipeline's own
    # partition and prefix, and redacts sensitive values without 'edit'.
    ("GET", "pipelines/*/state"): "pipelines:read",
    ("GET", "pipelines/*/state/document"): "pipelines:read",
    # Cross-step log search within one execution (CloudWatch Logs Insights).
    # The searchable surface is only the log groups this execution's own step
    # rows recorded, and the caller's term is a query ARGUMENT, never structure.
    ("GET", "pipelines/*/executions/*/logs/search"): "pipelines:read_logs",
    ("GET", "pipelines/*/export"): "pipelines:read",
    ("GET", "pipelines/*/variables"): "pipelines:read",
    ("GET", "pipelines/*/versions"): "pipelines:read",
    ("GET", "pipelines/*/versions/compare"): "pipelines:read",
    ("GET", "pipelines/executions/*"): "pipelines.executions:list",
    # Filter options for the executions list. Mapped EXPLICITLY even though the
    # `pipelines/executions/*` wildcard above would already resolve it: that match
    # only works by reading "facets" as an execution id, so the coverage would be an
    # accident of arity rather than a decision, and narrowing the wildcard later would
    # silently 403 this route. Same capability as the list — the options describe
    # exactly the rows `pipelines.executions:list` already permits, and withholding
    # them from someone who can read the list would only make the list harder to use.
    ("GET", "pipelines/executions/facets"): "pipelines.executions:list",
    # Cost attribution is its own capability: spend is commercially sensitive in
    # a way run status is not, so it is grantable independently of the ability to
    # list executions. Action matching is exact, so pipelines.executions:list
    # does NOT satisfy this.
    ("GET", "pipelines/executions/*/cost"): "pipelines.costs:read",
    # Correlation view (news-persona decomposition, E-4). Both arities explicit for
    # the same reason as `facets`: `pipelines/executions/*` would only cover the graph
    # route by reading "correlations" as an execution id, and nothing covers the
    # five-segment cost path. The graph is an executions-list read — it shows the
    # same rows the list would — and the cost read is the costs capability, exactly
    # as for one execution.
    ("GET", "pipelines/executions/correlations/*"): "pipelines.executions:list",
    ("GET", "pipelines/executions/correlations/*/cost"): "pipelines.costs:read",
    # The stories one asset took part in — the asset page's server-side
    # summary. Same capability as the list it summarises.
    ("GET", "pipelines/executions/by-asset/*/correlations"): "pipelines.executions:list",
    ("GET", "pipelines/executions/*/snapshot"): "pipelines.executions:list",
    ("GET", "pipelines/executions/*/steps"): "pipelines.executions:list",
    ("GET", "pipelines/executions/*/timeline"): "pipelines.executions:list",
    # Playback query surfaces: current-state document +
    # canonical event timeline. Same capability tier as the other
    # execution-inspection reads.
    ("GET", "pipelines/executions/*/playback/state"): "pipelines.executions:list",
    ("GET", "pipelines/executions/*/playback/events"): "pipelines.executions:list",
    ("GET", "pipelines/executions/dlq/analytics"): "pipelines.executions:list",
    ("GET", "schemas/*/*"): "schemas:read",
    # V2 block config. NEEDED as its own entry: the generic `schemas/*/*`
    # wildcard is three segments and this path is four, so without it both config routes
    # resolve to NOT_FOUND and fail closed with 403 for EVERY caller — a platform admin
    # included. Found by the `guardrails` suite, which is the check that exists because
    # "the authorizer table matches on path arity, so one disagreement there fails closed
    # platform-wide".
    ("GET", "schemas/blocks/*/config"): "schemas:read",
    # Display-name timeline and copy-to-namespace (provenance contract).
    ("GET", "schemas/blocks/*/name-history"): "schemas:read",
    ("POST", "schemas/blocks/*/copy"): "schemas:create",
    ("GET", "schemas/blocks/*/impact"): "schemas:read",
    # A block's flagged index paths and field budget: four segments, so its own row.
    ("GET", "schemas/blocks/*/index-state"): "schemas:read",
    # The namespace-addressed block resolution and its config, which replace V1's
    # `schemas/namespaces/*` pair. Both need their own entries for the arity reason above:
    # `schemas/blocks/by-namespace/*` is three segments and `.../config` is four, and the
    # generic wildcards cover neither at those arities with a literal second segment.
    #
    # These carry `schemas:read` and NOT a narrower gate on purpose: this is the route the
    # metadata write gate calls on every versioned write, and a 403 here is read by the
    # caller's resolver as "unresolvable", which fails closed and routes every write to
    # candidate — silently. A too-narrow permission would present as metadata mysteriously
    # never publishing.
    ("GET", "schemas/blocks/by-namespace/*"): "schemas:read",
    ("GET", "schemas/blocks/by-namespace/*/config"): "schemas:read",
    # V2 block versions. **All seven now need explicit entries**, and that is a
    # consequence of deleting V1 rather than a change of mind: three of them used to be covered
    # incidentally by the V1 wildcards `schemas/*/*/versions` and `.../versions/*/publish`,
    # which are gone. Partial coverage by an unrelated pattern was indistinguishable from
    # deliberate coverage until the pattern was removed — this is what that looks like when it
    # is discovered.
    # Every visible block's content-index mapping, read by the indexes service's
    # reconciler. Two segments with a literal second
    # one, so it needs its own row.
    ("GET", "schemas/mappings"): "schemas:read",
    ("GET", "schemas/blocks/*/versions"): "schemas:read",
    # The block's one draft: create, read, replace, drop, preview and publish.
    ("POST", "schemas/blocks/*/draft"): "schemas:create",
    ("GET", "schemas/blocks/*/draft"): "schemas:read",
    ("PUT", "schemas/blocks/*/draft"): "schemas:update",
    ("DELETE", "schemas/blocks/*/draft"): "schemas:update",
    ("POST", "schemas/blocks/*/draft/preview"): "schemas:update",
    ("POST", "schemas/blocks/*/draft/publish"): "schemas:publish",
    ("GET", "schemas/blocks/*/versions/*"): "schemas:read",
    # The compiled standalone artifact for one major — the route every metadata validator
    # calls. Five segments, so nothing else covers it.
    ("GET", "schemas/blocks/*/versions/*/artifact"): "schemas:read",
    ("POST", "schemas/blocks/*/versions/*/deprecate"): "schemas:deprecate",
    ("POST", "schemas/blocks/*/versions/*/archive"): "schemas:archive",
    ("PATCH", "assets/*"): "assets:update",
    ("PATCH", "assets/*/locations/*"): "assets:update",
    ("PATCH", "assets/*/metadata"): "assets:update",
    # Metadata-versioning alias moves: curator capability, distinct
    # from assets:update — promote/rollback repoint the production alias.
    ("POST", "assets/*/metadata/*/versions/*/promote"): "assets.metadata:promote",
    ("POST", "assets/*/metadata/*/versions/*/rollback"): "assets.metadata:rollback",
    ("PATCH", "assets/*/representations/*"): "assets:update",
    # descriptive.base (description, tags): also needs the metadata write grant.
    ("PATCH", "assets/*/base"): "assets:update",
    ("PATCH", "connectors/*"): "connectors:update",
    ("PATCH", "connectors/*/explorer/prefixes"): "connectors:update",
    ("PATCH", "integrations/*"): "integrations:update",
    ("PATCH", "notifications/*/read"): None,
    ("PATCH", "notifications/preferences"): None,
    ("PATCH", "notifications/read-all"): None,
    ("PATCH", "pipelines/*"): "pipelines:update",
    ("PATCH", "schemas/*/*"): "schemas:update",
    ("PATCH", "schemas/blocks/*/config"): "schemas:update",
    ("PATCH", "teams/*/permission-sets"): "teams:update",
    ("POST", "assets/*/editions"): "assets:update",
    ("POST", "assets/*/publish"): "assets:update",
    ("POST", "assets/*/relationships"): "assets:update",
    ("POST", "assets/*/representations"): "assets:update",
    ("POST", "assets/*/representations/*/components"): "assets:update",
    # Final removal of one representation: its own capability, held by Admin and the
    # pipeline-node ceiling, never by Editors (nothing can restore what it deletes).
    ("POST", "assets/*/representations/*/remove"): "assets.representations:remove",
    ("POST", "assets/*/representations/*/versions/*/restore"): "assets:update",
    # Storage tiering. Moving bytes colder imposes a
    # minimum-duration cost tail and a read penalty, so it is its own capability
    # (``assets:tier``, Admin by default); a retrieval rides the existing
    # ``assets:restore`` that Editors already hold for download restores.
    ("GET", "assets/*/storage"): "assets:read",
    ("POST", "assets/*/tier"): "assets:tier",
    ("POST", "assets/*/representations/*/tier"): "assets:tier",
    ("POST", "assets/*/representations/*/retrieve"): "assets:restore",
    ("POST", "assets/bulk/tier"): "assets:tier",
    ("GET", "assets/bulk/tier/*"): "assets:read",
    # The caller's own retrievals (the /me card); the route reads only the caller's list.
    ("GET", "assets/retrievals"): "assets:read",
    # The asset service asks the owning connector's Worker to tag, restore or copy an
    # object (``2026-11-26-connector-worker-owns-bucket-writes``).
    ("POST", "connectors/*/tier-object"): "connectors:tier_object",
    # Link this asset as the next version of another; the handler also requires
    # assets:delete, since the linked asset is merged and removed.
    ("POST", "assets/*/link-as-version"): "assets:update",
    ("POST", "assets/*/resolve"): "assets:read",
    ("POST", "assets/*/resolve/frame"): "assets:read",
    ("POST", "assets/*/restore"): "assets:delete",
    ("POST", "assets/*/share-links"): "assets:update",
    ("POST", "assets/batch/delete"): "assets:delete",
    # Bulk trash (`backend/src/assets/api/routes/delete_asset.py`). Same grant as the
    # single `POST assets/*/trash`: trashing many is not a broader authority than one.
    ("POST", "assets/bulk/trash"): "assets:delete",
    ("POST", "assets/resolve"): "assets:read",
    ("POST", "assets/search"): "assets:read",
    ("POST", "connectors/*/disable"): "connectors:update",
    ("POST", "connectors/*/enable"): "connectors:update",
    ("POST", "connectors/*/explorer/folders"): "connectors:update",
    # Retry a connector whose provisioning failed: the permission that created it.
    ("POST", "connectors/*/provision"): "connectors:create",
    ("POST", "connectors/*/rollback"): "connectors:update",
    ("POST", "connectors/*/rotate-external-id"): "connectors:update",
    ("POST", "connectors/*/restore-object"): "connectors:restore_object",
    ("POST", "connectors/*/sync/*/cancel"): "connectors:update",
    ("POST", "connectors/*/test"): "connectors:update",
    ("POST", "connectors/*/upgrade"): "connectors:update",
    # Webhook mode: retry a failed activation; rotate the store webhook's key now.
    ("POST", "connectors/*/webhook/activate"): "connectors:update",
    ("POST", "connectors/*/webhook/rotate"): "connectors:update",
    ("POST", "connectors/versions"): "connectors:update",
    ("POST", "notifications/send"): "notifications:send",
    ("POST", "notifications/subscriptions"): "notifications:update",
    ("POST", "pipelines/*/alerts/*/acknowledge"): "pipelines:update",
    ("POST", "pipelines/*/clone"): "pipelines:create",
    ("POST", "pipelines/*/deploy"): "pipelines:execute",
    ("POST", "pipelines/*/disable"): "pipelines:update",
    ("POST", "pipelines/*/enable"): "pipelines:update",
    ("POST", "pipelines/*/executions"): "pipelines:execute",
    ("POST", "pipelines/*/rollback"): "pipelines:update",
    ("POST", "pipelines/*/test"): "pipelines:execute",
    ("POST", "pipelines/*/variables/resolve"): "pipelines:read",
    ("POST", "pipelines/async-jobs/*/*/complete"): "pipelines:update",
    ("POST", "pipelines/circuits/*/close"): "pipelines:update",
    ("POST", "pipelines/executions/*/abort"): "pipelines:execute",
    ("POST", "pipelines/executions/*/resume"): "pipelines:execute",
    ("POST", "pipelines/executions/*/retry"): "pipelines:execute",
    ("POST", "pipelines/executions/batch-retry"): "pipelines:execute",
    ("POST", "pipelines/import"): "pipelines:create",
    # Replay invalidation is a named admin
    # action. Edge gates on the pipelines capability; the handler
    # additionally requires the platform.pipelines admin capability
    # (platform carve-out — a tenant *:* is still 403'd in-handler).
    ("GET", "pipelines/replay-invalidations"): "pipelines:read",
    ("POST", "pipelines/replay-invalidations"): "pipelines:update",
    # NOTE: the POST pipelines/review/callback stub route is retired;
    # the Review Service owns review lifecycle + workflow resume end to end.
    # Run It From the Bin: run-group creation/retry are starts
    # (in-handler ``authorize('trigger', …)`` is the per-pipeline decision); the
    # run-group read powers live counts. ``POST pipelines/runnable`` — the
    # discovery query Run It From the Bin also uses — is declared once with the agent-launch
    # routes above; it was duplicated here with the identical ``pipelines:read``,
    # so the second entry silently shadowed the first and tripped ruff's F601.
    ("POST", "pipelines/run-groups"): "pipelines:execute",
    ("GET", "pipelines/run-groups/*"): "pipelines:read",
    # The caller's own run list (the Bin's Activity side) and taking one off it:
    # both act only on the caller's runs (the key is the caller's user id), so the
    # read capability suffices; a user who lost execute can still tidy their list.
    ("GET", "pipelines/run-groups"): "pipelines:read",
    ("POST", "pipelines/run-groups/*/dismiss"): "pipelines:read",
    ("POST", "pipelines/run-groups/*/retry-failed"): "pipelines:execute",
    ("POST", "pipelines/validate"): "pipelines:read",
    ("POST", "schemas/*"): "schemas:create",
    # Exact match, so it ranks above `schemas/*`. Ensuring a crop lane for a ratio is part
    # of saving a crop plan, an asset edit; the route mints only the fixed
    # `reframe.crop.<ratio>` shape, so it must not require schema authoring.
    ("POST", "schemas/reframe-crop-lanes"): "assets:update",
    # `archive` is its OWN capability rather than sharing `schemas:update`, because it is
    # irreversible in effect while deprecation is not (a deprecated major keeps resolving
    # for its existing mounts) — so an operator may legitimately hold one without the other.
    # `schemas:update`, NOT `schemas:deprecate`. `deprecate` is not in
    # `shared_utilities.permissions.LIFECYCLE_ACTIONS` — the registry has `publish`,
    # `archive`, `restore`, `promote`, `rollback` and `transition`, and validation refuses
    # anything else. A `schemas:deprecate` here is therefore a permission NOBODY CAN BE
    # GRANTED, so the route would deny every caller. Matches the V1 precedent
    # (`POST schemas/*/*/deprecate` is also `schemas:update`), and see the note in
    # `schema/api/permissions.py` for why the service-side reference table still spells it
    # the other way.
    ("POST", "teams/*/restore"): "teams:update",
    ("POST", "uploads/abort"): "uploads:create",
    ("POST", "uploads/complete"): "uploads:create",
    ("POST", "uploads/presigned-url"): "uploads:create",
    ("POST", "uploads/sign-part"): "uploads:create",
    ("PUT", "pipelines/*/aliases/*"): "pipelines:update",
    ("PUT", "pipelines/*/environments/*"): "pipelines:update",
    ("PUT", "pipelines/*/variables"): "pipelines:update",
    # Models service (AI model invocation, aliases, providers, policies, usage).
    # NOTE: this service is TypeScript (backend/src/models/api/router.ts), not the
    # Python @app pattern, so the completeness guardrail (which scans @app
    # decorators) does not see it — these are mapped explicitly here. Routes were
    # UNMAPPED → NOT_FOUND → fail-closed 403 (broke Settings→AI Models). Mapped to
    # the ``models`` capability (invoke/read/list/create/update/delete) and
    # ``models.aliases:*`` for the alias sub-routes the handler checks. providers/
    # policies/usage reuse the base ``models`` resource (no separate registry noun).
    ("POST", "models/invoke"): "models:invoke",
    # The fit check compiles and resolves but invokes nothing.
    ("POST", "models/fit"): "models:read",
    ("POST", "models/estimate"): "models:read",
    # Reference libraries: the prepared provider resource per
    # collection. Preparing or attaching creates/uses a provider resource under the
    # tenant's key, so it is the invoke capability; Collections checks the person's
    # edit right on the signed on-behalf-of read.
    ("GET", "models/libraries/*"): "models:read",
    ("POST", "models/libraries/*/prepare"): "models:invoke",
    ("POST", "models/libraries/*/attach"): "models:invoke",
    ("POST", "models/embed"): "models:invoke",
    # The cross-encoder relevance pass search calls to reorder a retrieved window (search
    # results). Unmapped here it would be NOT_FOUND, hence a fail-closed 403 — which the
    # search gateway reports as "the model is unavailable" and answers with the fused order,
    # silently and forever.
    ("POST", "models/rerank"): "models:invoke",
    ("POST", "models/decide"): "models:invoke",
    # Image classification and object detection on self-hosted vision models.
    ("POST", "models/vision"): "models:invoke",
    ("POST", "models/segment"): "models:invoke",
    ("POST", "models/upscale"): "models:invoke",
    ("POST", "models/generate/image"): "models:invoke",
    # Audio and video generation are the same capability as any other inference —
    # they spend the tenant's provider budget. Omitting them here would fail
    # CLOSED at the edge (the authorizer denies an unmapped route), so the route
    # would 403 for every caller including a platform admin.
    ("POST", "models/generate/audio"): "models:invoke",
    ("POST", "models/generate/video"): "models:invoke",
    ("POST", "models/batch"): "models:invoke",
    ("POST", "models/test"): "models:invoke",
    ("GET", "models/search"): "models:read",
    ("GET", "models/provider-models"): "models:read",
    ("GET", "models/provider-models/facets"): "models:read",
    ("GET", "models/jobs"): "models:read",
    # Batch transcription is reached through ("POST", "models/invoke") with
    # ?async=true and read back here, so it needs no entry of its own. It used to
    # have two — ("POST", "models/transcribe") and ("GET", "models/transcribe/*") —
    # because a transcription job's state lived with the provider rather than in the
    # Models Service job table, making it a different path and a different resource.
    # Retiring those routes folded it into the ordinary job store, so the generic
    # wildcard below now covers the read.
    ("GET", "models/jobs/*"): "models:read",
    # Saving a generated artifact WRITES: it copies media into intake, from which
    # the connector registers an asset. Gated on assets:create rather than
    # models:invoke because the lasting effect is a new library asset, not a model
    # call — someone who may generate is not thereby entitled to add to the catalog.
    ("POST", "models/jobs/*/save"): "assets:create",
    ("GET", "models/usage"): "models:read",
    ("GET", "models/usage/cost"): "models:read",
    # The tiered invocation read facade. Same permission as the hot-row route above:
    # it exposes the same records over a longer window, so gating it differently
    # would let history be reachable through one door and not the other.
    ("GET", "models/invocations"): "models:read",
    # Versioned rates, so any domain can price its own cost facts from a single
    # source instead of duplicating rates or the formula. Read-only, and gated on
    # models:read like the other pricing-adjacent reads.
    ("GET", "models/pricing/rates"): "models:read",
    ("GET", "models/usage/models/*"): "models:read",
    ("GET", "models/selectable"): "models:read",
    ("GET", "models"): "models:read",
    ("GET", "models/aliases"): "models.aliases:list",
    ("POST", "models/aliases"): "models.aliases:create",
    ("GET", "models/aliases/*"): "models.aliases:read",
    ("PATCH", "models/aliases/*"): "models.aliases:update",
    ("DELETE", "models/aliases/*"): "models.aliases:delete",
    ("GET", "models/providers"): "models:read",
    ("POST", "models/providers"): "models:create",
    ("GET", "models/providers/*"): "models:read",
    ("PATCH", "models/providers/*"): "models:update",
    ("DELETE", "models/providers/*"): "models:delete",
    ("POST", "models/providers/*/sync"): "models:update",
    ("GET", "models/providers/*/models"): "models:read",
    ("GET", "models/providers/*/huggingface"): "models:read",
    ("GET", "models/policies"): "models:read",
    ("POST", "models/policies"): "models:create",
    ("GET", "models/policies/*"): "models:read",
    ("PATCH", "models/policies/*"): "models:update",
    # Runtime admin routes.
    # PLATFORM PLANE: served by the Python ``modelctl-api`` Lambda, mounted at the nested
    # API Gateway resources ``/models/runtime`` and ``/models/runtime/{proxy+}`` (which
    # API Gateway prefers over the TypeScript Models API's ``/models/{proxy+}``;
    # correction 148). Gated on ``platform.models`` / ``platform.locations`` so a tenant
    # ``*:*`` never satisfies them (carve-out); the handler re-asserts the same scope.
    ("GET", "models/runtime/drivers"): "platform.models:read",
    ("GET", "models/runtime/hub-catalog"): "platform.models:read",
    ("GET", "models/runtime/packages"): "platform.models:read",
    ("GET", "models/runtime/locations"): "platform.locations:read",
    ("GET", "models/runtime/locations/*"): "platform.locations:read",
    ("POST", "models/runtime/locations"): "platform.locations:manage",
    ("GET", "models/runtime/locations/*/health"): "platform.locations:read",
    ("GET", "models/runtime/locations/*/capabilities"): "platform.locations:read",
    # Location mutations.
    ("PATCH", "models/runtime/locations/*"): "platform.locations:manage",
    ("DELETE", "models/runtime/locations/*"): "platform.locations:manage",
    ("POST", "models/runtime/locations/*/probe"): "platform.locations:manage",
    # Installations, previews and their mutations.
    # Reads are ``platform.models:read``; every mutation (each requires an
    # Idempotency-Key, enforced in-handler) is ``platform.models:manage``. The literal
    # ``drivers``/``locations``/``health``/``placement-previews``/``install`` keys above and
    # below out-rank the ``models/runtime/*`` wildcard for the same segment count.
    ("GET", "models/runtime"): "platform.models:read",
    # The model × location matrix; the handler also requires locations:read.
    ("GET", "models/runtime/matrix"): "platform.models:read",
    ("GET", "models/runtime/*"): "platform.models:read",
    ("GET", "models/runtime/placement-previews/*"): "platform.models:read",
    ("GET", "models/runtime/*/deployments/*"): "platform.models:read",
    ("GET", "models/runtime/*/rollouts/*"): "platform.models:read",
    ("POST", "models/runtime/placement-previews"): "platform.models:manage",
    # Hub preflights and the Hub import token.
    ("POST", "models/runtime/preflights"): "platform.models:manage",
    ("GET", "models/runtime/preflights/*"): "platform.models:read",
    ("PUT", "models/runtime/hub-token"): "platform.models:manage",
    ("GET", "models/runtime/hub-token"): "platform.models:read",
    ("POST", "models/runtime/install"): "platform.models:manage",
    # The models an import needs. The Templates Service calls it on behalf of the
    # importing user; the handler accepts that service only, and decides from the user's
    # platform.models:manage whether an upgrade or an instance-backed install is allowed.
    ("POST", "models/runtime/requirements"): "templates:import",
    ("POST", "models/runtime/*/upgrade"): "platform.models:manage",
    ("POST", "models/runtime/*/retry"): "platform.models:manage",
    ("POST", "models/runtime/*/failover"): "platform.models:manage",
    ("POST", "models/runtime/*/deployments"): "platform.models:manage",
    ("PUT", "models/runtime/*/placement"): "platform.models:manage",
    ("GET", "models/runtime/*/plans/*"): "platform.models:read",
    ("POST", "models/runtime/*/plans/*/confirm"): "platform.models:manage",
    ("POST", "models/runtime/*/plans/*/reject"): "platform.models:manage",
    ("DELETE", "models/runtime/*/deployments/*"): "platform.models:manage",
    ("POST", "models/runtime/*/deployments/*/abandon"): "platform.models:manage",
    ("POST", "models/runtime/*/deployments/*/reconcile"): "platform.models:manage",
    ("POST", "models/runtime/*/rollouts/*/abort"): "platform.models:manage",
    ("POST", "models/runtime/*/rollouts/*/retry"): "platform.models:manage",
    ("DELETE", "models/runtime/*"): "platform.models:manage",
    ("DELETE", "models/runtime/*/versions/*"): "platform.models:manage",
    # Dashboards + sub-resources.
    # Personal dashboard CRUD, resolution, governance tiers, widget definitions.
    # platform.dashboards:manage routes require the platform carve-out (a tenant
    # *:* never satisfies platform.*).
    ("GET", "dashboards"): "dashboards:read",
    ("POST", "dashboards"): "dashboards:create",
    ("GET", "dashboards/active"): "dashboards:read",
    ("GET", "dashboards/widgets/definitions"): "dashboards:read",
    ("GET", "dashboards/tenant-standard"): "dashboards:read",
    ("GET", "dashboards/tenant-standard/versions"): "dashboards:read",
    ("GET", "dashboards/platform-default"): "dashboards:read",
    ("GET", "dashboards/platform-default/versions"): "dashboards:read",
    ("PUT", "dashboards/tenant-standard"): "dashboards:manage",
    ("DELETE", "dashboards/tenant-standard"): "dashboards:manage",
    ("PUT", "dashboards/platform-default"): "platform.dashboards:manage",
    ("PUT", "dashboards/widgets/definitions/*"): "platform.dashboards:manage",
    ("GET", "dashboards/*"): "dashboards:read",
    ("PUT", "dashboards/*"): "dashboards:update",
    ("DELETE", "dashboards/*"): "dashboards:delete",
    ("POST", "dashboards/*/set-default"): "dashboards:update",
    ("POST", "dashboards/reset"): "dashboards:update",
    ("POST", "dashboards/*/dismiss-update"): "dashboards:update",
    # Agent Fabric. The permission groups are exactly the
    # agents route groups: reads of agents/versions/deployments/skills/tools/
    # models/policy/cost → agents:read; chat, sessions, runs, run input,
    # interrupts, UI-action outcomes, the caller's own saved defaults and
    # decisions → agents:invoke; create/edit/retire of agents and versions →
    # agents:create/agents:edit/agents:delete; deployment writes → agents:deploy;
    # skill writes → skills:create/skills:edit/skills:delete; model-profile
    # writes → platform.agents:manage.
    #
    # Matching is exact-first then right-to-left wildcard (get_required_permission),
    # so a literal like ``agents/cost`` wins over ``agents/*`` without ordering
    # tricks. The context/events and tasks service routes carry dedicated
    # service capabilities (agents.runs:write, agents.tasks:create) that only the
    # agents-run-contract and pipeline-node ceilings hold. This whole block lands
    # with the agents routes: test_route_table_covers_all_app_routes compares the two.
    #
    # Agents control plane (agent bodies, versions, default version).
    ("GET", "agents"): "agents:read",
    ("POST", "agents"): "agents:create",
    # Skills (skill bodies and versions). update-availability is a read-shaped
    # comparison kept from today.
    ("GET", "agents/skills"): "agents:read",
    ("POST", "agents/skills"): "skills:create",
    ("POST", "agents/skills/update-availability"): "agents:read",
    ("GET", "agents/skills/*"): "agents:read",
    ("PATCH", "agents/skills/*"): "skills:edit",
    # The templates rollback path's destination delete — a skill
    # imported from the catalog must be removable by the job that created it.
    ("DELETE", "agents/skills/*"): "skills:delete",
    ("GET", "agents/skills/*/versions"): "agents:read",
    ("POST", "agents/skills/*/versions"): "skills:edit",
    ("GET", "agents/skills/*/versions/*/skill-md"): "agents:read",
    # Tools catalogue read (kept route).
    ("GET", "agents/tools"): "agents:read",
    # OAuth connections (the caller's own connections are agents:invoke;
    # the handler applies the owner scopes and the starter check).
    ("GET", "agents/connections"): "agents:invoke",
    ("POST", "agents/connections"): "agents:invoke",
    ("GET", "agents/connections/*"): "agents:invoke",
    ("DELETE", "agents/connections/*"): "agents:invoke",
    ("POST", "agents/connections/*/reconnect"): "agents:invoke",
    ("GET", "agents/oauth/attempts/*"): "agents:invoke",
    ("POST", "agents/oauth/complete"): "agents:invoke",
    # Tenant policy, restrictions and UI actions.
    ("GET", "agents/policy"): "agents:read",
    ("PUT", "agents/policy"): "agents:manage",
    ("GET", "agents/policy/restrictions"): "agents:read",
    ("PUT", "agents/policy/restrictions"): "agents:manage",
    ("GET", "agents/ui-actions"): "agents:read",
    # A chat's tool selection: the chat's owner, checked in the API.
    ("GET", "agents/sessions/*/tool-selection"): "agents:invoke",
    ("PUT", "agents/sessions/*/tool-selection"): "agents:invoke",
    # Assignments: create and delete by permission; the handler
    # allows tenant rows to tenant admins and platform rows to operators.
    ("GET", "agents/assignments"): "agents:read",
    ("POST", "agents/assignments"): "agents:create",
    ("DELETE", "agents/assignments/*"): "agents:delete",
    # MCP servers and their tools. Writes need the
    # agents.servers permissions; approve, suspend, resume, re-sync and a tool's
    # classification or release need agents:manage. The handler then applies
    # the owner checks.
    ("GET", "agents/mcp-servers"): "agents:read",
    ("POST", "agents/mcp-servers"): "agents.servers:create",
    ("GET", "agents/mcp-servers/*"): "agents:read",
    # The handler answers only whoever may manage the server.
    ("GET", "agents/mcp-servers/*/activity"): "agents:read",
    ("PATCH", "agents/mcp-servers/*"): "agents.servers:edit",
    ("DELETE", "agents/mcp-servers/*"): "agents.servers:delete",
    # A user-delegated server's first sign-in: whoever may edit the server
    # (agents.servers:edit; the handler applies the owner check).
    ("POST", "agents/mcp-servers/*/authorize"): "agents.servers:edit",
    ("POST", "agents/mcp-servers/*/approve"): "agents:manage",
    ("POST", "agents/mcp-servers/*/suspend"): "agents:manage",
    ("POST", "agents/mcp-servers/*/resume"): "agents:manage",
    ("POST", "agents/mcp-servers/*/sync"): "agents:manage",
    ("GET", "agents/tools/*"): "agents:read",
    ("PATCH", "agents/tools/*"): "agents:manage",
    ("POST", "agents/tools/*/approve"): "agents:manage",
    # Sessions + the message list, chat options and default-model routes.
    ("GET", "agents/sessions"): "agents:invoke",
    ("POST", "agents/sessions"): "agents:invoke",
    ("GET", "agents/sessions/*"): "agents:invoke",
    ("PATCH", "agents/sessions/*"): "agents:invoke",
    ("DELETE", "agents/sessions/*"): "agents:invoke",
    ("GET", "agents/sessions/*/messages"): "agents:invoke",
    ("GET", "agents/sessions/*/options"): "agents:invoke",
    ("PUT", "agents/sessions/*/model"): "agents:invoke",
    # Runs. The run list scope is checked in-handler; input, cancel, client-timings
    # and the step documents read are the caller's own runs. ``agents/runs``
    # exact entries win over the ``agents/*`` wildcard.
    ("GET", "agents/runs"): "agents:invoke",
    ("POST", "agents/runs"): "agents:invoke",
    # A run read and its children are agents:read; the
    # handler scopes them to the caller's tenant.
    ("GET", "agents/runs/*"): "agents:read",
    ("POST", "agents/runs/*/input"): "agents:invoke",
    ("POST", "agents/runs/*/cancel"): "agents:invoke",
    ("GET", "agents/runs/*/steps/*/documents"): "agents:invoke",
    # run events from a sequence (reconnect, S20 timeline); owner-checked in the API.
    ("GET", "agents/runs/*/events"): "agents:invoke",
    ("POST", "agents/runs/*/client-timings"): "agents:invoke",
    ("GET", "agents/runs/*/interrupts"): "agents:invoke",
    # Interrupts and actions: the interrupt page and a decision on an action.
    ("GET", "agents/interrupts/*"): "agents:invoke",
    ("GET", "agents/actions"): "agents:invoke",
    ("GET", "agents/actions/*"): "agents:invoke",
    ("POST", "agents/actions/*/decision"): "agents:invoke",
    # The caller's own saved default models.
    ("GET", "agents/model-defaults"): "agents:invoke",
    ("DELETE", "agents/model-defaults/*"): "agents:invoke",
    # Model profiles (operator-only writes). Reads are agents:read.
    ("GET", "agents/models"): "agents:read",
    ("POST", "agents/models"): "platform.agents:manage",
    ("GET", "agents/models/*"): "agents:read",
    ("PATCH", "agents/models/*"): "platform.agents:manage",
    ("DELETE", "agents/models/*"): "platform.agents:manage",
    # Agent invocation reads: the three-tier read facade over DynamoDB,
    # OpenSearch and S3 Tables. Fabric runs write the invocation records, one per
    # run, keyed by the run id.
    ("GET", "agents/invocations/*"): "agents:read",
    ("GET", "agents/*/invocations"): "agents:read",
    ("GET", "agents/*/chat-capabilities"): "agents:read",
    ("POST", "agents/interface-agent/overlay"): "agents:deploy",
    ("GET", "agents/interface-agent/overlay"): "agents:read",
    # Service routes (context/events, tasks), served by /agents/{proxy+}
    # and authorized by the custom authorizer's IAM strategy. Only the
    # agents-run-contract ceiling (both AgentCore runtimes; tenant from the run)
    # holds agents.runs:write, and only pipeline-node (the agent-task node)
    # holds agents.tasks:create. The agents Lambda then requires that service
    # identity and a matching tenant (service_routes_guard).
    ("POST", "agents/runs/*/context"): "agents.runs:write",
    ("POST", "agents/runs/*/events"): "agents.runs:write",
    ("POST", "agents/tasks"): "agents.tasks:create",
    # Per-agent reads: Agent, its version list/get, default version, cost and
    # the run list filtered by agentId (which replaces the invocation reads).
    ("GET", "agents/*"): "agents:read",
    ("PATCH", "agents/*"): "agents:edit",
    ("DELETE", "agents/*"): "agents:delete",
    ("GET", "agents/*/versions"): "agents:read",
    ("POST", "agents/*/versions"): "agents:edit",
    ("GET", "agents/*/versions/*"): "agents:read",
    ("PUT", "agents/*/default-version"): "agents:edit",
    # Deployments and runtime profiles. Reads pass the edge on
    # agents:read and the handler answers operators only; writes need the
    # operator permission at the edge too.
    ("GET", "agents/*/deployments"): "agents:read",
    ("POST", "agents/*/deployments"): "platform.agents:manage",
    ("PATCH", "agents/*/deployments/*"): "platform.agents:manage",
    ("GET", "agents/runtime-profiles"): "agents:read",
    # Delegation: the gateway's Media Lake target only; the handler refuses
    # any caller that is not the gateway acting for a user.
    # A run's delegated children; owner-checked in the API.
    ("GET", "agents/runs/*/children"): "agents:read",
    ("POST", "agents/delegations"): "agents:invoke",
    ("GET", "agents/delegations/*"): "agents:invoke",
    # Per-agent cost. ``agents:read`` — the same capability as the agent read it
    # is a tab on, so a reader who can see the agent can see what it cost. Minting
    # a separate ``agents.costs:read`` would 403 the Cost tab for every human
    # until roles were re-granted.
    ("GET", "agents/*/cost"): "agents:read",
    # Domain-wide spend rollup behind the Agents page's usage tab. ``agents:read``
    # like the per-agent read — it aggregates exactly the records a reader can
    # already see one agent at a time, so gating it higher would let a reader see
    # each part but not the sum. Matched before ``agents/*`` because exact wins.
    ("GET", "agents/cost"): "agents:read",
}


# ---------------------------------------------------------------------------
# Alternative capabilities
# ---------------------------------------------------------------------------
#
# A route's ROUTE_PERMISSIONS entry is the capability the edge requires. A few
# service-only routes are also opened, at the edge, by ONE other narrow capability
# held by a different service identity; the handler then checks that caller against
# the asset it acts on. Keys are ROUTE_PERMISSIONS keys; a route not listed here has
# no alternative. Never list a capability a human role holds.
#
# ``assets.live-sources:write`` is the ``live-source-node`` capability (the TAMS
# pipeline nodes acting for a connector): it
# writes the source and derived media timelines and the renditions snapshot of an
# asset of the connector the request names.
ROUTE_ALTERNATIVE_PERMISSIONS: dict[tuple[str, str], tuple[str, ...]] = {
    ("PUT", "assets/*/media-timeline"): ("assets.live-sources:write",),
    ("PUT", "assets/*/source-renditions"): ("assets.live-sources:write",),
}


def get_alternative_permissions(method: str, path: str) -> tuple[str, ...]:
    """The other capabilities that satisfy a route at the edge (``()`` for none)."""
    matched = _match_route(method, path)
    if matched is None:
        return ()
    return ROUTE_ALTERNATIVE_PERMISSIONS.get(matched, ())


# ---------------------------------------------------------------------------
# Tenant setting gates
#
# Keys are the SAME (method, pattern) tuples as ROUTE_PERMISSIONS. A route listed here also needs
# a tenant setting to be ON for the caller's tenant
# (``tenant_setting_gates.tenant_setting_enabled``). The handler checks it AFTER the route's
# permission check passes, and only for these routes: a user who lacks the permission is refused
# without the setting being read. An unreadable setting refuses (fail closed).
#
# ``api_keys_enabled``: turning API keys off stops new keys, so creating and rotating one are
# refused. Listing, reading and deleting keys are NOT here, so an admin can still clean up. (A
# request that AUTHENTICATES with an API key of a tenant that has them off is refused earlier, in
# ``strategies/api_key_strategy.py``.) Each key must also be in ROUTE_PERMISSIONS with a
# permission; ``tests/test_api_keys_off.py`` locks both.
# ---------------------------------------------------------------------------

ROUTE_TENANT_SETTING_GATES: dict[tuple[str, str], str] = {
    ("POST", "auth/api-keys"): "api_keys_enabled",
    ("POST", "auth/api-keys/*/rotate"): "api_keys_enabled",
}


def get_required_tenant_setting(method: str, path: str) -> str | None:
    """The tenant setting a route needs to be on, or ``None`` when the route is not gated."""
    matched = _match_route(method, path)
    if matched is None:
        return None
    return ROUTE_TENANT_SETTING_GATES.get(matched)


# ---------------------------------------------------------------------------
# Declared route authorization
#
# Keys are the SAME (method, pattern) tuples as ROUTE_PERMISSIONS. A route with
# an entry here has its Cedar resource entity / instance id / actionId taken
# from the DECLARATION; a route without one keeps the legacy first-segment
# inference. The declared-route guardrail asserts every entity type and action
# named here exists in the STRICT Cedar schema (infra authorization_stack).
# ---------------------------------------------------------------------------

ROUTE_AUTH_SPECS: dict[tuple[str, str], RouteAuthSpec] = {
    # Connector/alias-targeted uploads stay under the /uploads primary resource,
    # but the authorization decision is about the CONNECTOR / ALIAS instance:
    # the 'upload' Cedar action is carved out of the broad tenant-member permit
    # and granted only by UploadTargetAccessPolicy (allow-list attributes
    # resolved at decision time), so per-target upload ABAC is enforced at the
    # edge — on the value, never the token.
    ("POST", "uploads/connectors/*/presigned-url"): RouteAuthSpec(
        resource_entity="Connector", resource_param=0, cedar_action="upload"
    ),
    ("POST", "uploads/aliases/*/presigned-url"): RouteAuthSpec(
        resource_entity="UploadAlias", resource_param=0, cedar_action="upload"
    ),
    # Native TAMS playback: the decision is a READ of the asset named by the first
    # wildcard, not of an unmodelled ``media`` noun (first-segment inference would send
    # ``MediaLake::Media`` with id ``tams/{id}/...``, a type the STRICT schema's ``read``
    # action does not apply to). The media handler also re-reads the asset with the
    # viewer's token, so per-asset scoping is enforced by the assets service either way.
    ("GET", "media/tams/*/sources/*"): RouteAuthSpec(
        resource_entity="Asset", resource_param=0, cedar_action="read"
    ),
    ("GET", "media/tams/*/flows"): RouteAuthSpec(
        resource_entity="Asset", resource_param=0, cedar_action="read"
    ),
    ("GET", "media/tams/*/flows/*"): RouteAuthSpec(
        resource_entity="Asset", resource_param=0, cedar_action="read"
    ),
    ("GET", "media/tams/*/flows/*/segments"): RouteAuthSpec(
        resource_entity="Asset", resource_param=0, cedar_action="read"
    ),
    ("GET", "media/tams/*/window"): RouteAuthSpec(
        resource_entity="Asset", resource_param=0, cedar_action="read"
    ),
    # The TAMS store preview: ``create`` on ``Connector::"*"``, a decision about no one
    # connector (none exists yet). Without a declaration, first-segment inference would
    # ask about an unmodelled ``media`` resource. The instance is ``*``, not the path's
    # integration id, because the Connector attribute spec reads the upload allow-list
    # row, which an integration id never names; with ``*`` that fetch is skipped.
    ("GET", "media/tams/preview/*/sources"): RouteAuthSpec(
        resource_entity="Connector", resource_param=None, cedar_action="create"
    ),
    ("GET", "media/tams/preview/*/*/window"): RouteAuthSpec(
        resource_entity="Connector", resource_param=None, cedar_action="create"
    ),
    ("GET", "media/tams/preview/*/*/sources/*"): RouteAuthSpec(
        resource_entity="Connector", resource_param=None, cedar_action="create"
    ),
    ("GET", "media/tams/preview/*/*/flows"): RouteAuthSpec(
        resource_entity="Connector", resource_param=None, cedar_action="create"
    ),
    ("GET", "media/tams/preview/*/*/flows/*"): RouteAuthSpec(
        resource_entity="Connector", resource_param=None, cedar_action="create"
    ),
    ("GET", "media/tams/preview/*/*/flows/*/segments"): RouteAuthSpec(
        resource_entity="Connector", resource_param=None, cedar_action="create"
    ),
}


# ---------------------------------------------------------------------------
# Lookup helper
# ---------------------------------------------------------------------------


#: Routes a JWT with NO ``custom:tenant_id`` claim may reach.
#:
#: Every other request from a tenantless token is rejected at authentication. The
#: one exception is the bootstrap that GIVES a user their first tenant: an invitee
#: signs in (their Cognito user exists but has no membership yet, so pre-token-gen
#: can inject no tenant), then accepts the invite, which is what creates the
#: membership + active-tenant rows the next token is built from. Rejecting that call
#: on "no tenant" made accepting an invitation impossible for every first-time
#: invitee.
#:
#: Deliberately a closed set of exact patterns, each of which must also be a
#: permission-less (``None``) route — asserted by
#: tests/guardrails/test_permissionless_routes_allowlist.py. The handler behind it
#: must scope all work to the caller's own identity (accept_invitation validates the
#: token AND that the invite is addressed to the caller's verified email).
#:
#: The tenant picker is the other bootstrap. A user with no ACTIVE_TENANT pointer and
#: zero or several memberships gets a token with no tenant (pre-token-gen will not
#: guess), and the only way out is to list their memberships and choose one. Those
#: three routes read and write only the caller's ``USER#{sub}`` rows, never a
#: tenant partition, and the switch is conditional on the membership existing.
#:
#: This is the ONLY list. The authorizer stamps ``tenantlessRoute=true`` into the
#: API Gateway context when it admits such a request, and the shared
#: ``api_middleware`` honours an empty tenant only on that flag.
TENANTLESS_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "invitations/accept"),
        ("GET", "me/tenants"),
        ("GET", "me/active-tenant"),
        ("PUT", "me/active-tenant"),
    }
)


def is_tenantless_route(method: str, path: str) -> bool:
    """True when ``method path`` resolves to a route in :data:`TENANTLESS_ROUTES`.

    Matched through the same pattern resolver as permissions, so a path that only
    shares a prefix (``invitations/accept/x``) does not qualify.
    """
    matched = _match_route(method, path)
    return matched is not None and matched in TENANTLESS_ROUTES


#: HTTP method -> Cedar action verb for routes whose action is inferred from the
#: method rather than declared in :data:`ROUTE_AUTH_SPECS`.
HTTP_METHOD_ACTIONS: dict[str, str] = {
    "GET": "read",
    "POST": "create",
    "PUT": "update",
    "PATCH": "update",
    "DELETE": "delete",
}


def is_self_profile_route(method: str, path: str) -> bool:
    """True when the authorizer evaluates this route against the caller's own UserProfile.

    Three families act on the caller's own state rather than on a tenant resource:
    every ``/me`` route, the permission-less notification self-service routes (a
    notification is delivered only to its recipient), and the tenantless bootstrap
    routes (accepting your own invitation). The authorizer sends all three to Cedar
    as ``MediaLake::UserProfile`` with ``resource_id = principal``.
    """
    segments = path.strip("/").split("/")
    first = segments[0] if segments and segments[0] else ""
    if first == "me":
        return True
    required = get_required_permission(method, path)
    if first == "notifications" and required is None:
        return True
    return is_tenantless_route(method, path)


def self_profile_action(method: str) -> str:
    """The Cedar action for a self-profile route: ``read`` for GET, ``update`` otherwise.

    The policy store schema declares ``UserProfile`` for the ``read`` and ``update``
    actions only, and a STRICT store rejects any other action against it with a
    ValidationException, which the authorizer turns into a DENY. Mapping POST to
    ``create`` and DELETE to ``delete`` therefore denied every self-service mutation
    (adding a favourite, switching tenant, accepting an invitation, dismissing a
    notification). Every write the caller makes to their own state is an update of
    their profile, so that is the action Cedar is asked about.
    """
    return "read" if HTTP_METHOD_ACTIONS.get(method.upper()) == "read" else "update"


#: The identity a platform function reads release flags as. Every role in a stack that
#: deploys after the API is bound to it (``infra/constants/_services/service_identity.py``,
#: ``ServiceIdentity.RELEASE_FLAGS_READER``), and ``shared_utilities.release_flags`` names
#: it in ``X-Source-Service``. An infra test pins the three spellings.
RELEASE_FLAGS_READER_SERVICE = "release-flags-reader"
#: The one route that identity may call.
RELEASE_FLAGS_READ_ROUTE: tuple[str, str] = ("POST", "config/ofrep/v1/evaluate/flags")


def release_flags_reader_may_call(method: str, path: str) -> bool:
    """Whether ``release-flags-reader`` may call this route: the flag read, nothing else.

    The identity is bound to nearly every role of the deployment, so it must be worth
    exactly one route. Its ceiling is empty, which already refuses every route that asks
    for a capability. This closes the rest: the permission-less routes are open to any
    caller who is signed in, and most of them act for a person.
    """
    return (method.upper(), path.strip("/")) == RELEASE_FLAGS_READ_ROUTE


def get_required_permission(method: str, path: str) -> str | None | Literal["NOT_FOUND"]:
    """Look up the required permission for a route.

    Tries an exact match first, then progressively replaces path segments
    (right-to-left) with ``*`` to find a wildcard pattern match.

    Args:
        method: HTTP method (e.g. ``"GET"``, ``"POST"``).
        path: Resource path **without** leading slash or stage prefix
              (e.g. ``"teams/abc123/members"``).

    Returns:
        * The permission string if a matching route requires one.
        * ``None`` if the route exists but needs no permission check.
        * The literal ``"NOT_FOUND"`` if no route matches.
    """
    matched = _match_route(method, path)
    if matched is None:
        return "NOT_FOUND"
    return ROUTE_PERMISSIONS[matched]


def get_route_auth(method: str, path: str) -> tuple[RouteAuthSpec, str] | None:
    """Look up a route's DECLARED authorization spec and bind its resource id.

    Declared-route authorization:
    when the matched route pattern has an entry in :data:`ROUTE_AUTH_SPECS`, the
    Cedar resource entity type, instance id (the pattern wildcard named by
    ``resource_param``), and actionId come from the DECLARATION — never from
    first-segment inference.

    Returns:
        ``(spec, resource_id)`` for a declared route, or ``None`` when the route
        is undeclared (callers fall back to the legacy noun inference) or the
        declared wildcard cannot be bound (fail to legacy, never to a wrong id).
    """
    matched = _match_route(method, path)
    if matched is None:
        return None
    spec = ROUTE_AUTH_SPECS.get(matched)
    if spec is None:
        return None
    # Bind the pattern's wildcard values from the concrete path.
    pattern_segments = matched[1].split("/")
    path_segments = path.strip("/").split("/")
    if len(pattern_segments) != len(path_segments):
        # Exact-match keys always align; defensive for malformed input.
        return None
    if spec.resource_param is None:
        # A capability-level decision: no instance is named, so bind ``*``.
        return spec, "*"
    wildcard_values = [s for p, s in zip(pattern_segments, path_segments, strict=True) if p == "*"]
    if spec.resource_param >= len(wildcard_values):
        # The declaration names a wildcard the pattern does not have — a table
        # authoring bug, locked by the declared-route guardrail. Do NOT fall
        # back to legacy inference: that would evaluate a DIFFERENT action, so
        # the `upload` carve-out and UploadTargetAccessPolicy allow-list would
        # both be bypassed and a grant-less in-tenant member could be permitted.
        # Keep the declared path with an unbindable id so AVP still evaluates
        # the upload action and denies.
        return spec, "*"
    return spec, wildcard_values[spec.resource_param]


def _match_route(method: str, path: str) -> tuple[str, str] | None:
    """Match a request to its most-specific route-table key.

    Single matcher shared by :func:`get_required_permission` and
    :func:`get_route_auth` so Tier-1 (capability) and Tier-2 (declared Cedar
    resource) always agree on WHICH route matched.

    Returns the ``(method, pattern)`` key, or ``None`` when no route matches.
    """
    method = method.upper()
    # Strip leading/trailing slashes for consistency
    path = path.strip("/")

    # 1. Exact match (most specific — a fully literal pattern always wins)
    key = (method, path)
    if key in ROUTE_PERMISSIONS:
        return key

    # 2. Structured segment-wise pattern match.
    #
    # Match the request path against every route pattern for this method where
    # a ``*`` in the pattern matches exactly one path segment. This correctly
    # resolves patterns with ANY number of wildcards (e.g.
    # ``tenants/*/delegation/*`` needs TWO wildcards) and — crucially — does
    # NOT depend on whether a segment value happens to collide with a literal
    # route keyword used elsewhere in the table. (The previous heuristic wrongly
    # kept a segment literal if its value appeared anywhere in the table, so
    # ``tenants/{id}/delegation/branding`` failed to match
    # ``tenants/*/delegation/*`` because ``branding`` is a literal in
    # ``tenants/*/branding`` — fail-closed DENY of a valid route.)
    #
    # Among the patterns that match, pick the MOST SPECIFIC one: fewest
    # wildcards first, then the one whose leftmost segments are literal (a
    # literal segment out-ranks a ``*`` at the same position). This preserves
    # precedence like ``entities/types`` (0 wildcards) beating ``entities/*``.
    path_segments = path.split("/")
    n = len(path_segments)

    best_key: tuple[str, str] | None = None
    best_rank: tuple[int, tuple[int, ...]] | None = None
    for route_method, pattern in ROUTE_PERMISSIONS:
        if route_method != method:
            continue
        pattern_segments = pattern.split("/")
        if len(pattern_segments) != n:
            continue
        if not _pattern_matches(pattern_segments, path_segments):
            continue
        # Rank: (#wildcards asc, then literal-positions preferred left-to-right).
        # For the tie-breaker we build a tuple where 0 = literal, 1 = wildcard
        # per position; the lexicographically smallest tuple has the leftmost
        # literals and therefore wins.
        wildcard_count = sum(1 for seg in pattern_segments if seg == "*")
        position_mask = tuple(1 if seg == "*" else 0 for seg in pattern_segments)
        rank = (wildcard_count, position_mask)
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best_key = (route_method, pattern)

    if best_key is not None:
        return best_key

    return None


def _pattern_matches(pattern_segments: list[str], path_segments: list[str]) -> bool:
    """True if a route pattern matches a path, ``*`` matching one segment.

    Assumes both have the same length (checked by the caller).
    """
    return all(p == "*" or p == s for p, s in zip(pattern_segments, path_segments, strict=True))
