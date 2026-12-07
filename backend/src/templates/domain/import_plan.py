"""The import plan — one pure planner, shared by preview and the state machine.

An import plan answers four questions about a catalog entry, and answers them the
same way whether it was asked by a dry-run preview or by the state machine's own
plan state:

* **what gets created, in what order** — the resolved resources grouped into
  topological levels,
* **what the user still has to supply** — declared variables with derived
  requiredness,
* **what has to be bound** — the integration requirements the resolved nodes
  declare,
* and, composed by the caller, **whether this tenant may import it at all**
  (the availability specification's ``import`` verb).

**Why one function and not two.** The preview and the frozen plan state must
produce the *same* document, because the import journey states the creation order as a
commitment: a preview that promises an order the job then contradicts is worse
than no preview. Sharing a helper is not enough — the whole plan is one call, so
there is no seam where the two could diverge.

This module is **pure**. It takes already-loaded records (:class:`PlanSource`) and
returns a plan; it never reads DynamoDB, S3 or OpenSearch. ``infra/plan_loader.py``
is the adapter that builds a :class:`PlanSource`, and both the API route and the
task Lambda go through it — so the two callers share the *loading* as well as the
planning without the domain layer learning about AWS.

Nothing here is persisted by this module. The import job writes the plan onto the job
item once and immutably; a preview writes nothing at all.

"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from domain.dependency_graph import ORDERING_EDGE_TYPES, Edge, topological_levels
from domain.errors import InvalidManifestError
from domain.import_state import CreateStatus, RollbackStatus
from domain.manifests import (
    IntegrationBindingDecl,
    ModelRequirementDecl,
    NodeRequirementDecl,
    VariableDecl,
    effective_required,
    normalize_variable_decls,
)
from domain.semver import satisfies

__all__ = [
    "DESTINATION_BY_KIND",
    "LEGACY_VARIANT_BY_KIND",
    "MAX_RESOURCES_PER_PACKAGE",
    "VARIANTS_BY_KIND",
    "EntryRef",
    "ImportPlan",
    "PlanResourceInput",
    "PlanSource",
    "PlannedModelRequirement",
    "plan_model_requirements",
    "PlannedBinding",
    "PlannedResource",
    "PlannedVariable",
    "build_plan",
    "declared_variable_surface",
    "destination_for_kind",
    "initial_resource_states",
    "kind_has_variants",
    "resolve_variant",
    "variable_surface",
]

#: Hard ceiling on a package's resource count. This is the number the single-item
#: job budget and the execution-history budget are both sized against, so it is
#: enforced at plan time — the one point before which nothing has been created and a
#: refusal is free.
#:
#: The same number also appears in ``infra/constants/_services/templates.py`` for
#: the stack's own sizing. The two cannot import each other (the Lambda has no
#: access to the CDK package), so this is a deliberate duplication and **this copy
#: is the enforcement point**.
#:
#: Exceeding it raises ``TEMPLATE-004`` (nonconformant manifest) rather than a new
#: code: the closed catalog reserves new codes for net-new *operations*, and an
#: oversized package is a conformance failure on an existing one. It is also
#: really a publish-time gate — enforcing it here catches content published before
#: the gate existed, which is the only way an oversized package can reach a plan.
MAX_RESOURCES_PER_PACKAGE = 100

#: Which domain owns creation for each resource kind. Closed, because
#: :class:`~domain.manifests.ResourceKind` is closed — a new kind needs a
#: destination before it can be imported, and discovering that at create time
#: means discovering it after the job has started.
DESTINATION_BY_KIND: Mapping[str, str] = {
    "pipeline": "pipelines",
    "node": "nodes",
    "agent": "agents",
    "prompt": "prompts",
    "schema": "schemas",
    "skill": "skills",
    "entity-view": "entity-views",
}


def destination_for_kind(kind: str) -> str:
    """Resolve the owning destination domain for ``kind``.

    Raises ``TEMPLATE-004`` for an unmapped kind rather than defaulting: a guessed
    destination is a create call to the wrong service, which either 404s or
    creates the wrong thing.
    """
    try:
        return DESTINATION_BY_KIND[str(kind)]
    except KeyError:
        raise InvalidManifestError(
            f"resource kind {kind!r} has no destination service; "
            f"expected one of {sorted(DESTINATION_BY_KIND)}"
        ) from None


# ---------------------------------------------------------------------------
# Variants — one kind, several addressable sub-collections
# ---------------------------------------------------------------------------

#: Kinds whose destination exposes more than ONE create route, and the closed set
#: of routes each offers.
#:
#: A schema is one *kind* of thing to a user browsing the catalog, but the Schema
#: service addresses **several** distinct sub-collections — the count grows, most
#: recently with ``relationship-segment-schemas`` — and it derives the
#: schema's
#: scope and grain **from the URL alone**. ``SchemaCreateRequest`` carries no
#: ``scope``/``grain`` and forbids extra fields, so the body genuinely cannot say
#: what it is: the route is the only channel. With a single hardcoded route, six of
#: the seven schema types that existed at the time imported **silently mis-filed**
#: — accepted with a 201,
#: stored as ``asset/segment``, then 404 at their intended route forever, because
#: every read re-checks the pair and there is no re-file operation.
#:
#: Modelled as a variant on the resource rather than as one ``ResourceKind``
#: value per sub-collection
#: values on purpose. The kind space is user-facing (browse facets, package
#: references, catalog counts) and there is one kind of thing here; splitting it
#: would show a user a kind per route to answer a routing question. It is also not
#: a second destination map: the owning *service* is the same for every one of them,
#: only the route within it differs.
#: **Empty now, and that is the end state rather than a gap.**
#:
#: A variant existed because the Schema service addressed SEVEN schema sub-collections and
#: derived a schema's scope and grain from the URL alone, so the create route was the only
#: record of what a schema was. V2 has ONE create route, ``POST /schemas/blocks``, and the
#: body carries ``scope`` and ``plane`` explicitly — so there is no longer a route to choose
#: and nothing for a variant to record.
#:
#: Kept as an empty mapping rather than deleted along with the machinery around it: a kind
#: whose destination grows a second create route can be added back here, and
#: ``validate_variant_declaration`` still refuses a variant on a kind that has none — which is
#: now the check that matters, because a manifest left carrying ``variant: entity-types`` is
#: declaring something no longer read.
VARIANTS_BY_KIND: Mapping[str, frozenset[str]] = {}

#: What a variant-bearing kind meant BEFORE it could declare one. Empty for the same reason:
#: with no variant-bearing kinds there is no legacy value to map, and a schema published
#: before V2 resolves to ``None`` — which is what its destination now expects.
LEGACY_VARIANT_BY_KIND: Mapping[str, str] = {}


def kind_has_variants(kind: str) -> bool:
    """Whether ``kind``'s destination exposes more than one create route."""
    return str(kind) in VARIANTS_BY_KIND


def resolve_variant(kind: str, declared: str | None, *, ref: str = "") -> str | None:
    """Resolve the route variant for one resource, or ``None`` if its kind has none.

    Called at **plan** time, over a published release. A release that predates the
    field carries no variant, and there is exactly one thing it can have been
    created as — the route that was hardcoded — so it resolves to
    :data:`LEGACY_VARIANT_BY_KIND` rather than failing an import that used to work.
    New content cannot reach here undeclared: publish refuses it while the author
    is still present (``validate_variant_declaration``).

    Raises:
        InvalidManifestError: ``TEMPLATE-004`` for a variant outside the kind's
            closed set, or a variant declared on a kind that has none. Never
            defaults on an *unknown* value: that is a create call to the wrong
            sub-collection, which succeeds and mis-files.
    """
    kind = str(kind)
    allowed = VARIANTS_BY_KIND.get(kind)
    value = (declared or "").strip() or None

    if allowed is None:
        if value:
            raise InvalidManifestError(
                f"{ref or kind} declares variant {value!r}, but {kind!r} resources have "
                "a single create route and take no variant",
                field="variant",
            )
        return None

    if value is None:
        return LEGACY_VARIANT_BY_KIND[kind]
    if value not in allowed:
        raise InvalidManifestError(
            f"{ref or kind} declares unknown variant {value!r}; "
            f"{kind!r} resources accept one of {sorted(allowed)}",
            field="variant",
        )
    return value


# ---------------------------------------------------------------------------
# Inputs — pure records the loader fills in
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EntryRef:
    """Immutable coordinates of what is being imported.

    ``plane`` distinguishes the three importable shapes rather than being inferred
    from which ids happen to be set — an inferred plane is a branch that silently
    picks the wrong repository read when a caller fills the wrong field.
    """

    plane: str  # "package" | "resource" | "internal_template"
    entry_id: str
    version: str
    #: Only meaningful for ``internal_template``: which partition it resolved from.
    owner_tenant_id: str | None = None

    def to_api_response(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "plane": self.plane,
            "entry_id": self.entry_id,
            "version": self.version,
        }
        if self.owner_tenant_id:
            data["owner_tenant_id"] = self.owner_tenant_id
        return data


@dataclass(frozen=True)
class PlanResourceInput:
    """One resource the plan will create, as the loader found it."""

    resource_logical_id: str
    kind: str
    source_resource_id: str
    resolved_version: str
    declared_version_range: str | None = None
    #: Which of the destination's create routes this resource targets, as declared
    #: on the release. ``None`` on a release published before the field existed —
    #: the planner resolves that to the kind's legacy route.
    variant: str | None = None
    #: Raw declared variables in either manifest shape — normalized by the planner.
    variables: Any = None
    #: ``{"type": ..., "target": ...}`` dependency declarations, if the resource
    #: carries them itself (standalone releases do; package refs carry theirs on
    #: the release's edge records).
    dependencies: Sequence[Mapping[str, Any]] = ()


@dataclass(frozen=True)
class PlanSource:
    """Everything the planner needs, already read. No adapters past this point."""

    entry: EntryRef
    resources: Sequence[PlanResourceInput] = ()
    #: ``{"from": ..., "to": ..., "type": ...}`` edges over ``resource_logical_id``.
    edges: Sequence[Mapping[str, Any]] = ()
    node_requirements: Sequence[NodeRequirementDecl] = ()
    model_requirements: Sequence[ModelRequirementDecl] = ()


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PlannedResource:
    """A resource the job will create, with its place in the creation order."""

    resource_logical_id: str
    kind: str
    destination: str
    source_resource_id: str
    resolved_version: str
    declared_version_range: str | None
    level: int
    depends_on: tuple[str, ...]
    #: Which of the destination's create routes to call. ``None`` for a destination
    #: with a single route. **Resolved here and frozen**, because the plan is the
    #: authority: re-deriving it at create time from a release that has since
    #: been re-published would route somewhere the user never previewed.
    variant: str | None = None

    def to_api_response(self) -> dict[str, Any]:
        return {
            "resource_logical_id": self.resource_logical_id,
            "kind": self.kind,
            "destination": self.destination,
            "source_resource_id": self.source_resource_id,
            "resolved_version": self.resolved_version,
            "declared_version_range": self.declared_version_range,
            "level": self.level,
            "depends_on": list(self.depends_on),
            "variant": self.variant,
        }


@dataclass(frozen=True)
class PlannedVariable:
    """A declared variable, its derived requiredness, and whether it is satisfied."""

    name: str
    type: str
    required: bool
    has_default: bool
    default: Any = None
    description: str = ""
    enum: tuple[Any, ...] | None = None
    #: Which resources declared it — a package's variable surface is the union over
    #: its resources, so "which resource does this belong to" needs an answer.
    declared_by: tuple[str, ...] = ()
    supplied: bool = False
    #: Which substitution surface it targets — ``body`` or ``display_name``.
    substitute_into: str = "body"

    @property
    def satisfied(self) -> bool:
        """Whether a value exists: supplied, or covered by a declared default."""
        return self.supplied or self.has_default

    @property
    def missing(self) -> bool:
        """Required with no value and no default — this is what parks a job."""
        return self.required and not self.satisfied

    def to_api_response(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "required": self.required,
            "has_default": self.has_default,
            "default": self.default,
            "description": self.description,
            "enum": list(self.enum) if self.enum is not None else None,
            "declared_by": list(self.declared_by),
            "supplied": self.supplied,
            "missing": self.missing,
            # Carried onto the plan because the create phase reads it from the frozen
            # plan, not from the manifest — the manifest is not in hand at create time.
            "substitute_into": self.substitute_into,
        }


@dataclass(frozen=True)
class PlannedBinding:
    """An integration requirement declared by one of the resolved nodes."""

    logical_node_ref: str
    node_type: str
    ref: str
    provider: str
    auth_type: str
    required: bool
    required_scopes: tuple[str, ...] = ()
    #: Auto-matching against the tenant's integrations happens later. Until it
    #: runs this is ``False`` for every requirement, which is the honest answer —
    #: a preview claiming a binding is resolved when nothing has looked would
    #: promise an import that then parks.
    resolved: bool = False

    @property
    def unresolved_required(self) -> bool:
        return self.required and not self.resolved

    def to_api_response(self) -> dict[str, Any]:
        return {
            "logical_node_ref": self.logical_node_ref,
            "node_type": self.node_type,
            "ref": self.ref,
            "provider": self.provider,
            "auth_type": self.auth_type,
            "required": self.required,
            "required_scopes": list(self.required_scopes),
            "resolved": self.resolved,
        }


#: How a model requirement stands against the deployment's installed models.
MODEL_MET = "met"
MODEL_NOT_INSTALLED = "not_installed"
MODEL_OUT_OF_RANGE = "out_of_range"
#: The installed models could not be read (no permission, or the read failed).
MODEL_UNKNOWN = "unknown"


@dataclass(frozen=True)
class PlannedModelRequirement:
    """One ``model_requirements`` row and whether this deployment meets it.

    An unmet requirement neither parks nor refuses the import. When the job finalizes,
    the Templates Service asks the Models Service to install the newest shipped release
    in range (``ensure_model_requirements``), and records the outcome in the installation;
    the content that needs the model runs once that installation is ready.
    """

    model_id: str
    version_range: str
    status: str
    installed_version: str | None = None

    @property
    def unmet(self) -> bool:
        return self.status in (MODEL_NOT_INSTALLED, MODEL_OUT_OF_RANGE)

    @property
    def message(self) -> str:
        if self.status == MODEL_NOT_INSTALLED:
            return (
                f"requires model {self.model_id} {self.version_range}; not installed, "
                "so it is installed with this package"
            )
        if self.status == MODEL_OUT_OF_RANGE:
            return (
                f"requires model {self.model_id} {self.version_range}; "
                f"installed at {self.installed_version}, outside the range, so it is "
                "upgraded with this package"
            )
        if self.status == MODEL_UNKNOWN:
            return (
                f"requires model {self.model_id} {self.version_range}; "
                "the installed models could not be read"
            )
        return f"model {self.model_id} {self.installed_version} satisfies {self.version_range}"

    def to_api_response(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "version_range": self.version_range,
            "status": self.status,
            "installed_version": self.installed_version,
            "message": self.message,
        }


def plan_model_requirements(
    requirements: Iterable[ModelRequirementDecl],
    installed: Mapping[str, Sequence[str]] | None,
) -> tuple[PlannedModelRequirement, ...]:
    """Each requirement against ``installed`` (model id → installed versions).

    ``installed`` is ``None`` when the inventory could not be read: every row is then
    ``unknown`` rather than ``not_installed``, so a failed read never tells an
    operator to install a model they already have.
    """
    rows: list[PlannedModelRequirement] = []
    for req in requirements:
        if installed is None:
            rows.append(PlannedModelRequirement(req.model_id, req.version_range, MODEL_UNKNOWN))
            continue
        versions = list(installed.get(req.model_id, ()))
        if not versions:
            rows.append(
                PlannedModelRequirement(req.model_id, req.version_range, MODEL_NOT_INSTALLED)
            )
            continue
        good = [v for v in versions if satisfies(req.version_range, v)]
        if good:
            rows.append(
                PlannedModelRequirement(req.model_id, req.version_range, MODEL_MET, good[0])
            )
        else:
            rows.append(
                PlannedModelRequirement(
                    req.model_id, req.version_range, MODEL_OUT_OF_RANGE, sorted(versions)[0]
                )
            )
    return tuple(sorted(rows, key=lambda r: r.model_id))


@dataclass(frozen=True)
class ImportPlan:
    """The document a preview returns and the state machine persists once."""

    entry: EntryRef
    resources: tuple[PlannedResource, ...] = ()
    levels: tuple[tuple[str, ...], ...] = ()
    variables: tuple[PlannedVariable, ...] = ()
    bindings: tuple[PlannedBinding, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)
    model_requirements: tuple[PlannedModelRequirement, ...] = ()

    @property
    def missing_variables(self) -> tuple[str, ...]:
        return tuple(v.name for v in self.variables if v.missing)

    @property
    def unresolved_bindings(self) -> tuple[str, ...]:
        return tuple(b.ref for b in self.bindings if b.unresolved_required)

    @property
    def would_park(self) -> bool:
        """Whether submitting this plan now would park in ``awaiting_bindings``.

        Computed here so the preview can *say so* before the user commits, rather
        than the user discovering it from a job that stopped. An unresolved
        required variable **or** binding parks the job.
        """
        return bool(self.missing_variables or self.unresolved_bindings)

    def to_api_response(self) -> dict[str, Any]:
        return {
            "entry": self.entry.to_api_response(),
            "resources": [r.to_api_response() for r in self.resources],
            "levels": [list(level) for level in self.levels],
            "variables": [v.to_api_response() for v in self.variables],
            "bindings": [b.to_api_response() for b in self.bindings],
            "missing_variables": list(self.missing_variables),
            "unresolved_bindings": list(self.unresolved_bindings),
            "would_park": self.would_park,
            "warnings": list(self.warnings),
            "model_requirements": [m.to_api_response() for m in self.model_requirements],
            "unmet_model_requirements": [m.model_id for m in self.model_requirements if m.unmet],
        }


# ---------------------------------------------------------------------------
# The planner
# ---------------------------------------------------------------------------


def _plan_variables(
    resources: Sequence[PlanResourceInput],
    supplied: Mapping[str, Any] | None,
) -> tuple[tuple[PlannedVariable, ...], tuple[str, ...]]:
    """Union the resources' variable declarations into one ordered surface.

    A package's variables are the union over its resources, so the same name can
    be declared twice. Merging is **fail-closed on requiredness**: if any
    declaration makes it required, the merged variable is required, because
    treating it as optional would let the import proceed and then substitute
    nothing into the resource that needed it. A material disagreement (different
    type, or conflicting defaults) is reported as a warning rather than silently
    resolved — it is a publishing defect, and preview is where a user can see it.
    """
    supplied = supplied or {}
    merged: dict[str, PlannedVariable] = {}
    warnings: list[str] = []

    for resource in resources:
        for decl in normalize_variable_decls(resource.variables):
            planned = _planned_variable(decl, resource.resource_logical_id, supplied)
            existing = merged.get(decl.name)
            if existing is None:
                merged[decl.name] = planned
                continue
            merged[decl.name], conflicts = _merge_variable(existing, planned)
            warnings.extend(conflicts)

    return tuple(merged.values()), tuple(warnings)


def _planned_variable(
    decl: VariableDecl, declared_by: str, supplied: Mapping[str, Any]
) -> PlannedVariable:
    return PlannedVariable(
        name=decl.name,
        type=decl.type,
        # Derived, never read off ``required`` alone — see effective_required.
        required=effective_required(decl),
        has_default=decl.default is not None,
        default=decl.default,
        description=decl.description or "",
        enum=tuple(decl.enum) if decl.enum else None,
        declared_by=(declared_by,),
        # Names are user-authored keys and are matched verbatim.
        supplied=decl.name in supplied,
        substitute_into=decl.substitute_into,
    )


def _merge_variable(
    existing: PlannedVariable, incoming: PlannedVariable
) -> tuple[PlannedVariable, list[str]]:
    """Merge two declarations of one name; requiredness widens, conflicts surface."""
    conflicts: list[str] = []
    if existing.type != incoming.type:
        conflicts.append(
            f"variable {existing.name!r} is declared as {existing.type!r} by "
            f"{', '.join(existing.declared_by)} and as {incoming.type!r} by "
            f"{', '.join(incoming.declared_by)}"
        )
    if existing.has_default and incoming.has_default and existing.default != incoming.default:
        conflicts.append(
            f"variable {existing.name!r} has conflicting defaults across "
            f"{', '.join(existing.declared_by + incoming.declared_by)}"
        )
    merged = PlannedVariable(
        name=existing.name,
        type=existing.type,
        required=existing.required or incoming.required,
        # A default anywhere satisfies the variable, so keep the one that exists.
        has_default=existing.has_default or incoming.has_default,
        default=existing.default if existing.has_default else incoming.default,
        description=existing.description or incoming.description,
        enum=existing.enum or incoming.enum,
        declared_by=existing.declared_by + incoming.declared_by,
        supplied=existing.supplied or incoming.supplied,
        substitute_into=existing.substitute_into,
    )
    if existing.substitute_into != incoming.substitute_into:
        conflicts.append(
            f"variable {existing.name!r} targets {existing.substitute_into!r} in "
            f"{', '.join(existing.declared_by)} and {incoming.substitute_into!r} in "
            f"{', '.join(incoming.declared_by)}"
        )
    return merged, conflicts


def _plan_bindings(
    node_requirements: Iterable[NodeRequirementDecl],
) -> tuple[PlannedBinding, ...]:
    """Flatten node requirements into one row per integration binding.

    One row per (node, binding) rather than per node: bindings resolve *per
    requirement per node*, and a node declaring two bindings is two decisions.
    """
    rows: list[PlannedBinding] = []
    for requirement in node_requirements:
        bindings: Sequence[IntegrationBindingDecl] = requirement.integration_bindings or ()
        for binding in bindings:
            rows.append(
                PlannedBinding(
                    logical_node_ref=requirement.logical_node_ref,
                    node_type=requirement.node_type,
                    ref=binding.ref,
                    provider=binding.provider,
                    auth_type=binding.auth_type,
                    required=binding.required,
                    required_scopes=tuple(binding.required_scopes or ()),
                )
            )
    return tuple(rows)


def _collect_edges(source: PlanSource) -> tuple[list[Edge], list[str]]:
    """Edges from the release's own edge records plus any per-resource declarations.

    Both are legitimate: a package release stores its edges as separate items,
    while a standalone release carries its dependencies inline. A dependency
    naming a target outside the plan is dropped and reported as a plan warning
    rather than failing — for a single-resource import that target is simply not
    part of this job, and hard-failing would make every standalone resource with
    an external reference unimportable. The warning is what tells the importer
    that the resource expects something this job will not create.

    Returns:
        The edges inside the plan, and one warning per dependency that points
        outside it.
    """
    known = {r.resource_logical_id for r in source.resources}
    edges: list[Edge] = []
    warnings: list[str] = []

    for raw in source.edges:
        from_id = raw.get("from") or raw.get("from_id")
        to_id = raw.get("to") or raw.get("to_id")
        if not from_id or not to_id:
            raise InvalidManifestError(f"dependency edge missing from/to: {dict(raw)!r}")
        if from_id in known and to_id in known:
            edges.append(Edge(str(from_id), str(to_id), str(raw.get("type", "depends_on"))))

    for resource in source.resources:
        for dep in resource.dependencies or ():
            target = dep.get("target")
            if not target:
                continue
            if target in known:
                edges.append(
                    Edge(
                        resource.resource_logical_id,
                        str(target),
                        str(dep.get("type", "depends_on")),
                    )
                )
                continue
            wanted = f" {dep['version_range']}" if dep.get("version_range") else ""
            warnings.append(
                f"{resource.resource_logical_id} declares a {dep.get('type', 'depends_on')} "
                f"dependency on {target!r}{wanted}, which this import does not include; "
                "install it separately or import a package that carries both"
            )

    return edges, warnings


def variable_surface(
    resources: Sequence[PlanResourceInput],
    supplied: Mapping[str, Any] | None = None,
) -> tuple[tuple[PlannedVariable, ...], tuple[str, ...]]:
    """One entry's variable surface, without planning the rest of the import.

    A catalog READ needs the same answer a preview gives — "what will this ask me
    for" — but must not depend on anything else the planner computes. A package
    release carries no variables of its own (only refs), so the detail read that
    served the release record verbatim showed an empty Variables card no matter
    what the referenced pipeline declared: a suite whose pipeline had just made
    three values REQUIRED still looked like it asked for nothing, which is exactly
    the reading a user takes as "no configuration needed".

    Exposed rather than reimplemented in the route because the merge rules are not
    obvious — requiredness widens across duplicate declarations and a conflict is
    a warning, not a silent pick (see :func:`_plan_variables`) — and a second copy
    of them is a second answer to the same question.

    Nothing is supplied by a catalog read: it has no import in flight, so every
    variable comes back unsupplied and ``required`` is the declaration's own. The
    update planner DOES pass values — the originating import's, plus anything the
    caller has answered for variables the new release added — because there the
    question is "what is still missing", not "what does this ask for".

    Returns:
        The merged variables and any conflict warnings, in declaration order.
    """
    return _plan_variables(resources, supplied)


def declared_variable_surface(
    declared: Any,
    *,
    declared_by: str,
    supplied: Mapping[str, Any] | None = None,
) -> tuple[tuple[PlannedVariable, ...], tuple[str, ...]]:
    """The surface for ONE entry that carries its own declarations.

    For the single-resource planes — a standalone resource release and an internal
    template version — where the entry *is* the resource. ``declared`` may be either
    manifest shape (the list a resource manifest carries, or the name-keyed map a
    template version stores); ``normalize_variable_decls`` reconciles them.

    Exists so a catalog read reports the same requiredness the planner will act on.
    ``required`` is **derived** (:func:`domain.manifests.effective_required`): a
    declaration with no default is required whether or not it says so, because there is
    no defined substitution for a variable that is optional and has no value. Serving the
    stored ``required`` field instead — which the resource and template-version reads did
    — meant such a variable rendered as "Optional" on a detail page while an import of it
    parked. Two answers to "must I supply this", from the same row.

    ``kind`` and ``resolved_version`` are left empty deliberately: the surface depends on
    the declarations and the logical id alone, and inventing values for the rest would
    imply this record is usable as a plan input, which it is not.
    """
    return _plan_variables(
        (
            PlanResourceInput(
                resource_logical_id=declared_by,
                kind="",
                source_resource_id=declared_by,
                resolved_version="",
                variables=declared,
            ),
        ),
        supplied,
    )


def build_plan(
    source: PlanSource,
    supplied_variables: Mapping[str, Any] | None = None,
    *,
    installed_models: Mapping[str, Sequence[str]] | None = None,
) -> ImportPlan:
    """Compute the import plan. Pure: same input, same plan, no side effects.

    Args:
        source: The already-loaded records for one entry (built by the loader).
        supplied_variables: Values the caller has provided so far, keyed verbatim
            by variable name. Absent values are reported as missing rather than
            defaulted, so a preview and the submission that follows it agree about
            what is still needed.

    Raises:
        CircularDependencyError: (``TEMPLATE-006``) the dependency graph cycles.
        InvalidManifestError: (``TEMPLATE-004``) more resources than the ceiling, a
            malformed edge, or a kind with no destination.
    """
    resources = list(source.resources)
    if len(resources) > MAX_RESOURCES_PER_PACKAGE:
        raise InvalidManifestError(
            f"{source.entry.plane} {source.entry.entry_id}@{source.entry.version} declares "
            f"{len(resources)} resources, above the ceiling of {MAX_RESOURCES_PER_PACKAGE}"
        )

    edges, dropped = _collect_edges(source)
    levels = topological_levels([r.resource_logical_id for r in resources], edges)
    level_of = {logical_id: index for index, level in enumerate(levels) for logical_id in level}

    prereqs: dict[str, set[str]] = {r.resource_logical_id: set() for r in resources}
    for edge in edges:
        if edge.type in ORDERING_EDGE_TYPES and edge.from_id in prereqs:
            prereqs[edge.from_id].add(edge.to_id)

    planned = tuple(
        sorted(
            (
                PlannedResource(
                    resource_logical_id=r.resource_logical_id,
                    kind=str(r.kind),
                    destination=destination_for_kind(r.kind),
                    source_resource_id=r.source_resource_id,
                    resolved_version=r.resolved_version,
                    declared_version_range=r.declared_version_range,
                    level=level_of[r.resource_logical_id],
                    depends_on=tuple(sorted(prereqs[r.resource_logical_id])),
                    variant=resolve_variant(
                        r.kind, r.variant, ref=f"resource {r.resource_logical_id!r}"
                    ),
                )
                for r in resources
            ),
            # Creation order, presented: level first, then the level's own
            # lexicographic order. UJ-1 step 4 renders this list as the promise.
            key=lambda p: (p.level, p.resource_logical_id),
        )
    )

    variables, warnings = _plan_variables(resources, supplied_variables)

    return ImportPlan(
        entry=source.entry,
        resources=planned,
        levels=tuple(tuple(level) for level in levels),
        variables=variables,
        bindings=_plan_bindings(source.node_requirements),
        warnings=tuple(dropped) + warnings,
        model_requirements=plan_model_requirements(source.model_requirements, installed_models),
    )


def initial_resource_states(plan: ImportPlan) -> dict[str, dict[str, Any]]:
    """The ``resource_states`` map at rest: every row pending on both axes.

    This is what a preview renders and what the job persists at creation, so
    the preview envelope and a freshly created job are the same document. Keyed by
    ``resource_logical_id`` — the one spelling of the resource identifier, which is
    also the rollback lineage key and the idempotency-key component.
    """
    return {
        resource.resource_logical_id: {
            "create_status": CreateStatus.PENDING.value,
            "rollback_status": RollbackStatus.NONE.value,
            "runtime_resource_id": None,
            "possibly_created": False,
            # A third, orthogonal axis: whether the activation phase has run for
            # this row. Needed because activation is NOT idempotent at every
            # destination — re-publishing a schema version is refused as immutable
            # (422), and re-publishing a prompt mints another version — so a retry
            # of an already-successful job would report it half-created, or quietly
            # accumulate versions. Absent from older records, so every reader must
            # default it to False.
            "activated": False,
            "error_code": None,
            "error_message": None,
        }
        for resource in plan.resources
    }
