"""Pydantic request models for the Templates Service API (camelCase wire).

All request bodies inherit ``BaseRequest`` (camelCase aliases, ``extra=forbid``,
whitespace-stripped). Responses are built from domain ``to_api_response()`` dicts
and serialized by ``json_response``/``paginated_response``.

"""

from __future__ import annotations

from typing import Any, Literal

# Re-exported: the catalog listing contract lives in the domain layer so
# ``infra.search_gateway`` (its only compiler) can consume it without importing api.
from domain.catalog_query import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    CatalogQuery,
    CatalogSort,
)
from domain.manifests import ResourceKind
from domain.models import TenantAvailabilityMode
from pydantic import Field

from shared_utilities.models import BaseRequest

__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "PRESERVE_OPAQUE_KEYS",
    "CatalogQuery",
    "CatalogSort",
    "CreateInternalTemplateRequest",
    "HydrateRequest",
    "IntegrationBindingBody",
    "NodeRequirementBody",
    "PublishPackageRequest",
    "PublishResourceRequest",
    "PublishVersionRequest",
    "SetAvailabilityRequest",
    "TenantAvailabilityBody",
    "UpdateAvailabilityRef",
    "UpdateAvailabilityRequest",
    "UpdateInternalTemplateRequest",
    "VariableDeclBody",
]

#: Response subtrees whose keys are opaque user data rather than schema fields. A
#: variable's ``default`` and its ``validation`` constraints come from a
#: hand-authored declaration, and camelCasing inside them hands the client a value
#: that no longer matches what gets substituted.
#:
#: Shared by every route that serves a variable declaration. Two surfaces render
#: the same declarations — the import envelope and the authoring version read — and
#: a key protected in one but not the other is a value that changes shape depending
#: on which endpoint you asked.
_PRESERVE_DECLARATION_KEYS = frozenset({"default", "validation", "enum"})

#: The update surface's opaque subtrees, for the same reason and a sharper one: these
#: are keyed by data the server does not own.
#:
#: * ``choices`` is keyed by ``resource_logical_id`` — an *author-chosen* identifier.
#:   Case-converting ``{"my_agent": "merge"}`` to ``{"myAgent": ...}`` means the value
#:   echoed back to the client no longer names a resource in the plan, and submitting
#:   it earns ``'myAgent' is not part of this update`` from ``_assert_choices_valid``.
#: * ``pre_update_snapshots`` is keyed by logical id *and* holds a verbatim copy of the
#:   pre-update resource body — the only thing an agent revert has to restore from
#: Rewriting ``model_id`` to ``modelId`` inside it corrupts the restore.
#: * ``before``/``after``/``base``/``theirs``/``target`` are field *values* lifted out of
#:   a tenant's live resource and an author's template. A value that happens to be an
#:   object is user data all the way down; the diff a reviewer is deciding on has to be
#:   the bytes that are actually in the resource.
_PRESERVE_UPDATE_KEYS = frozenset(
    {
        "choices",
        "pre_update_snapshots",
        "before",
        "after",
        "base",
        "theirs",
        "target",
    }
)

PRESERVE_OPAQUE_KEYS = _PRESERVE_DECLARATION_KEYS | _PRESERVE_UPDATE_KEYS


class VariableDeclBody(BaseRequest):
    """One authored variable declaration (the declaration surface).

    Mirrors :class:`domain.manifests.VariableDecl` at the API boundary so an
    authored declaration is *structurally checked when it is written* rather than
    when something tries to import it. ``BaseRequest`` forbids extra keys, which is
    the whole point: a misspelled ``enumm`` or ``requred`` would otherwise be
    dropped in silence and the author would believe a constraint exists that the
    import engine never sees. There is no later validation pass that would catch
    it — the draft is stored as authored and snapshotted verbatim at publish.

    ``required`` is what the author *declares*; whether a variable must be supplied
    before an import proceeds is derived by
    :func:`domain.manifests.effective_required`, which also treats
    "no default" as required. So a declaration is never silently optional.
    """

    type: str = "string"
    required: bool = False
    default: Any | None = None
    description: str | None = None
    validation: dict[str, Any] | None = None
    enum: list[Any] | None = None
    #: Which substitution surface the variable targets — declared, never inferred
    #: A display-name variable leaves no body reference at all, so it is
    #: indistinguishable from a typo unless the author says so.
    substitute_into: Literal["body", "display_name"] = "body"


class IntegrationBindingBody(BaseRequest):
    """A node's declared integration requirement — never a credential value."""

    ref: str = Field(..., min_length=1, max_length=255)
    provider: str = Field(..., min_length=1, max_length=255)
    auth_type: str = Field(..., min_length=1, max_length=64)
    required: bool = True
    required_scopes: list[str] = Field(default_factory=list)


class NodeRequirementBody(BaseRequest):
    """A per-node integration requirement for import-time resolution."""

    logical_node_ref: str = Field(..., min_length=1, max_length=255)
    node_type: str = Field(..., min_length=1, max_length=255)
    version_range: str = Field(default="*", min_length=1, max_length=64)
    integration_bindings: list[IntegrationBindingBody] = Field(default_factory=list)


class CreateInternalTemplateRequest(BaseRequest):
    """``POST /templates`` — create an internal template draft (one domain)."""

    name: str = Field(..., min_length=1, max_length=255)
    domain: ResourceKind
    description: str = Field(default="", max_length=2000)
    category: str = Field(default="", max_length=255)
    tags: list[str] = Field(default_factory=list)
    scope: str = Field(default="tenant", pattern="^(tenant|platform)$")


class UpdateInternalTemplateRequest(BaseRequest):
    """``PUT /templates/{id}`` — edit the draft body / metadata / variables."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    category: str | None = Field(default=None, max_length=255)
    tags: list[str] | None = None
    body: dict[str, Any] | None = None
    #: Name-keyed declaration map — the shape ``normalize_variable_decls`` and
    #: ``TemplateVersion.variables`` already speak, so publishing snapshots it
    #: without a translation step.
    variables: dict[str, VariableDeclBody] | None = None
    node_requirements: list[NodeRequirementBody] | None = None


class PublishVersionRequest(BaseRequest):
    """``POST /templates/{id}/versions`` — freeze the draft into a SemVer version."""

    version: str = Field(..., min_length=1)
    release_notes: str = Field(default="", max_length=2000)


class TenantAvailabilityBody(BaseRequest):
    """Per-tenant availability targeting payload."""

    mode: TenantAvailabilityMode = "all_tenants"
    tenant_ids: list[str] = Field(default_factory=list)


class SetAvailabilityRequest(BaseRequest):
    """``PUT /.../availability`` — set per-tenant availability targeting."""

    tenant_availability: TenantAvailabilityBody


class UpdateAvailabilityRef(BaseRequest):
    """One runtime reference: which resource, in which destination domain.

    Runtime coordinates rather than entry ids, deliberately: the caller holds a
    page of *resources* (pipelines, prompts), and letting it pass entry ids would
    invite it to keep template coordinates in its own store — the denormalisation
    the ownership rule forbids. Templates resolves its own lineage.
    """

    destination: str = Field(..., min_length=1, max_length=64)
    runtime_resource_id: str = Field(..., min_length=1, max_length=255)


class UpdateAvailabilityRequest(BaseRequest):
    """``POST /templates/update-availability`` — bulk currency for one page of references.

    Capped at 100: the largest catalog/list page, and the same ceiling the
    imported-entries batch read uses. A list bigger than a page is two calls.
    """

    refs: list[UpdateAvailabilityRef] = Field(..., min_length=1, max_length=100)


class HydrateRequest(BaseRequest):
    """``POST /templates/hydrate`` (IAM) — reconcile one entry into one tenant.

    Everything that identifies the operation is a **parameter of the call** —
    the target tenant, the entry, the version, the variables (never
    constants). Per-tenant hydration at provisioning is then a caller change,
    not a rewrite.

    One entry per call, deliberately: the supersede path observes and deletes
    synchronously, so the API timeout bounds one entry's worth of destination
    calls rather than a whole deploy's.
    """

    tenant_id: str = Field(..., min_length=1, max_length=128)
    plane: str = Field(..., pattern="^(internal_template|package|resource)$")
    entry_id: str = Field(..., min_length=1, max_length=255)
    version: str = Field(..., min_length=1, max_length=64)
    #: Keyed verbatim by variable name, exactly as a user submission.
    variables: dict[str, Any] = Field(default_factory=dict)


class ReleaseRecordBody(BaseRequest):
    """The release record a publish carries — the same shape as ``release.yaml``.

    Required on the IAM publish routes: a release without a date and notes is a
    deploy instant, which is the thing this contract removes.
    """

    released_at: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    change_kind: str = Field(..., pattern=r"^(feature|fix|dependency-bump|breaking)$")
    notes: str = Field(..., min_length=1, max_length=60_000)
    breaking: bool = False
    supersedes: str | None = None
    source_commit_sha: str | None = None
    pin_reason: str | None = None

    def to_record(self):
        from shared_utilities.release import parse_release_record

        return parse_release_record(
            {"api_version": "medialake.release/v1", **self.model_dump(exclude_none=True)}
        )


class PublishPackageRequest(BaseRequest):
    """``POST /packages/publish`` (IAM) — publish a built package release."""

    manifest: dict[str, Any]
    version: str = Field(..., min_length=1)
    available_resources: dict[str, list[str]] = Field(default_factory=dict)
    source_commit_sha: str | None = None
    release: ReleaseRecordBody
    readme_markdown: str = Field(default="", max_length=200_000)


class PublishResourceRequest(BaseRequest):
    """``POST /resources/publish`` (IAM) — publish a built standalone resource."""

    manifest: dict[str, Any]
    body_b64: str = Field(..., min_length=1)
    release: ReleaseRecordBody
    #: Artifact-root README; optional, replaces the root's on publish.
    readme_markdown: str = Field(default="", max_length=200_000)
