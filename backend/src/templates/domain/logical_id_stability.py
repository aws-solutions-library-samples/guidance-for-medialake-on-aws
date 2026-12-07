"""``resource_logical_id`` stability across package releases — pure, no AWS.

**The update planner's prerequisite, and the one that cannot be worked around at
execution time**.

A three-way reconcile needs to know which of a tenant's live resources corresponds
to which resource in the new release. The only candidate identity is
``resource_logical_id``:

* the **runtime id** is minted by the destination and says nothing about lineage;
* the **standalone resource id** and its **version** both change across releases
  as a matter of course — swapping ``prompt.review@1.0.0`` for a rewritten
  ``prompt.review.v2@1.0.0`` is a normal authoring move;
* the **display name** is a substituted variable, so it is per-tenant.

The logical id is the join key by elimination, not by design — and it is only a
*reliable* key if publish makes it one. Nothing in the artifact stores enforces
that: releases are immutable individually, and immutability of each version says
nothing about the relationship *between* two versions.

So this module answers one question — **is every logical id in the prior release
accounted for in this one?** — and publish refuses when the answer is no. The three
acceptable answers are:

1. **retained** — the id is still there. The planner will diff it (`UPDATE` /
   `UNCHANGED`).
2. **renamed** — some resource declares ``renamed_from: <prior id>``. The planner
   follows the declaration and updates the same runtime resource.
3. **removed** — the id is listed in ``spec.removed_resources`` with a reason. The
   planner reports ``REMOVED_FROM_TEMPLATE``, leaves the resource running (the product
   forbids uninstall) and marks the lineage orphaned.

Anything else is an *undeclared* drop, and the failure it causes is the one this
whole module exists to prevent: the planner sees a removal plus an unrelated
addition, orphans a live tenant resource, and creates a second copy beside it. That
is silent, per-tenant, and needs hand work to undo.

**Which release counts as "prior".** The immediate SemVer predecessor — the highest
published version strictly below the one being published — not the catalog's
``latest`` pointer. Back-ports are why: publishing ``1.2.5`` after ``1.3.0`` exists
is legitimate, and ``1.2.5`` may honestly lack a resource ``1.3.0`` added. Compared
against ``latest`` that reads as an undeclared removal and the back-port is refused
for being a back-port. Compared against its predecessor ``1.2.4`` it is judged
against the release it actually descends from.

That choice also buys transitivity for free: if every release accounts for its
predecessor's ids, then any update path ``from → to`` composes through the chain of
predecessors between them, so the planner can join across a multi-version jump
without publish having to check every pair. The one gap is a back-port published
*after* a newer release renames an id — the chain forks there — and that is
accepted rather than solved, because the alternative is refusing back-ports.

Implements: prerequisite 1 (PRD OQ7) — publish-time logical-id stability lint
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from domain.errors import LogicalIdStabilityError
from domain.manifests import PackageResourceRef, RemovedResourceDecl
from domain.semver import Version

__all__ = [
    "LogicalIdDelta",
    "assert_logical_ids_stable",
    "logical_id_delta",
    "predecessor_version",
]


@dataclass(frozen=True)
class LogicalIdDelta:
    """How a release's logical ids relate to its predecessor's.

    Returned as well as asserted on, because the same partition is what the
    planner's own ``ADD`` / ``UPDATE`` / ``REMOVED_FROM_TEMPLATE`` dispositions are
    derived from later. Computing it in one pure place keeps publish's refusal and
    the planner's plan from ever disagreeing about what changed.
    """

    #: Ids in this release that the predecessor did not have, and that inherit
    #: nothing — genuinely new resources (planner: ``ADD``).
    added: tuple[str, ...] = ()
    #: Ids present in both (planner: ``UPDATE`` or ``UNCHANGED``).
    retained: tuple[str, ...] = ()
    #: ``(prior_id, new_id)`` pairs from a declared ``renamed_from``.
    renamed: tuple[tuple[str, str], ...] = ()
    #: Predecessor ids dropped **with** a declaration (planner:
    #: ``REMOVED_FROM_TEMPLATE``).
    declared_removals: tuple[str, ...] = ()
    #: Predecessor ids dropped with no declaration. Non-empty ⇒ publish refuses.
    undeclared_removals: tuple[str, ...] = ()
    #: Declarations that do not describe reality — a ``renamed_from`` or a removal
    #: naming an id the predecessor never had, two resources claiming the same
    #: ancestor, and so on. Each entry is a whole sentence, because it is read by
    #: the author. Non-empty ⇒ publish refuses.
    contradictions: tuple[str, ...] = field(default=())

    @property
    def stable(self) -> bool:
        """Whether this delta is safe for the planner to join across."""
        return not self.undeclared_removals and not self.contradictions


def predecessor_version(version: str, published: Iterable[str]) -> str | None:
    """The highest published version strictly below ``version``, or ``None``.

    ``None`` for a first release, and for a version below every published one —
    both of which have nothing to be judged against. Unparseable stored versions
    are skipped rather than raising: a damaged catalog row must not make an
    unrelated publish impossible, and the worst case of skipping is that the lint
    compares against an older release, which is strictly more permissive.
    """
    target = Version.parse(version)
    best: Version | None = None
    for text in published:
        try:
            candidate = Version.parse(str(text))
        except Exception:  # noqa: BLE001 — a damaged row must not block a publish
            continue
        if candidate >= target:
            continue
        if best is None or candidate > best:
            best = candidate
    return str(best) if best is not None else None


def logical_id_delta(
    *,
    prior_logical_ids: Iterable[str],
    resources: Iterable[PackageResourceRef],
    removed: Iterable[RemovedResourceDecl] = (),
) -> LogicalIdDelta:
    """Partition the prior release's logical ids against this release's declarations.

    Pure and total — it never raises. Every fault becomes an entry in
    ``undeclared_removals`` or ``contradictions`` so that a manifest wrong in three
    ways is reported three ways at once, rather than the author fixing one and
    resubmitting to discover the next. Publish's refusal
    (:func:`assert_logical_ids_stable`) is a thin wrapper over this.

    Assumes ``resources`` has no duplicate ``logical_id`` — ``TEMPLATE-005``
    (``validate_package_manifest``) has already established that, and it runs first
    for exactly this reason.
    """
    prior = list(dict.fromkeys(str(i) for i in prior_logical_ids))
    prior_set = set(prior)
    new_ids = [resource.logical_id for resource in resources]
    new_set = set(new_ids)

    contradictions: list[str] = []

    # -- rename declarations ------------------------------------------------
    #
    # Collected before anything is judged, because a rename is the mechanism by
    # which a prior id survives a change of name, and a *broken* rename declaration
    # is worse than none: it reads as an accounted-for id while accounting for
    # nothing.
    claims: dict[str, list[str]] = {}
    for resource in resources:
        ancestor = (resource.renamed_from or "").strip()
        if not ancestor:
            continue
        if ancestor == resource.logical_id:
            contradictions.append(
                f"resource {resource.logical_id!r} declares renamed_from itself — "
                "drop the declaration; the id has not changed"
            )
            continue
        if ancestor not in prior_set:
            contradictions.append(
                f"resource {resource.logical_id!r} declares renamed_from {ancestor!r}, "
                "which the prior release does not contain — check the spelling, or "
                "drop the declaration if this resource is new"
            )
            continue
        if ancestor in new_set:
            # Both ids live in this release, so a tenant running the old one has two
            # candidate successors and the planner cannot pick. This is the
            # ambiguity the single-valued declaration exists to avoid.
            contradictions.append(
                f"resource {resource.logical_id!r} declares renamed_from {ancestor!r}, "
                f"but {ancestor!r} is still declared in this release — a live resource "
                "cannot have two successors; rename one of them or drop the declaration"
            )
            continue
        claims.setdefault(ancestor, []).append(resource.logical_id)

    for ancestor, claimants in claims.items():
        if len(claimants) > 1:
            contradictions.append(
                f"{', '.join(repr(c) for c in sorted(claimants))} all declare "
                f"renamed_from {ancestor!r} — one live resource cannot become several; "
                "keep the rename on the successor and declare the others as new"
            )

    renamed = tuple(
        sorted(
            (ancestor, claimants[0])
            for ancestor, claimants in claims.items()
            if len(claimants) == 1
        )
    )
    renamed_ancestors = {ancestor for ancestor, _ in renamed}
    rename_targets = {target for _, target in renamed}

    # -- removal declarations ----------------------------------------------
    declared_removals: list[str] = []
    seen_removals: set[str] = set()
    for decl in removed:
        logical_id = decl.logical_id.strip()
        if logical_id in seen_removals:
            contradictions.append(f"logical id {logical_id!r} is declared removed more than once")
            continue
        seen_removals.add(logical_id)
        if logical_id in new_set:
            contradictions.append(
                f"logical id {logical_id!r} is declared removed but is still declared "
                "as a resource in this release — remove one of the two declarations"
            )
            continue
        if logical_id in renamed_ancestors:
            contradictions.append(
                f"logical id {logical_id!r} is declared both removed and renamed — "
                "it cannot be dropped and inherited at the same time"
            )
            continue
        if logical_id not in prior_set:
            contradictions.append(
                f"logical id {logical_id!r} is declared removed but the prior release "
                "does not contain it — there is nothing to remove"
            )
            continue
        declared_removals.append(logical_id)

    accounted = new_set | renamed_ancestors | set(declared_removals)
    undeclared = tuple(i for i in prior if i not in accounted)

    return LogicalIdDelta(
        added=tuple(i for i in new_ids if i not in prior_set and i not in rename_targets),
        retained=tuple(i for i in new_ids if i in prior_set),
        renamed=renamed,
        declared_removals=tuple(declared_removals),
        undeclared_removals=undeclared,
        contradictions=tuple(contradictions),
    )


def assert_logical_ids_stable(
    *,
    package_id: str,
    version: str,
    prior_version: str,
    prior_logical_ids: Iterable[str],
    resources: Iterable[PackageResourceRef],
    removed: Iterable[RemovedResourceDecl] = (),
) -> LogicalIdDelta:
    """Refuse a release whose logical ids the update planner could not join.

    Raises:
        LogicalIdStabilityError: (``TEMPLATE-029``) on an undeclared drop or a
            self-contradictory declaration. Every fault found is named in one
            message — the author is present exactly once, at publish, and sending
            them round a fix-one-resubmit loop wastes the only moment the content
            can still be corrected cheaply.
    """
    delta = logical_id_delta(
        prior_logical_ids=prior_logical_ids, resources=resources, removed=removed
    )
    if delta.stable:
        return delta

    problems: list[str] = []
    if delta.undeclared_removals:
        problems.append(
            "drops logical id(s) "
            + ", ".join(repr(i) for i in delta.undeclared_removals)
            + " without declaring it — every tenant already running one of these keeps "
            "a resource this entry no longer maintains. Declare the successor with "
            "`renamed_from` if it was renamed, or list it under "
            "`spec.removed_resources` with a reason if the drop is intended"
        )
    problems.extend(delta.contradictions)

    raise LogicalIdStabilityError(
        f"package {package_id!r} release {version} "
        f"(prior release {prior_version}) " + "; ".join(problems)
    )
