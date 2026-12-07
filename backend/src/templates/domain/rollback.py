"""Rollback ordering, the modification gate, and the outcome. Pure Python.

Three decisions live here, and each of them is one a rollback gets wrong in a way that
costs the tenant real work:

1. **Reverse dependency order**, derived from the job's own plan. Deleting a dependency
   before the thing that references it turns a cleanup into a second incident: the
   dependent's delete then fails on integrity, and the debris that is left is *worse
   ordered* than what we started with.
2. **An absent modification signal degrades to retention**. "We could not tell
   whether the tenant changed this" and "the tenant did not change this" are different
   facts, and only one of them makes deletion safe. Collapsing them means the first
   unreadable response deletes somebody's edited pipeline.
3. **The outcome is judged over the candidate set only.** A `partial_failed` job always
   carries a row that was never created; asking "is every row deleted" would report
   `partial_rolled_back` for a rollback that removed everything it ever could.

"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from domain.import_state import JobState, RollbackStatus

__all__ = [
    "ModificationVerdict",
    "RETAINED_REASONS",
    "deletion_order",
    "destination_revision",
    "destination_updated_at",
    "modification_verdict",
    "rollback_outcome_state",
    "rollback_report",
    "upgrade_baseline_may_advance",
]

#: Where destinations put "when did this last change". Four spellings because each
#: service picked its own and none of them is going to change it.
UPDATED_AT_FIELDS: tuple[str, ...] = ("updatedAt", "updated_at", "modifiedAt", "modified_at")


def deletion_order(
    plan: Mapping[str, Any] | None, candidates: Sequence[str]
) -> tuple[tuple[str, ...], ...]:
    """The candidate set grouped into levels, **deepest dependency last**.

    Built from ``plan["levels"]`` — the very structure creation walked forwards — and
    reversed, so the order is the exact inverse of the order the user was shown and
    agreed to. Deriving it from anything else (a fresh graph read, a sort by name) would
    let cleanup order drift from creation order, and the drift only shows up as a failed
    delete on a resource that still has a referrer.

    Candidates the plan does not mention are appended as a final level rather than
    dropped: a resource that exists and is not in the plan is exactly the debris a
    rollback is for, and it goes last because nothing in the plan can depend on it.
    """
    levels = [list(level) for level in (plan or {}).get("levels") or []]
    wanted = list(candidates)
    remaining = set(wanted)

    ordered: list[tuple[str, ...]] = []
    for level in reversed(levels):
        group = tuple(logical_id for logical_id in level if logical_id in remaining)
        if group:
            ordered.append(group)
            remaining.difference_update(group)

    if remaining:
        # Deterministic tail, so two runs over the same job delete in the same order.
        ordered.append(tuple(sorted(remaining)))
    return tuple(ordered)


@dataclass(frozen=True)
class ModificationVerdict:
    """Whether a candidate may be deleted, and why not when it may not."""

    #: ``True`` when the resource looks untouched since the import created it.
    deletable: bool
    reason: str = ""

    @property
    def retained(self) -> bool:
        return not self.deletable


#: Why a candidate was kept. Both are *reported*, never silently skipped — the row is
#: the only place a user finds out their edit survived.
RETAINED_REASONS = {
    "modified_since_import": "the resource changed after it was imported",
    "modification_unknown": "no reliable modification signal was available",
}


def modification_verdict(
    *,
    import_wrote_at: str,
    observed: Mapping[str, Any] | None,
    revision_field: str | None = None,
    baseline_revision: int | None = None,
    initial_revision: int = 1,
    updated_at_fields: Sequence[str] = UPDATED_AT_FIELDS,
) -> ModificationVerdict:
    """Decide whether a candidate is safe to delete.

    Two signals, in order of how much they can be trusted.

    **The destination's own edit counter, where it publishes one.** ``revision_field``
    names it and ``baseline_revision`` is what it read when the import finished (or
    ``None`` for a resource imported before baselines were recorded, in which case
    ``initial_revision`` — the value a freshly created resource carries — is the
    comparison point). A counter at or below the baseline means nobody has edited the
    resource. This is the primary signal because it is the only one immune to *our own*
    later writes: the pipelines service finishes deploying ~31s after the import's state
    machine has finished, so its ``updatedAt`` moves after any read-back we could take,
    while ``editRevision`` only moves when a tenant changes the pipeline (its definition,
    or a step's name, note or pins; never a layout-only save).

    **The timestamp, otherwise.** ``import_wrote_at`` is when the import itself last
    wrote — ``ResourceLineage.modification_baseline``, which prefers the destination's
    read-back stamp over our creation clock. Correct for destinations whose writes all
    land inside the import (schemas, prompts), which is every destination that publishes
    no counter.

    Either way the absent-signal cases degrade to retention:

    * **no observation** → ``modification_unknown``. This is the clause that gets written
      the other way round by accident, because "we could not check, so proceed" is the
      shape most error handling already has.
    * **no timestamp and no counter** → ``modification_unknown``. A destination that
      answered without saying whether the resource changed has given us no signal, which
      is the same position as not answering.
    * **either timestamp unparseable** → ``modification_unknown``. We hold a string we
      cannot order; that is an absent signal, not a licence to delete.

    Timestamps are **parsed, not compared as strings**. Lexical comparison looks safe
    because ISO-8601 UTC sorts as text, and is not, because the two sides do not share a
    precision: ``'.'`` (46) sorts *below* ``'Z'`` (90), so ``"…:52.635044Z" > "…:52Z"``
    is ``False``. A tenant edit landing in the same second as our baseline therefore read
    as untouched and the resource became **deletable** — the one direction of this gate
    that loses somebody's work.
    """
    if not observed:
        return ModificationVerdict(deletable=False, reason="modification_unknown")

    if revision_field:
        revision = destination_revision(observed, revision_field)
        if revision is not None:
            floor = initial_revision if baseline_revision is None else baseline_revision
            if revision > floor:
                return ModificationVerdict(deletable=False, reason="modified_since_import")
            return ModificationVerdict(deletable=True)

    stamp = _first_timestamp(observed, updated_at_fields)
    if not stamp:
        return ModificationVerdict(deletable=False, reason="modification_unknown")
    if not import_wrote_at:
        # We know when it changed but not when we made it. Cannot conclude "untouched".
        return ModificationVerdict(deletable=False, reason="modification_unknown")

    observed_at = _parse_iso8601(stamp)
    baseline = _parse_iso8601(import_wrote_at)
    if observed_at is None or baseline is None:
        return ModificationVerdict(deletable=False, reason="modification_unknown")

    if observed_at > baseline:
        return ModificationVerdict(deletable=False, reason="modified_since_import")
    return ModificationVerdict(deletable=True)


def destination_revision(observed: Mapping[str, Any] | None, field: str) -> int | None:
    """The destination's edit counter from an observation, or ``None``.

    ``None`` for anything that is not a whole number — an absent field, a null, a string
    that is not a count. A counter we cannot read is an absent signal, and the caller
    falls through to the timestamp rather than inventing a value: defaulting to ``0``
    would make every unreadable counter look untouched, which is the deletable branch.

    ``bool`` is rejected explicitly. It is an ``int`` in Python, and a destination
    answering ``{"editRevision": true}`` would otherwise read as revision 1.

    ``field`` may be a dotted path (``active.version``) for a destination whose GET
    answers an envelope of sub-documents rather than the resource itself: entity views
    answer ``{entityTypeId, draft, active}``, and the counter that moves on a tenant edit
    is the published ``active.version``. A missing step on the path is an absent signal.
    """
    if not observed:
        return None
    body: Any = observed.get("data", observed)
    if not isinstance(body, Mapping):
        body = observed
    value: Any = body
    for step in field.split("."):
        if not isinstance(value, Mapping):
            return None
        value = value.get(step)
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _parse_iso8601(value: str) -> datetime | None:
    """Parse an ISO-8601 instant to an aware UTC datetime, or ``None``.

    Tolerates the three spellings this path actually sees — a ``Z`` suffix, an explicit
    ``+00:00`` offset, and (from older records) no zone at all. A naive stamp is *assumed
    UTC*, which is true of every timestamp this service and its destinations emit; the
    alternative is to treat it as unparseable and retain, which would strand the rows
    written before the read-back existed.
    """
    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _first_timestamp(observed: Mapping[str, Any], fields: Sequence[str]) -> str:
    """Read the resource's last-modified stamp, tolerating envelope shapes and casing."""
    body: Any = observed.get("data", observed)
    if not isinstance(body, Mapping):
        body = observed
    for field in fields:
        value = body.get(field)
        if isinstance(value, str) and value:
            return value
    return ""


def destination_updated_at(
    observed: Mapping[str, Any] | None,
    fields: Sequence[str] = UPDATED_AT_FIELDS,
) -> str:
    """The destination's own last-modified stamp from an observation, or ``""``.

    Public because two callers need the *same* answer: the modification gate, which
    compares it, and the end of an import, which records it as the baseline the gate will
    later compare against. Two readers with two field orders would be two definitions of
    "when did this last change", and they would disagree on exactly the destinations that
    spell it differently.
    """
    if not observed:
        return ""
    return _first_timestamp(observed, fields)


def rollback_outcome_state(
    resource_states: Mapping[str, Mapping[str, Any]], candidates: Sequence[str]
) -> str:
    """``rolled_back`` when every candidate was deleted, else ``partial_rolled_back``.

    **Judged over the candidate set only.** A `partial_failed` job always carries a row
    that was never created; a "were all rows deleted" test would report
    `partial_rolled_back` for a rollback that removed everything it could ever remove,
    and the user would be told their cleanup was incomplete when it was total.

    An empty candidate set is ``rolled_back``: there was nothing to remove, and the
    route refuses a rollback with no candidates before it ever gets here.
    """
    for logical_id in candidates:
        entry = resource_states.get(logical_id) or {}
        if str(entry.get("rollback_status", RollbackStatus.NONE.value)) != (
            RollbackStatus.DELETED.value
        ):
            return JobState.PARTIAL_ROLLED_BACK.value
    return JobState.ROLLED_BACK.value


def rollback_report(
    resource_states: Mapping[str, Mapping[str, Any]], candidates: Sequence[str]
) -> dict[str, list[str]]:
    """Group the candidate set by what happened to it, for the after-the-fact account.

    Keyed by ``rollback_status`` so the report vocabulary and the persisted vocabulary are
    the same six words. A report with its own labels is a report that can disagree
    with the rows it summarises.
    """
    grouped: dict[str, list[str]] = {}
    for logical_id in candidates:
        entry = resource_states.get(logical_id) or {}
        status = str(entry.get("rollback_status", RollbackStatus.NONE.value))
        grouped.setdefault(status, []).append(logical_id)
    return {status: sorted(ids) for status, ids in sorted(grouped.items())}


#: Choices after which the resource still carries a tenant's edit, so the baseline
#: must stay where it was: ``keep_mine`` never applied the update, and ``merge`` wrote
#: the tenant's value back onto every collided path.
_TENANT_EDIT_KEEPING_CHOICES: frozenset[str] = frozenset({"keep_mine", "merge"})


def upgrade_baseline_may_advance(
    *,
    plan_row: Mapping[str, Any],
    choice: str,
    baseline_revision: int | None,
    baseline_updated_at: str,
) -> bool:
    """Whether an in-place upgrade may move the modification baseline to its own write.

    The upgrade PATCHes the resource, which bumps the destination's edit counter and
    timestamp. Left alone, the next uninstall compares that bump against the import-time
    baseline and reads **our own upgrade** as a tenant edit, so the resource is retained
    as "yours" when it should be removed. Moving the baseline fixes that — but moving it
    over a tenant's edit makes their resource read as untouched and therefore deletable,
    which is the one direction of the gate that loses work. So it moves only when the
    resource provably had no tenant edit to protect:

    * the choice did not keep a tenant edit (``keep_mine`` / ``merge``);
    * the plan saw no conflict, no unobservable path, and no tenant drift that the
      template did not converge on;
    * the destination's state frozen at preview (the plan's ``precondition``) had not
      moved past the current baseline — the counter where the destination publishes
      one, the timestamp otherwise. A moved counter means an edit the governed-path
      diff may not see (an ungoverned field), and that still counts.

    Anything unknown answers ``False`` — the old, over-retaining behaviour — never
    ``True``.
    """
    if choice in _TENANT_EDIT_KEEPING_CHOICES:
        return False
    if plan_row.get("unobservable") or plan_row.get("conflicts"):
        return False
    # Drift the author converged on (both moved to the same value) is not an edit the
    # upgrade preserved — the resource now holds the template's value there.
    converged = {str(path) for path in plan_row.get("converged") or ()}
    kept_drift = [
        change
        for change in plan_row.get("tenant_drift") or ()
        if not isinstance(change, Mapping) or str(change.get("path", "")) not in converged
    ]
    if kept_drift:
        return False
    precondition = plan_row.get("precondition") or {}
    if not isinstance(precondition, Mapping):
        return False

    raw_revision = precondition.get("revision")
    if raw_revision is not None:
        if baseline_revision is None:
            return False
        try:
            return int(raw_revision) <= int(baseline_revision)
        except (TypeError, ValueError):
            return False

    seen_at = _parse_iso8601(str(precondition.get("expected_updated_at") or ""))
    baseline_at = _parse_iso8601(baseline_updated_at or "")
    if seen_at is None or baseline_at is None:
        return False
    return seen_at <= baseline_at
