"""Per-tenant content index constants: names, FGAC rights, limits and alarm signals.

Each tenant gets ``assets_{t}_r001``, ``entities_{t}_r001`` and ``vectors_{t}_r001``,
created at RUNTIME by the indexes service's reconciler. So this module carries no index
body: it carries the names the deploy-time plane needs, which are the cluster setting that
refuses an auto-create in the four name prefixes, the FGAC patterns and rights of the
reconcile identity, and the metric names its alarms watch.

``NAME_PREFIXES`` mirrors ``shared_utilities.content_indexes.NAME_PREFIXES``, the runtime
source of truth. Infra cannot import the Lambda layer at synth, so the two are kept in
step by ``tests/test_content_index_grants.py``.
"""

from __future__ import annotations


class ContentIndex:
    """The per-tenant content index plane: deploy-time names, rights and signals."""

    # -----------------------------------------------------------------
    # Families and names (design 7.2)
    # -----------------------------------------------------------------

    FAMILY_ASSETS = "assets"
    FAMILY_ENTITIES = "entities"
    FAMILY_VECTORS = "vectors"

    FAMILIES: tuple[str, ...] = (FAMILY_ASSETS, FAMILY_ENTITIES, FAMILY_VECTORS)

    #: The families whose mapping is derived from Schema's block catalog. Vectors take
    #: no block field, so their reconciler reads no catalog.
    SCHEMA_DERIVED_FAMILIES: tuple[str, ...] = (FAMILY_ASSETS, FAMILY_ENTITIES)

    #: Segment documents live in ``assets_{t}`` and are reached through their own
    #: filtered aliases, so ``segments_`` is a name prefix without being a family.
    SEGMENTS = "segments"

    #: Every content index and alias name starts with one of these. None matches a kept
    #: shared index (``collections-0001``, ``vec-osm-*``), which is what lets the
    #: auto-create exclusions and the FGAC patterns use bare prefixes.
    NAME_PREFIXES: tuple[str, ...] = ("assets_", "segments_", "entities_", "vectors_")

    #: The name prefixes one family's indexes and aliases use.
    FAMILY_PREFIXES: dict[str, tuple[str, ...]] = {
        FAMILY_ASSETS: ("assets_", "segments_"),
        FAMILY_ENTITIES: ("entities_",),
        FAMILY_VECTORS: ("vectors_",),
    }

    @staticmethod
    def pattern(prefix: str) -> str:
        """``assets_*``: every revision and alias of one name prefix."""
        return f"{prefix}*"

    @staticmethod
    def read_alias_pattern(prefix: str) -> str:
        """``assets_*_read``: read aliases only, which is all the query path gets."""
        return f"{prefix}*_read"

    @classmethod
    def family_patterns(cls, family: str) -> list[str]:
        """Every pattern of a family; assets also covers its segment aliases."""
        return [cls.pattern(prefix) for prefix in cls.FAMILY_PREFIXES[family]]

    @classmethod
    def family_read_alias_patterns(cls, family: str) -> list[str]:
        """The read-alias patterns of a family."""
        return [cls.read_alias_pattern(prefix) for prefix in cls.FAMILY_PREFIXES[family]]

    @classmethod
    def all_patterns(cls) -> list[str]:
        """``assets_*``, ``segments_*``, ``entities_*``, ``vectors_*``."""
        return [cls.pattern(prefix) for prefix in cls.NAME_PREFIXES]

    # -----------------------------------------------------------------
    # The cluster setting (design 7.5)
    # -----------------------------------------------------------------

    AUTO_CREATE_INDEX_SETTING = "action.auto_create_index"

    #: ``-assets_*,-segments_*,-entities_*,-vectors_*,+*``. A write to a missing family
    #: index then fails with ``index_not_found`` and is parked instead of creating an
    #: index with dynamic mappings, and no late write can bring back a deleted tenant's
    #: index. Every other pattern keeps auto-create.
    AUTO_CREATE_INDEX = ",".join([*(f"-{p}*" for p in NAME_PREFIXES), "+*"])

    #: The provisioner's ``cluster_settings`` payload, applied as PERSISTENT settings in
    #: its first step and skipped when the live value matches.
    CLUSTER_SETTINGS: dict[str, str] = {AUTO_CREATE_INDEX_SETTING: AUTO_CREATE_INDEX}

    # -----------------------------------------------------------------
    # FGAC (design 7.8)
    # -----------------------------------------------------------------

    #: The one reconcile identity. The indexes service owns all three families, so one
    #: category covers the four prefixes.
    CATEGORY_INDEXES_RECONCILE = "indexes-reconcile"

    #: Create, read and write (which carry ``update_by_query`` and ``_reindex``), plus the
    #: narrow admin actions a run needs. Never ``manage`` (``indices:admin/*``).
    RECONCILE_ALLOWED_ACTIONS: tuple[str, ...] = (
        "create_index",
        "read",
        "write",
        "indices:admin/delete",
        "indices:admin/mapping/put",
        "indices:admin/mappings/get",
        "indices:admin/aliases*",
        # ``_cat/indices`` (``content_indexes.list_indexes``, the only enumerator erasure
        # has) issues ``indices:monitor/*`` sub-requests that the security plugin checks
        # against the index permissions, so ``cluster_monitor`` does not cover it.
        "indices_monitor",
        # ``update_by_query(slices="auto")`` first asks for the index's shard layout
        # (``_search_shards``). Without this the backfill is ACCEPTED, returns a task id,
        # and the task then dies with a security_exception that lands only in the task
        # document, so every sweep resubmitted it and no path ever reached ``ready``.
        "indices:admin/shards/search_shards",
    )

    #: What a document writer gets on its own family's indexes and aliases: read and
    #: write (``write`` carries ``delete_by_query`` and ``update_by_query``). Never
    #: ``create_index``: only the reconciler brings an index into being, so a write to a
    #: missing index fails ``index_not_found`` and is parked rather than creating one.
    WRITER_ALLOWED_ACTIONS: tuple[str, ...] = ("read", "write")

    #: ``cluster_monitor`` covers the capacity guard's reads (cluster settings with
    #: defaults, node stats, cluster health) and ``_tasks`` for a RUNNING task.
    RECONCILE_CLUSTER_PERMISSIONS: tuple[str, ...] = (
        "cluster_composite_ops",
        "cluster_monitor",
    )

    #: ``GET _tasks/{id}`` for a COMPLETED backfill is read back from the ``.tasks``
    #: index, which needs an index permission; FGAC answers a missing one with
    #: ``index_not_found``, which looks exactly like a lost task and made every sweep
    #: resubmit the backfill. Read only: the index holds task bookkeeping, not documents.
    RECONCILE_TASK_RESULT_PATTERNS: tuple[str, ...] = (".tasks",)

    # -----------------------------------------------------------------
    # The reconcile plane (design 7.4)
    # -----------------------------------------------------------------

    #: The EventBridge source the indexes service publishes on.
    EVENT_SOURCE = "media-lake.indexes"

    #: The detail type the reconciler publishes at the end of every run.
    RECONCILED_DETAIL_TYPE = "ContentIndexReconciled"

    #: The erasure acknowledgement it publishes after deleting a tenant's indexes.
    ERASED_DETAIL_TYPE = "TenantDataErased"

    #: The detail type of the owning domain's erasure ack, which releases index deletion.
    OWNER_ACK_DETAIL_TYPE = "TenantDataErased"

    #: Per family, ``(EventBridge source, ack domain)`` of the domain whose ack must precede
    #: the deletion of the family's indexes. Mirrors ``shared_utilities.tenant_index.
    #: ERASURE_OWNERS`` (a test pins the two). Vectors have no owner and erase at once.
    ERASURE_OWNERS: dict[str, tuple[str, str]] = {
        FAMILY_ASSETS: ("media-lake.assets", "assets"),
        FAMILY_ENTITIES: ("media-lake.entities", "entities"),
    }

    #: Detail types on ``media-lake.indexes`` that an indexer consuming the bus by source
    #: alone must not receive. Listed for the asset and entity indexers' rules.
    INDEXER_EXCLUDED_DETAIL_TYPES: tuple[str, ...] = (
        RECONCILED_DETAIL_TYPE,
        ERASED_DETAIL_TYPE,
    )

    #: One FIFO queue per family; ``MessageGroupId={family}#{tenant}`` makes runs for one
    #: (family, tenant) strictly serial. ``ManagedQueue`` adds the prefix, environment
    #: and ``.fifo`` suffix.
    QUEUE_NAMES: dict[str, str] = {
        FAMILY_ASSETS: "assets-reconcile",
        FAMILY_ENTITIES: "entities-reconcile",
        FAMILY_VECTORS: "vectors-reconcile",
    }

    #: The parked queue of the document indexers (design 7.5): a write that finds its
    #: index missing is parked and retried, and reaches the DLQ at the end of its window.
    #: Owned by the indexer's own stack (assets, entities), because the indexer is both
    #: its producer and its consumer, so there is one queue per INDEXER: a message only
    #: ever comes back to the code that parked it. Vectors park nothing.
    PARKED_QUEUE_NAMES: dict[str, str] = {
        "index-assets": "assets-index-parked",
        "index-segments": "assets-segments-index-parked",
        "index-entities": "entities-index-parked",
    }

    #: The periodic sweep over the family's ``CONTENTINDEX#{family}`` rows.
    SWEEP_INTERVAL_MINUTES = 15

    #: The sweep mode the router is invoked with (``tenant_index.SWEEP_MODE``).
    SWEEP_MODE = "sweep"

    #: ``MaximumConcurrency`` of the FIFO event-source mapping. Five is Lambda's floor.
    MAX_CONCURRENCY = 5

    #: Parked writes are retried for up to 24 h: 15 min visibility x 96 receives.
    PARKED_VISIBILITY_SECONDS = 900
    PARKED_MAX_RECEIVE_COUNT = 96

    # -----------------------------------------------------------------
    # Limits (design 7.6) and the deploy custom resource
    # -----------------------------------------------------------------

    #: ``index.mapping.total_fields.limit`` of every family index.
    TOTAL_FIELDS_LIMIT = 12000

    #: The fixed fields of a family's baseline (``contracts/indexes/{family}.baseline.json``)
    #: and the seeded system blocks' fields. What is left is the tenant's field budget.
    BASELINE_RESERVE: dict[str, int] = {FAMILY_ASSETS: 300, FAMILY_ENTITIES: 300}
    SYSTEM_RESERVE: dict[str, int] = {FAMILY_ASSETS: 400, FAMILY_ENTITIES: 200}

    @classmethod
    def tenant_field_budget(cls, family: str) -> int:
        """Fields a tenant's own blocks may add to one family's index (design 7.6)."""
        return cls.TOTAL_FIELDS_LIMIT - cls.BASELINE_RESERVE[family] - cls.SYSTEM_RESERVE[family]

    #: 70% of ``total_fields``: 8,400 mapped fields.
    FIELD_CAPACITY_ALARM_FRACTION = 0.7
    FIELD_CAPACITY_ALARM_THRESHOLD = int(TOTAL_FIELDS_LIMIT * FIELD_CAPACITY_ALARM_FRACTION)

    #: A ``CONTENTINDEX`` row in ``pending-schemas`` for more than 30 minutes.
    PENDING_SCHEMAS_ALARM_SECONDS = 30 * 60

    #: The oldest parked write worth an alarm before the 24 h window ends at the DLQ.
    PARKED_AGE_ALARM_SECONDS = 60 * 60

    #: The custom resource property carrying the baseline fingerprint, so a baseline
    #: change re-runs the deploy handler.
    FINGERPRINT_PROPERTY = "MappingFingerprint"

    # -----------------------------------------------------------------
    # Metrics and alarms
    # -----------------------------------------------------------------

    METRIC_NAMESPACE = "MediaLake/ContentIndex"

    @staticmethod
    def metric_service(family: str) -> str:
        """``assets-reconcile``: the reconciler's ``POWERTOOLS_SERVICE_NAME``."""
        return f"{family}-reconcile"

    #: The names the reconciler passes to ``metrics.add_metric``. A parity test asserts
    #: them against the worker's constants: an alarm on a series nothing writes sits in
    #: OK for ever with ``TreatMissingData.NOT_BREACHING``.
    METRIC_PENDING_SCHEMAS_AGE = "ContentIndexPendingSchemasAgeSeconds"
    METRIC_REFUSED_CAPACITY = "ContentIndexRefusedCapacity"
    METRIC_TOTAL_FIELDS_REFUSED = "ContentIndexTotalFieldsRefused"
    METRIC_MAPPED_FIELDS = "ContentIndexMappedFields"

    #: Every alarm this plane builds names this runbook in its description.
    RUNBOOK = "runbook-operations.md"

    @staticmethod
    def alarm_name(resource_prefix: str, environment: str, family: str, signal: str) -> str:
        """``{prefix}-{env}-{family}-index-{signal}``."""
        return f"{resource_prefix}-{environment}-{family}-index-{signal}"

    ALARM_PENDING_SCHEMAS = "pending-schemas"
    ALARM_PARKED_AGE = "parked-age"
    ALARM_FIELD_COUNT = "field-count"
    ALARM_TOTAL_FIELDS_REFUSED = "total-fields-refused"
    ALARM_REFUSED_CAPACITY = "refused-capacity"

    # -----------------------------------------------------------------
    # Environment variables
    # -----------------------------------------------------------------

    #: Which family a router, reconciler or deploy handler serves.
    ENV_FAMILY = "CONTENT_INDEX_FAMILY"
    #: The family's FIFO queue; the router sends, the reconciler consumes.
    ENV_QUEUE_URL = "RECONCILE_QUEUE_URL"
    #: The parked queue, on the indexer that parks.
    ENV_PARKED_QUEUE_URL = "PARKED_WRITES_QUEUE_URL"
