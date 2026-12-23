"""Templates domain entities — pure Python (Pydantic ``InternalModel``), no AWS.

Canonical records persisted in the ``{prefix}-{env}-templates`` single table
(business attributes snake_case; structural ``PK``/``SK``/``GSI*`` keys are added
by the repository, not here). ``InternalModel.extra="ignore"`` drops structural
keys on ``model_validate(item)``.

Shapes follow.
``resource_logical_id`` on :class:`ResolvedResource` is the stable lineage anchor
 that import-time lineage capture resolves against.

"""

from __future__ import annotations

from typing import Any, Literal

from domain.manifests import (
    ModelRequirementDecl,
    NodeRequirementDecl,
    ResourceKind,
    VariableDecl,
    normalize_variable_decls,
)
from domain.partitions import scope_for_partition
from pydantic import Field, computed_field

from shared_utilities.models import InternalModel

__all__ = [
    "AvailabilityState",
    "ImportabilityState",
    "InternalTemplate",
    "Origin",
    "Package",
    "PackageRelease",
    "PublicationState",
    "ResolvedResource",
    "Scope",
    "StandaloneResourceRecord",
    "StandaloneResourceRoot",
    "TemplateVersion",
    "TenantAvailability",
    "TenantAvailabilityMode",
]

PublicationState = Literal["draft", "published", "deprecated"]
AvailabilityState = Literal["active", "hidden", "disabled", "region_blocked"]
ImportabilityState = Literal["importable", "warning_only", "blocked"]
Origin = Literal["external", "internal"]
Scope = Literal["tenant", "platform"]
TenantAvailabilityMode = Literal["all_tenants", "allow_tenants", "deny_tenants"]


class TenantAvailability(InternalModel):
    """Per-tenant availability targeting on an external catalog entry."""

    mode: TenantAvailabilityMode = "all_tenants"
    tenant_ids: list[str] = Field(default_factory=list)


class Package(InternalModel):
    """External package root record (global, not tenant-partitioned)."""

    package_id: str
    name: str
    description: str = ""
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    origin: Origin = "external"
    publisher: str = "medialake"
    publication_state: PublicationState = "published"
    availability_state: AvailabilityState = "active"
    tenant_availability: TenantAvailability = Field(default_factory=TenantAvailability)
    latest_release_version: str | None = None
    #: When the latest release was published (ISO 8601). Stamped by the publisher
    #: at the same instant as the release's own ``released_at`` and projected
    #: into the browse doc's ``released_at`` — the field the catalog's
    #: ``recent`` sort reads. Optional so roots written before it existed still
    #: validate; those entries carry no publish date and sort to the end.
    latest_released_at: str | None = None
    #: The artifact-root README: living, long-form documentation for the
    #: detail page. Replaced on every publish; never part of a release record.
    readme_markdown: str = ""
    resource_counts: dict[str, int] = Field(default_factory=dict)
    allowed_regions: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    required_integrations: list[str] = Field(default_factory=list)
    #: Names of variables an import of the latest release MUST be given a value for —
    #: derived requiredness (:func:`domain.manifests.effective_required`), so a
    #: no-default declaration counts whether or not it says ``required``.
    #:
    #: On the ROOT because the browse doc projects the root, and browse is where a user
    #: decides whether to open an entry at all. ``required_integrations`` was already
    #: here, so a listing could say "this needs a Slack credential" and could not say
    #: "this needs three bucket names" — the same blind spot, one level up from the
    #: detail read that reported no variables at all.
    required_variables: list[str] = Field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class ResolvedResource(InternalModel):
    """A package release's resolved reference to a standalone resource.

    ``resource_logical_id`` is the stable lineage anchor across releases.

    Both halves of the resolution are kept: ``declared_version_range`` is what the
    manifest asked for and ``resource_version`` is what it resolved to at publish
    time. Storing only the resolved version would make the provenance "declared range +
    resolved version" unanswerable after publish, and a reader could no longer
    tell a pinned dependency from a range that happened to resolve there. The
    node requirements already carried both (``declared_range`` /
    ``resolved_version``); resources did not.
    """

    resource_logical_id: str
    kind: ResourceKind
    standalone_resource_id: str
    resource_version: str
    #: Optional so releases published before this field existed still validate.
    declared_version_range: str | None = None


class PackageRelease(InternalModel):
    """Immutable external package release record."""

    package_id: str
    package_release_version: str
    publication_state: PublicationState = "published"
    availability_state: AvailabilityState = "active"
    importability_state: ImportabilityState = "importable"
    artifact_bucket: str = ""
    artifact_prefix: str = ""
    manifest_s3_key: str = ""
    source_repo_url: str | None = None
    source_commit_sha: str | None = None
    resolved_resources: list[ResolvedResource] = Field(default_factory=list)
    declared_node_version_ranges: dict[str, str] = Field(default_factory=dict)
    node_requirements: list[NodeRequirementDecl] = Field(default_factory=list)
    #: Self-hosted models the package's pipelines call; installed with the import.
    model_requirements: list[ModelRequirementDecl] = Field(default_factory=list)
    required_integrations: list[str] = Field(default_factory=list)
    resource_counts: dict[str, int] = Field(default_factory=dict)
    allowed_regions: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    min_platform_version: str | None = None
    #: The package's import policy, carried from the source manifest. It was
    #: previously parsed at publish and then **thrown away**, which made the rule
    #: "partial-package import is rejected" unenforceable at import time: the engine
    #: had no way to know a package said whole-package-only. Defaulted so releases
    #: published before the field existed still validate.
    import_policy_mode: str = "whole-package-only"
    #: ``require-bindings`` (the default) or ``none``. Read by the activation phase.
    activation_policy: str = "require-bindings"
    #: Provenance: from the version directory's release.yaml, never the
    #: clock. ``released_at`` is the API-boundary widening of the recorded date
    #: (``YYYY-MM-DDT00:00:00Z``). Governance (``created_at`` / ``updated_at``) is
    #: this environment's row and stays deploy-time.
    released_at: str = ""
    release_notes: str = ""
    change_kind: str = ""
    breaking: bool = False
    #: SHA-256 of the compiled release manifest — the third leg of the
    #: provenance triple (source commit, published-at, checksum). Standalone
    #: releases already carried one over their body snapshot; packages embed no
    #: bodies, so the manifest is the artifact whose integrity can be attested.
    manifest_checksum_sha256: str = ""
    #: Security-scan suppressions honoured at publish, each carrying its recorded
    #: justification. On the immutable release rather than only in the
    #: manifest so the decision survives exactly as long as the content it covers.
    security_suppressions_applied: list[dict[str, str]] = Field(default_factory=list)

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class StandaloneResourceRecord(InternalModel):
    """Immutable external standalone-resource release record (owns the body snapshot)."""

    standalone_resource_id: str
    resource_version: str
    name: str = ""
    kind: ResourceKind
    #: Which of the destination's create routes this release targets, where its kind
    #: offers more than one. ``None`` on releases published before the field existed;
    #: the planner resolves that to the kind's legacy route.
    variant: str | None = None
    origin: Origin = "external"
    description: str = ""
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    snapshot_s3_key: str = ""
    content_type: str = ""
    checksum_sha256: str = ""
    dependency_targets: list[dict[str, Any]] = Field(default_factory=list)
    #: Flat provider list, for the catalog's ``required_integration`` facet.
    required_integrations: list[str] = Field(default_factory=list)
    #: The per-node structure the import engine resolves against.
    #: Distinct from ``required_integrations``: that answers "which providers does this
    #: touch" for browse, this answers "which node needs which credential" for a park.
    node_requirements: list[NodeRequirementDecl] = Field(default_factory=list)
    #: The self-hosted models this release calls. Empty on releases published before
    #: the field existed.
    model_requirements: list[ModelRequirementDecl] = Field(default_factory=list)
    variables: list[VariableDecl] = Field(default_factory=list)
    #: Provenance: from the version directory's release.yaml, never the
    #: clock. ``released_at`` is the API-boundary widening of the recorded date
    #: (``YYYY-MM-DDT00:00:00Z``). Governance (``created_at`` / ``updated_at``) is
    #: this environment's row and stays deploy-time.
    released_at: str = ""
    release_notes: str = ""
    change_kind: str = ""
    breaking: bool = False
    #: Security-scan suppressions honoured at publish, each with its justification
    #: — durable alongside the body they cover.
    security_suppressions_applied: list[dict[str, str]] = Field(default_factory=list)
    #: Breaking changes against the predecessor that the author waived at publish,
    #: each with its reason (``TEMPLATE-035``) — durable alongside the body they cover.
    compatibility_waivers_applied: list[dict[str, str]] = Field(default_factory=list)

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class StandaloneResourceRoot(InternalModel):
    """External standalone-resource root record (stable metadata + availability)."""

    standalone_resource_id: str
    name: str
    kind: ResourceKind
    description: str = ""
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    origin: Origin = "external"
    publication_state: PublicationState = "published"
    availability_state: AvailabilityState = "active"
    tenant_availability: TenantAvailability = Field(default_factory=TenantAvailability)
    latest_release_version: str | None = None
    #: When the latest release was published — same contract as ``Package``.
    latest_released_at: str | None = None
    #: The artifact-root README: living, long-form documentation for the
    #: detail page. Replaced on every publish; never part of a release record.
    readme_markdown: str = ""
    allowed_regions: list[str] = Field(default_factory=list)
    required_integrations: list[str] = Field(default_factory=list)
    #: Names of variables an import of the latest release MUST be given a value for —
    #: derived requiredness (:func:`domain.manifests.effective_required`), so a
    #: no-default declaration counts whether or not it says ``required``.
    #:
    #: On the ROOT because the browse doc projects the root, and browse is where a user
    #: decides whether to open an entry at all. ``required_integrations`` was already
    #: here, so a listing could say "this needs a Slack credential" and could not say
    #: "this needs three bucket names" — the same blind spot, one level up from the
    #: detail read that reported no variables at all.
    required_variables: list[str] = Field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class InternalTemplate(InternalModel):
    """Tenant- or platform-authored internal template root record.

    Ownership authority is the **partition**, not a field:

    * ``owner_tenant_id`` is a materialized projection of ``PK``. The repository
      stamps it on read and ignores any incoming value on write, where the
      explicit partition argument is the single source of truth. It is not
      persisted, so there is nothing to drift.
    * ``scope`` is a **computed** field derived from that partition and is
      therefore not independently writable — passing ``scope=`` to the
      constructor is silently ignored (``extra="ignore"``). Route the write to
      the intended partition instead.

    ``authoring_tenant_id`` is the one piece of ownership information the partition
    *cannot* carry, and it is not redundant with ``owner_tenant_id``: a
    platform-scope template lands in the ``PLATFORM`` partition, so without this
    field the tenant whose admin authored it is unrecoverable — every
    platform-scope template in the deployment would look identically
    platform-originated. For a tenant-scope template the two agree, which is why
    the distinction is easy to miss until the first cross-tenant question is asked.
    """

    template_id: str
    name: str
    slug: str = ""
    description: str = ""
    domain: ResourceKind
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    origin: Origin = "internal"
    owner_tenant_id: str = ""
    #: Tenant whose admin authored this template. Provenance, not
    #: authority — it never widens or narrows who may read or write the record.
    authoring_tenant_id: str = ""
    current_version: str | None = None
    latest_version: str | None = None
    draft_present: bool = True
    # ``aliases`` (latest/stable) is reserved for the R18 follow-on; the
    # foundation only repoints ``latest`` implicitly on version publish.
    aliases: dict[str, str] = Field(default_factory=dict)
    is_deleted: bool = False
    #: Retirement provenance. A soft delete that records only
    #: the flag retains the record but not the decision, which is the half of
    #: "retained for audit" that anyone actually asks about later.
    deleted_at: str | None = None
    deleted_by: str | None = None
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str = ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def scope(self) -> Scope:
        """Derived from the owning partition — never independently written."""
        return scope_for_partition(self.owner_tenant_id)  # type: ignore[return-value]

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class TemplateVersion(InternalModel):
    """Immutable published version of an internal template.

    ``variables`` is stored as the author wrote it — a **name-keyed map** — because
    that is the shape ``normalize_variable_decls`` consumes and the shape a
    hand-authored template body reads naturally. It is *served* as a list, which is
    not cosmetic: the API camelCases response keys, and a variable name is
    user-authored data, so ``pipeline_name`` would be read back as
    ``pipelineName``. The transform is not reversible either — ``slack_channel_id_2``
    has no unique inverse — so a client that re-submitted what it read would rename
    every snake_case variable and leave the body substituting a token that no longer
    exists. Carrying the name as a *value* is what makes the round trip safe, and it
    is the same shape the import planner already emits.
    """

    template_id: str
    version: str
    domain: ResourceKind
    body_s3_key: str = ""
    variables: dict[str, Any] = Field(default_factory=dict)
    node_requirements: list[NodeRequirementDecl] = Field(default_factory=list)
    dependencies: list[dict[str, Any]] = Field(default_factory=list)
    is_breaking: bool = False
    #: Provenance: what changed and when, per version. For shipped
    #: (hydrated) templates these come from release.yaml; for in-app publishes
    #: from the authoring request. ``is_breaking`` is the same fact as
    #: ``breaking`` on the other families and is kept under that name here
    #: because the authoring API already speaks it.
    release_notes: str = ""
    released_at: str = ""
    change_kind: str = ""
    created_by: str = ""
    created_at: str = ""
    # Deprecation fields reserved for the R19 follow-on (never set by foundation).
    is_deprecated: bool = False
    deprecation_message: str | None = None
    deprecation_sunset: str | None = None

    def to_api_response(self) -> dict[str, Any]:
        data = self.model_dump(mode="json", exclude_none=True)
        data["variables"] = [
            decl.model_dump(mode="json", exclude_none=True)
            for decl in normalize_variable_decls(self.variables)
        ]
        return data
