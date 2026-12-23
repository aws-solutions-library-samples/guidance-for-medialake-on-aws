"""Schema service constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

# =============================================================================
# Schema Service Constants
# =============================================================================


class SchemaService:
    """Schema Service constants — type registry, versioning, and control plane."""

    # DynamoDB single table
    SCHEMA_TABLE = "schema"

    # EventBridge event source
    EVENT_SOURCE = "media-lake.schema"

    # Per-domain Lambda layer name
    DOMAIN_LAYER = "domain-schema"

    # ID prefixes
    ID_PREFIX_FIELD = "fld-"

    class EventTypes:
        """Schema Service event detail-types (PascalCase)."""

        #: A V2 block major became active, carrying the physical mapping it needs.
        #: Mirrored here because CDK cannot import the Lambda layer that owns the canonical
        #: registry; the pair is asserted equal by a test rather than trusted to stay in step.
        BLOCK_VERSION_PUBLISHED = "BlockVersionPublished"
        #: A block retired. Mirrored for the same reason; a consumer rule that does not name
        #: these keeps serving a block the Schema Service has already withdrawn.
        BLOCK_DEPRECATED = "BlockDeprecated"
        BLOCK_ARCHIVED = "BlockArchived"
        #: A block's MUTABLE presentation changed via PATCH — no new major.
        #: Mirrored for the same reason as the pair above: the entity-service
        #: rules must name it or an author's presentation edit reaches no
        #: entity surface until the next publish, silently.
        BLOCK_PRESENTATION_UPDATED = "BlockPresentationUpdated"
        #: A block's index-affecting settings changed in place. The content-index reconcile and
        #: the entity read plane subscribe; mirrored like the rest and asserted equal by a test.
        BLOCK_SETTINGS_UPDATED = "BlockSettingsUpdated"
        #: One major of a block retired. The entity type catalog demotes the type row's
        #: resolvable major on these, so its rule must name them.
        BLOCK_VERSION_DEPRECATED = "BlockVersionDeprecated"
        BLOCK_VERSION_ARCHIVED = "BlockVersionArchived"

    class ResolverRoutes:
        """Resolver-routing registry for the capabilities document.

        Fixed map of resolvable *kinds* → the platform service that resolves
        instances of that kind. Consumers (mention composer, agents-service,
        UI) MUST read the ``resolver`` block off the capabilities document —
        they never hardcode routing by type. Authors never invent new routes:
        every resolvable type falls into one of these two kinds.

        - ``entityType``   — one instance of the ``entity`` service resolves
                              every entity type (``#person:…`` / ``#org:…`` /
                              tenant-authored types). Endpoint template
                              carries ``type={name}`` so the type discriminator
                              lands in the query string, not the route, plus
                              ``q={value}`` for free-text candidate retrieval.
        - ``resourceFamily`` — asset & (dormant) collection resource families
                              are resolved by the ``search`` service (asset)
                              or defined-but-dormant (collection). Emitted as
                              ``resolver: null`` while collection is dormant.

        A registered kind with ``service=None`` is dormant and surfaces in the
        capabilities document without a resolver block — the UI can render the
        type as "defined-but-dormant" without exposing an unbacked endpoint.
        """

        # Kind labels (used verbatim in the capabilities document's ``kind``
        # field). PascalCase intentionally — this is the
        # wire shape, not a Python constant.
        KIND_ENTITY_TYPE = "entityType"
        KIND_RESOURCE_FAMILY = "resourceFamily"

        # The routing map. Each entry is (service, endpoint_template). A
        # value of ``None`` means "dormant" — the capabilities document omits
        # the resolver block (or sets it to null,) for that kind, but
        # still lists the type so consumers can render it as defined.
        #
        # Never keyed per *type* — keyed per *kind*, so `person`, `organization`
        # etc. all share ``entityType``. The document assembly code plugs the
        # specific type name into ``{type}`` at build time.
        #
        # Division of labor: template = candidate retrieval (free-text); the
        # composer verifies the matched key's field equality client-side —
        # never a silent first-hit guess. The ``{key}`` placeholder is
        # deliberately absent: the consumer endpoints (``GET /entities``
        # ``q``/``type``, ``GET /search`` ``q``) do free-text/multi-field
        # matching, so per-key precision is enforced by the frontend match
        # verification, not by a ``{key}={value}`` query param the endpoints
        # do not accept. (Media narrowing via keys remains a documented
        # mention-grammar concern; the search route's ``assetType`` param can
        # be adopted later without a contract change.)
        ROUTES: dict[str, dict[str, str] | None] = {
            KIND_ENTITY_TYPE: {
                "service": "entity",
                "endpointTemplate": "entities?type={type}&q={value}",
            },
            "asset": {
                "service": "search",
                "endpointTemplate": "search?q={value}",
            },
            # Collection is defined but dormant until the collections
            # workstream lands (AD addendum). ``None`` here → the doc
            # emits ``resolver: null``.
            "collection": None,
        }

    class SSMPaths:
        """SSM parameter paths for Schema Service resources."""

        @staticmethod
        def table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the schema table name."""
            return f"/{resource_prefix}/{environment}/schema/table-name"

        @staticmethod
        def api_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the schema API Lambda ARN."""
            return f"/{resource_prefix}/{environment}/schema/api-lambda-arn"
