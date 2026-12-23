"""The bump classifier: which part of ``MAJOR.MINOR.PATCH`` a draft raises.

A pure function over two :class:`~domain.records.BlockVersion` values. The server, not the
caller, picks the bump, so a person cannot label a breaking change as a minor.

Every row of the table in the block-model design (section 4) is one branch below. Anything
the draft changes that no row names is refused as unclassified (SCHEMA-071), so a new
attribute of the version model forces a decision here instead of defaulting to a bump. A
draft equal to its base is refused (SCHEMA-072). A field type or kind change is not
classified: SCHEMA-065 refuses it at publish.

The order of references and of enum values does not matter to the comparison.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Any

from domain.errors import NoChangeError, UnclassifiedChangeError
from domain.records import BlockFieldReference, BlockVersion

__all__ = ["Bump", "Change", "classify", "classify_changes", "next_version"]


class Bump(IntEnum):
    """Ordered so the largest bump found wins."""

    PATCH = 1
    MINOR = 2
    MAJOR = 3

    @property
    def label(self) -> str:
        return self.name.lower()


@dataclass(frozen=True)
class Change:
    """One difference between a draft and its base."""

    bump: Bump
    kind: str
    subject: str
    detail: str = ""

    def to_wire(self) -> dict[str, str]:
        return {
            "bump": self.bump.label,
            "kind": self.kind,
            "subject": self.subject,
            "detail": self.detail,
        }


#: Attributes of a version that are identity, derived or bookkeeping, never content.
_META: frozenset[str] = frozenset(
    {
        "block_id",
        "major",
        "minor",
        "patch",
        "status",
        "field_snapshot",
        "content_hash",
        "published_at",
        "created_at",
        "created_by",
        "base_version",
        "revision",
    }
)
#: Attributes of a version the classifier compares explicitly.
_COMPARED: frozenset[str] = frozenset(
    {"fields", "granularity_policy", "relationship", "key_policy", "open"}
)
_REFERENCE_COMPARED: frozenset[str] = frozenset(
    {"field_id", "name", "required", "tightenings", "source_tag"}
)
_RELATIONSHIP_COMPARED: frozenset[str] = frozenset(
    {
        "source_types",
        "target_types",
        "cardinality",
        "allow_circular",
        "endpoint_constraints",
        "endpoint_pairs",
    }
)

#: Cardinality strictness: a higher rank admits fewer links.
_CARDINALITY_RANK: dict[str, int] = {
    "many_to_many": 0,
    "one_to_many": 1,
    "many_to_one": 1,
    "one_to_one": 2,
}
_FLOORS = ("minimum", "minLength", "minItems")
_CEILINGS = ("maximum", "maxLength", "maxItems")


def classify(base: BlockVersion | None, draft: BlockVersion) -> Bump:
    """The bump ``draft`` raises over ``base``; ``MAJOR`` for the first version of a block.

    Raises:
        NoChangeError: the draft equals its base (SCHEMA-072).
        UnclassifiedChangeError: the draft changes something no row of the table names
            (SCHEMA-071).
    """
    changes = classify_changes(base, draft)
    if not changes:
        raise NoChangeError(
            "The draft is the same as its base version. Change something before publishing."
        )
    return max(change.bump for change in changes)


def next_version(bump: Bump, base: BlockVersion | None, latest_major: int) -> tuple[int, int, int]:
    """``(major, minor, patch)`` the bump produces.

    A major starts a new line at ``latest_major + 1``. A minor or patch continues the base
    major, so ``base`` must be the live row of that major.
    """
    if bump is Bump.MAJOR or base is None:
        return (latest_major + 1, 0, 0)
    if bump is Bump.MINOR:
        return (base.major, base.minor + 1, 0)
    return (base.major, base.minor, base.patch + 1)


def classify_changes(base: BlockVersion | None, draft: BlockVersion) -> list[Change]:
    """Every difference between ``draft`` and ``base``, each with its bump.

    ``base`` of ``None`` is a block's first version: one major change, no comparison.
    """
    if base is None:
        return [Change(Bump.MAJOR, "first_version", draft.block_id, "first version of the block")]

    changes: list[Change] = []
    _compare_fields(base, draft, changes)
    _compare_open(base, draft, changes)
    _compare_relationship(base, draft, changes)
    if list(base.key_policy) != list(draft.key_policy):
        changes.append(
            Change(
                Bump.MAJOR,
                "key_policy_changed",
                "key_policy",
                f"{list(base.key_policy)} -> {list(draft.key_policy)}",
            )
        )
    if _dump(base.granularity_policy) != _dump(draft.granularity_policy):
        changes.append(Change(Bump.MAJOR, "granularity_changed", "granularity_policy"))
    _refuse_residual(base, draft)
    return changes


# ---------------------------------------------------------------------------
# Field references
# ---------------------------------------------------------------------------


def _compare_fields(base: BlockVersion, draft: BlockVersion, out: list[Change]) -> None:
    before = {ref.field_id: ref for ref in base.fields}
    after = {ref.field_id: ref for ref in draft.fields}
    for field_id, old in before.items():
        if field_id not in after:
            out.append(Change(Bump.MAJOR, "field_removed", old.name, field_id))
    for field_id, new in after.items():
        old = before.get(field_id)
        if old is None:
            if new.required:
                out.append(Change(Bump.MAJOR, "required_field_added", new.name, field_id))
            else:
                out.append(Change(Bump.MINOR, "optional_field_added", new.name, field_id))
            continue
        _compare_reference(old, new, out)


def _compare_reference(
    old: BlockFieldReference, new: BlockFieldReference, out: list[Change]
) -> None:
    if old.name != new.name:
        out.append(Change(Bump.MAJOR, "field_renamed", old.name, f"{old.name} -> {new.name}"))
    if old.required != new.required:
        if new.required:
            out.append(Change(Bump.MAJOR, "optional_to_required", new.name))
        else:
            out.append(Change(Bump.MINOR, "required_to_optional", new.name))
    _compare_tightenings(new.name, old.tightenings or {}, new.tightenings or {}, out)
    if old.source_tag != new.source_tag:
        out.append(
            Change(
                Bump.PATCH, "source_tag_changed", new.name, f"{old.source_tag} -> {new.source_tag}"
            )
        )
    if _residual(old, _REFERENCE_COMPARED) != _residual(new, _REFERENCE_COMPARED):
        raise UnclassifiedChangeError(
            f"Field reference {new.name!r} changed in a way the bump table does not name."
        )


def _compare_tightenings(
    name: str, old: dict[str, Any], new: dict[str, Any], out: list[Change]
) -> None:
    for key in sorted(set(old) | set(new)):
        before, after = old.get(key), new.get(key)
        if before == after:
            continue
        subject = f"{name}.{key}"
        if key not in old:
            out.append(Change(Bump.MAJOR, "tightening_added", subject))
        elif key not in new:
            out.append(Change(Bump.MINOR, "tightening_removed", subject))
        elif key == "enum":
            was, now = set(before or []), set(after or [])
            if was - now:
                out.append(
                    Change(Bump.MAJOR, "enum_value_removed", subject, ", ".join(sorted(was - now)))
                )
            else:
                out.append(
                    Change(Bump.MINOR, "enum_value_added", subject, ", ".join(sorted(now - was)))
                )
        elif key in _FLOORS:
            out.append(_bound(subject, narrowed=after > before))
        elif key in _CEILINGS:
            out.append(_bound(subject, narrowed=after < before))
        else:
            # A pattern has no order, so a different one is treated as a narrower rule.
            out.append(Change(Bump.MAJOR, "tightening_changed", subject, f"{before} -> {after}"))


def _bound(subject: str, *, narrowed: bool) -> Change:
    if narrowed:
        return Change(Bump.MAJOR, "bound_narrowed", subject)
    return Change(Bump.MINOR, "bound_widened", subject)


# ---------------------------------------------------------------------------
# Open switch and relationship
# ---------------------------------------------------------------------------


def _compare_open(base: BlockVersion, draft: BlockVersion, out: list[Change]) -> None:
    if base.open == draft.open:
        return
    if draft.open:
        out.append(Change(Bump.MINOR, "block_opened", "open"))
    else:
        out.append(Change(Bump.MAJOR, "block_closed", "open"))


def _compare_relationship(base: BlockVersion, draft: BlockVersion, out: list[Change]) -> None:
    old, new = base.relationship, draft.relationship
    if old is None and new is None:
        return
    if old is None or new is None:
        out.append(Change(Bump.MAJOR, "relationship_contract_changed", "relationship"))
        return

    for side in ("source_types", "target_types"):
        was, now = set(getattr(old, side)), set(getattr(new, side))
        if was - now:
            out.append(
                Change(Bump.MAJOR, "endpoint_type_removed", side, ", ".join(sorted(was - now)))
            )
        if now - was:
            out.append(
                Change(Bump.MINOR, "endpoint_type_added", side, ", ".join(sorted(now - was)))
            )

    if old.cardinality != new.cardinality:
        was_rank = _CARDINALITY_RANK.get(old.cardinality, 0)
        now_rank = _CARDINALITY_RANK.get(new.cardinality, 0)
        detail = f"{old.cardinality} -> {new.cardinality}"
        if now_rank < was_rank:
            out.append(Change(Bump.MINOR, "cardinality_relaxed", "cardinality", detail))
        else:
            # Stricter, or sideways (one_to_many <-> many_to_one): neither admits a superset.
            out.append(Change(Bump.MAJOR, "cardinality_narrowed", "cardinality", detail))

    if old.allow_circular != new.allow_circular:
        if new.allow_circular:
            out.append(Change(Bump.MINOR, "circular_links_allowed", "allow_circular"))
        else:
            out.append(Change(Bump.MAJOR, "circular_links_refused", "allow_circular"))

    _compare_endpoint_constraints(old.endpoint_constraints, new.endpoint_constraints, out)

    was_pairs = {(tuple(p.source_types), tuple(p.target_types)) for p in old.endpoint_pairs}
    now_pairs = {(tuple(p.source_types), tuple(p.target_types)) for p in new.endpoint_pairs}
    if was_pairs - now_pairs:
        out.append(Change(Bump.MAJOR, "endpoint_pair_removed", "endpoint_pairs"))
    if now_pairs - was_pairs:
        # Declaring the first pair turns a cross product into an explicit list.
        bump = Bump.MINOR if was_pairs else Bump.MAJOR
        out.append(Change(bump, "endpoint_pair_added", "endpoint_pairs"))

    if _residual(old, _RELATIONSHIP_COMPARED) != _residual(new, _RELATIONSHIP_COMPARED):
        raise UnclassifiedChangeError(
            "The relationship contract changed in a way the bump table does not name."
        )


def _compare_endpoint_constraints(old: Any, new: Any, out: list[Change]) -> None:
    for side in sorted(set(old) | set(new)):
        before, after = old.get(side), new.get(side)
        subject = f"endpoint_constraints.{side}"
        if before is None:
            out.append(Change(Bump.MAJOR, "endpoint_constraint_added", subject))
            continue
        if after is None:
            out.append(Change(Bump.MINOR, "endpoint_constraint_removed", subject))
            continue
        if _dump(before) == _dump(after):
            continue
        if before.entity_type_id != after.entity_type_id:
            out.append(Change(Bump.MAJOR, "endpoint_constraint_narrowed", subject, "entity type"))
        was, now = before.fields or {}, after.fields or {}
        for key in sorted(set(was) | set(now)):
            if key not in was:
                out.append(Change(Bump.MAJOR, "endpoint_constraint_narrowed", f"{subject}.{key}"))
            elif key not in now:
                out.append(Change(Bump.MINOR, "endpoint_constraint_relaxed", f"{subject}.{key}"))
            elif set(was[key]) - set(now[key]):
                out.append(Change(Bump.MAJOR, "endpoint_constraint_narrowed", f"{subject}.{key}"))
            elif set(now[key]) - set(was[key]):
                out.append(Change(Bump.MINOR, "endpoint_constraint_relaxed", f"{subject}.{key}"))


# ---------------------------------------------------------------------------
# What no row names
# ---------------------------------------------------------------------------


def _dump(value: Any) -> Any:
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


def _residual(model: Any, handled: frozenset[str]) -> dict[str, Any]:
    data = model.model_dump(mode="json")
    return {key: val for key, val in data.items() if key not in handled}


def _refuse_residual(base: BlockVersion, draft: BlockVersion) -> None:
    skip = _META | _COMPARED
    before, after = _residual(base, skip), _residual(draft, skip)
    if before != after:
        names = sorted(key for key in set(before) | set(after) if before.get(key) != after.get(key))
        raise UnclassifiedChangeError(
            f"The draft changes {', '.join(names)}, which the bump table does not name. "
            "Add a row for it before it can publish."
        )
