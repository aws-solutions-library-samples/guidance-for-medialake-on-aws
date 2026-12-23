"""Plan an install, upgrade or uninstall of one catalog entry against shared resources.

The one planner every installation operation goes through — preview, submit and
hydration alike. It composes three things that
already exist and adds the shared-resource decision between them:

1. :func:`domain.import_plan.build_plan` — the entry's resources in dependency order,
   with variables and bindings. Unchanged.
2. :func:`domain.resolution.resolve` — for each resource, given what the tenant already
   runs and who else uses it: create, adopt, upgrade, release, or block.
3. :class:`infra.update_planner.UpdatePlanner` — for every resource being **upgraded**,
   the three-way reconcile of what shipped, what the tenant has, and the target.

The result is frozen onto the job: the import plan's rows carry their resolved
``action``, and the reconcile rows travel as the job's update plan, so the executor acts
on exactly what the user previewed.

"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from aws_lambda_powertools import Logger
from domain.errors import ActionUnavailableError, ModelRequirementBlockedError
from domain.import_plan import (
    MODEL_CONFLICT,
    EntryRef,
    ImportPlan,
    build_plan,
    destination_for_kind,
)
from domain.installations import Installation, InstalledResourceRecord
from domain.resolution import (
    Action,
    EntryRelease,
    Intent,
    RequestedResource,
    Resolution,
    ResolutionInput,
    ResourceResolution,
    resolve,
)
from domain.semver import Version
from domain.sharing import installation_key, resource_key, split_installation_key
from domain.update_plan import (
    REVERSIBLE_DESTINATIONS,
    Disposition,
    UpdatePlan,
    UpdateResourcePlan,
    update_verb_for,
    within_diff_budget,
)
from infra.destinations import DESTINATION_SPECS, Actor
from infra.plan_loader import (
    PLANE_INTERNAL_TEMPLATE,
    PLANE_PACKAGE,
    PLANE_RESOURCE,
    LoadedPlanSource,
    load_plan_source,
)
from infra.update_planner import RenderBasis, Side, UpdatePlanner, newest_target_version

logger = Logger(child=True)

__all__ = [
    "InstallationPlan",
    "InstallationPlanner",
    "assert_models_installable",
    "catalog_resource_ref",
    "created_sibling_placeholder",
    "requested_resources",
]


def assert_models_installable(planned: Any, *, verb: str) -> None:
    """Refuse a plan whose models cannot be installed as planned (``TEMPLATE-036``).

    Every submit path calls it after the resource blockers, so an import, an upgrade
    and a re-install refuse the same plan for the same reason.
    """
    blockers = planned.model_blockers
    if blockers:
        raise ModelRequirementBlockedError(
            f"{planned.installation_key} cannot be {verb}: "
            + "; ".join(str(b.get("message", "")) for b in blockers),
            blockers=blockers,
        )


def created_sibling_placeholder(logical_id: str) -> str:
    """What an upgrade preview shows for a reference to a sibling it will create.

    Only the comparison render uses it; the executor renders the update after the
    sibling exists, with its real runtime id.
    """
    return f"<created by this upgrade: {logical_id}>"


# ---------------------------------------------------------------------------
# Catalog identity of a planned resource
# ---------------------------------------------------------------------------


def catalog_resource_ref(entry: EntryRef, source_resource_id: str) -> str:
    """The catalog identity a planned resource is shared under: its resource id.

    One namespace across every plane. A shipped internal template and the standalone
    resource it is seeded from share an id and are the same thing — the same pipeline
    name at the destination — so keying them apart would make them collide there.
    """
    del entry  # the plane does not qualify the identity; see above
    return source_resource_id


def requested_resources(plan: ImportPlan, loaded: LoadedPlanSource) -> list[RequestedResource]:
    """The resolver's view of what this release asks for.

    A package reference carries its own declared range and the version the publisher
    pinned. A standalone or internal-template import names one exact version; it is
    requested as ``^version`` so an installed copy in the same compatibility line is
    adopted rather than upgraded or duplicated.
    """
    private = _private_refs(loaded)
    out: list[RequestedResource] = []
    for resource in plan.resources:
        pinned = resource.resolved_version
        declared = resource.declared_version_range or f"^{pinned}"
        out.append(
            RequestedResource(
                logical_id=resource.resource_logical_id,
                kind=resource.kind,
                resource_ref=catalog_resource_ref(plan.entry, resource.source_resource_id),
                declared_range=declared,
                pinned_version=pinned,
                private=resource.resource_logical_id in private,
            )
        )
    return out


def _private_refs(loaded: LoadedPlanSource) -> set[str]:
    resolved = getattr(loaded.release, "resolved_resources", None) or ()
    return {
        str(r.resource_logical_id)
        for r in resolved
        if str(getattr(r, "instance", "shared") or "shared") == "private"
    }


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InstallationPlan:
    """Everything one installation operation will do, frozen at submission."""

    intent: Intent
    installation_key: str
    entry: EntryRef
    resolution: Resolution
    #: The release's import plan, its resource rows annotated with their resolved
    #: ``action``. ``None`` for an uninstall.
    plan: ImportPlan | None
    plan_doc: dict[str, Any]
    #: Reconcile rows for every resource an upgrade touches; ``None`` when nothing is
    #: upgraded or released.
    update_plan: UpdatePlan | None
    installation: Installation | None
    installed: Mapping[str, InstalledResourceRecord] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    @property
    def blockers(self) -> list[dict[str, Any]]:
        """Every reason this plan cannot run, as the preview reports them."""
        out = [row.to_api_response() for row in self.resolution.blocked]
        if self.update_plan is not None:
            for row in self.update_plan.resources:
                if row.disposition == Disposition.REFUSED.value:
                    out.append(
                        {
                            "logical_id": row.resource_logical_id,
                            "kind": row.kind,
                            "resource_ref": row.source_resource_id,
                            "action": Action.BLOCKED.value,
                            "blocker": {
                                "reason": "upgrade_refused",
                                "message": row.reason,
                                "blocking": [],
                                "remedies": [],
                            },
                        }
                    )
        return out

    @property
    def model_blockers(self) -> list[dict[str, Any]]:
        """Models the plan cannot install as planned (``TEMPLATE-036`` on submit)."""
        return [dict(b) for b in (self.plan.model_blockers if self.plan else ())]

    @property
    def executable(self) -> bool:
        return not self.blockers and not self.model_blockers

    @property
    def conflicted(self) -> tuple[str, ...]:
        return self.update_plan.conflicted if self.update_plan else ()

    @property
    def missing_variables(self) -> tuple[str, ...]:
        if self.update_plan is not None and self.intent is Intent.UPGRADE:
            return self.update_plan.missing_variables
        return self.plan.missing_variables if self.plan else ()

    def by_logical_id(self) -> dict[str, ResourceResolution]:
        return {r.logical_id: r for r in self.resolution.resources if r.logical_id}

    def to_api_response(self) -> dict[str, Any]:
        return {
            "installation": self.installation_key,
            "intent": self.intent.value,
            "executable": self.executable,
            "resolution": self.resolution.to_api_response(),
            "blockers": self.blockers,
            "model_blockers": self.model_blockers,
            "update": self.update_plan.to_api_response() if self.update_plan else None,
            "installed_version": self.installation.version if self.installation else None,
        }


@dataclass
class InstallationPlanner:
    catalog: Any
    imports: Any
    installations: Any
    artifacts: Any
    destinations: Any

    @property
    def _reconciler(self) -> UpdatePlanner:
        return UpdatePlanner(
            catalog=self.catalog,
            imports=self.imports,
            artifacts=self.artifacts,
            destinations=self.destinations,
        )

    def _build_plan(
        self, loaded: LoadedPlanSource, variables: Mapping[str, Any], actor: Actor
    ) -> ImportPlan:
        """The plan, with each model it needs answered by a Models Service dry run.

        The rows are merged and their ranges joined by the planner, so the plan is built
        once to learn what to ask, and again with the answers. Planning is pure, so the
        second build differs only in the model rows. The dry run is made as ``actor``:
        whether a model can be installed depends on who is importing it.
        """
        plan = build_plan(loaded.source, supplied_variables=dict(variables))
        asks = [
            (m.model_id, m.version_range)
            for m in plan.model_requirements
            if m.status != MODEL_CONFLICT
        ]
        if not asks:
            return plan
        ensure = getattr(self.destinations, "ensure_runtime_models", None)
        answers = (
            ensure(actor=actor, requirements=asks, dry_run=True) if ensure is not None else None
        )
        return build_plan(loaded.source, supplied_variables=dict(variables), model_answers=answers)

    # -- entry points ---------------------------------------------------------

    def plan_install(
        self,
        *,
        tenant_id: str,
        actor: Actor,
        loaded: LoadedPlanSource,
        variables: Mapping[str, Any],
        bindings: Mapping[str, Any] | None = None,
        job_id: str | None = None,
    ) -> InstallationPlan:
        """Plan installing ``loaded`` for the first time, or re-installing it.

        An entry already installed at a **different** version is refused here: that is
        an upgrade, and it has its own route, because it changes resources the tenant
        already runs.
        """
        entry = loaded.source.entry
        key = installation_key(entry.plane, entry.entry_id)
        existing = self.installations.get_installation(tenant_id, entry.plane, entry.entry_id)
        if existing is not None and existing.version and existing.version != entry.version:
            raise ActionUnavailableError(
                f"{entry.entry_id!r} {existing.version} is already installed; upgrade the "
                f"installation to {entry.version} instead of installing it again"
            )
        plan = self._build_plan(loaded, variables, actor)
        return self._plan(
            tenant_id=tenant_id,
            actor=actor,
            intent=Intent.INSTALL,
            key=key,
            loaded=loaded,
            plan=plan,
            installation=existing,
            variables=dict(variables),
            bindings=dict(bindings or {}),
            job_id=job_id,
        )

    def plan_upgrade(
        self,
        *,
        tenant_id: str,
        actor: Actor,
        installation: Installation,
        to_version: str | None,
        supplied_variables: Mapping[str, Any] | None = None,
        job_id: str | None = None,
    ) -> InstallationPlan:
        """Plan moving an installation to a newer release of its entry."""
        target = str(
            to_version
            or newest_target_version(
                self.catalog,
                plane=installation.plane,
                entry_id=installation.entry_id,
                tenant_id=tenant_id,
                owner_tenant_id=installation.owner_tenant_id,
            )
            or ""
        )
        if not target:
            raise ActionUnavailableError(
                f"no version of {installation.entry_id!r} is available to upgrade to"
            )
        _assert_forward(installation.entry_id, installation.version, target)
        supplied = dict(supplied_variables or {})
        restated = sorted(name for name in supplied if name in installation.variables)
        if restated:
            raise ActionUnavailableError(
                "an upgrade cannot change a variable the installation already has: "
                + ", ".join(repr(n) for n in restated)
                + ". Only variables the new version adds may be supplied."
            )
        loaded = load_plan_source(
            self.catalog,
            plane=installation.plane,
            entry_id=installation.entry_id,
            version=target,
            tenant_id=tenant_id,
        )
        variables = {**installation.variables, **supplied}
        plan = self._build_plan(loaded, variables, actor)
        declared = {v.name for v in plan.variables}
        unknown = sorted(name for name in supplied if name not in declared)
        if unknown:
            raise ActionUnavailableError(
                f"{target} declares no such variable: " + ", ".join(repr(n) for n in unknown)
            )
        return self._plan(
            tenant_id=tenant_id,
            actor=actor,
            intent=Intent.UPGRADE,
            key=installation.key,
            loaded=loaded,
            plan=plan,
            installation=installation,
            variables=variables,
            bindings=dict(installation.bindings),
            job_id=job_id,
        )

    def plan_uninstall(self, *, tenant_id: str, installation: Installation) -> InstallationPlan:
        """Plan releasing every resource the installation consumes."""
        installed = self.installations.get_resources(tenant_id, installation.resources.values())
        resolution = resolve(
            ResolutionInput(
                installation=installation.key,
                intent=Intent.UNINSTALL,
                requested=[],
                installed={k: r.to_resolution() for k, r in installed.items()},
                published={},
            )
        )
        entry = EntryRef(
            plane=installation.plane,
            entry_id=installation.entry_id,
            version=installation.version,
            owner_tenant_id=installation.owner_tenant_id,
        )
        rows = [self._release_row(r, installed[r.resource_key]) for r in resolution.resources]
        # Reverse install order would be ideal; without the release's edges at hand,
        # dependents are released first by kind (pipelines and agents reference the rest).
        rows.sort(key=lambda row: (_RELEASE_ORDER.get(row.kind, 9), row.resource_logical_id))
        update_plan = UpdatePlan(
            from_entry=entry,
            to_version=installation.version,
            source_job_id=installation.last_job_id,
            resources=tuple(rows),
            levels=tuple((row.resource_logical_id,) for row in rows),
        )
        by_lid = {r.logical_id: r for r in resolution.resources}
        plan_doc = {
            "entry": entry.to_api_response(),
            "installation": installation.key,
            "intent": Intent.UNINSTALL.value,
            "resources": [
                _release_plan_row(
                    by_lid[row.resource_logical_id],
                    installed[by_lid[row.resource_logical_id].resource_key],
                )
                for row in rows
            ],
            "levels": [list(level) for level in update_plan.levels],
            "variables": [],
            "bindings": [],
        }
        return InstallationPlan(
            intent=Intent.UNINSTALL,
            installation_key=installation.key,
            entry=entry,
            resolution=resolution,
            plan=None,
            plan_doc=plan_doc,
            update_plan=update_plan,
            installation=installation,
            installed=installed,
        )

    # -- the shared core ------------------------------------------------------

    def _plan(
        self,
        *,
        tenant_id: str,
        actor: Actor,
        intent: Intent,
        key: str,
        loaded: LoadedPlanSource,
        plan: ImportPlan,
        installation: Installation | None,
        variables: dict[str, Any],
        bindings: dict[str, Any],
        job_id: str | None,
    ) -> InstallationPlan:
        requested = requested_resources(plan, loaded)
        keys = {_request_key(r, key) for r in requested}
        if installation is not None:
            keys |= set(installation.resources.values())
        installed = self.installations.get_resources(tenant_id, keys)
        published = self._published(plan.entry, requested, tenant_id)

        def run(entry_releases: Mapping[str, Sequence[EntryRelease]]) -> Resolution:
            return resolve(
                ResolutionInput(
                    installation=key,
                    intent=intent,
                    requested=requested,
                    installed={k: r.to_resolution() for k, r in installed.items()},
                    published=published,
                    entry_releases=entry_releases,
                    job_id=job_id,
                    # Only the hydration installer is the deploy, and only the deploy
                    # may move a platform-scope resource (the SYSTEM-partition views).
                    platform_deploy=actor.system_installer,
                )
            )

        resolution = run({})
        if not resolution.executable:
            # Remedies need the blocking entries' releases. Read only when blocked, and
            # only for the entries named, so an ordinary preview costs nothing extra.
            blocking = {
                inst
                for row in resolution.blocked
                if row.blocker
                for inst in (*row.blocker.blocking, key)
            }
            resolution = run(self._entry_releases(blocking))

        by_id = {r.logical_id: r for r in resolution.resources if r.logical_id}
        plan = _resolved_plan(plan, by_id)
        plan_doc = _annotated_plan_doc(plan, by_id, installed, key, intent)
        # Resources the new release no longer references are released. They are not in
        # the release's plan, so they are appended here with their shared key: the
        # executor addresses the shared record from the frozen plan and nothing else.
        plan_doc["resources"].extend(
            _release_plan_row(res, installed[res.resource_key])
            for res in resolution.resources
            if res.action is Action.RELEASE and res.resource_key in installed
        )

        update_plan = self._update_plan(
            tenant_id=tenant_id,
            actor=actor,
            intent=intent,
            plan=plan,
            installation=installation,
            resolution=resolution,
            installed=installed,
            variables=variables,
            bindings=bindings,
        )
        return InstallationPlan(
            intent=intent,
            installation_key=key,
            entry=plan.entry,
            resolution=resolution,
            plan=plan,
            plan_doc=plan_doc,
            update_plan=update_plan,
            installation=installation,
            installed=installed,
            warnings=tuple(plan.warnings) + (update_plan.warnings if update_plan else ()),
        )

    def _update_plan(
        self,
        *,
        tenant_id: str,
        actor: Actor,
        intent: Intent,
        plan: ImportPlan,
        installation: Installation | None,
        resolution: Resolution,
        installed: Mapping[str, InstalledResourceRecord],
        variables: Mapping[str, Any],
        bindings: Mapping[str, Any],
    ) -> UpdatePlan | None:
        by_id = {r.logical_id: r for r in resolution.resources if r.logical_id}
        source_ids = set(installation.resources) if installation else set()
        target_basis = RenderBasis(
            variables=dict(variables),
            declared_variables=tuple(v.to_api_response() for v in plan.variables),
            plan_bindings=tuple(b.to_api_response() for b in plan.bindings),
            binding_choices=dict(bindings),
            sibling_runtime_ids={
                # A sibling this job creates has no runtime id until it runs, so the
                # comparison renders a stand-in for it. Without one, an upgrade whose
                # updated resource references a newly added sibling could not render its
                # target and was refused, although the executor creates the sibling first
                # and renders the update with its real id (`_build_update_body`).
                **{
                    lid: created_sibling_placeholder(lid)
                    for lid, r in by_id.items()
                    if r.action is Action.CREATE
                },
                **{
                    lid: installed[r.resource_key].runtime_resource_id
                    for lid, r in by_id.items()
                    if r.action in (Action.ADOPT, Action.UPGRADE)
                    and r.resource_key in installed
                    and installed[r.resource_key].runtime_resource_id
                },
            },
        )
        warnings: list[str] = []
        rows: list[UpdateResourcePlan] = []
        for planned_row in plan.resources:
            lid = planned_row.resource_logical_id
            res = by_id.get(lid)
            if res is None or res.action is Action.BLOCKED:
                continue
            record = installed.get(res.resource_key)
            if res.action is Action.UPGRADE and res.revive and record is not None:
                rows.append(
                    self._revive_row(actor=actor, planned_row=planned_row, res=res, record=record)
                )
                continue
            if (
                res.action is Action.UPGRADE
                and record is not None
                and getattr(
                    DESTINATION_SPECS.get(planned_row.destination), "supersede_by_republish", False
                )
            ):
                # Versions by republishing (entity views): creating the new document
                # mints the next version in place. No reconcile, nothing removed.
                rows.append(
                    UpdateResourcePlan(
                        resource_logical_id=lid,
                        kind=str(planned_row.kind),
                        destination=planned_row.destination,
                        disposition=Disposition.ADD.value,
                        runtime_resource_id=record.runtime_resource_id or None,
                        from_version=record.version,
                        to_version=str(res.to_version),
                        source_resource_id=planned_row.source_resource_id,
                        reversible=True,
                        reason=f"republished at {res.to_version}; the previous version stays resolvable",
                        level=planned_row.level,
                        depends_on=tuple(planned_row.depends_on),
                    )
                )
                continue
            if res.action is Action.UPGRADE and record is not None:
                source = _side(planned_row, record.version)
                target = _side(planned_row, str(res.to_version))
                basis = (
                    RenderBasis.from_context(record.render) if record.render is not None else None
                )
                row = self._reconciler.plan_resource(
                    tenant_id=tenant_id,
                    actor=actor,
                    logical_id=lid,
                    source=source,
                    target=target,
                    runtime_id=record.runtime_resource_id or None,
                    base_basis=basis,
                    target_basis=target_basis,
                    warnings=warnings,
                )
                rows.append(row)
                continue
            if intent is not Intent.UPGRADE:
                continue  # an install only reconciles what it upgrades
            rows.append(
                _settled_row(
                    planned_row,
                    res,
                    record,
                    in_source=lid in source_ids,
                )
            )

        for res in resolution.resources:
            if res.action is Action.RELEASE and res.resource_key in installed:
                rows.append(self._release_row(res, installed[res.resource_key]))

        if not rows:
            return None
        bounded = within_diff_budget(rows)
        for before, after in zip(rows, bounded, strict=True):
            if before.disposition != after.disposition:
                warnings.append(f"{after.resource_logical_id}: {after.reason}")
        release_level = tuple(
            r.resource_logical_id
            for r in bounded
            if r.disposition == Disposition.REMOVED_FROM_TEMPLATE.value
        )
        acting = {r.resource_logical_id for r in bounded}
        levels = [tuple(lid for lid in level if lid in acting) for level in plan.levels]
        levels = [level for level in levels if level]
        if release_level:
            levels.append(release_level)
        from_version = installation.version if installation else plan.entry.version
        return UpdatePlan(
            from_entry=replace(plan.entry, version=from_version),
            to_version=plan.entry.version,
            source_job_id=installation.last_job_id if installation else "",
            resources=bounded,
            levels=tuple(levels),
            variables=plan.variables if intent is Intent.UPGRADE else (),
            warnings=tuple(warnings),
        )

    def _revive_row(
        self,
        *,
        actor: Actor,
        planned_row: Any,
        res: ResourceResolution,
        record: InstalledResourceRecord,
    ) -> UpdateResourcePlan:
        """Republish a resource Templates retired onto the identity it still holds.

        Not reconciled. What the retired copy contains does not matter — nothing governs
        with it any more — so the release's body is published as the next version, which
        for a schema mints the next major on the held block. That is an ordinary
        ``update``, executed by the ordinary update path.

        Refused when the destination copy cannot be read, or when it is in a state the
        removal does not explain: a tenant who deprecated or archived a schema block itself
        has made a decision no removal marker records, and publishing over it would undo
        that. A destination that archives on removal and declares a ``revive_path``
        (prompts) is expected to be ``archived`` — the worker restores it first.
        """
        destination = planned_row.destination
        runtime_id = record.runtime_resource_id or None
        disposition = Disposition.UPDATE.value
        reason = f"an earlier uninstall retired it; {res.to_version} is published onto it again"
        observed = (
            self.destinations.observe(
                destination=destination, runtime_resource_id=runtime_id, actor=actor
            )
            if runtime_id
            else None
        )
        data = observed.get("data", observed) if isinstance(observed, dict) else None
        status = str(data.get("status", "")) if isinstance(data, dict) else ""
        if not isinstance(data, dict):
            disposition = Disposition.REFUSED.value
            reason = (
                f"{destination} did not return the retired resource, so it cannot be "
                "brought back safely"
            )
        elif status and status not in _revivable_statuses(destination):
            disposition = Disposition.REFUSED.value
            reason = (
                f"it was {status} in {destination} by someone in this tenant, so it is not "
                "published again over that decision"
            )
        return UpdateResourcePlan(
            resource_logical_id=planned_row.resource_logical_id,
            kind=str(planned_row.kind),
            destination=destination,
            disposition=disposition,
            runtime_resource_id=runtime_id,
            variant=planned_row.variant,
            from_version=record.version,
            to_version=str(res.to_version),
            source_resource_id=planned_row.source_resource_id,
            update_verb=update_verb_for(destination, disposition),
            # The retired version is left as it was — publishing adds the next one — so
            # nothing this changes needs a snapshot to be undone.
            reversible=True,
            reason=reason,
            level=planned_row.level,
            depends_on=tuple(planned_row.depends_on),
        )

    def _release_row(
        self, res: ResourceResolution, record: InstalledResourceRecord
    ) -> UpdateResourcePlan:
        others = sorted(i.installation for i in res.impacts)
        reason = (
            "no other installation uses it: it is removed unless it was modified in this "
            "tenant, in which case it is kept"
            if res.last_consumer
            else "still used by " + ", ".join(others) + ", so it keeps running"
        )
        return UpdateResourcePlan(
            resource_logical_id=str(res.logical_id),
            kind=record.kind,
            destination=record.destination,
            disposition=Disposition.REMOVED_FROM_TEMPLATE.value,
            runtime_resource_id=record.runtime_resource_id or None,
            from_version=record.version,
            to_version="",
            source_resource_id=record.resource_ref,
            update_verb=update_verb_for(
                record.destination, Disposition.REMOVED_FROM_TEMPLATE.value
            ),
            reversible=False,
            reason=reason,
        )

    # -- catalog reads --------------------------------------------------------

    def _published(
        self, entry: EntryRef, requested: Iterable[RequestedResource], tenant_id: str
    ) -> dict[str, tuple[str, ...]]:
        out: dict[str, tuple[str, ...]] = {}
        for req in requested:
            if req.resource_ref in out:
                continue
            if entry.plane == PLANE_INTERNAL_TEMPLATE:
                owner = entry.owner_tenant_id or tenant_id
                records = self.catalog.list_template_versions(owner, entry.entry_id)
                field_name = "version"
            else:
                records = self.catalog.list_standalone_releases(req.resource_ref)
                field_name = "resource_version"
            versions = tuple(
                str(getattr(r, field_name, ""))
                for r in records
                if str(getattr(r, "publication_state", "published") or "published") == "published"
                and not getattr(r, "is_deprecated", False)
                and getattr(r, field_name, "")
            )
            # The release being installed pinned this version; it is published by
            # construction even when a governance flag hides it from "newest".
            out[req.resource_ref] = tuple(sorted(set(versions) | {req.pinned_version}))
        return out

    def _entry_releases(self, installations: Iterable[str]) -> dict[str, list[EntryRelease]]:
        out: dict[str, list[EntryRelease]] = {}
        for key in installations:
            try:
                plane, entry_id = split_installation_key(key)
            except ValueError:
                continue
            try:
                if plane == PLANE_PACKAGE:
                    out[key] = [
                        EntryRelease(
                            version=str(r.package_release_version),
                            ranges={
                                rr.standalone_resource_id: rr.declared_version_range
                                or f"={rr.resource_version}"
                                for rr in r.resolved_resources
                            },
                        )
                        for r in self.catalog.list_package_releases(entry_id)
                    ]
                elif plane == PLANE_RESOURCE:
                    out[key] = [
                        EntryRelease(
                            version=str(r.resource_version),
                            ranges={entry_id: f"^{r.resource_version}"},
                        )
                        for r in self.catalog.list_standalone_releases(entry_id)
                    ]
            except Exception:  # noqa: BLE001 — a remedy is advice; the block stands without it
                logger.warning("Could not read releases for a remedy", extra={"entry": key})
        return out


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

#: Release order for an uninstall: what references others first.
_RELEASE_ORDER = {
    "pipeline": 0,
    "agent": 1,
    "entity-view": 2,
    "skill": 3,
    "prompt": 4,
    "node": 5,
    "schema": 6,
}


def _assert_forward(entry_id: str, from_version: str, to_version: str) -> None:
    try:
        current, target = Version.parse(from_version), Version.parse(to_version)
    except Exception:  # noqa: BLE001 — a damaged stored version must not block an upgrade
        return
    if target == current:
        raise ActionUnavailableError(f"{entry_id!r} already runs {from_version}")
    if target < current:
        raise ActionUnavailableError(
            f"{to_version} is older than the installed {from_version}; downgrades are not supported"
        )


def _request_key(req: RequestedResource, installation: str) -> str:
    try:
        return resource_key(
            req.kind,
            req.resource_ref,
            instance=installation if req.private else None,
        )
    except ValueError:
        # A private identity kind is refused by the resolver against its shared key.
        return resource_key(req.kind, req.resource_ref)


def _release_plan_row(res: ResourceResolution, record: InstalledResourceRecord) -> dict[str, Any]:
    """The frozen-plan row for a resource this operation releases."""
    return {
        "resource_logical_id": res.logical_id,
        "kind": record.kind,
        "destination": record.destination,
        "source_resource_id": record.resource_ref,
        "resolved_version": record.version,
        "action": Action.RELEASE.value,
        "resource_key": res.resource_key,
        "runtime_resource_id": record.runtime_resource_id or None,
        "destination_scope": record.destination_scope,
        "level": 0,
        "depends_on": [],
    }


def _resolved_plan(plan: ImportPlan, by_id: Mapping[str, ResourceResolution]) -> ImportPlan:
    """The plan with each resource's version replaced by the one it will end up at."""
    resources = []
    for p in plan.resources:
        res = by_id.get(p.resource_logical_id)
        if res is not None and res.to_version and res.action is not Action.BLOCKED:
            p = replace(p, resolved_version=str(res.to_version))
        resources.append(p)
    return replace(plan, resources=tuple(resources))


def _revivable_statuses(destination: str) -> frozenset[str]:
    """The observed statuses a revive may publish onto, per destination."""
    spec = DESTINATION_SPECS.get(destination)
    if spec is not None and spec.revive_path:
        # Restored first, so the archive this destination applied on removal is expected.
        # `draft` is what a never-published prompt is restored to.
        return frozenset({"active", "draft", "archived"})
    return frozenset({"active"})


def _annotated_plan_doc(
    plan: ImportPlan,
    by_id: Mapping[str, ResourceResolution],
    installed: Mapping[str, InstalledResourceRecord],
    key: str,
    intent: Intent,
) -> dict[str, Any]:
    doc = plan.to_api_response()
    for row in doc.get("resources") or []:
        res = by_id.get(str(row.get("resource_logical_id")))
        if res is None:
            continue
        record = installed.get(res.resource_key)
        row["action"] = res.action.value
        row["resource_key"] = res.resource_key
        row["from_version"] = res.from_version
        row["pinned_version"] = next(
            (i.pinned_version for i in res.impacts if i.installation == key), None
        )
        if res.action in (Action.ADOPT, Action.UPGRADE) and record is not None:
            row["runtime_resource_id"] = record.runtime_resource_id or None
            row["destination_scope"] = record.destination_scope
            # Whether this operation is what makes the installation a consumer, so a
            # rollback removes exactly the consumer rows this job added and no others.
            row["new_consumer"] = key not in record.consumers
        if res.revive:
            # Read by `take_leases`: the lease is taken on a removed marker, and giving
            # it up must restore the marker rather than declare the resource live.
            row["revive"] = True
    doc["installation"] = key
    doc["intent"] = intent.value
    return doc


def _side(planned: Any, version: str) -> Side:
    return Side(
        resource_logical_id=planned.resource_logical_id,
        kind=str(planned.kind),
        destination=planned.destination or destination_for_kind(str(planned.kind)),
        source_resource_id=planned.source_resource_id,
        resolved_version=version,
        variant=planned.variant,
        level=planned.level,
        depends_on=tuple(planned.depends_on),
    )


def _settled_row(
    planned: Any,
    res: ResourceResolution,
    record: InstalledResourceRecord | None,
    *,
    in_source: bool,
) -> UpdateResourcePlan:
    """An upgrade row for a resource whose action needs no reconcile."""
    destination = planned.destination
    if res.action is Action.CREATE:
        disposition = Disposition.ADD.value
        reason = (
            "no longer installed in this tenant; the upgrade installs it again"
            if in_source
            else "new in the target version"
        )
    elif res.action is Action.ADOPT and not in_source:
        disposition = Disposition.ADOPT.value
        reason = f"already installed at {res.to_version}; shared with this installation"
    else:
        disposition = Disposition.UNCHANGED.value
        reason = (
            f"held at {res.to_version} because "
            + ", ".join(res.held_back_by)
            + " does not accept the newer version"
            if res.held_back_by
            else "the target version uses the installed version as it is"
        )
    return UpdateResourcePlan(
        resource_logical_id=planned.resource_logical_id,
        kind=str(planned.kind),
        destination=destination,
        disposition=disposition,
        runtime_resource_id=(record.runtime_resource_id or None) if record else None,
        variant=planned.variant,
        from_version=res.from_version or "",
        to_version=str(res.to_version or ""),
        source_resource_id=planned.source_resource_id,
        update_verb=update_verb_for(destination, disposition),
        reversible=bool(REVERSIBLE_DESTINATIONS.get(destination, False)),
        reason=reason,
        level=planned.level,
        depends_on=tuple(planned.depends_on),
    )
