"""Response models for the Nodes Service API.

Pydantic response models extending BaseResponse that serialize domain models
to API-safe camelCase JSON. These form Layer 3 of the three-layer defense
against DynamoDB key leakage. All models use extra="ignore" (inherited from
BaseResponse) to silently drop any unexpected fields.
"""

from __future__ import annotations

from domain.models import NodeDefinition, NodeVersion, OutdatedNodeInfo, ValidationResult

from shared_utilities.compute_sizing import describe_compute
from shared_utilities.models import BaseResponse


class NodeSummaryResponse(BaseResponse):
    """Compact response for list endpoints — maps from NodeDefinition domain model."""

    # EXCLUDED: PK, SK, GSI keys, entityType — never in response
    node_id: str
    category: str
    title: str
    #: The newest version's one-line summary.
    summary: str = ""
    description: str = ""
    #: ``{locale: {text path: string}}``: the title, summary, description and port text.
    summary_translations: dict = {}
    icon: str = ""
    latest_version: str = ""
    deprecated: bool = False
    deprecation_message: str | None = None
    execution_pattern: str = ""
    tags: list[str] = []
    connections: dict | None = None
    updated_at: str = ""

    @classmethod
    def from_domain(cls, node: NodeDefinition) -> NodeSummaryResponse:
        """Create response from NodeDefinition domain model."""
        return cls.model_validate(node, from_attributes=True)


class NodeVersionResponse(BaseResponse):
    """Full response for detail/version endpoints — maps from NodeVersion domain model."""

    # EXCLUDED: PK, SK, GSI keys, entityType — never in response
    node_id: str
    version: str
    runtime: str = ""
    category: str = ""
    title: str = ""
    summary: str = ""
    description: str = ""
    #: Ordered optional-field groups ``[{id, title}]``.
    sections: list[dict] = []
    #: ``{locale: {text path: string}}`` for the version's authored text.
    translations: dict = {}
    #: ``{locale: markdown}`` README translations, from the node record.
    readme_translations: dict = {}
    icon: str = ""
    execution_pattern: str = ""
    #: ``{type, default, options}``: the node's own sizing and what a step may choose,
    #: resolved from the stored block by ``compute_sizing``. ``None``
    #: for a node that runs no node code.
    compute: dict | None = None
    max_retries: int = 0
    artifact_path: str = ""
    connections: dict = {}
    #: The declared parameters — the one shape the canvas form renders from.
    parameters: list[dict] = []
    #: Derived from ``parameters`` at seed time; kept for client-side validation.
    config_schema: dict = {}
    iam_policy: dict | None = None
    migration_from: dict | None = None
    deprecated: bool = False
    deprecation_message: str | None = None
    #: The version to use instead of a retired one (``extensions/nodes/retired.yaml``).
    replaced_by: str | None = None
    created_at: str = ""
    #: Provenance from the version's release record: the day it was released
    #: and what changed. ``created_at`` above is when THIS environment first saw it.
    #: Without these on the response the version-history surface can only ever
    #: render a version number.
    released_at: str = ""
    release_notes: str = ""
    change_kind: str = ""
    breaking: bool = False
    #: Artifact-root README — long-form docs for the detail panel; from the definition.
    readme_markdown: str = ""
    #: What the node needs from the run's subject asset ({subject, accepts, ...}).
    #: The canvas reads it to offer ``{{subject.*}}`` references — only on a node
    #: that declares a subject, because nowhere else does the middleware resolve one.
    consumes: dict = {}
    #: Prompt variables the node fills itself ([{name, type, purpose}]).
    supplied_variables: list[dict] = []
    #: Pipeline-state declaration (manifest ``state``): scopes, slots and access.
    #: Pipeline validation reads it (PIPE_038, PIPE_040, PIPE_050, PIPE_051) and the canvas lists slots.
    state: dict = {}

    @classmethod
    def from_domain(
        cls,
        version: NodeVersion,
        definition: NodeDefinition | None = None,
    ) -> NodeVersionResponse:
        """Create response from NodeVersion domain model.

        When the owning ``NodeDefinition`` is supplied, definition-level
        deprecation (the admin PATCH flag) is overlaid onto the
        version record so catalog consumers (palette, pipeline validation)
        see one truthful ``deprecated`` bit.
        """
        response = cls.model_validate(version, from_attributes=True)
        response.compute = describe_compute(version.compute)
        if definition is not None:
            response.readme_markdown = definition.readme_markdown
            response.readme_translations = definition.readme_translations
        if definition is not None and definition.deprecated:
            response.deprecated = True
            # A version's own retirement message is more specific than the node's.
            response.deprecation_message = (
                response.deprecation_message or definition.deprecation_message
            )
        return response


class ValidationResultResponse(BaseResponse):
    """Response for POST /v1/nodes/{nodeId}/validate."""

    # EXCLUDED: PK, SK, GSI keys, entityType — never in response
    valid: bool
    errors: list[dict] = []

    @classmethod
    def from_domain(cls, result: ValidationResult) -> ValidationResultResponse:
        """Create response from ValidationResult domain model."""
        return cls(
            valid=result.valid,
            errors=[e.model_dump() for e in result.errors],
        )


class OutdatedNodeResponse(BaseResponse):
    """Response item for POST /v1/nodes/check-updates."""

    # EXCLUDED: PK, SK, GSI keys, entityType — never in response
    node_id: str
    current_version: str
    latest_version: str
    has_breaking_changes: bool = False
    # Deprecation flags — upgrade path for deprecated instances.
    deprecated: bool = False
    deprecation_message: str | None = None
    suggested_version: str | None = None

    @classmethod
    def from_domain(cls, info: OutdatedNodeInfo) -> OutdatedNodeResponse:
        """Create response from OutdatedNodeInfo domain model."""
        return cls.model_validate(info, from_attributes=True)
