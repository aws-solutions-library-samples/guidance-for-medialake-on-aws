"""The nine-class conflict taxonomy, and mount authoring validation.

Nine classes, and the useful thing about the taxonomy is how few of them are
runtime errors:

===== =============================================== ==============================
Class Conflict                                        Disposition
===== =============================================== ==============================
1     Same block, same path, same major, same         **impossible** — the
      tightenings, from two profiles                  effective table keys on
                                                      ``(blockId, path,
                                                      purposes)``, so it is one
                                                      entry
2     Same block and path, compatible tightenings     **resolved** — the meet
3     Same block and path, tightenings whose meet is   **static reject**
      empty                                           ``SCHEMA-054``
4     Two *different* blocks at one path               **static reject**
                                                      ``SCHEMA-052``
5     One block resolved at two majors                 **static reject**
                                                      ``SCHEMA-053``
6     Two profiles drawn from one exclusive axis       **static reject**
                                                      ``SCHEMA-058``
7     Segment-plane block at an asset-plane target,    **static reject**
      or carrying representation purposes             ``SCHEMA-055``
8     Two chunk policies for one block                 **impossible** — the policy
                                                      lives on the block version
                                                      and a mount cannot override
                                                      it
9     One asset-plane block at two paths for one       **static reject**
      target (overlapping purposes)                   ``SCHEMA-056``
===== =============================================== ==============================

Classes 1 and 8 are unreachable *by construction*, not by checking, and that is
the point of recording them: a taxonomy that lists nine runtime checks would be
describing a model that had not been fixed properly.

**Class 9** is the one that would otherwise be found in production. Asset metadata is
keyed by namespace, never by path, so one block mounted at two asset-plane paths has a
single storage row for two intended value sets: they overwrite or mirror each other
depending on write order. Two mounts of a representation-scope block at different paths
collide only when some rendition gets both, which is when their purposes overlap (an
empty list means every rendition). Segment-plane multi-lane mounting is unaffected
because segment rows carry ``mount_path``.

Every rejection here happens at **profile-set validation, before compilation**
(the acceptance rule for class 4). A conflict discovered during compilation surfaces as
a JSON Schema build failure, which names a fragment rather than the two profiles a
human has to reconcile.
"""

from __future__ import annotations

from dataclasses import dataclass

from domain.errors import (
    DuplicateBlockMountError,
    EmptyConstraintMeetError,
    ExclusiveAxisConflictError,
    MountShapeUndeclaredError,
    OneBlockTwoMajorsError,
    PlaneTargetMismatchError,
    SchemaValidationError,
    ScopeIncompatibleMountError,
    TwoBlocksAtOnePathError,
)
from domain.mount_table import EffectiveMountTable, meet_tightenings
from domain.records import Axis, Block, Mount, SchemaProfile
from domain.vocabulary import SCOPE_COMPATIBILITY, Cardinality, MountKind, Plane

__all__ = [
    "CAPABILITY_FLAG_NAMES",
    "MountAuthoringContext",
    "assert_scope_compatible",
    "validate_mount_authoring",
    "validate_profile_set",
]

#: Capability flags a mount may never tighten. Named here rather than
#: inferred, so the refusal can say *which* flag and a new flag added to
#: :class:`~domain.records.Capability` does not silently become tightenable.
CAPABILITY_FLAG_NAMES: frozenset[str] = frozenset(
    {
        "editable",
        "searchable",
        "filterable",
        "sortable",
        "matchStrategies",
        "match_strategies",
        "capabilityFloor",
        "capability_floor",
    }
)


@dataclass(frozen=True)
class MountAuthoringContext:
    """What a single mount must be validated against.

    Held as a record because the checks need three things at once — the mount, the
    block it targets, and the major's declared field set — and threading them as
    separate parameters through every rule is how one rule ends up validating
    against a stale copy.
    """

    mount: Mount
    block: Block
    #: The wire names the pinned major declares, for tightening-name validation.
    declared_field_names: frozenset[str]
    #: The plane of the target the mount attaches to. Differs from
    #: ``block.plane`` exactly in the class-7 case, which is why it is separate.
    target_plane: Plane


def validate_mount_authoring(context: MountAuthoringContext) -> None:
    """Validate one mount at authoring time.

    Four rules, each rejecting a mount that would otherwise be accepted and then
    behave in a way the author did not ask for:

    1. **The shape must be declared** (``SCHEMA-057``). A block cannot declare its
       own cardinality because the wrapper differs per mount, so a mount that
       declares neither ``cardinality`` nor ``required`` has not made the decision
       — and defaulting it would pick one silently.
    2. **A tightening must name a field the major declares.** A tightening on an
       unknown name is inert: it looks like a narrowing and constrains nothing.
    3. **A tightening may narrow, never add or rename.** Only the constraint keys
       that *have* a meet are accepted.
    4. **A tightening may not touch a capability flag**, because
       capabilities are keyed ``(blockId, fieldId)`` and collapse across mounts.
    5. **Class 7**: a segment-plane block may not be mounted at an asset-plane
       target (``SCHEMA-055``).
    """
    mount, block = context.mount, context.block

    if "cardinality" not in mount.model_fields_set and "required" not in mount.model_fields_set:
        raise MountShapeUndeclaredError(
            f"Mount {mount.mount_id!r} declares neither cardinality nor required. A "
            "block cannot declare its own cardinality — the wrapper differs per "
            "mount — so silence here is a missing decision, not a default "
            "(SCHEMA-057)."
        )

    if block.plane is Plane.SEGMENT and context.target_plane is Plane.ASSET:
        raise PlaneTargetMismatchError(
            f"Mount {mount.mount_id!r} places segment-plane block "
            f"{block.namespace!r} at an asset-plane target. Segment rows carry a "
            "timerange and a mount path; asset rows carry neither, so the write "
            "has nowhere to land (class 7, SCHEMA-055)."
        )

    mount.validate_against_block(block)

    for field_name, constraint in mount.tightenings.items():
        if field_name in CAPABILITY_FLAG_NAMES:
            raise SchemaValidationError(
                f"Mount {mount.mount_id!r} tries to tighten capability "
                f"{field_name!r}. Capabilities are keyed (blockId, fieldId) and "
                "collapse across mounts, so two mounts tightening one flag "
                "differently would leave a single slot holding two answers.",
                field="tightenings",
            )
        if field_name not in context.declared_field_names:
            raise SchemaValidationError(
                f"Mount {mount.mount_id!r} tightens {field_name!r}, which "
                f"{block.namespace}@{mount.major} does not declare. An unknown "
                "name is an inert tightening: it reads as a narrowing and "
                "constrains nothing.",
                field="tightenings",
            )
        if not isinstance(constraint, dict):
            raise SchemaValidationError(
                f"Mount {mount.mount_id!r} tightens {field_name!r} with "
                f"{type(constraint).__name__}, not a constraint map.",
                field="tightenings",
            )
        for key in constraint:
            if key in CAPABILITY_FLAG_NAMES:
                raise SchemaValidationError(
                    f"Mount {mount.mount_id!r} tries to tighten capability "
                    f"{key!r} on field {field_name!r}. Capability flags cannot be tightened per mount.",
                    field="tightenings",
                )
            if key not in _NARROWABLE_CONSTRAINT_KEYS:
                raise SchemaValidationError(
                    f"Mount {mount.mount_id!r} sets {key!r} on {field_name!r}. A "
                    "mount may narrow cardinality, mark a field required, or "
                    f"narrow a bound or an enum — not {key!r}. Adding or renaming "
                    "is a new major of the block, not a mount edit.",
                    field="tightenings",
                )


#: Constraint keys a mount may narrow. Deliberately closed: an open list would
#: accept any key and carry it into the artifact, where an unmergeable constraint
#: becomes an arbitrary one at the next composition.
_NARROWABLE_CONSTRAINT_KEYS: frozenset[str] = frozenset(
    {
        "enum",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "required",
        "pattern",
    }
)


def validate_profile_set(
    profiles: list[SchemaProfile],
    table: EffectiveMountTable,
    *,
    blocks: dict[str, Block],
    axes: dict[str, Axis] | None = None,
) -> None:
    """Reject a profile set that does not compose, **before** compilation.

    Every diagnostic names both sources and the contested path, because the
    action a human has to take is to reconcile two profiles — and an error that
    says only "conflict at editorial.meta" leaves them to find which two.

    Args:
        profiles: The profile set, in any order.
        table: Their composed table (from
            :func:`~domain.mount_table.effective_mount_table`).
        blocks: ``{blockId: Block}`` for every block the table mounts, needed for
            the plane and purposes rules.
        axes: ``{axisId: Axis}``, needed for class 6. Omitted when no axis is in
            play — which is not the same as an empty dict, so the parameter is
            optional rather than defaulted to one.
    """
    _reject_class_6_two_profiles_from_one_exclusive_axis(profiles, axes or {})
    _reject_class_4_two_blocks_at_one_path(profiles)
    _reject_class_5_one_block_at_two_majors(profiles)
    _reject_class_3_empty_constraint_meet(profiles, table)
    _reject_class_9_one_block_twice_on_one_target(profiles, blocks)
    _reject_class_7_plane_mismatch(profiles, blocks)


def _sources_for(profiles: list[SchemaProfile], predicate) -> list[str]:
    """Profile ids whose mounts satisfy ``predicate``, for a diagnostic."""
    return [p.profile_id for p in profiles if any(predicate(m) for m in p.mounts)]


def _reject_class_4_two_blocks_at_one_path(profiles: list[SchemaProfile]) -> None:
    """Class 4 — two different blocks at one path (``SCHEMA-052``).

    Checked against the profile set rather than the table, because the table keys
    on ``(blockId, path)``: two different blocks at one path are two *entries*
    there, so the table is exactly where this conflict is invisible.
    """
    by_path: dict[str, dict[str, list[str]]] = {}
    for profile in profiles:
        for mount in profile.mounts:
            if mount.kind is MountKind.SLOT:
                continue  # slot paths are derived per parent; class 4 is a path rule
            by_path.setdefault(mount.path, {}).setdefault(mount.block_id, []).append(
                profile.profile_id
            )
    for path, blocks_at_path in sorted(by_path.items()):
        if len(blocks_at_path) > 1:
            detail = " and ".join(
                f"{block_id} (from {', '.join(sorted(set(sources)))})"
                for block_id, sources in sorted(blocks_at_path.items())
            )
            raise TwoBlocksAtOnePathError(
                f"mount conflict at {path or '<root>'}: {detail}. Two different "
                "blocks cannot occupy one path — the path is the JSON property, so "
                "one of them would be unreachable (class 4, SCHEMA-052)."
            )


def _reject_class_5_one_block_at_two_majors(profiles: list[SchemaProfile]) -> None:
    """Class 5 — one block resolved at two majors (``SCHEMA-053``).

    Across the whole set, not per path: one block at two majors anywhere in a
    composition means two different field sets claim one namespace, and the
    ``_block`` stamp carries one major, so a stored instance could not say which
    it satisfied.
    """
    majors: dict[str, dict[int, list[str]]] = {}
    for profile in profiles:
        for mount in profile.mounts:
            majors.setdefault(mount.block_id, {}).setdefault(mount.major, []).append(
                profile.profile_id
            )
    for block_id, by_major in sorted(majors.items()):
        if len(by_major) > 1:
            detail = " and ".join(
                f"{block_id}@{major} (from {', '.join(sorted(set(sources)))})"
                for major, sources in sorted(by_major.items())
            )
            raise OneBlockTwoMajorsError(
                f"mount conflict on block {block_id}: {detail}. One block resolves "
                "at one major per composition — the _block stamp carries a single "
                "major, so an instance could not say which field set it satisfied "
                "(class 5, SCHEMA-053)."
            )


def _reject_class_3_empty_constraint_meet(
    profiles: list[SchemaProfile], table: EffectiveMountTable
) -> None:
    """Class 3 — two tightenings whose meet admits nothing (``SCHEMA-054``).

    Reported over the whole table so a set with several empty meets names them
    all, rather than making an author fix them one deploy at a time.
    """
    empty: list[str] = []
    for key, mount in sorted(table.entries.items()):
        for field_name, constraint in mount.tightenings.items():
            if not isinstance(constraint, dict):
                continue
            enum = constraint.get("enum")
            if enum is not None and len(enum) == 0:
                empty.append(f"{key[1] or '<root>'}.{field_name}")
            if "__conflict__" in constraint:
                empty.append(f"{key[1] or '<root>'}.{field_name} ({constraint['__conflict__']!r})")
            minimum, maximum = constraint.get("minimum"), constraint.get("maximum")
            if minimum is not None and maximum is not None and minimum > maximum:
                empty.append(f"{key[1] or '<root>'}.{field_name} (minimum > maximum)")
    if empty:
        contributors = ", ".join(sorted(p.profile_id for p in profiles))
        raise EmptyConstraintMeetError(
            f"constraint meet is empty at {', '.join(empty)} across profiles "
            f"[{contributors}]. Two tightenings that admit nothing between them "
            "would reject every value, including the ones already stored "
            "(class 3, SCHEMA-054)."
        )


def _purposes_overlap(left: list[str], right: list[str]) -> bool:
    """Whether two mounts' purpose sets can both apply to one rendition (empty = all)."""
    if not left or not right:
        return True
    return bool(set(left) & set(right))


def _reject_class_9_one_block_twice_on_one_target(
    profiles: list[SchemaProfile], blocks: dict[str, Block]
) -> None:
    """Class 9 — one asset-plane block mounted at two paths for one target (``SCHEMA-056``).

    Asset-plane metadata is keyed by namespace, never by path, so two mounts of one block at
    different paths share one storage row and overwrite each other. The check groups by block
    and ignores the path for that reason. Two mounts of a representation block at different
    paths only collide when some rendition gets both, which is when their purposes overlap
    (an empty list means every rendition); ``["master"]`` and ``["proxy"]`` never meet.
    Segment-plane rows carry ``mount_path``, so multi-lane mounting is legitimate there.
    """
    seen: dict[str, list[tuple[str, str, list[str]]]] = {}
    for profile in profiles:
        for mount in profile.mounts:
            block = blocks.get(mount.block_id)
            if block is None or block.plane is not Plane.ASSET or mount.kind is MountKind.SLOT:
                continue
            seen.setdefault(mount.block_id, []).append(
                (profile.profile_id, mount.path, list(mount.purposes))
            )
    for block_id, occurrences in sorted(seen.items()):
        ordered = sorted(occurrences, key=lambda o: (o[1], o[0]))
        for i, (left_profile, left_path, left_purposes) in enumerate(ordered):
            for right_profile, right_path, right_purposes in ordered[i + 1 :]:
                if left_path == right_path:
                    continue
                if not _purposes_overlap(left_purposes, right_purposes):
                    continue
                raise DuplicateBlockMountError(
                    f"mount conflict on block {block_id}: {left_path or '<root>'} (from "
                    f"{left_profile}) and {right_path or '<root>'} (from {right_profile}). "
                    "Asset metadata is keyed by namespace, never by path, so these two "
                    "mounts share one storage row and would overwrite each other "
                    "depending on write order (class 9, SCHEMA-056)."
                )


def _reject_class_7_plane_mismatch(profiles: list[SchemaProfile], blocks: dict[str, Block]) -> None:
    """Class 7 — a segment-plane block mounted with representation purposes.

    Purposes select renditions, and a span sits on the asset timeline that every rendition
    shares, so a segment-plane mount carrying purposes is the composition-time form of the
    mistake authoring validation refuses per mount. Checked again here because a profile set
    can be assembled from mounts authored separately, and the block a mount points at can be
    replaced.
    """
    for profile in profiles:
        for mount in profile.mounts:
            block = blocks.get(mount.block_id)
            if block is None:
                continue
            if block.plane is Plane.SEGMENT and mount.purposes:
                raise PlaneTargetMismatchError(
                    f"mount conflict at {mount.path or '<root>'}: segment-plane "
                    f"block {block.namespace!r} carries purposes {mount.purposes} (from "
                    f"{profile.profile_id}). Spans sit on the asset timeline, which every "
                    "representation shares (class 7, SCHEMA-055)."
                )


def _reject_class_6_two_profiles_from_one_exclusive_axis(
    profiles: list[SchemaProfile], axes: dict[str, Axis]
) -> None:
    """Class 6 — two profiles drawn from one exclusive axis (``SCHEMA-058``).

    An exclusive axis carries exactly one value per instance, so two profiles from
    it describe two mutually exclusive shapes for one asset. Checked first,
    because when it fires every other diagnostic in the set is downstream noise:
    the mount conflicts a caller would see next are consequences of composing two
    profiles that should never have met.
    """
    by_axis: dict[str, list[tuple[str, str]]] = {}
    for profile in profiles:
        if not profile.axis_id:
            continue
        by_axis.setdefault(profile.axis_id, []).append(
            (profile.profile_id, profile.axis_value or "")
        )
    for axis_id, members in sorted(by_axis.items()):
        axis = axes.get(axis_id)
        if axis is None or not axis.exclusive:
            continue
        distinct_values = {value for _, value in members}
        if len(distinct_values) > 1:
            detail = " and ".join(
                f"{profile_id} ({value})" for profile_id, value in sorted(members)
            )
            raise ExclusiveAxisConflictError(
                f"profile set draws two values from exclusive axis {axis_id}: "
                f"{detail}. An exclusive axis carries exactly one value per "
                "instance, so these describe two mutually exclusive shapes for one "
                "asset (class 6, SCHEMA-058)."
            )


def assert_meet_is_nonempty(left: dict, right: dict) -> dict:
    """Meet two tightening maps and reject an empty result (``SCHEMA-054``).

    A convenience for callers that want the class-3 refusal at the point of the
    meet rather than after composing a whole table — the mount authoring route,
    which is editing one mount against one co-occurring set.
    """
    merged = meet_tightenings(left, right)
    for field_name, constraint in merged.items():
        if not isinstance(constraint, dict):
            continue
        if constraint.get("enum") == []:
            raise EmptyConstraintMeetError(
                f"constraint meet on {field_name!r} admits no values (class 3, SCHEMA-054)."
            )
        if "__conflict__" in constraint:
            raise EmptyConstraintMeetError(
                f"constraint meet on {field_name!r} has no meet: "
                f"{constraint['__conflict__']!r} (class 3, SCHEMA-054)."
            )
    return merged


def cardinality_is_narrowing(declared: Cardinality, tightened: Cardinality) -> bool:
    """Whether ``tightened`` narrows ``declared`` rather than widening it.

    ``many -> one`` narrows; ``one -> many`` widens and is not a tightening. Kept
    beside the taxonomy rather than in :mod:`domain.mount_table` because it is an
    authoring **rule**, not part of the composition algebra.
    """
    return not (declared is Cardinality.ONE and tightened is Cardinality.MANY)


def assert_scope_compatible(profile: SchemaProfile, block: Block) -> None:
    """Refuse a mount whose block scope the profile's scope may not compose (``SCHEMA-070``)."""
    allowed = SCOPE_COMPATIBILITY.get(profile.scope, frozenset())
    if block.scope not in allowed:
        raise ScopeIncompatibleMountError(
            f"Profile {profile.display_name or profile.profile_id!r} (scope "
            f"{profile.scope.value!r}) cannot mount {block.namespace!r} (scope "
            f"{block.scope.value!r}); it may mount {sorted(s.value for s in allowed)}."
        )
