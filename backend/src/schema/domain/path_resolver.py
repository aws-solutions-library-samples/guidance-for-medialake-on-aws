"""Path-aware resolution: an effective mount table to ``(path, ResolvedBlockField)``.

The retired model resolved and merged **per name**, and the merge silently discarded the loser:
``own_field_names`` was a flat set of names, so a composed field whose name was
already taken was dropped with no diagnostic. Two consequences, both wrong here:

* ``technical.video.bitrate`` and ``technical.audio.bitrate`` could not coexist —
  the second ``bitrate`` was discarded, so a video asset's audio bitrate simply
  vanished from the resolved artifact;
* a block mounted twice lost its second occurrence entirely, which is the
  multi-lane case that path resolution depends on.

Here the merge key is the **full path** — ``mount.path`` joined to the field's wire
name — so the two ``bitrate`` fields are two different paths and both survive. A
genuine collision (two fields at one identical path) is an **error with a
diagnostic naming both sources**, not a silent drop: the whole reason the retired model
behaviour was dangerous is that it looked like success.

``group`` is carried through, and it is **security-relevant, not presentational**:
it drives the editability floor, where a ``technical`` or ``structural`` group
on a representation-position mount forces ``editable`` false regardless of what a
payload declares. Dropping it as "just presentation" would loosen a capability
floor.

"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from domain.errors import SchemaValidationError
from domain.member_tightenings import member_constraints
from domain.mount_table import EffectiveMountTable
from domain.records import Block, BlockVersion, Capability, Field
from domain.vocabulary import Cardinality, MountKind, Rung, Scope

__all__ = [
    "ResolvedBlockField",
    "field_path",
    "resolve_paths",
]

#: Groups whose ``editable`` capability is structurally forced false on a
#: representation-position mount: introspective facts about the bit-stream
#: and container, never authored by a human. Carried over unchanged from the retired model
#: because the floor is a security property, not a display convention.
SYSTEM_DERIVED_GROUPS: frozenset[str] = frozenset({"technical", "structural"})


def field_path(mount_path: str, name: str) -> str:
    """Join a mount path and a field's wire name into the field's full path.

    The root mount's path is the empty string, so a root-mounted field's path is
    just its name — which is correct: a root mount contributes its properties to
    the instance's own object.
    """
    return f"{mount_path}.{name}" if mount_path else name


@dataclass(frozen=True)
class ResolvedBlockField:
    """One field, at one path, with the provenance needed to explain it.

    ``block_id``/``major``/``field_id`` are the join keys every consumer needs:
    the capabilities projection is keyed ``(blockId, fieldId)``, the ``_block``
    stamp carries ``{namespace}@{major}``, and a validation error has to be
    attributable to a block a human can go and edit.
    """

    path: str
    name: str
    field_id: str
    block_id: str
    namespace: str
    major: int
    field_type: str
    required: bool
    constraints: dict[str, Any]
    capability: Capability
    #: Which physical rung this field sits on — ``flat`` forces filter/sort off.
    rung: Rung = Rung.BOUND
    display_name: str = ""
    description: str = ""
    unit: str | None = None
    group: str | None = None
    #: The mount that placed it, for a diagnostic that names the contributor.
    mount_id: str = ""
    cardinality: Cardinality = Cardinality.ONE

    @property
    def capability_key(self) -> tuple[str, str]:
        """``(blockId, fieldId)`` — the key capabilities collapse on."""
        return (self.block_id, self.field_id)


def _apply_tightenings(
    constraints: dict[str, Any], tightening: dict[str, Any] | None
) -> dict[str, Any]:
    """Overlay a mount's tightening onto a field's declared constraints.

    Narrow-only, and the caller has already validated that: by the
    time a tightening reaches here it names a declared field and carries only
    narrowable keys. Applied last so the mount wins on the keys it sets, which is
    what "tighten" means.
    """
    if not tightening:
        return dict(constraints)
    merged = dict(constraints)
    base_enum = constraints.get("enum")
    merged.update(tightening)
    merged.pop("required", None)  # `required` is a mount fact, not a constraint
    # An enum narrows as a MEET with the vocabulary it lands on — the field's own or the
    # block member's. Overlaying it let a mount re-admit values the block had closed
    # out: a mount listing a value the Story lane refuses would have compiled it back in.
    # Base order is kept, so the block's declared vocabulary order survives.
    if isinstance(base_enum, list) and isinstance(tightening.get("enum"), list):
        admitted = set(map(str, tightening["enum"]))
        merged["enum"] = [value for value in base_enum if str(value) in admitted]
    return merged


def _capability_with_floor(
    field: Field, *, group: str | None, describes_representation: bool, rung: Rung
) -> Capability:
    """The field's capability after the editability floor and the rung's physical limits.

    Two independent reductions, and neither is a validation:

    * **Editability floor** — a ``technical``/``structural`` group on a representation-scope
      block is a system-derived facet, read out of the file, and is not editable whatever
      the field declares. A floor that could be declared away is not a floor. Keyed on the
      block's scope rather than on how it is mounted, so it also holds in the standalone
      artifact a single block compiles to.
    * **Rung limit** — the ``flat`` rung cannot support filter or sort at all
     : a range query against a ``flat_object`` compares ASCII and returns
      silently wrong rows, so this is a physical fact rather than a policy.
    """
    capability = field.capability_floor.model_copy()
    if describes_representation and (group or "") in SYSTEM_DERIVED_GROUPS:
        capability = capability.model_copy(update={"editable": False})
    if rung is Rung.FLAT:
        capability = capability.model_copy(update={"filterable": False, "sortable": False})
    return capability


def resolve_paths(
    table: EffectiveMountTable,
    *,
    blocks: dict[str, Block],
    versions: dict[str, BlockVersion],
) -> list[ResolvedBlockField]:
    """Resolve an effective mount table to its full ``(path, field)`` set.

    Args:
        table: The composed mount table.
        blocks: ``{blockId: Block}`` — for the namespace (the ``_block`` stamp is
            built from it) and the plane.
        versions: ``{blockId@major: BlockVersion}``. The version's
            **field snapshot** is used when present, because that snapshot is what
            the major's ``contentHash`` covers and what makes a published major
            reproducible. A ``draft`` has no snapshot, so its live field
            references are used — which is correct: a draft is *meant* to move.

    Returns:
        Every resolved field, sorted by path, so two callers cannot disagree about
        order and the compiled artifact is byte-stable.

    Raises:
        SchemaValidationError: two fields resolve to one identical path. Names both
            contributing mounts and the path, because the fix is to move one mount
            — and a silent drop here is precisely the retired behaviour this replaces.
    """
    resolved: dict[str, ResolvedBlockField] = {}

    for mount in table.mounts():
        block = blocks.get(mount.block_id)
        if block is None:
            raise SchemaValidationError(
                f"Mount {mount.mount_id!r} pins block {mount.block_id!r}, which was "
                "not supplied to the resolver. Resolving without it would silently "
                "omit every field the block contributes.",
                field="blockId",
            )
        token = f"{mount.block_id}@{mount.major}"
        version = versions.get(token)
        if version is None:
            raise SchemaValidationError(
                f"Mount {mount.mount_id!r} pins {token}, which was not supplied to the resolver.",
                field="major",
            )

        snapshot_by_id = {f.field_id: f for f in version.field_snapshot}
        base_path = "" if mount.kind is MountKind.SLOT else mount.path

        for ref in version.fields:
            field = snapshot_by_id.get(ref.field_id)
            if field is None:
                # A draft has no snapshot. Resolving it needs the live Field
                # records, which the caller supplies through the snapshot map for
                # a published major; for a draft the caller passes them the same
                # way, so an absence here is a missing input rather than a state.
                raise SchemaValidationError(
                    f"{token} references field {ref.field_id!r} with no definition "
                    "available. A published major carries its snapshot; a draft "
                    "must be resolved with the live field records supplied.",
                    field="fields",
                )

            path = field_path(base_path, ref.name)
            rung = Rung.FLAT if field.type == "openMap" else Rung.BOUND
            candidate = ResolvedBlockField(
                path=path,
                name=ref.name,
                field_id=ref.field_id,
                block_id=mount.block_id,
                namespace=block.namespace,
                major=mount.major,
                field_type=field.type,
                required=ref.required or bool(mount.tightenings.get(ref.name, {}).get("required")),
                # The block member's own narrowing first (its lane vocabulary), then the
                # mount's, which may only narrow further.
                constraints=_apply_tightenings(
                    member_constraints(field, ref.tightenings), mount.tightenings.get(ref.name)
                ),
                capability=_capability_with_floor(
                    field,
                    group=block.presentation.group,
                    describes_representation=block.scope is Scope.REPRESENTATION,
                    rung=rung,
                ),
                rung=rung,
                display_name=field.display_name,
                description=field.description,
                unit=field.unit,
                group=block.presentation.group,
                mount_id=mount.mount_id,
                cardinality=mount.cardinality,
            )

            existing = resolved.get(path)
            if existing is not None and existing.field_id != candidate.field_id:
                raise SchemaValidationError(
                    f"field collision at {path!r}: {existing.field_id} (from mount "
                    f"{existing.mount_id}, block {existing.namespace}@"
                    f"{existing.major}) and {candidate.field_id} (from mount "
                    f"{candidate.mount_id}, block {candidate.namespace}@"
                    f"{candidate.major}). Two fields cannot occupy one path — the "
                    "path is the JSON property, the mapping path and the query key. "
                    "The retired model discarded the second silently; this refuses so the mount "
                    "that has to move is named.",
                    field="path",
                )
            if existing is not None:
                # Same field id at one path from two mounts of the same block:
                # required is monotone across them, everything else is identical.
                resolved[path] = replace(existing, required=existing.required or candidate.required)
                continue
            resolved[path] = candidate

    return [resolved[path] for path in sorted(resolved)]
