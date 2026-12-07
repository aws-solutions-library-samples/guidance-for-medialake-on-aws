"""The update plan — per-resource dispositions, not a job-level verb. Pure.

**The single thing this design gets right that a naive one gets wrong: update is not
one operation**. The four destinations have structurally different version
models, so a planner that models "update the resource" is correct for exactly one of
them:

======== ====================================== ======================= ============
kind     version model                          verb                    destructive?
======== ====================================== ======================= ============
schemas  a published version is immutable       **new version**, then   no — additive
         and majors are pinned by consumers     publish                 by construction
prompts  draft is mutable; publishing freezes    ``PUT /draft`` then     no
         a numbered version, moves ``latest``   publish → N+1
pipelines ``PATCH`` mints a version; deploy      patch then redeploy     **yes** in
         makes it live                                                  effect
agents   ``PATCH`` mutates in place; no          patch                   **yes** — no
         version axis                                                   prior state
======== ====================================== ======================= ============

Two consequences are encoded in the plan rather than discovered at execution time:
schemas and prompts update by *addition*, so the old contract survives and an update
is safe even under drift; pipelines and agents update by *mutation*, and only
pipelines have a version to fall back to. **An agent update is the only genuinely
irreversible one** and is gated accordingly.

Like :class:`~domain.import_plan.ImportPlan`, this is the preview artifact *and*, once
accepted, the frozen contract. Nothing is re-derived at execution time, because
a release republished between preview and execution would otherwise act on something
the user never saw — and here the stakes are higher than for an import, since the thing
being acted on is a resource the tenant already depends on.

"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from domain.import_plan import EntryRef, PlannedVariable
from domain.reconcile import FieldChange, FieldConflict, ReconcileResult

__all__ = [
    "Choice",
    "Disposition",
    "MAX_FROZEN_PLAN_DIFF_BYTES",
    "REVERSIBLE_DESTINATIONS",
    "UpdatePlan",
    "UpdateResourcePlan",
    "UpdateVerb",
    "choose_disposition",
    "levels_for",
    "update_verb_for",
    "within_diff_budget",
]


class Disposition(StrEnum):
    """What the plan intends to do with one resource. Closed."""

    #: In the target, not in the source. Create it, then rebind siblings that point
    #: at it — which is why ``levels`` is carried: an added resource can be a
    #: dependency of an existing one.
    ADD = "add"
    #: In the target, not in the source, and **already installed** by another entry
    #: at a version inside the target's range. Nothing is sent to a destination; this
    #: installation becomes one more consumer of the shared copy.
    ADOPT = "adopt"
    #: In both, and the author changed something the tenant did not.
    UPDATE = "update"
    #: In both, and there is nothing to do.
    UNCHANGED = "unchanged"
    #: In the source, not in the target. This installation stops consuming it. The
    #: resource is deleted only when no other installation uses it and the tenant has
    #: not modified it; otherwise it keeps running.
    REMOVED_FROM_TEMPLATE = "removed_from_template"
    #: Both sides changed the same field differently. Parks for a human.
    CONFLICT = "conflict"
    #: Cannot be reasoned about at all: base reconstruction failed its checksum, the
    #: item route did not answer, the destination declares no update route, or the
    #: tenant deleted the resource. Consistent with the retry predicate's rule that a
    #: resource the tenant deliberately deleted is never re-created.
    REFUSED = "refused"


class UpdateVerb(StrEnum):
    """*How* an update lands, per destination."""

    #: Mint a new immutable version and publish it. Schemas, prompts.
    NEW_VERSION = "new_version"
    #: Mutate, then make live. Pipelines.
    PATCH_AND_REDEPLOY = "patch_and_redeploy"
    #: Mutate in place, no second call and no version axis. Agents.
    PATCH_IN_PLACE = "patch_in_place"
    #: Nothing will be sent to a destination.
    NONE = "none"


class Choice(StrEnum):
    """What a user may decide about a conflicted resource.

    **A conflict is never auto-resolved and never silently overwritten.** The tenant's
    edit is the thing the platform has least right to discard, and the no-overwrite rule exists
    precisely because the available mechanism (hydration's delete-and-reimport) would
    discard it.
    """

    #: Skip this resource; stay on the old template version for it. Always available.
    KEEP_MINE = "keep_mine"
    #: Replace with the target, discarding the tenant's edit. Only with explicit
    #: per-resource confirmation, and only where ``reversible``.
    TAKE_THEIRS = "take_theirs"
    #: Apply the non-conflicting template changes, keep the tenant's value on
    #: conflicting fields. Only where structural drift was available.
    MERGE = "merge"


#: Whether a destination's update can be undone, and *by what mechanism*.
#:
#: Not a property of the plan or of the change — a property of the destination's
#: version model, which is why it is a table here and not a computed field. It drives
#: what the UI may offer and, for agents, whether a pre-update snapshot is mandatory:
#: "we changed your agent and cannot undo it" is not an acceptable outcome of clicking
#: a chip.
REVERSIBLE_DESTINATIONS: Mapping[str, bool] = {
    # The old published version still exists; revert = re-point the pin/alias.
    "schemas": True,
    "prompts": True,
    # The prior pipeline version is retained and re-deployable.
    "pipelines": True,
    # The Agents API makes an agent update a REPUBLISH: a new immutable `AgentVersion`
    # is published and made the default, and every prior version stays resolvable, so
    # a revert is re-pointing the default. This reverses today's in-place `PATCH`, the
    # one update with no version axis — which is why the pre-update snapshot it
    # mandated is no longer required for agents.
    "agents": True,
    # No update route at all, so the question does not arise.
    "nodes": False,
    # The Agents API makes a skill update a republish too: a new `SkillVersion` and a re-pointed
    # default. Previously there was no update route (REFUSED); the Agents API now states the semantics.
    "skills": True,
}

#: Which verb each destination's update uses. A row, so "which verb" never becomes a
#: branch in the executor (the same discipline as ``delete_method``).
_VERB_BY_DESTINATION: Mapping[str, str] = {
    "schemas": UpdateVerb.NEW_VERSION.value,
    "prompts": UpdateVerb.NEW_VERSION.value,
    "pipelines": UpdateVerb.PATCH_AND_REDEPLOY.value,
    # Publish a new `AgentVersion`/`SkillVersion` and re-point the default — the
    # same NEW_VERSION shape as schemas and prompts, not the former in-place PATCH.
    "agents": UpdateVerb.NEW_VERSION.value,
    "skills": UpdateVerb.NEW_VERSION.value,
}


def update_verb_for(destination: str, disposition: str) -> str:
    """The verb for one resource, or ``NONE`` where nothing will be sent.

    ``ADD`` deliberately reports ``NONE``: an added resource goes through the *create*
    path, not the update path, and giving it an update verb would invite an executor to
    patch a resource that does not exist yet.

    ``CONFLICT`` reports the destination's real verb, because a conflict is a decision
    pending rather than a decision made: the row is telling a user "if you resolve this,
    here is how it lands", and ``take_theirs`` and ``merge`` both go down the update path.
    Reporting ``NONE`` there would describe the one outcome (``keep_mine``) that is not
    yet chosen.
    """
    if disposition in {
        Disposition.UNCHANGED.value,
        Disposition.REMOVED_FROM_TEMPLATE.value,
        Disposition.REFUSED.value,
        Disposition.ADD.value,
        Disposition.ADOPT.value,
    }:
        return UpdateVerb.NONE.value
    return _VERB_BY_DESTINATION.get(destination, UpdateVerb.NONE.value)


def choose_disposition(
    *,
    in_source: bool,
    in_target: bool,
    runtime_resource_id: str | None,
    live: bool,
    updatable: bool,
    reconciled: ReconcileResult | None,
    refusal_reason: str = "",
) -> tuple[str, str]:
    """Decide one resource's disposition. Returns ``(disposition, reason)``.

    The order of these tests is the policy, and it is refuse-first on purpose. Every
    early return is a case where the planner **cannot** establish something it would
    need in order to act safely, and in each of them the honest answer is a refusal
    that names the gap rather than a plausible-looking plan:

    1. **not in the target** ⇒ ``REMOVED_FROM_TEMPLATE``, before anything else. It is
       not a failure and it is not an update; the resource keeps running.
    2. **not in the source** ⇒ ``ADD``. Nothing to reconcile against.
    3. **no runtime id, or not live** ⇒ ``REFUSED``. The tenant deleted it, or it never
       landed. Re-creating it would resurrect something deliberately removed.
    4. **the destination declares no update route** ⇒ ``REFUSED``, fail closed.
    5. **no reconcile result** ⇒ ``REFUSED``. Base reconstruction failed its checksum,
       or the item route did not answer. A wrong base makes every field verdict wrong
       in a plausible way, which is worse than refusing.
    6. **conflicts** ⇒ ``CONFLICT``, which parks for a person.
    7. otherwise ``UPDATE``, or ``UNCHANGED`` when the diff is empty or fully
       converged.
    """
    if not in_target:
        return (
            Disposition.REMOVED_FROM_TEMPLATE.value,
            "this resource is not part of the target version; it keeps running and is "
            "no longer maintained by this template",
        )
    if not in_source:
        return Disposition.ADD.value, "new in the target version"
    if not runtime_resource_id or not live:
        return (
            Disposition.REFUSED.value,
            refusal_reason
            or "the resource this would update is not running in the tenant; an update "
            "never re-creates something that was deleted",
        )
    if not updatable:
        return (
            Disposition.REFUSED.value,
            refusal_reason
            or "this destination declares no update route, so an update cannot be "
            "performed without guessing at its semantics",
        )
    if reconciled is None:
        return (
            Disposition.REFUSED.value,
            refusal_reason
            or "the version originally imported could not be reconstructed and verified, "
            "so what changed cannot be established",
        )
    if reconciled.conflicts:
        return (
            Disposition.CONFLICT.value,
            f"{len(reconciled.conflicts)} field(s) were changed both by the template "
            "author and in this tenant",
        )
    if reconciled.is_noop:
        return Disposition.UNCHANGED.value, "the target version changes nothing here"
    return Disposition.UPDATE.value, ""


@dataclass(frozen=True)
class UpdateResourcePlan:
    """One resource's disposition, and everything a user needs to judge it."""

    #: The join key across versions — the whole reason publish lints its stability
    #: (:mod:`domain.logical_id_stability`).
    resource_logical_id: str
    kind: str
    destination: str
    disposition: str
    #: The author's human name for this resource, from its release record — "Review
    #: System Prompt", not ``prompt.review.system``.
    #:
    #: On the row rather than looked up by the client, because the client has nothing to
    #: look it up *with*: the resource has no catalog detail page of its own, and the
    #: entry's name is the package's, not this resource's. Empty when the release could
    #: not be read, in which case the surface falls back to the logical id — which is the
    #: join key and correct, just unfriendly.
    display_name: str = ""
    #: ``None`` ⇒ the resource is new in the target version.
    runtime_resource_id: str | None = None
    variant: str | None = None
    from_version: str = ""
    to_version: str = ""
    source_resource_id: str = ""
    update_verb: str = UpdateVerb.NONE.value
    reversible: bool = False
    #: What the AUTHOR changed (``base → target``). Tenant-independent.
    template_changes: tuple[FieldChange, ...] = ()
    #: What the TENANT changed (``base → theirs``).
    tenant_drift: tuple[FieldChange, ...] = ()
    conflicts: tuple[FieldConflict, ...] = ()
    #: Governed paths the destination's item route did not report. Non-empty ⇒ no
    #: field-level merge is offered for this resource.
    unobservable: tuple[str, ...] = ()
    #: Paths the author and the tenant both moved **to the same value**. Applied as a
    #: no-op, reported because it is the difference between "the template changed 40
    #: fields" and "the template changed 40 fields, 38 of which you already have".
    #: Without it a reviewer reads the raw diff and over-estimates the update.
    converged: tuple[str, ...] = ()
    #: The value the executor will send as an optimistic-concurrency precondition,
    #: and the field it came from. Frozen at preview: that is what makes a
    #: precondition failure at execution mean "the tenant edited it since", which is
    #: the signal the update design refuses to treat as a transient.
    precondition: Mapping[str, Any] = field(default_factory=dict)
    #: Why, in one sentence, for a disposition that is not an ordinary update.
    reason: str = ""
    #: Dependency level, reused from the import planner — a prompt that pins a schema
    #: must be updated after it.
    level: int = 0
    depends_on: tuple[str, ...] = ()

    @property
    def blocked(self) -> bool:
        """Whether this resource stops the plan being submittable as it stands."""
        return self.disposition in {Disposition.CONFLICT.value, Disposition.REFUSED.value}

    @property
    def acts(self) -> bool:
        """Whether accepting the plan changes anything for this resource."""
        return self.disposition in {
            Disposition.UPDATE.value,
            Disposition.ADD.value,
            Disposition.ADOPT.value,
            Disposition.REMOVED_FROM_TEMPLATE.value,
        }

    @property
    def available_choices(self) -> tuple[str, ...]:
        """What a user may decide about this resource.

        ``keep_mine`` is always available — skipping is the one answer that can never
        destroy anything. ``take_theirs`` needs the destination to be reversible,
        because "discard your edit" is only an acceptable offer when the discard can be
        undone. ``merge`` needs structural drift to have been fully observable, since a
        merge writes field-by-field and cannot write over a field nobody could read.
        """
        if self.disposition != Disposition.CONFLICT.value:
            return ()
        choices = [Choice.KEEP_MINE.value]
        if self.reversible:
            choices.append(Choice.TAKE_THEIRS.value)
        if not self.unobservable:
            choices.append(Choice.MERGE.value)
        return tuple(choices)

    def to_api_response(self) -> dict[str, Any]:
        return {
            "resource_logical_id": self.resource_logical_id,
            "kind": self.kind,
            "destination": self.destination,
            "disposition": self.disposition,
            "display_name": self.display_name,
            "runtime_resource_id": self.runtime_resource_id,
            "variant": self.variant,
            "from_version": self.from_version,
            "to_version": self.to_version,
            "source_resource_id": self.source_resource_id,
            "update_verb": self.update_verb,
            "reversible": self.reversible,
            "template_changes": [c.to_api_response() for c in self.template_changes],
            "tenant_drift": [c.to_api_response() for c in self.tenant_drift],
            "conflicts": [c.to_api_response() for c in self.conflicts],
            "unobservable": list(self.unobservable),
            "converged": list(self.converged),
            "precondition": dict(self.precondition),
            "available_choices": list(self.available_choices),
            "reason": self.reason,
            "level": self.level,
            "depends_on": list(self.depends_on),
        }


@dataclass(frozen=True)
class UpdatePlan:
    """The preview artifact, and once accepted the frozen contract."""

    from_entry: EntryRef
    #: The pinned target, **never** ``"latest"``. A plan that resolved "latest" at
    #: execution time would act on a release published after the user approved.
    to_version: str = ""
    #: The import this updates. Read-only: a terminal job is closed to everything
    #: except ``ttl``, so the audit record and rollback report must not change after
    #: the fact — which is why the update is a new job.
    source_job_id: str = ""
    resources: tuple[UpdateResourcePlan, ...] = ()
    #: Dependency order, reused from the import planner.
    levels: tuple[tuple[str, ...], ...] = ()
    #: The TARGET release's variable surface, with ``supplied`` reflecting the
    #: originating import's values plus anything answered for this update.
    #:
    #: Present because a new release may **declare a variable the original import
    #: never had**, and the originating job cannot have a value for it. Rendering the
    #: target without one raises ``TEMPLATE-013`` deep in the planner, where the broad
    #: per-resource handler turned it into "this resource could not be rendered for
    #: comparison" — a message that names the symptom and hides the cause, on a row
    #: whose ``REFUSED`` disposition accepts no answer. The update was then a dead
    #: end: the values could not be supplied, because the update path deliberately
    #: does not re-collect them.
    #:
    #: So the missing ones are named here, on the plan, the same way the import
    #: preview names them — and the same way it blocks until they are answered.
    variables: tuple[PlannedVariable, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def missing_variables(self) -> tuple[str, ...]:
        """Variables the target requires that nothing has a value for.

        Only ever variables the new release ADDED: one carried over from the original
        import is already supplied, and one that has a default is satisfied by it.
        """
        return tuple(v.name for v in self.variables if v.missing)

    @property
    def new_variables(self) -> tuple[str, ...]:
        """Variables the target declares that the originating import did not supply.

        Includes the satisfied-by-default ones, which the missing set excludes: a
        client rendering "what does this update newly ask for" wants both, and the
        submit gate wants only the unanswered.
        """
        return tuple(v.name for v in self.variables if not v.supplied)

    @property
    def conflicted(self) -> tuple[str, ...]:
        return tuple(
            r.resource_logical_id
            for r in self.resources
            if r.disposition == Disposition.CONFLICT.value
        )

    @property
    def refused(self) -> tuple[str, ...]:
        return tuple(
            r.resource_logical_id
            for r in self.resources
            if r.disposition == Disposition.REFUSED.value
        )

    @property
    def orphaned(self) -> tuple[str, ...]:
        return tuple(
            r.resource_logical_id
            for r in self.resources
            if r.disposition == Disposition.REMOVED_FROM_TEMPLATE.value
        )

    @property
    def blocked(self) -> bool:
        """Whether this plan can be submitted as it stands.

        Same shape as the import preview's ``would_park``/``missing_variables``: the
        preview *says so* before the user commits, rather than the user finding out
        from a job that stopped. A blocked plan needs per-resource choices first,
        or a value for a variable the new release added.
        """
        return bool(self.conflicted or self.refused or self.missing_variables)

    @property
    def is_noop(self) -> bool:
        """Whether accepting this plan **as planned** would change nothing anywhere.

        Reads dispositions only, so a ``CONFLICT`` counts as no work — which is correct
        for an unanswered plan and wrong for an answered one. Use
        :meth:`is_noop_given` wherever choices are in hand.
        """
        return not any(r.acts for r in self.resources)

    def is_noop_given(self, choices: Mapping[str, str] | None = None) -> bool:
        """Whether the plan changes nothing **once the choices are applied**.

        A conflict is work unless it has been answered ``keep_mine``:

        * answered ``take_theirs`` or ``merge`` — the executor sends an update for it
          (``workers.import_task.update``'s ``resolved_conflict`` branch);
        * **not answered at all** — the job parks and asks, which is work in the only
          sense that matters here: something happens, and the outcome is not yet known.
          Treating an undecided conflict as a no-op would refuse the submit with "would
          change nothing" and leave the user no way to reach the decision;
        * answered ``keep_mine`` — the one answer that leaves the resource alone, so a
          plan answered entirely that way really does change nothing.

        Judging this with :attr:`is_noop` instead read dispositions only, so a plan whose
        only rows were conflicts was refused the moment someone chose ``take_theirs`` —
        which made that choice unreachable for such a plan.
        """
        answered = dict(choices or {})
        return not any(
            r.acts
            or (
                r.disposition == Disposition.CONFLICT.value
                and answered.get(r.resource_logical_id) != Choice.KEEP_MINE.value
            )
            for r in self.resources
        )

    @property
    def irreversible(self) -> tuple[str, ...]:
        """Resources whose update cannot be undone — agents, in practice.

        Surfaced on the plan and not only per resource, because it is the one thing a
        user must be told *before* approving the whole update rather than while
        reading down a list.
        """
        return tuple(r.resource_logical_id for r in self.resources if r.acts and not r.reversible)

    def to_api_response(self) -> dict[str, Any]:
        return {
            "from_entry": self.from_entry.to_api_response(),
            "to_version": self.to_version,
            "source_job_id": self.source_job_id,
            "resources": [r.to_api_response() for r in self.resources],
            "levels": [list(level) for level in self.levels],
            # Same field names the import preview uses, so a client renders one
            # variable form for both flows rather than two that drift.
            "variables": [v.to_api_response() for v in self.variables],
            "missing_variables": list(self.missing_variables),
            "new_variables": list(self.new_variables),
            "conflicted": list(self.conflicted),
            "refused": list(self.refused),
            "orphaned": list(self.orphaned),
            "irreversible": list(self.irreversible),
            "blocked": self.blocked,
            "is_noop": self.is_noop,
            "warnings": list(self.warnings),
        }


#: How many bytes of serialized diff the frozen plan may carry, in total.
#:
#: The plan is frozen onto the update job, and that job is one DynamoDB item —
#: 400 KB, hard, shared with ``run_parameters.plan``, up to a hundred
#: ``resource_states`` rows and later a set of pre-update snapshots. A conflict carries
#: three copies of every value (``base``/``theirs``/``target``) and a snapshot adds a
#: fourth, so a handful of resources with large bodies can reach the ceiling on their
#: own.
#:
#: Bounded at **preview**, which is the whole point: without this the oversize is
#: discovered by ``transact_write_items`` at submit, surfacing as an unmapped 500 on a
#: click the user was told would work — and a plan parked at the ceiling could never be
#: resolved, because ``set_update_choices`` writes the same item.
MAX_FROZEN_PLAN_DIFF_BYTES = 240_000


def _diff_bytes(row: UpdateResourcePlan) -> int:
    """Serialized size of one resource's diff document.

    Measures every variable-length collection the row carries and nothing else: the
    fixed fields are bounded by construction (ids, versions, enum values), so counting
    them would add a constant to every comparison without changing any decision.

    ``converged`` and ``unobservable`` are in here because they are *lists of paths* and
    a document can have a great many of them — a resource where the author and the tenant
    made the same forty edits carries forty converged paths and no conflicts at all. They
    were omitted when this was written and added to the row afterwards, which made the
    budget under-count exactly the row it was cheapest to under-count.
    """
    import json  # noqa: PLC0415 — measurement only, not on the hot path

    try:
        return len(
            json.dumps(
                {
                    "template_changes": [c.to_api_response() for c in row.template_changes],
                    "tenant_drift": [c.to_api_response() for c in row.tenant_drift],
                    "conflicts": [c.to_api_response() for c in row.conflicts],
                    "converged": list(row.converged),
                    "unobservable": list(row.unobservable),
                },
                default=str,
            ).encode()
        )
    except (TypeError, ValueError):  # pragma: no cover — `default=str` makes this unreachable
        return MAX_FROZEN_PLAN_DIFF_BYTES + 1


def within_diff_budget(
    resources: Sequence[UpdateResourcePlan],
    *,
    budget: int = MAX_FROZEN_PLAN_DIFF_BYTES,
) -> tuple[UpdateResourcePlan, ...]:
    """Refuse the fewest resources needed to bring the plan's diff under ``budget``.

    **Refused, never truncated**, and that is the load-bearing decision. A conflict's
    ``theirs`` value is not display data: ``merge`` writes it back onto the conflicting
    paths at execution time (``workers.import_task.update``), so a shortened value would
    be written into the tenant's resource. Truncating here would turn a size problem into
    silent data corruption — precisely the class of failure the planner refuses over.

    Largest-first, so the fewest resources are lost and the outcome does not depend on
    the order the union happened to produce. Ties break on logical id, so two runs of the
    same preview cannot refuse different resources.

    Clearing the diff is what reclaims the bytes — **every collection ``_diff_bytes``
    measures**, or the refused row still carries the weight it was refused for. A refused
    row keeps its identity and its reason, which is all the surface needs to explain the
    refusal by name.
    """
    from dataclasses import replace  # noqa: PLC0415 — one call site

    sizes = {row.resource_logical_id: _diff_bytes(row) for row in resources}
    total = sum(sizes.values())
    if total <= budget:
        return tuple(resources)

    over: set[str] = set()
    # Descending size, ascending logical id — a total order, so this is deterministic.
    for logical_id, size in sorted(sizes.items(), key=lambda kv: (-kv[1], kv[0])):
        if total <= budget:
            break
        over.add(logical_id)
        total -= size

    out: list[UpdateResourcePlan] = []
    for row in resources:
        if row.resource_logical_id not in over:
            out.append(row)
            continue
        out.append(
            replace(
                row,
                disposition=Disposition.REFUSED.value,
                update_verb=update_verb_for(row.destination, Disposition.REFUSED.value),
                template_changes=(),
                tenant_drift=(),
                conflicts=(),
                converged=(),
                unobservable=(),
                reason=(
                    "the differences on this resource are too large to record on the "
                    f"update job ({sizes[row.resource_logical_id]:,} bytes of a "
                    f"{budget:,} byte budget shared by the whole update). Update it on "
                    "its own, or reduce what this version changes."
                ),
            )
        )
    return tuple(out)


def levels_for(
    resources: Sequence[UpdateResourcePlan],
    source_levels: Sequence[Sequence[str]] = (),
) -> tuple[tuple[str, ...], ...]:
    """Dependency levels for the update, derived from the source job's own plan.

    Reused rather than recomputed, for the same reason rollback reuses them in
    reverse: an update has the same ordering problem as an import — a prompt that
    pins a schema must be updated after it — and deriving the order from anything
    other than the structure creation walked lets the two drift.

    Resources the source plan never mentioned (an ``ADD``) are appended as a final
    level: nothing existing can depend on them, and they may depend on existing ones.
    """
    wanted = {r.resource_logical_id for r in resources}
    ordered: list[tuple[str, ...]] = []
    placed: set[str] = set()
    for level in source_levels:
        group = tuple(logical_id for logical_id in level if logical_id in wanted)
        if group:
            ordered.append(group)
            placed.update(group)
    tail = tuple(sorted(wanted - placed))
    if tail:
        ordered.append(tail)
    return tuple(ordered)
