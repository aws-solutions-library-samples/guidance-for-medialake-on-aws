"""Load an entry reference into the pure planner's input. The one adapter seam.

:func:`load_plan_source` turns "package X release 1.2.0" into a
:class:`~domain.import_plan.PlanSource` — every record the planner needs, read
once. It is the *only* place the three importable planes are resolved to records,
and both callers go through it:

* the synchronous preview route, and
* the import state machine's plan state, which lands later.

Keeping the loading here rather than in the route is what makes the rule "preview
and plan emit one identical document" hold. If the route loaded its own records
and the task Lambda loaded its own, the two would share the planner and still
diverge — a preview reading the latest release while the task reads the pinned one
produces two different plans from one function.

It also returns the entry's **root** record alongside the source, because
eligibility is composed from root + release (the availability specification's ``entry_state_for_release``)
and the root is already in hand here. Making the caller re-read it would be a
second point read and a second chance to read a different record.

**Read budget.** The design gives preview a 3-second target, and the thing that would
break it is a read count that grows with anything other than the package's own
size. A package costs ``2 + 1 + N`` reads (root, release, edges, then one per
resolved resource) — linear in the package, and **independent of tenant history,
catalog size and release count**. The per-resource reads exist because a package
embeds no bodies: its variable surface lives on the resources it references. At
the 100-resource ceiling this is the first thing to batch, and it is the only
place in the path that would need it.

"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from aws_lambda_powertools import Logger
from domain.dependency_graph import ORDERING_EDGE_TYPES
from domain.errors import InvalidManifestError, ReleaseNotFoundError, TemplateNotFoundError
from domain.import_plan import (
    MAX_RESOURCES_PER_PACKAGE,
    EntryRef,
    PlanResourceInput,
    PlanSource,
)
from domain.manifests import ModelRequirementDecl, NodeRequirementDecl
from domain.semver import Version, resolve_range
from domain.validation import validate_display_name_variables_are_scoped

logger = Logger(child=True)

__all__ = [
    "PLANE_INTERNAL_TEMPLATE",
    "PLANE_PACKAGE",
    "PLANE_RESOURCE",
    "LoadedPlanSource",
    "expand_dependencies",
    "load_plan_source",
]

PLANE_PACKAGE = "package"
PLANE_RESOURCE = "resource"
PLANE_INTERNAL_TEMPLATE = "internal_template"


@dataclass(frozen=True)
class LoadedPlanSource:
    """The planner's input plus the records eligibility is composed from."""

    source: PlanSource
    #: Package / StandaloneResourceRoot / InternalTemplate — carries targeting.
    root: Any
    #: PackageRelease / StandaloneResourceRecord / TemplateVersion — carries the
    #: environment requirements, which legitimately differ between versions.
    release: Any


def load_plan_source(
    repo: Any,
    *,
    plane: str,
    entry_id: str,
    version: str,
    tenant_id: str,
) -> LoadedPlanSource:
    """Resolve one importable entry to its records.

    Raises ``TEMPLATE-001`` when the entry does not exist **or is not visible to
    this tenant** — the two are deliberately indistinguishable. Raises
    ``TEMPLATE-002`` when the entry exists but the named version does not, which is
    a different fact and safe to disclose to a caller who can already see the entry.
    """
    if plane == PLANE_PACKAGE:
        return _load_package(repo, entry_id, version)
    if plane == PLANE_RESOURCE:
        return _load_standalone(repo, entry_id, version)
    if plane == PLANE_INTERNAL_TEMPLATE:
        return _load_internal_template(repo, entry_id, version, tenant_id)
    raise TemplateNotFoundError(f"unknown import plane {plane!r}")


def _load_package(repo: Any, package_id: str, version: str) -> LoadedPlanSource:
    package = repo.get_package(package_id)
    if package is None:
        raise TemplateNotFoundError(f"package {package_id} not found")
    release = repo.get_package_release(package_id, version)
    if release is None:
        raise ReleaseNotFoundError(f"release {version} of package {package_id} not found")

    resources: list[PlanResourceInput] = []
    for resolved in release.resolved_resources:
        # The referenced release is what carries the variable declarations and the
        # body snapshot; the package only carries the pointer. A missing one is a
        # broken release rather than a missing entry, so it fails as TEMPLATE-002
        # naming both ends of the reference.
        record = repo.get_standalone_release(
            resolved.standalone_resource_id, resolved.resource_version
        )
        if record is None:
            raise ReleaseNotFoundError(
                f"package {package_id}@{version} references "
                f"{resolved.standalone_resource_id}@{resolved.resource_version}, "
                "which is not in the catalog"
            )
        resources.append(
            PlanResourceInput(
                resource_logical_id=resolved.resource_logical_id,
                kind=str(resolved.kind),
                source_resource_id=resolved.standalone_resource_id,
                resolved_version=resolved.resource_version,
                declared_version_range=resolved.declared_version_range,
                # Read off the RESOURCE, never off the package's reference to it.
                # Routing is a property of what the resource *is* — letting a
                # package restate it would let one package file someone else's
                # entity type as a segment schema.
                variant=record.variant,
                variables=record.variables,
                # The resource's own dependencies. Those on another member become
                # edges between members (alongside the package's own edge records);
                # those on something the package does not ship are pulled in.
                dependencies=tuple(record.dependency_targets or ()),
                model_requirements=_as_model_requirements(record),
            )
        )

    expanded, pulled_requirements = expand_dependencies(repo, resources)
    source = PlanSource(
        entry=EntryRef(plane=PLANE_PACKAGE, entry_id=package_id, version=version),
        resources=expanded,
        edges=tuple(repo.list_dependency_edges(package_id, version)),
        node_requirements=tuple(release.node_requirements or ()) + pulled_requirements,
        model_requirements=tuple(getattr(release, "model_requirements", None) or ()),
    )
    return LoadedPlanSource(source=source, root=package, release=release)


def _load_standalone(repo: Any, resource_id: str, version: str) -> LoadedPlanSource:
    root = repo.get_standalone_root(resource_id)
    if root is None:
        raise TemplateNotFoundError(f"resource {resource_id} not found")
    record = repo.get_standalone_release(resource_id, version)
    if record is None:
        raise ReleaseNotFoundError(f"release {version} of resource {resource_id} not found")

    resources, pulled_requirements = expand_dependencies(
        repo,
        [
            PlanResourceInput(
                # The resource's logical id is its own resource id — the same key a
                # package would use for it, so lineage and idempotency keys have one
                # shape across both planes. What it depends on is pulled in under the
                # names its body uses for them (`expand_dependencies`).
                resource_logical_id=resource_id,
                kind=str(record.kind),
                source_resource_id=resource_id,
                resolved_version=version,
                variant=record.variant,
                variables=record.variables,
                dependencies=tuple(record.dependency_targets or ()),
                model_requirements=_as_model_requirements(record),
            ),
        ],
    )
    source = PlanSource(
        entry=EntryRef(plane=PLANE_RESOURCE, entry_id=resource_id, version=version),
        resources=resources,
        edges=(),
        # From the resource's own release record — the content that needs the
        # credential declares it (never a separate registry). This was
        # hardcoded empty, which meant a standalone pipeline whose nodes need
        # integrations imported with **zero** requirements and so never parked.
        node_requirements=tuple(_as_node_requirements(record.node_requirements))
        + pulled_requirements,
    )
    return LoadedPlanSource(source=source, root=root, release=record)


def _load_internal_template(
    repo: Any, template_id: str, version: str, tenant_id: str
) -> LoadedPlanSource:
    resolved = repo.resolve_internal_template(template_id, tenant_id=tenant_id)
    if resolved is None or resolved[1].is_deleted:
        raise TemplateNotFoundError(f"internal template {template_id} not found")
    owner_tenant_id, template = resolved

    record = repo.get_template_version(owner_tenant_id, template_id, version)
    if record is None:
        raise ReleaseNotFoundError(f"version {version} of template {template_id} not found")

    source = PlanSource(
        entry=EntryRef(
            plane=PLANE_INTERNAL_TEMPLATE,
            entry_id=template_id,
            version=version,
            owner_tenant_id=owner_tenant_id,
        ),
        resources=(
            PlanResourceInput(
                resource_logical_id=template_id,
                kind=str(record.domain),
                source_resource_id=template_id,
                resolved_version=version,
                # The name-keyed map shape — normalized by the planner, not here,
                # so both shapes meet the same normalizer.
                variables=record.variables,
                dependencies=tuple(record.dependencies or ()),
            ),
        ),
        edges=(),
        node_requirements=tuple(_as_node_requirements(record.node_requirements)),
    )
    return LoadedPlanSource(source=source, root=template, release=record)


def _as_node_requirements(declared: Any) -> list[NodeRequirementDecl]:
    """Coerce stored node requirements, tolerating raw dicts from older writes."""
    out: list[NodeRequirementDecl] = []
    for entry in declared or ():
        if isinstance(entry, NodeRequirementDecl):
            out.append(entry)
        else:
            out.append(NodeRequirementDecl.model_validate(entry))
    return out


def _as_model_requirements(record: Any) -> tuple[ModelRequirementDecl, ...]:
    """A release's own model requirements, tolerating raw dicts and older records."""
    return tuple(
        entry
        if isinstance(entry, ModelRequirementDecl)
        else ModelRequirementDecl.model_validate(entry)
        for entry in (getattr(record, "model_requirements", None) or ())
    )


def expand_dependencies(
    repo: Any, resources: Sequence[PlanResourceInput]
) -> tuple[tuple[PlanResourceInput, ...], tuple[NodeRequirementDecl, ...]]:
    """Pull every declared dependency into the plan, transitively.

    A resource declares what it needs (``dependencies``) and, for each, the name its body
    uses for it in ``{{ref:<ref>}}``. The plan has to hold those resources under those
    names for the references to resolve: the import substitutes a reference with the
    runtime id of the plan resource whose logical id it names, whether the job created
    that resource or adopted the tenant's existing copy.

    * A dependency on a resource already in the plan (same source resource) becomes an
      edge to it.
    * Any other ordering dependency (``depends_on`` / ``references``) is added under its
      ``ref``, or its target id when it has none, at the newest published release that
      satisfies its ``version_range``. Its own dependencies are expanded in turn.
    * Every resource's dependencies are rewritten to point at plan logical ids, which
      is what the planner turns into edges.

    Returns:
        The expanded resources, and the node requirements the pulled-in releases declare
        (a pulled-in pipeline whose nodes need an integration must park the import the
        same way it would on its own). A pulled-in release's model requirements travel
        on its resource input (``pulled_in=True``), so the planner gathers them with
        everyone else's.

    Raises:
        InvalidManifestError: (``TEMPLATE-004``) one logical id would name two different
            resources, two resources would share a display-name variable, or the plan
            would exceed the resource ceiling.
        ReleaseNotFoundError: (``TEMPLATE-002``) a dependency names a resource with no
            published release satisfying its range.
    """
    planned: list[PlanResourceInput] = list(resources)
    node_requirements: list[NodeRequirementDecl] = []
    logical_by_source: dict[str, str] = {}
    source_by_logical: dict[str, str] = {}
    for resource in planned:
        logical_by_source.setdefault(resource.source_resource_id, resource.resource_logical_id)
        source_by_logical[resource.resource_logical_id] = resource.source_resource_id

    index = 0
    while index < len(planned):
        resource = planned[index]
        rewritten: list[dict[str, Any]] = []
        for dep in resource.dependencies or ():
            dep_type = str(dep.get("type") or "depends_on")
            target = str(dep.get("target") or "")
            if not target:
                continue
            if target in source_by_logical and target not in logical_by_source:
                # Already a plan logical id (a package edge written that way).
                rewritten.append({"type": dep_type, "target": target})
                continue
            existing = logical_by_source.get(target)
            if existing is not None:
                rewritten.append({"type": dep_type, "target": existing})
                continue
            if dep_type not in ORDERING_EDGE_TYPES:
                rewritten.append(dict(dep))
                continue
            logical_id = str(dep.get("ref") or target)
            held_by = source_by_logical.get(logical_id)
            if held_by is not None and held_by != target:
                raise InvalidManifestError(
                    f"{resource.resource_logical_id} depends on {target!r} as {logical_id!r}, "
                    f"but {logical_id!r} already names {held_by!r} in this import",
                    field="dependencies",
                )
            pulled, record = _dependency_input(repo, resource, dep, target, logical_id)
            planned.append(pulled)
            node_requirements.extend(_as_node_requirements(record.node_requirements))
            if len(planned) > MAX_RESOURCES_PER_PACKAGE:
                raise InvalidManifestError(
                    f"importing {planned[0].resource_logical_id} needs more than "
                    f"{MAX_RESOURCES_PER_PACKAGE} resources with its dependencies"
                )
            logical_by_source[target] = logical_id
            source_by_logical[logical_id] = target
            rewritten.append({"type": dep_type, "target": logical_id})
        planned[index] = replace(resource, dependencies=tuple(rewritten))
        index += 1
    if len(planned) > len(resources):
        # The variable surface is the union over the plan, so a pulled-in resource that
        # declares the same display-name variable as another would be created under the
        # other's name, and the second create would fail on the duplicate.
        validate_display_name_variables_are_scoped(
            {r.resource_logical_id: r.variables for r in planned},
            ref=f"import of {planned[0].resource_logical_id}",
        )
    return tuple(planned), tuple(node_requirements)


def _dependency_input(
    repo: Any,
    dependent: PlanResourceInput,
    dep: Mapping[str, Any],
    target: str,
    logical_id: str,
) -> tuple[PlanResourceInput, Any]:
    """The plan input for one pulled-in dependency, at its newest satisfying release."""
    version_range = dep.get("version_range") or None
    versions = [r.resource_version for r in repo.list_standalone_releases(target)]
    if not versions:
        raise ReleaseNotFoundError(
            f"{dependent.resource_logical_id} depends on {target}, which has no published release"
        )
    # An unsatisfiable range is TEMPLATE-007, raised by resolve_range itself.
    version = (
        resolve_range(str(version_range), versions)
        if version_range
        else str(max(Version.parse(v) for v in versions))
    )
    record = repo.get_standalone_release(target, version)
    if record is None:
        raise ReleaseNotFoundError(
            f"{dependent.resource_logical_id} depends on {target}@{version}, "
            "which is not in the catalog"
        )
    pulled = PlanResourceInput(
        resource_logical_id=logical_id,
        kind=str(record.kind),
        source_resource_id=target,
        resolved_version=version,
        declared_version_range=version_range,
        variant=record.variant,
        variables=record.variables,
        dependencies=tuple(record.dependency_targets or ()),
        model_requirements=_as_model_requirements(record),
        pulled_in=True,
    )
    return pulled, record
