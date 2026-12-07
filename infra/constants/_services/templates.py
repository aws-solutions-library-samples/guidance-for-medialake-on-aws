"""Templates service constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

from hydration import cached_hydrated_set


class _Hydrated:
    """Class attribute that reads one field of the hydrated set on first access.

    Lazy rather than computed at import: deriving the set parses every template manifest
    with `yaml`, and `constants` must stay importable by a bare interpreter (the
    model-artifact buildspecs import it before installing anything, and never touch
    templates). Access stays `TemplatesService.HYDRATED_PROMPTS`, so no caller changes;
    the derivation is cached, so the manifests are still parsed once per process.
    """

    def __init__(self, field_name: str) -> None:
        self._field = field_name

    def __get__(self, instance: object, owner: type) -> tuple:
        return getattr(cached_hydrated_set(), self._field)


# =============================================================================
# Templates Service Constants
# =============================================================================


class TemplatesService:
    """Templates Service constants — catalog, packaging, distribution, import."""

    # DynamoDB single table (logical base name; resolve with ResourceNames.table_name)
    TEMPLATES_TABLE = "templates"

    # Import jobs live on their own table, not on the catalog table.
    # The catalog is a library of immutable artifacts with a rebuildable read model;
    # jobs are high-churn mutable operational records with a TTL. Sharing one table
    # would put a Streams projector on job writes that no read model wants, and
    # would make the catalog's retention policy answer for job retention.
    TEMPLATE_IMPORTS_TABLE = "template-imports"

    # Retention for a *terminal* import job, in days. The number is a deferred
    # product + compliance decision (PRD OQ5); it is wired as configuration so
    # settling it is not a code change. The write *point* is not configurable:
    # `ttl` is stamped only at the terminal transition, so a job parked awaiting
    # human input never expires.
    IMPORT_JOB_TTL_DAYS = 90

    # TTL attribute name on the imports table.
    IMPORT_JOB_TTL_ATTRIBUTE = "ttl"

    # EventBridge event source
    EVENT_SOURCE = "media-lake.templates"

    # FGAC category for OpenSearch
    FGAC_CATEGORY = "templates"

    # OpenSearch read-model index (single index, doc_type discriminator)
    OPENSEARCH_INDEX = "ml-templates"

    # Shared artifacts bucket prefix (immutable published artifacts live here)
    ARTIFACTS_PREFIX = "templates/"

    # Per-domain Lambda layer name
    DOMAIN_LAYER = "domain-templates"

    @staticmethod
    def platform_capabilities() -> tuple[str, ...]:
        """Capabilities this deployment declares to the availability specification.

        **Derived from the authoritative deployed-domain list** rather than
        hand-written, so it cannot go stale when a domain is added or removed. A
        catalog entry may declare ``required_capabilities``; the templates API
        compares them against this set to answer the eligibility question.

        Undeclared is not the same as empty: the API treats a missing
        ``PLATFORM_CAPABILITIES`` as "cannot be verified" rather than reporting
        every requirement as missing, which is why this must actually be wired
        into the function environment for eligibility to be useful.
        """
        from constants._layers import LambdaLayers

        prefix = "domain-"
        return tuple(
            sorted(
                name.removeprefix(prefix)
                for name in LambdaLayers.DOMAIN_LAYER_NAMES
                if name.startswith(prefix)
            )
        )

    # ------------------------------------------------------------------
    # Hydration — DERIVED from the manifests, never pinned here (R6).
    #
    # A shipped template declares `spec.hydration.platform: true` to say every
    # deployment hydrates it, and `spec.hydration.auto: true` to say the version
    # is fit to hydrate unattended. `infra/hydration.py` walks the manifests and
    # picks the highest `platform: true` version per artifact. The four names
    # below are kept so the seeder, the hydration stack, the prompt seeder and
    # the entity-view constants read the derivation without changing.
    #
    # Per-version release notes live in each version's `release.yaml`, not here.
    # ------------------------------------------------------------------
    HYDRATED_PIPELINE_TEMPLATES: tuple[tuple[str, str], ...] = _Hydrated("pipelines")  # type: ignore[assignment]
    HYDRATED_PROMPTS: tuple[tuple[str, str], ...] = _Hydrated("prompts")  # type: ignore[assignment]
    HYDRATED_STARTER_PACKS: tuple[tuple[str, str], ...] = _Hydrated("starter_packs")  # type: ignore[assignment]
    HYDRATED_ENTITY_VIEWS: tuple[tuple[str, str], ...] = _Hydrated("entity_views")  # type: ignore[assignment]
    # How often the reconciliation sweep re-runs hydration for every declared entry.
    # One number, because it is two decisions that must agree: the
    # EventBridge rate AND the failure alarm's evaluation period — the alarm treats
    # missing data as breaching, so a period shorter than the cadence would alarm
    # between sweeps on a healthy deployment.
    HYDRATION_SWEEP_SCHEDULE_HOURS: int = 6
    # Default pipelines that exist only for social reframing / smart crop. A
    # deployment with ``reframe.enabled: false`` does not hydrate them (they stay in
    # the catalog): Social Reframe and Smart Crop Analyze run Elemental Inference or
    # the reframe render, and Batch Download only reacts to the renditions they make.
    REFRAME_PIPELINE_TEMPLATE_IDS: frozenset[str] = frozenset(
        {
            "social-reframe-pipeline",
            "smart-crop-analyze-pipeline",
            "batch-download-pipeline",
        }
    )

    # Destination lifecycle events that change whether an imported resource is still
    # live. One EventBridge rule per source, because a rule's pattern
    # cannot pair a source with only *its own* detail-types — a single combined rule
    # would match `media-lake.nodes` + `PipelineDeleted` and invoke the worker for
    # events that can never resolve.
    #
    # This is a **cost control, not the contract**: the authority is
    # `templates/domain/lineage.py::LIFECYCLE_EVENTS`, which the worker consults on
    # every invocation. Kept in step by an infra test that compares the two.
    #
    # Note that prompts and schemas *archive* rather than delete, and that a prompt can
    # be restored — liveness is not monotonically decreasing.
    LIFECYCLE_EVENT_SOURCES: dict[str, tuple[str, ...]] = {
        "media-lake.pipelines": ("PipelineDeleted",),
        "media-lake.nodes": ("NodeDeleted",),
        "media-lake.agents": ("AgentDeleted", "SkillDeleted"),
        "media-lake.prompts": ("PromptArchived", "PromptRestored"),
        # Every schema import creates a **block**, whose removal signal is the
        # block-level `BlockArchived`. Without it a tenant-archived imported block
        # stayed badged "imported" forever (orphaned schema imports).
        "media-lake.schema": ("BlockArchived",),
        # Entity views: removal for a published view is the ARCHIVE
        # lifecycle verb (delete stays draft-only), so archive is the removal
        # signal — the same shape as BlockArchived.
        "media-lake.entities": ("EntityViewArchived",),
    }

    # OpenSearch read-model document-type discriminator values
    DOC_TYPE_PACKAGE = "package"
    DOC_TYPE_RESOURCE = "resource"
    DOC_TYPE_INTERNAL_TEMPLATE = "internal_template"

    # Limits (per the technical specs)
    MAX_RESOURCES_PER_PACKAGE = 100
    MAX_DEPENDENCY_DEPTH = 10
    MAX_CONCURRENT_IMPORTS_PER_TENANT = 10
    MAX_INTERNAL_DRAFT_BYTES = 1 * 1024 * 1024  # 1 MB
    MAX_STANDALONE_ARTIFACT_BYTES = 5 * 1024 * 1024  # 5 MB
    MAX_PACKAGE_MANIFEST_BYTES = 1 * 1024 * 1024  # 1 MB

    class EventTypes:
        """Templates Service event detail-types (PascalCase)."""

        PACKAGE_PUBLISHED = "PackagePublished"
        STANDALONE_RESOURCE_PUBLISHED = "StandaloneResourcePublished"
        TEMPLATE_PUBLISHED = "TemplatePublished"
        IMPORT_STARTED = "ImportStarted"
        IMPORT_BINDINGS_REQUESTED = "ImportBindingsRequested"
        IMPORT_COMPLETED = "ImportCompleted"
        IMPORT_PARTIAL_FAILED = "ImportPartialFailed"
        IMPORT_FAILED = "ImportFailed"
        IMPORT_CANCELLED = "ImportCancelled"
        # Reserved for the deferred R19 deprecation follow-on
        TEMPLATE_VERSION_DEPRECATED = "TemplateVersionDeprecated"

    class SSMPaths:
        """SSM parameter paths for Templates Service resources."""

        @staticmethod
        def table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the templates table name."""
            return f"/{resource_prefix}/{environment}/templates/table-name"

        @staticmethod
        def table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the templates table ARN."""
            return f"/{resource_prefix}/{environment}/templates/table-arn"

        @staticmethod
        def imports_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the import-jobs table name."""
            return f"/{resource_prefix}/{environment}/templates/imports-table-name"

        @staticmethod
        def imports_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the import-jobs table ARN."""
            return f"/{resource_prefix}/{environment}/templates/imports-table-arn"

        @staticmethod
        def artifacts_bucket_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the shared artifacts bucket name used by templates."""
            return f"/{resource_prefix}/{environment}/templates/artifacts-bucket-name"

        @staticmethod
        def api_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the templates API Lambda ARN."""
            return f"/{resource_prefix}/{environment}/templates/api-lambda-arn"

        @staticmethod
        def publisher_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the templates publisher worker Lambda ARN."""
            return f"/{resource_prefix}/{environment}/templates/publisher-lambda-arn"
