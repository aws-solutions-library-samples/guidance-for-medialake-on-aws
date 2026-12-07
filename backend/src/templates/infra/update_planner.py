"""Build an :class:`~domain.update_plan.UpdatePlan` — the one adapter seam for it.

Everything *decided* here is decided in the domain layer (:mod:`domain.reconcile`,
:mod:`domain.update_plan`, :mod:`domain.body_render`). This module only does what a
pure function cannot: read the catalog, fetch artifact bytes, and ask each destination
what its copy of a resource looks like right now.

The three-way reconcile needs three documents per resource, and where each comes from
is the whole design:

* **base** — the old release's snapshot, re-rendered with the *originating job's*
  variables. Reconstructible because the artifact is immutable in both stores and
  rendering is a pure function; **verified** against the release's recorded checksum,
  never trusted.
* **theirs** — the destination's item route, the same seam rollback's ``observe`` uses.
* **target** — the new release's snapshot, rendered with the same variables.

Two invariants this module exists to hold:

**The same variables render both sides.** If the target were rendered with anything
else — a fresh default, a re-read declaration — the difference would show up as
"template changes" that the author never made, and the user would be asked to approve
someone else's edit as an update.

**A failure to establish any of the three is a refusal, not a guess.** An unverifiable
base or an unanswered item route yields ``REFUSED`` for that resource. A wrong base
does not fail visibly: it marks the author's changes as tenant drift and the tenant's
as converged, and produces a plausible plan that is wrong in both directions.

"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from aws_lambda_powertools import Logger
from domain.body_render import ChecksumMismatchError, RenderInputs, render_destination_body
from domain.errors import TemplateNotFoundError, UnresolvedVariableError
from domain.reconcile import ReconcileResult, reconcile
from domain.rollback import destination_revision, destination_updated_at
from domain.update_availability import newest_eligible_version
from domain.update_plan import (
    REVERSIBLE_DESTINATIONS,
    Disposition,
    UpdatePlan,
    UpdateResourcePlan,
    choose_disposition,
    update_verb_for,
)
from infra.destinations import DESTINATION_SPECS, Actor, DestinationClient
from infra.plan_loader import (
    PLANE_INTERNAL_TEMPLATE,
    PLANE_PACKAGE,
    PLANE_RESOURCE,
)

logger = Logger(child=True)

__all__ = [
    "RenderBasis",
    "Side",
    "UpdatePlanner",
    "newest_target_version",
    "orphaned_lineage_pairs",
    "updated_lineage_pairs",
]


def newest_target_version(
    catalog: Any,
    *,
    plane: str,
    entry_id: str,
    tenant_id: str,
    owner_tenant_id: str | None = None,
) -> str | None:
    """The newest version of an entry this tenant could be updated to.

    Reuses :func:`domain.update_availability.newest_eligible_version`, which is the same function
    the update-available indicator uses. That reuse is the point rather than a convenience: the chip
    that told the user an update exists and the planner that acts on it must agree about
    which version "newest" means, or a user follows a nudge to 1.3.7 and is handed
    1.3.6. It also inherits the governance half for free — a draft or deprecated release
    is never a target.

    ``owner_tenant_id`` matters only for the ``internal_template`` plane, and getting it
    wrong is silent: a shipped internal template lives in the **system** partition and is
    resolved into a tenant, so reading versions under the *caller's* tenant finds none and
    the planner reports "no version is available to update to" for an entry that has
    several (for example ``default-image-pipeline``). The
    job's own ``EntryRef`` records which partition it resolved from, and that is what is
    passed here; falling back to :meth:`resolve_internal_template` covers a job written
    before the field was populated.
    """
    if plane == PLANE_PACKAGE:
        return newest_eligible_version(
            catalog.list_package_releases(entry_id), version_field="package_release_version"
        )
    if plane == PLANE_RESOURCE:
        return newest_eligible_version(
            catalog.list_standalone_releases(entry_id), version_field="resource_version"
        )
    if plane == PLANE_INTERNAL_TEMPLATE:
        owner = owner_tenant_id
        if not owner:
            resolved = catalog.resolve_internal_template(entry_id, tenant_id=tenant_id)
            if resolved is None:
                return None
            owner = resolved[0]
        return newest_eligible_version(
            catalog.list_template_versions(owner, entry_id), version_field="version"
        )
    raise TemplateNotFoundError(f"unknown import plane {plane!r}")


@dataclass(frozen=True)
class Side:
    """One version's view of one resource, as the plan or the catalog describes it."""

    resource_logical_id: str
    kind: str
    destination: str
    source_resource_id: str
    resolved_version: str
    variant: str | None = None
    variables: Any = None
    level: int = 0
    depends_on: tuple[str, ...] = ()


@dataclass(frozen=True)
class RenderBasis:
    """Everything a body render depends on besides the release itself.

    The base of an upgrade renders with the basis the resource was **actually** created
    or last upgraded with (recorded on the installed resource); the target renders with
    the upgrading operation's basis. Nothing is read from a job, so an upgrade does not
    depend on which job created a shared resource, or on that job still existing.
    """

    variables: Mapping[str, Any] = field(default_factory=dict)
    declared_variables: Sequence[Mapping[str, Any]] = ()
    plan_bindings: Sequence[Mapping[str, Any]] = ()
    binding_choices: Mapping[str, Any] = field(default_factory=dict)
    sibling_runtime_ids: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def from_context(cls, context: Any) -> RenderBasis:
        return cls(
            variables=dict(getattr(context, "variables", {}) or {}),
            declared_variables=tuple(getattr(context, "declared_variables", ()) or ()),
            plan_bindings=tuple(getattr(context, "plan_bindings", ()) or ()),
            binding_choices=dict(getattr(context, "binding_choices", {}) or {}),
            sibling_runtime_ids=dict(getattr(context, "sibling_runtime_ids", {}) or {}),
        )


@dataclass
class UpdatePlanner:
    """Reconciles one live resource against a newer version of its release."""

    catalog: Any
    imports: Any
    artifacts: Any
    destinations: DestinationClient

    def plan_resource(
        self,
        *,
        tenant_id: str,
        actor: Actor,
        logical_id: str,
        source: Side | None,
        target: Side | None,
        runtime_id: str | None,
        base_basis: RenderBasis | None,
        target_basis: RenderBasis,
        warnings: list[str],
    ) -> UpdateResourcePlan:
        """One resource's disposition. ``source``/``target`` absent ⇒ removed/added."""
        side = target or source
        assert side is not None  # one of them exists by construction
        destination = side.destination
        spec = DESTINATION_SPECS.get(destination)

        reconciled: ReconcileResult | None = None
        precondition: dict[str, Any] = {}
        refusal = ""
        live = True

        if source is not None and target is not None and runtime_id:
            live = self._is_live(tenant_id, destination, str(runtime_id))
            if live and spec is not None and spec.updatable and base_basis is None:
                refusal = (
                    "what was originally installed cannot be reconstructed: the resource "
                    "carries no record of how it was rendered"
                )
            elif live and spec is not None and spec.updatable and base_basis is not None:
                observed = self.destinations.observe(
                    destination=destination,
                    runtime_resource_id=str(runtime_id),
                    actor=actor,
                    variant=side.variant if spec.requires_variant else None,
                )
                try:
                    base = self._render(base_basis, source)
                    desired = self._render(target_basis, target)
                except ChecksumMismatchError as exc:
                    refusal = (
                        "the version originally installed could not be verified, so what "
                        f"changed cannot be established ({exc})"
                    )
                    logger.error(
                        "Refusing to plan an update over an unverifiable artifact",
                        extra={"resource": logical_id},
                    )
                except UnresolvedVariableError as exc:
                    refusal = (
                        f"{target.resolved_version} needs a value that this installation "
                        f"does not carry ({exc}). Supply it with the upgrade."
                    )
                except Exception as exc:  # noqa: BLE001 — one resource, never the plan
                    refusal = f"this resource could not be rendered for comparison: {exc}"
                    logger.warning(
                        "Could not render a resource for update comparison",
                        extra={"resource": logical_id, "error": str(exc)},
                    )
                else:
                    reconciled = reconcile(base, observed, desired, observed=observed is not None)
                    if observed is None:
                        warnings.append(
                            f"{logical_id}: {destination} did not return the resource, so "
                            "changes in this tenant could not be inspected"
                        )
                    precondition = self._precondition(
                        spec,
                        observed,
                        self.destinations.read_precondition_source(
                            destination=destination,
                            runtime_resource_id=str(runtime_id),
                            actor=actor,
                            variant=side.variant if spec.requires_variant else None,
                        ),
                    )

        disposition, reason = choose_disposition(
            in_source=source is not None,
            in_target=target is not None,
            runtime_resource_id=str(runtime_id) if runtime_id else None,
            live=live,
            updatable=bool(spec is not None and spec.updatable),
            reconciled=reconciled,
            refusal_reason=refusal,
        )

        return UpdateResourcePlan(
            resource_logical_id=logical_id,
            kind=side.kind,
            destination=destination,
            disposition=disposition,
            display_name=self._display_name(target or side),
            runtime_resource_id=str(runtime_id) if runtime_id else None,
            variant=side.variant,
            from_version=source.resolved_version if source else "",
            to_version=target.resolved_version if target else "",
            source_resource_id=side.source_resource_id,
            update_verb=update_verb_for(destination, disposition),
            reversible=bool(REVERSIBLE_DESTINATIONS.get(destination, False)),
            template_changes=reconciled.template_changes if reconciled else (),
            tenant_drift=reconciled.tenant_drift if reconciled else (),
            conflicts=reconciled.conflicts if reconciled else (),
            unobservable=reconciled.unobservable if reconciled else (),
            converged=reconciled.converged if reconciled else (),
            precondition=precondition,
            reason=reason,
            level=(target or source).level if (target or source) else 0,
            depends_on=(target or source).depends_on if (target or source) else (),
        )

    def _display_name(self, side: Side) -> str:
        """The author's human name for one resource, or ``""``.

        Read from the release record — the same object ``_render`` already fetches, so
        this costs no extra round trip on the side being rendered and one cheap ``GetItem``
        on a side that is not (an ``ADD`` or a ``REMOVED_FROM_TEMPLATE``).

        Never raises. A missing name is a cosmetic loss and the logical id is a correct
        fallback; failing the preview over it would trade the whole update for a label.
        """
        try:
            record = self.catalog.get_standalone_release(
                side.source_resource_id, side.resolved_version
            )
        except Exception:  # noqa: BLE001 — a label is never worth failing a preview for
            return ""
        return str(getattr(record, "name", "") or "") if record is not None else ""

    def _is_live(self, tenant_id: str, destination: str, runtime_id: str) -> bool:
        """Whether the resource still exists, per the single liveness owner.

        Read from lineage rather than from the destination, deliberately. Liveness has
        one owner and one definition; asking the destination here would create a second,
        and the two would disagree during the window a deletion event has not yet been
        applied. A **missing** lineage row reads as live: rows written before this path
        existed are legitimate, and refusing them would make every pre-existing import
        un-updatable to enforce a record we simply do not have.
        """
        lineage = self.imports.get_lineage(
            tenant_id, destination=destination, runtime_resource_id=runtime_id
        )
        return True if lineage is None else bool(lineage.live)

    @staticmethod
    def _precondition(
        spec: Any,
        observed: dict[str, Any] | None,
        guarded: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Freeze the optimistic-concurrency value the executor will check.

        Frozen **at preview**, which is what gives a precondition failure at execution
        its meaning: the resource changed between the user seeing the diff and the run
        applying it. Read fresh at execution instead, it could never fail and would
        protect nothing.

        Both signals are recorded where both exist. The revision counter is the one to
        trust — ``updatedAt`` moves for writes that are *ours*, since the pipelines
        service finishes deploying ~31s after the import's state machine has already
        finished — and the timestamp is the fallback for destinations that publish no
        counter. Which one the executor sends is the spec's ``update_precondition``.

        ``guarded`` is the record the destination actually compares the header against,
        where that is **not** the item (``precondition_path`` — prompts guard the draft).
        Reading the value from the item there produced a header that could never match:
        item and draft are separate records with timestamps microseconds apart, so every
        prompt update was refused ``Draft was modified by another request``. Falls back
        to ``observed`` when the destination guards what it serves.
        """
        source = guarded if guarded is not None else observed
        if source is None:
            return {}
        out: dict[str, Any] = {}
        if spec.revision_field:
            revision = destination_revision(source, spec.revision_field)
            if revision is not None:
                out["revision"] = revision
                out["revision_field"] = spec.revision_field
        stamp = destination_updated_at(source)
        if stamp:
            out["expected_updated_at"] = stamp
        if spec.update_precondition:
            out["header"] = spec.update_precondition
        return out

    def _render(self, basis: RenderBasis, side: Side) -> dict[str, Any]:
        """Render one side's destination payload from its published snapshot.

        The **same** renderer the import create path uses, against a different release,
        so a base produced here cannot drift from what was actually sent.
        """
        record = self.catalog.get_standalone_release(side.source_resource_id, side.resolved_version)
        if record is None:
            raise ValueError(
                f"{side.source_resource_id}@{side.resolved_version} is no longer in the catalog"
            )
        spec = DESTINATION_SPECS.get(side.destination)
        return render_destination_body(
            self.artifacts.get_bytes(record.snapshot_s3_key),
            RenderInputs(
                content_type=getattr(record, "content_type", "") or "",
                resource_logical_id=side.resource_logical_id,
                destination=side.destination,
                source_resource_id=side.source_resource_id,
                resolved_version=side.resolved_version,
                resource_name=getattr(record, "name", "") or "",
                name_field=spec.name_field if spec else "name",
                name_slug=spec.name_slug if spec else False,
                variables=basis.variables,
                declared_variables=basis.declared_variables,
                plan_bindings=basis.plan_bindings,
                binding_choices=basis.binding_choices,
                sibling_runtime_ids=basis.sibling_runtime_ids,
            ),
            expected_checksum=getattr(record, "checksum_sha256", None),
        )


def updated_lineage_pairs(plan: UpdatePlan) -> tuple[tuple[str, str], ...]:
    """``(destination, runtime_id)`` for every resource an update actually changed."""
    return tuple(
        (row.destination, str(row.runtime_resource_id))
        for row in plan.resources
        if row.disposition == Disposition.UPDATE.value and row.runtime_resource_id
    )


def orphaned_lineage_pairs(plan: UpdatePlan) -> tuple[tuple[str, str], ...]:
    """``(destination, runtime_id)`` for every resource the target stopped shipping."""
    return tuple(
        (row.destination, str(row.runtime_resource_id))
        for row in plan.resources
        if row.disposition == Disposition.REMOVED_FROM_TEMPLATE.value and row.runtime_resource_id
    )
