"""Which service identities each stack's roles may act as (signed service identity).

A service-to-service call proves its caller with a presigned
``sts:GetCallerIdentity``; the custom authorizer redeems it for the caller's IAM
role and reads the role's ``medialake:service-ids`` tag to learn which
``SERVICE#{id}`` records (capability ceilings) that role may act as. This module
is where those tags come from for every CloudFormation-created role:

- :data:`ServiceIdentity.BY_STACK` — every IAM role created in the stack carries
  the stack's ids (tagged in ``infra/app.py``'s per-stack tag loop). The stack is the
  service boundary: a domain's Lambdas may act as the domain's identities, and no
  other domain's.
- :data:`ServiceIdentity.BY_OPENSEARCH_CATEGORY` — the shared OpenSearch category
  roles live in ``DataPlaneStack`` but run the owning domain's Lambdas, so each is
  tagged with the ids of the stack that uses it.

Per-pipeline and per-connector roles are created at runtime by their
provisioners and bound by their ``ManagedBy``/``TenantId`` tags instead (a
tenant's ``pipeline-node`` / ``pipeline-trigger`` / ``connector-worker``); they
never carry this tag.

Adding a caller: give its stack (or category) the id here and seed the id's
ceiling in ``ApiStack._seed_service_registry``. A stack absent from the map has
roles that act as nothing — fail closed.
"""

from __future__ import annotations


class ServiceIdentity:
    """Role-tag bindings for the custom authorizer's IAM strategy."""

    #: IAM role tag the authorizer reads (space-separated service ids).
    SERVICE_IDS_TAG = "medialake:service-ids"

    #: Stack class name → the service ids its roles may act as.
    BY_STACK: dict[str, tuple[str, ...]] = {
        # agents-run-contract: both AgentCore runtimes (the interface agent's and the
        # nested LangGraph runtime's roles) posting a run's C2 context and events.
        # agents-runtime was retired with the old gateway interceptor.
        "AgentsServiceStack": ("agents-api", "agents-run-contract"),
        # assets-roots-reconciler: the storage-root reconciler runs on the shared
        # asset-event-workers role, so it is bound stack-wide rather than per role.
        "AssetServiceStack": ("asset-service", "assets-roots-reconciler", "assets-service"),
        "CollectionsServiceStack": ("collections-service",),
        "ConfigServiceStack": ("config-api",),
        "ConnectorServiceStack": ("connector-worker", "connectors-service"),
        "EntityServiceStack": (
            "entities-erasure-worker",
            # person-faces the identity review apply worker re-reads a decided
            # identity.proposal review before applying it (ceiling: reviews:read).
            "entities-identity-review-apply",
            "entities-rollup-worker",
            "entities-seed",
            "entity-service",
        ),
        "IndexServiceStack": ("index-service",),
        "IntegrationServiceStack": ("integrations-service",),
        "ModelsServiceStack": ("models-api",),
        "NodesServiceStack": ("nodes-api",),
        "NotificationsApiServiceStack": ("notifications-service",),
        "NotificationsStack": ("notifications-service",),
        "PermissionsServiceStack": ("permission-service",),
        "PipelineHydrationStack": ("pipeline-hydration",),
        "PipelinesServiceStack": ("pipelines-api",),
        "PlatformConsoleServiceStack": ("platform-observability",),
        "PromptsServiceStack": ("prompts-api",),
        "ReviewServiceStack": ("reviews-service",),
        "SearchServiceStack": ("search-service",),
        "TeamsServiceStack": ("teams-service",),
        "TemplatesServiceStack": ("pipeline-hydration", "templates-service"),
        "UploadsServiceStack": ("uploads-service",),
        # me-service was retired on main (ApiStack.RETIRED_SERVICES): the Me service makes
        # no cross-service calls, and the /me tenant routes moved to the Users Lambda.
        "UsersServiceStack": ("users-service",),
    }

    #: Single roles bound NARROWER than their stack (construct id of the Lambda →
    #: the ids its role may act as). The role's own tag replaces the stack-wide one
    #: (applied at :data:`ROLE_TAG_PRIORITY`), so the role acts as exactly these ids
    #: and the rest of the stack never acts as them. Use it when one Lambda of a
    #: stack needs an identity the others must not hold.
    BY_ROLE: dict[str, tuple[str, ...]] = {
        # AssetServiceStack's media Lambda: the signed range read behind a
        # live-source playlist (POST /connectors/{id}/sources/{ref}/read).
        "MediaApiFn": ("media-service",),
    }

    #: CDK tag priority for a :data:`BY_ROLE` tag — above the default (100) the
    #: per-stack tag is applied with, so the role's own value wins.
    ROLE_TAG_PRIORITY: int = 200

    #: The only services that may name a human actor with ``X-On-Behalf-Of-User``.
    #: ``collections-service`` does so to run a type's pipeline action as the caller
    #: (``POST /pipelines/{id}/executions``); its ceiling holds ``pipelines:execute`` for that.
    #: Everything else acting for a user would be a service asserting a person it
    #: never authenticated. (The AgentCore Gateway no longer calls as a service: its
    #: actor comes from the run, through ``GatewayClientStrategy``.) Tenant-scoped
    #: runtime roles (pipeline nodes, triggers, connector workers) can never assert an
    #: actor, whatever this set says.
    #: ``collections-service`` acts for the calling user to start pipelines (collection actions).
    #: ``search-service`` does so for the ``collectionId`` filter: it asks Collections whether
    #: the searching user may read the collection (``GET /collections/{id}``).
    ON_BEHALF_OF_SERVICES: frozenset[str] = frozenset(
        {"templates-service", "collections-service", "search-service"}
    )

    #: The S3 connector version whose Worker sends the identity proof. The
    #: service-identity migration upgrades Workers on the same major line below it.
    #: 4.1.0: 4.0.0 (the first version that declares its settings; older versions
    #: can no longer be deployed) with the trigger-output/3 envelope. 4.1.1 is 4.1.0
    #: with main's 3.5.1 ETag fix. 4.2.0 is 4.1.1 with main's 3.6.0 (storage root and
    #: key, the only Location shape the asset service accepts) and 3.7.0 (the caller
    #: proof). 4.3.0 is 4.2.0 with main's in-place 3.7.0 object-version work, and is the
    #: target. The connector settings migration (which runs first) moves every Worker
    #: onto it.
    MIGRATION_S3_TARGET_VERSION: str = "4.3.0"

    #: Bump to re-run the migration on environments that already completed it.
    MIGRATION_REVISION: str = "1"

    #: OpenSearch FGAC category (``DataPlaneStack``) → the stack whose Lambdas run as it.
    BY_OPENSEARCH_CATEGORY: dict[str, str] = {
        "agents": "AgentsServiceStack",
        "assets": "AssetServiceStack",
        "collections-api": "CollectionsServiceStack",
        "collections-erasure": "CollectionsServiceStack",
        "collections-indexer": "CollectionsServiceStack",
        "collections-path-rewrite": "CollectionsServiceStack",
        "collections-purge": "CollectionsServiceStack",
        "collections-saved-match": "CollectionsServiceStack",
        "connectors": "ConnectorServiceStack",
        "console": "PlatformConsoleServiceStack",
        "entities": "EntityServiceStack",
        "indexes-reconcile": "IndexServiceStack",
        "models": "ModelsServiceStack",
        "nodes": "NodesServiceStack",
        "pipelines": "PipelinesServiceStack",
        "reviews": "ReviewServiceStack",
        "search": "SearchServiceStack",
        "search-mapping": "SearchServiceStack",
        "search-saved-match-backfill": "SearchServiceStack",
        "search-saved-match-register": "SearchServiceStack",
        "search-saved-match-reregister": "SearchServiceStack",
        "search-saved-match-evaluate": "SearchServiceStack",
        "search-saved-match-erasure": "SearchServiceStack",
        "templates": "TemplatesServiceStack",
    }

    @classmethod
    def ids_for_stack(cls, stack_class_name: str) -> tuple[str, ...]:
        return cls.BY_STACK.get(stack_class_name, ())

    @classmethod
    def ids_for_category(cls, category_name: str) -> tuple[str, ...]:
        stack = cls.BY_OPENSEARCH_CATEGORY.get(category_name)
        return cls.ids_for_stack(stack) if stack else ()

    @classmethod
    def tag_value(cls, service_ids: tuple[str, ...]) -> str:
        """The tag value: sorted, space-separated (IAM tag values allow spaces)."""
        return " ".join(sorted(set(service_ids)))
