"""Template manifest models — pure Python (Pydantic ``InternalModel``), no AWS.

Four manifest kinds, all ``api_version: medialake.templates/v1``:

* ``TemplatePackageSource`` / ``StandaloneResourceSource`` — authored in
  ``extensions/templates/`` (snake_case YAML/JSON). A package **references**
  standalone resources (``resource_ref`` + SemVer ``version_range``); it never
  embeds resource bodies.
* ``PublishedTemplatePackage`` / ``PublishedStandaloneResource`` — compiled at
  publish with SemVer ranges resolved to exact versions and body snapshots
  written to S3.

``build_source_manifest_schema()`` exports a combined JSON Schema (discriminated
on ``kind``) to ``docs/api/templates-manifests.schema.json`` for source-repo CI.

"""

from __future__ import annotations

import json
import re
from enum import StrEnum
from typing import Annotated, Any, Literal

import yaml
from domain.errors import InvalidManifestError
from domain.semver import parse_range
from pydantic import Field, TypeAdapter, field_validator, model_validator

from shared_utilities.models import InternalModel, SourceManifestModel

__all__ = [
    "API_VERSION",
    "DependencyDecl",
    "decode_resource_body",
    "JSON_CONTENT_TYPE",
    "YAML_CONTENT_TYPE",
    "DependencyEdge",
    "HydrationDecl",
    "IntegrationBindingDecl",
    "NodeRequirementDecl",
    "PackageAvailability",
    "PackageResourceRef",
    "PublishedStandaloneResource",
    "PublishedTemplatePackage",
    "RemovedResourceDecl",
    "ResourceKind",
    "SecuritySuppression",
    "StandaloneResourceSource",
    "TemplatePackageSource",
    "VariableDecl",
    "CompatibilityWaiver",
    "build_source_manifest_schema",
    "effective_required",
    "normalize_variable_decls",
    "parse_source_manifest",
]

API_VERSION = "medialake.templates/v1"

#: Dependency edge types (only depends_on/references constrain import order).
DependencyType = Literal["depends_on", "references", "composes", "compatible_with", "triggers"]


class ResourceKind(StrEnum):
    """Single-domain resource kinds supported by the foundation."""

    PIPELINE = "pipeline"
    NODE = "node"
    AGENT = "agent"
    PROMPT = "prompt"
    SCHEMA = "schema"
    #: Agent skills (the starter skill pack). The Agents service owns the
    #: registry, enablement and the provisioning scope-ceiling check; Templates
    #: only delivers the declared body through the same import engine.
    SKILL = "skill"
    #: Entity View Definitions (the seeded Default Entity Pages).
    #: The Entities service owns ``/entity-views``: validation against the
    #: ``contracts/entity-view-definition/`` schema, the SYSTEM-partition write
    #: fence, and the publish transaction. Templates only delivers the authored
    #: definition body through the same import engine, as the installer actor.
    ENTITY_VIEW = "entity-view"


# ---------------------------------------------------------------------------
# Shared sub-models
# ---------------------------------------------------------------------------


class SourceRef(SourceManifestModel):
    """Git source reference for lineage/explainability."""

    repo_url: str | None = None
    repo_path: str | None = None
    git_ref: str | None = None


class SourceGit(InternalModel):
    """Resolved git source (repo + commit) recorded on a published artifact."""

    repo_url: str | None = None
    commit_sha: str | None = None


class PackageAvailability(SourceManifestModel):
    """Declarative region/capability/platform gates evaluated at import time."""

    allowed_regions: list[str] = Field(default_factory=list)
    blocked_regions: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    required_services: list[str] = Field(default_factory=list)
    min_platform_version: str | None = None


class ImportPolicy(SourceManifestModel):
    """Package import policy (whole-package only; activation gating)."""

    mode: Literal["whole-package-only"] = "whole-package-only"
    activation: Literal["require-bindings", "none"] = "require-bindings"


class HydrationDecl(SourceManifestModel):
    """Whether this content is auto-hydrated into tenants at deploy.

    Declared **in the manifest**, not in deployment code, because the marker gates a
    *publish-time* validation: auto-hydrated content must be importable with nobody
    present — no integration bindings to resolve, no default-less variables to
    supply — or hydration parks mid-deploy waiting for a person who is not there.
    A marker held only in CDK constants cannot be seen by the publish gates, so the
    one rule that makes hydration safe would be enforced nowhere.

    Two facts, two flags (R6). ``auto`` is *fitness*: this version can be hydrated
    with nobody present (the publish-time no-park gate is enforced against it).
    ``platform`` is *selection*: every deployment hydrates this artifact, at its
    highest ``platform: true`` version. Selection used to live in CDK pin tuples
    that had to agree with these markers and were checked only at synth; now the
    manifest is the only declaration and CDK derives the set
    (``infra/hydration.py``). A selected version must be fit.
    """

    auto: bool = False
    platform: bool = False

    @model_validator(mode="after")
    def _selected_implies_fit(self) -> HydrationDecl:
        if self.platform and not self.auto:
            raise ValueError(
                "hydration.platform: true requires hydration.auto: true (a selected version must be fit to hydrate)"
            )
        return self


class SecuritySuppression(SourceManifestModel):
    """A recorded decision to suppress one security-scan finding.

    Suppression is per finding **name** and demands a justification long enough to
    actually be one — the point is that the decision is versioned in the manifest,
    reviewed with the content, and carried onto the published release record. An
    unexplained suppression is indistinguishable from a leaked secret someone
    silenced, which is worse than the finding.
    """

    finding: str = Field(min_length=1)
    justification: str = Field(min_length=10, max_length=1000)


class CompatibilityWaiver(SourceManifestModel):
    """A recorded decision that one derived contract change is not really public.

    The breaking-change gate (``domain.compat``) derives a resource's public contract
    from its body, which is right almost always and cannot know intent. A waiver names
    one change by its stable code — e.g. ``pipeline.products.removed:metadata:debug`` —
    and says why no consumer can depend on it. Like a security suppression it is
    versioned with the content and carried onto the release record.
    """

    change: str = Field(min_length=3)
    reason: str = Field(min_length=10, max_length=1000)


class RemovedResourceDecl(SourceManifestModel):
    """A ``resource_logical_id`` this release intentionally drops.

    A dropped logical id is not a manifest error — content is allowed to stop
    shipping something. It is, however, a **decision with a tenant-visible
    consequence**: every tenant already running that resource keeps it, and the
    update planner reports it as ``REMOVED_FROM_TEMPLATE`` — never deleting it,
    but no longer maintaining it either. That orphaning is exactly what
    an accidental drop and a deliberate one look like from the outside, so publish
    demands the author say which this is.

    The reason is carried onto nothing and read by a person: it is a versioned
    record, reviewed with the content, of why a live resource stopped being part of
    the entry. An unexplained drop is indistinguishable from a typo, which is the
    failure mode the whole declaration exists to catch.
    """

    logical_id: str = Field(min_length=1)
    reason: str = Field(min_length=10, max_length=1000)


class DependencyDecl(SourceManifestModel):
    """A declared dependency edge from a source manifest.

    ``ref`` is the logical id the resource's body uses for this dependency in
    ``{{ref:<ref>}}``. An import pulls the target in under that logical id, so the
    reference resolves to the target's runtime id whether the resource is imported on
    its own or as part of a package (``infra/plan_loader.expand_dependencies``).
    """

    type: DependencyType
    target: str
    version_range: str | None = None
    ref: str | None = Field(
        default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$"
    )


class IntegrationBindingDecl(SourceManifestModel):
    """A logical node integration requirement (never a secret value)."""

    ref: str
    provider: str
    auth_type: str
    required: bool = True
    required_scopes: list[str] = Field(default_factory=list)


class NodeRequirementDecl(SourceManifestModel):
    """A node integration requirement declared on a package/template.

    **Freeze at publish what publish can enumerate; resolve at import what is
    per-deployment (R8).** Resource ranges are frozen at publish because their
    candidates are this service's own registry. Node ranges are *not*: node
    candidates live in the target deployment's catalog, which publish has never
    queried, so ``version_range`` stays a range on the published artifact and is
    resolved when the pipeline is created — one version per node type — by
    ``pipelines/api/routes/_catalog.resolve_node_version_ranges``. A shipped body
    node's ``version`` is the tested floor; its default range is ``~version``
    (patches flow, minors are a release).
    """

    logical_node_ref: str
    node_type: str
    version_range: str
    integration_bindings: list[IntegrationBindingDecl] = Field(default_factory=list)


class ModelRequirementDecl(SourceManifestModel):
    """A self-hosted model some content needs (runtime-models).

    Declared on a package or on a standalone resource, beside ``node_requirements``,
    and planned the same way, but it is not a resource: there is no ``model`` resource
    kind, and an uninstall leaves the model (it is deployment-wide). The import plan
    gathers the declarations of everything it creates, merges them to one row per model
    (``domain.model_requirements``) and reports whether a matching model is installed;
    when the job finalizes, a missing one is installed (an out-of-range one upgraded)
    through the Models Service, and the outcome is recorded in the installation.
    ``model_id`` is the model package id (``extensions/models/<model_id>``) and
    ``version_range`` the semver range its installed version must satisfy.
    """

    model_id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,127}$")
    version_range: str = Field(min_length=1)

    @field_validator("version_range")
    @classmethod
    def _range(cls, value: str) -> str:
        try:
            parse_range(value)
        except (ValueError, InvalidManifestError) as exc:
            raise ValueError(f"version_range {value!r}: {exc}") from exc
        return value


class VariableDecl(SourceManifestModel):
    """A template/resource variable declaration."""

    name: str
    type: str = "string"
    required: bool = False
    default: Any | None = None
    description: str | None = None
    validation: dict[str, Any] | None = None
    enum: list[Any] | None = None
    #: **Which substitution surface this variable targets** (there are three:
    #: resource bodies, resource display names, and target references).
    #:
    #: Declared rather than inferred, because the two surfaces are not
    #: distinguishable from the body: a display-name variable leaves **no** body
    #: reference at all, so a lint that demands one rejects it, and a substituter
    #: that guesses applies every variable to the name. Every shipped pipeline
    #: declares ``pipeline_name`` this way — 18 of them — and each was previously
    #: correct only by accident.
    substitute_into: Literal["body", "display_name"] = "body"


def effective_required(decl: VariableDecl) -> bool:
    """Whether ``decl`` must have a value before an import can proceed.

    Requiredness is **derived**, never taken from ``required`` alone, because the
    two manifest shapes disagree about whether that field exists: resource
    manifests declare variables as a list with **no** ``required`` field, while an
    internal template version declares a name-keyed map that has one. Reading the
    field's default (``False``) as "optional" would make every variable in the
    entire external catalog optional — including UJ-1's ``pipeline_name``, whose
    committed copy reads "Required. No default — the import parks until this is
    supplied."

    The rule is a disjunction, not a fallback: required if declared required,
    **or** if it declares no default. That is what closes the named hole —
    there is no class of variable that is optional with no default, because such a
    variable has no defined substitution semantics (empty string? omit the key?
    leave the token?) and three compliant implementations would behave three ways.

    ``model_fields_set`` deliberately plays no part. It cannot: the publisher
    persists these with ``model_dump(exclude_none=True)``, so ``required`` is
    materialized as ``False`` on every stored variable and the "was it declared?"
    signal does not survive the round trip. Only ``required`` and the presence of
    ``default`` are reliable after persistence, and this rule uses only those.
    """
    return bool(decl.required) or decl.default is None


#: The YAML body content type. Authored bodies with long prose (prompt segments)
#: are far more readable as YAML block scalars than as JSON strings full of ``\n``.
YAML_CONTENT_TYPE = "application/yaml"
JSON_CONTENT_TYPE = "application/json"


class _StrictYamlLoader(yaml.SafeLoader):
    """``SafeLoader`` minus YAML 1.1's implicit coercions.

    A body is a document the DESTINATION interprets, so the decoder must hand over
    exactly what the author typed. Stock YAML resolves ``yes``/``no``/``on``/``off``
    to booleans, ``2026-01-01`` to a date, ``1_000`` to an int and ``0o17`` to
    octal — every one of which would silently rewrite a prompt's enum value, a
    slot default or a schema constant. Only the JSON-equivalent scalars resolve
    here: ``null``, ``true``/``false`` (lowercase, literal), integers and floats.
    Everything else stays a string, which is what JSON would have made it.
    """


# Drop every implicit resolver, then re-add the JSON-equivalent set.
_StrictYamlLoader.yaml_implicit_resolvers = {}
for _tag, _regexp, _first in (
    ("tag:yaml.org,2002:null", re.compile(r"^(?:~|null|Null|NULL|)$"), ["~", "n", "N", ""]),
    ("tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$"), ["t", "f"]),
    ("tag:yaml.org,2002:int", re.compile(r"^[-+]?(?:0|[1-9][0-9]*)$"), list("-+0123456789")),
    (
        "tag:yaml.org,2002:float",
        re.compile(
            r"^[-+]?(?:[0-9][0-9]*)?\.[0-9]+(?:[eE][-+]?[0-9]+)?$"
            r"|^[-+]?[0-9][0-9]*[eE][-+]?[0-9]+$"
            r"|^[-+]?\.(?:inf|Inf|INF)$|^\.(?:nan|NaN|NAN)$"
        ),
        list("-+0123456789."),
    ),
):
    for _ch in _first:
        _StrictYamlLoader.add_implicit_resolver(_tag, _regexp, [_ch])


def _load_strict_yaml(text: str) -> Any:
    """Parse one YAML document with :class:`_StrictYamlLoader`; refuse several."""
    docs = list(yaml.load_all(text, Loader=_StrictYamlLoader))  # noqa: S506 — SafeLoader subclass
    if len(docs) != 1:
        raise ValueError(f"expected exactly one YAML document, found {len(docs)}")
    return docs[0]


def decode_resource_body(body: bytes, content_type: str | None = None) -> Any:
    """Decode a stored resource body snapshot into what the destination should get.

    **One decoder, because two would disagree about what a body IS.** A resource
    declares its own `body.content_type`, and the publisher writes the snapshot
    under the matching extension — `body.json`, `body.yaml`, `body.txt` for
    anything else. Publish-time linting already made this distinction; the import
    task did not, calling `get_json` unconditionally, so **every prompt-kind
    resource was unimportable**: the read raised `Expecting value: line 1 column 1
    (char 0)` before substitution ever ran. Found live, not by the suites, because
    the test artifact fake served already-parsed objects and never exercised the
    decode.

    ``content_type`` decides the parse when the caller knows it (the manifest at
    publish, the release record at import/update/read):

    * ``application/yaml`` → a structure, via the coercion-free loader. YAML is
      how a prompt author gets block scalars instead of ``\n``-laden JSON strings,
      and the structure that comes out is byte-for-byte what JSON would have
      produced from the equivalent document. A document that is not a mapping or
      list is refused — a resource body is a structure, never a bare scalar.
    * ``application/json`` → JSON.
    * anything else, or unknown → the original sniff: JSON if it parses, text
      otherwise. YAML is deliberately NOT sniffed: a markdown body whose lines
      happen to look like ``key: value`` must stay text.

    An undecodable byte sequence still returns text (with replacement chars)
    rather than raising: a body that reached publish is a body the destination
    should get its own say about.
    """
    if content_type == YAML_CONTENT_TYPE:
        text = body.decode("utf-8")
        doc = _load_strict_yaml(text)
        if not isinstance(doc, dict | list):
            raise ValueError(
                f"an application/yaml body must be a mapping or a list, not {type(doc).__name__}"
            )
        return doc
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        if content_type == JSON_CONTENT_TYPE:
            raise
        return body.decode("utf-8", errors="replace")


def normalize_variable_decls(declared: Any) -> list[VariableDecl]:
    """Normalize either manifest variable shape into one ordered list.

    Accepts the resource-manifest **list** and the internal-template
    **name-keyed map**, and returns one model in a stable order so the two shapes
    are indistinguishable past this boundary. Names are taken verbatim — they are
    user-authored keys, never case-transformed.

    A map entry that is not itself a mapping is treated as a bare default value
    (``{"pipeline_name": "demo"}``), which is the shape a hand-written template
    body most often carries.
    """
    if not declared:
        return []

    if isinstance(declared, dict):
        out: list[VariableDecl] = []
        for name, spec in declared.items():
            if isinstance(spec, VariableDecl):
                out.append(spec.model_copy(update={"name": name}))
            elif isinstance(spec, dict):
                out.append(VariableDecl.model_validate({**spec, "name": name}))
            else:
                # Bare value ⇒ a declaration whose only content is its default.
                out.append(VariableDecl(name=name, default=spec))
        return out

    return [
        decl if isinstance(decl, VariableDecl) else VariableDecl.model_validate(decl)
        for decl in declared
    ]


# ---------------------------------------------------------------------------
# Source manifests (authored in extensions/templates/)
# ---------------------------------------------------------------------------


class PackageResourceRef(SourceManifestModel):
    """A package's reference to a standalone resource (never embeds the body)."""

    logical_id: str
    kind: ResourceKind
    resource_ref: str  # standalone_resource_id
    version_range: str
    dependencies: list[DependencyDecl] = Field(default_factory=list)
    #: The logical id this resource **used to have** in the prior release of the
    #: package (PRD OQ7).
    #:
    #: ``logical_id`` is the join key the update planner uses to decide that a
    #: tenant's live resource and a resource in the new release are *the same
    #: thing*. A silent rename therefore reads as a removal plus an addition: the
    #: planner leaves the live resource orphaned and creates a second one beside
    #: it. The rename is not detectable from the content — a renamed resource can
    #: point at the same ``resource_ref`` at the same version, or at a different
    #: one, and both are legitimate — so the author is the only party who knows,
    #: and this is the only channel for saying so.
    #:
    #: Declared here rather than as a package-level map because the statement
    #: belongs to the resource making it, and one prior id maps to exactly one new
    #: id: a declaration that collapsed two live resources into one would leave the
    #: planner with no answer about which runtime resource survives, so
    #: ``assert_logical_ids_stable`` refuses it.
    renamed_from: str | None = None


class PackageMetadata(SourceManifestModel):
    package_id: str
    name: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    category: str = ""
    publisher: str = "medialake"


class TemplatePackageSpec(SourceManifestModel):
    source: SourceRef = Field(default_factory=SourceRef)
    availability: PackageAvailability = Field(default_factory=PackageAvailability)
    import_policy: ImportPolicy = Field(default_factory=ImportPolicy)
    resources: list[PackageResourceRef] = Field(default_factory=list)
    #: Logical ids present in the prior release that this one deliberately drops.
    #: Empty on a first release and on any release that only adds or keeps
    #: resources; required for a drop (``assert_logical_ids_stable``).
    removed_resources: list[RemovedResourceDecl] = Field(default_factory=list)
    node_requirements: list[NodeRequirementDecl] = Field(default_factory=list)
    #: Self-hosted models the package's pipelines call. The import installs any that are
    #: missing, as it does for the models its resources declare themselves.
    model_requirements: list[ModelRequirementDecl] = Field(default_factory=list)
    hydration: HydrationDecl = Field(default_factory=HydrationDecl)
    security_suppressions: list[SecuritySuppression] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_models(self) -> TemplatePackageSpec:
        _assert_models_unique(self.model_requirements)
        return self


def _assert_models_unique(requirements: list[ModelRequirementDecl]) -> None:
    ids = [r.model_id for r in requirements]
    if dupes := sorted({i for i in ids if ids.count(i) > 1}):
        raise ValueError(f"model_requirements names {dupes} more than once")


class TemplatePackageSource(SourceManifestModel):
    """Source manifest for a package (``kind: TemplatePackage``)."""

    api_version: Literal["medialake.templates/v1"] = API_VERSION
    kind: Literal["TemplatePackage"] = "TemplatePackage"
    metadata: PackageMetadata
    spec: TemplatePackageSpec


class ResourceBodyRef(SourceManifestModel):
    """Path + content type of a standalone resource body (materialized to S3)."""

    content_type: str = Field(
        description=(
            "How the body file is decoded before substitution. `application/json` and "
            "`application/yaml` decode to a structure (YAML through a coercion-free loader: "
            "only null/true/false/ints/floats resolve, so `yes`, `on`, dates and `1_000` stay "
            "strings exactly as JSON would keep them); anything else is opaque text. Prompts "
            "are authored as `application/yaml` so long segment bodies are block scalars."
        )
    )
    path: str


class StandaloneMetadata(SourceManifestModel):
    standalone_resource_id: str
    name: str
    kind: ResourceKind
    #: Which of the destination's create routes this resource targets, where its
    #: kind offers more than one (``VARIANTS_BY_KIND``). A schema must say whether
    #: it is an ``entity-types``, ``asset-schemas``, ``segment-schemas``… — the
    #: Schema service derives scope and grain from the URL and its create body
    #: cannot carry them, so this declaration is the only channel that exists.
    #:
    #: Declared rather than inferred, and required at publish for a kind that has
    #: variants (``validate_variant_declaration``): the single hardcoded route it
    #: replaces silently mis-filed six of the seven schema types, and a defaulted
    #: field would reproduce exactly that.
    variant: str | None = None
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    category: str = ""


class StandaloneResourceSpec(SourceManifestModel):
    source: SourceRef = Field(default_factory=SourceRef)
    declared_version: str
    body: ResourceBodyRef
    variables: list[VariableDecl] = Field(default_factory=list)
    dependencies: list[DependencyDecl] = Field(default_factory=list)
    #: Per-node integration requirements, declared by the content that needs them.
    #:
    #: A standalone resource could not declare these, which meant a standalone pipeline
    #: whose nodes need credentials imported with **zero** binding requirements and so
    #: never parked — the resource landed configured against a binding nobody
    #: supplied. Packages and internal templates always had the field; only this plane
    #: was missing it, and the plane ships importable.
    #:
    #: Defaulted, so releases published before the field existed still validate — and
    #: an empty list is the honest answer for a resource whose nodes need nothing.
    node_requirements: list[NodeRequirementDecl] = Field(default_factory=list)
    #: The self-hosted models this resource calls. Any kind may declare them; today only
    #: pipelines do. An import gathers them over everything it creates, including what
    #: it pulls in as a dependency, so importing the resource on its own, or as another
    #: resource's dependency, installs what it needs. Defaulted, so releases published
    #: before the field existed still validate.
    model_requirements: list[ModelRequirementDecl] = Field(default_factory=list)
    hydration: HydrationDecl = Field(default_factory=HydrationDecl)
    security_suppressions: list[SecuritySuppression] = Field(default_factory=list)
    #: Breaking changes against the predecessor on the same compatibility line that
    #: the author declares are not public (``TEMPLATE-035`` otherwise).
    compatibility_waivers: list[CompatibilityWaiver] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_models(self) -> StandaloneResourceSpec:
        _assert_models_unique(self.model_requirements)
        return self


class StandaloneResourceSource(SourceManifestModel):
    """Source manifest for a standalone resource (``kind: StandaloneResource``)."""

    api_version: Literal["medialake.templates/v1"] = API_VERSION
    kind: Literal["StandaloneResource"] = "StandaloneResource"
    metadata: StandaloneMetadata
    spec: StandaloneResourceSpec


# ---------------------------------------------------------------------------
# Published manifests (compiled at publish; SemVer resolved, bodies snapshotted)
# ---------------------------------------------------------------------------


class ResolvedRefTarget(InternalModel):
    standalone_resource_id: str
    resource_version: str
    release_manifest_s3_key: str | None = None


class PublishedResolvedResource(InternalModel):
    logical_id: str
    kind: ResourceKind
    #: What the source manifest asked for, kept beside what it resolved to — the
    #: same pairing ``PublishedResolvedNode`` already carried.
    declared_range: str | None = None
    resource_ref: ResolvedRefTarget


class PublishedResolvedNode(InternalModel):
    """A package's node requirement as published: the *range*, never a pin.

    Nodes are resolved at import against the target deployment's catalog, so a
    published artifact carries no concrete node version — a pin here would make one
    artifact valid in exactly one catalog state. (The field that used to hold the
    range under the name ``resolved_version`` is gone; it was never a version.)
    """

    logical_node_ref: str
    node_type: str
    declared_range: str
    integration_bindings: list[IntegrationBindingDecl] = Field(default_factory=list)


class DependencyEdge(InternalModel):
    """A normalized dependency edge in a published package (``{from, to, type}``)."""

    # ``from`` is a Python keyword; alias keeps the published JSON shape.
    from_id: str = Field(alias="from")
    to: str
    type: DependencyType


class PublishedPackageMetadata(InternalModel):
    package_id: str
    package_release_version: str
    released_at: str | None = None
    source_git: SourceGit = Field(default_factory=SourceGit)


class PublishedPackageSpec(InternalModel):
    availability: PackageAvailability = Field(default_factory=PackageAvailability)
    resolved_resources: list[PublishedResolvedResource] = Field(default_factory=list)
    resolved_nodes: list[PublishedResolvedNode] = Field(default_factory=list)
    dependency_edges: list[DependencyEdge] = Field(default_factory=list)


class PublishedTemplatePackage(InternalModel):
    """Compiled package release manifest."""

    api_version: Literal["medialake.templates/v1"] = API_VERSION
    kind: Literal["PublishedTemplatePackage"] = "PublishedTemplatePackage"
    metadata: PublishedPackageMetadata
    spec: PublishedPackageSpec


class ResourceSnapshot(InternalModel):
    content_type: str
    body_s3_key: str
    checksum_sha256: str


class PublishedDependency(InternalModel):
    type: DependencyType
    target: str
    version_range: str | None = None
    resolved_version: str | None = None
    ref: str | None = None


class PublishedStandaloneMetadata(InternalModel):
    standalone_resource_id: str
    resource_version: str
    kind: ResourceKind
    #: Mirrors ``StandaloneMetadata.variant`` — frozen into the release, because
    #: routing is part of what a published version *means*.
    variant: str | None = None
    released_at: str | None = None
    source_git: SourceGit = Field(default_factory=SourceGit)


class PublishedStandaloneSpec(InternalModel):
    snapshot: ResourceSnapshot
    variables: list[VariableDecl] = Field(default_factory=list)
    dependencies: list[PublishedDependency] = Field(default_factory=list)
    model_requirements: list[ModelRequirementDecl] = Field(default_factory=list)


class PublishedStandaloneResource(InternalModel):
    """Compiled standalone resource release manifest (owns the body snapshot)."""

    api_version: Literal["medialake.templates/v1"] = API_VERSION
    kind: Literal["PublishedStandaloneResource"] = "PublishedStandaloneResource"
    metadata: PublishedStandaloneMetadata
    spec: PublishedStandaloneSpec


# ---------------------------------------------------------------------------
# Source manifest parsing + JSON Schema export (for source-repo CI)
# ---------------------------------------------------------------------------

SourceManifest = Annotated[
    TemplatePackageSource | StandaloneResourceSource,
    Field(discriminator="kind"),
]

_SOURCE_ADAPTER: TypeAdapter[Any] = TypeAdapter(SourceManifest)


def parse_source_manifest(data: dict[str, Any]) -> TemplatePackageSource | StandaloneResourceSource:
    """Validate a source manifest dict, dispatching on the ``kind`` discriminator."""
    return _SOURCE_ADAPTER.validate_python(data)


def build_source_manifest_schema() -> dict[str, Any]:
    """Return the combined JSON Schema for both source manifest kinds.

    Exported to ``docs/api/templates-manifests.schema.json`` so the source
    authoring repository can validate manifests against it in CI.
    """
    return _SOURCE_ADAPTER.json_schema()
