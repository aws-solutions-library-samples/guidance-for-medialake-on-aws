"""The item inclusion transition table — pure, no AWS imports.

Design: ``openwiki/records/specs/collections-redesign/design.md`` (Items). An item is
**present** when it has at least one inclusion and ``excluded`` is false. Each function takes
the row as read (``None`` when absent) and returns an :class:`Outcome`: what to write (nothing,
the row, or a delete), the row after, the presence transition and the new ``item_version``.
The repository applies the outcome as one conditional write on ``item_version`` and, when the
condition fails, reads the row again and calls the function again, so the result is the same
whatever order concurrent writers arrive in.

=============  ==========================================================================
Action         Effect
=============  ==========================================================================
add manual     No row: create it with ``manual``. Row: add ``manual``; if it was excluded,
               clear ``excluded``.
remove manual  Drop ``manual``. A rule inclusion left: set ``excluded``, keep the row. None
               left: delete the row. (``exclude`` is this same action: a rule-fed item the
               user removes has no ``manual`` to drop.)
rule hit       Set ``rule:{id}`` with the event's ``seq`` if it is not older. Create the row
               if absent. Never clears ``excluded``.
rule miss      Drop ``rule:{id}`` if the event's ``seq`` is not older than the stored one.
               Delete the row when no inclusion is left.
rule release   The rule was deleted: drop ``rule:{id}``; with ``keep``, add ``manual`` in the same
               write unless the item is excluded. An empty row is deleted.
restore        Clear ``excluded``. Delete the row if no inclusion is left.
merge          An entity was merged into another (``merge_items``). The survivor's row takes
               the union of both rows' inclusions (per inclusion the newer ``seq`` and rule
               version win), keeps its own order key, and is excluded only when both rows
               were. With no survivor row, the old row's state moves to the survivor's key.
               The caller then deletes the old row.
=============  ==========================================================================
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from domain.models import (
    MANUAL_INCLUSION,
    Inclusion,
    Item,
    ItemRef,
    Transition,
    rule_inclusion_id,
)


@dataclass(frozen=True)
class ItemDraft:
    """What a create needs beyond the transition itself."""

    tenant_id: str
    collection_id: str
    ref: ItemRef
    order_key: str
    actor: str
    now: str


@dataclass(frozen=True)
class Outcome:
    write: Literal["none", "put", "delete"]
    #: The row after the write; ``None`` when the row is deleted or was never there.
    item: Item | None
    transition: Transition
    #: ``item_version`` of the state the write produces (current version when ``write == "none"``).
    item_version: int


def _transition(before: Item | None, after: Item | None) -> Transition:
    was = before is not None and before.present
    now = after is not None and after.present
    if now and not was:
        return Transition.ADDED
    if was and not now:
        return Transition.REMOVED
    return Transition.NONE


def _noop(current: Item | None) -> Outcome:
    return Outcome("none", current, Transition.NONE, current.item_version if current else 0)


def _new_row(draft: ItemDraft, inclusions: dict[str, Inclusion]) -> Item:
    return Item(
        tenant_id=draft.tenant_id,
        collection_id=draft.collection_id,
        kind=draft.ref.kind,
        ref_key=draft.ref.ref_key,
        ref=draft.ref.ref,
        inclusions=inclusions,
        excluded=False,
        order_key=draft.order_key,
        item_version=1,
        created_at=draft.now,
        created_by=draft.actor,
        updated_at=draft.now,
        updated_by=draft.actor,
    )


def _changed(current: Item, *, actor: str, now: str, **fields: object) -> Item:
    return current.model_copy(
        update={
            **fields,
            "item_version": current.item_version + 1,
            "updated_at": now,
            "updated_by": actor,
        }
    )


def _settle(current: Item, updated: Item) -> Outcome:
    """Turn the row after a change into an outcome: an empty row is deleted."""
    if not updated.inclusions:
        return Outcome("delete", None, _transition(current, None), current.item_version + 1)
    return Outcome("put", updated, _transition(current, updated), updated.item_version)


def add_manual(current: Item | None, draft: ItemDraft) -> Outcome:
    """Add by hand."""
    if current is None:
        row = _new_row(
            draft, {MANUAL_INCLUSION: Inclusion(added_at=draft.now, added_by=draft.actor)}
        )
        return Outcome("put", row, Transition.ADDED, row.item_version)
    if MANUAL_INCLUSION in current.inclusions and not current.excluded:
        return _noop(current)
    inclusions = dict(current.inclusions)
    inclusions.setdefault(MANUAL_INCLUSION, Inclusion(added_at=draft.now, added_by=draft.actor))
    updated = _changed(
        current, actor=draft.actor, now=draft.now, inclusions=inclusions, excluded=False
    )
    return _settle(current, updated)


def remove_manual(current: Item | None, *, actor: str, now: str) -> Outcome:
    """Remove by hand (also what excluding a rule-fed item does)."""
    if current is None:
        return _noop(current)
    inclusions = {k: v for k, v in current.inclusions.items() if k != MANUAL_INCLUSION}
    if not inclusions:
        return Outcome("delete", None, _transition(current, None), current.item_version + 1)
    if MANUAL_INCLUSION not in current.inclusions and current.excluded:
        return _noop(current)
    updated = _changed(current, actor=actor, now=now, inclusions=inclusions, excluded=True)
    return Outcome("put", updated, _transition(current, updated), updated.item_version)


#: ``exclude`` and ``remove manual`` are one action in the table.
exclude = remove_manual


def rule_hit(
    current: Item | None, draft: ItemDraft, *, rule_id: str, rule_version: int, seq: int
) -> Outcome:
    """A saved match found the document. The row never leaves ``excluded`` because of a hit."""
    key = rule_inclusion_id(rule_id)
    if current is None:
        row = _new_row(
            draft,
            {key: Inclusion(rule_version=rule_version, seq=seq, added_at=draft.now)},
        )
        return Outcome("put", row, Transition.ADDED, row.item_version)
    stored = current.inclusions.get(key)
    if stored is None:
        inclusion = Inclusion(rule_version=rule_version, seq=seq, added_at=draft.now)
    else:
        # A hit older than the stored one keeps the newer seq but may still carry the newer
        # rule version, which stops the backfill sweep from removing a live match.
        new_version = max(rule_version, stored.rule_version or 0)
        new_seq = max(seq, stored.seq or 0)
        if new_version == stored.rule_version and new_seq == stored.seq:
            return _noop(current)
        inclusion = stored.model_copy(update={"rule_version": new_version, "seq": new_seq})
    updated = _changed(
        current,
        actor=draft.actor,
        now=draft.now,
        inclusions={**current.inclusions, key: inclusion},
    )
    return Outcome("put", updated, _transition(current, updated), updated.item_version)


def _drop_rule(current: Item, key: str, *, actor: str, now: str) -> Outcome:
    inclusions = {k: v for k, v in current.inclusions.items() if k != key}
    updated = _changed(current, actor=actor, now=now, inclusions=inclusions)
    return _settle(current, updated)


def rule_miss(current: Item | None, *, rule_id: str, seq: int, actor: str, now: str) -> Outcome:
    """A saved match lost the document. A miss older than the stored hit is ignored."""
    if current is None:
        return _noop(current)
    key = rule_inclusion_id(rule_id)
    stored = current.inclusions.get(key)
    if stored is None or seq < (stored.seq or 0):
        return _noop(current)
    return _drop_rule(current, key, actor=actor, now=now)


def rule_sweep(
    current: Item | None, *, rule_id: str, below_rule_version: int, actor: str, now: str
) -> Outcome:
    """Drop ``rule:{id}`` when it was written for an older rule version (backfill completion)."""
    if current is None:
        return _noop(current)
    key = rule_inclusion_id(rule_id)
    stored = current.inclusions.get(key)
    if stored is None or (stored.rule_version or 0) >= below_rule_version:
        return _noop(current)
    return _drop_rule(current, key, actor=actor, now=now)


def rule_release(
    current: Item | None, *, rule_id: str, keep: bool, actor: str, now: str
) -> Outcome:
    """The rule is deleted: drop ``rule:{id}``; with ``keep`` an item that is shown stays by hand.

    ``keep`` adds ``manual`` in the same write that removes the rule inclusion, so the item is
    never without an inclusion in between and its presence does not change. An excluded item
    was hidden by the user: it does not become manual, and a row left with no inclusion goes.
    Without ``keep`` the row goes when no other inclusion is left.
    """
    if current is None:
        return _noop(current)
    key = rule_inclusion_id(rule_id)
    if key not in current.inclusions:
        return _noop(current)
    inclusions = {k: v for k, v in current.inclusions.items() if k != key}
    if keep and not current.excluded:
        inclusions.setdefault(MANUAL_INCLUSION, Inclusion(added_at=now, added_by=actor))
    return _settle(current, _changed(current, actor=actor, now=now, inclusions=inclusions))


def restore(current: Item | None, *, actor: str, now: str) -> Outcome:
    """Clear ``excluded``."""
    if current is None or not current.excluded:
        return _noop(current)
    updated = _changed(current, actor=actor, now=now, excluded=False)
    return _settle(current, updated)


def purge(current: Item | None) -> Outcome:
    """Delete the row whatever it holds (the asset or entity it points at is gone)."""
    if current is None:
        return _noop(current)
    return Outcome("delete", None, _transition(current, None), current.item_version + 1)


def _newer(a: Inclusion, b: Inclusion) -> Inclusion:
    """The inclusion with the higher ``seq``, then ``rule_version``; ``a`` on a tie."""
    return b if ((b.seq or 0), (b.rule_version or 0)) > ((a.seq or 0), (a.rule_version or 0)) else a


def merge_items(
    source: Item, target: Item | None, *, ref: ItemRef, actor: str, now: str
) -> Outcome:
    """Fold ``source`` into the row of ``ref`` (the surviving entity).

    ``target`` is that row as read (``None`` when absent). The outcome writes the survivor's
    row; the old row is deleted by the caller afterwards. Replaying it after it ran changes
    nothing, because the union of a row with itself is the row.
    """
    if target is None:
        row = source.model_copy(
            update={
                "kind": ref.kind,
                "ref_key": ref.ref_key,
                "ref": ref.ref,
                "item_version": 1,
                "updated_at": now,
                "updated_by": actor,
            }
        )
        return Outcome("put", row, _transition(None, row), row.item_version)
    inclusions = dict(target.inclusions)
    for key, inclusion in source.inclusions.items():
        inclusions[key] = _newer(inclusions[key], inclusion) if key in inclusions else inclusion
    excluded = target.excluded and source.excluded
    if inclusions == target.inclusions and excluded == target.excluded:
        return _noop(target)
    # The version passes the higher of the two rows, so a reader that saw either never sees it go back.
    updated = _changed(target, actor=actor, now=now, inclusions=inclusions, excluded=excluded)
    updated = updated.model_copy(
        update={"item_version": max(target.item_version, source.item_version) + 1}
    )
    return Outcome("put", updated, _transition(target, updated), updated.item_version)
