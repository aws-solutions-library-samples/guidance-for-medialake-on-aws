"""Resolve one block version to its fields, each with the capability it carries.

The resolution reads a published version's **field snapshot** (what its ``contentHash``
covers) and joins each field reference to it under the reference's wire name. A field
resolves to a :class:`ResolvedBlockField`, which carries the join keys every consumer
needs: the capabilities projection is keyed ``(blockId, fieldId)``, the ``_block`` stamp
carries ``{namespace}@{major}``, and a validation error has to be attributable to a block
a person can go and edit.

``group`` is carried through, and it is **security-relevant, not presentational**: it
drives the editability floor, where a ``technical`` or ``structural`` group on a
representation-scope block forces ``editable`` false regardless of what a payload
declares. Dropping it as "just presentation" would loosen a capability floor.

"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

from domain.errors import SchemaValidationError
from domain.member_tightenings import member_constraints
from domain.records import Block, BlockVersion, Capability, Field
from domain.vocabulary import Rung, Scope

__all__ = [
    "ResolvedBlockField",
    "resolve_fields",
]

#: Groups whose ``editable`` capability is structurally forced false on a
#: representation-scope block: introspective facts about the bit-stream
#: and container, never authored by a human. Carried over unchanged from the retired model
#: because the floor is a security property, not a display convention.
SYSTEM_DERIVED_GROUPS: frozenset[str] = frozenset({"technical", "structural"})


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
    #: ``{value: {locale: text}}`` of an enum field; empty for any other.
    value_names: dict[str, dict[str, str]] = dataclass_field(default_factory=dict)
    group: str | None = None
    #: Raw tag path (`<standard>:<path>`) that fills this field on a per-file block.
    source_tag: str | None = None

    @property
    def capability_key(self) -> tuple[str, str]:
        """``(blockId, fieldId)`` — the key capabilities collapse on."""
        return (self.block_id, self.field_id)


def _capability_with_floor(
    field: Field, *, group: str | None, describes_representation: bool, rung: Rung
) -> Capability:
    """The field's capability after the editability floor and the rung's physical limits.

    Two independent reductions, and neither is a validation:

    * **Editability floor** — a ``technical``/``structural`` group on a representation-scope
      block is a system-derived facet, read out of the file, and is not editable whatever
      the field declares. A floor that could be declared away is not a floor. Keyed on the
      block's scope, so it also holds in the standalone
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


def resolve_fields(block: Block, version: BlockVersion) -> list[ResolvedBlockField]:
    """Resolve one block version to its fields, sorted by wire name.

    The version's **field snapshot** supplies each field definition, because that snapshot is
    what the version's ``contentHash`` covers and what makes a published major reproducible.
    Sorted by name so two callers cannot disagree about order and the compiled artifact is
    byte-stable.

    Raises:
        SchemaValidationError: a reference has no definition in the snapshot, or two
            references share one wire name.
    """
    snapshot_by_id = {f.field_id: f for f in version.field_snapshot}
    token = f"{block.block_id}@{version.major}"
    resolved: dict[str, ResolvedBlockField] = {}
    for ref in version.fields:
        field = snapshot_by_id.get(ref.field_id)
        if field is None:
            raise SchemaValidationError(
                f"{token} references field {ref.field_id!r} with no definition "
                "available. A published major carries its snapshot; a draft "
                "must be resolved with the live field records supplied.",
                field="fields",
            )
        rung = Rung.FLAT if field.type == "openMap" else Rung.BOUND
        candidate = ResolvedBlockField(
            path=ref.name,
            name=ref.name,
            field_id=ref.field_id,
            block_id=block.block_id,
            namespace=block.namespace,
            major=version.major,
            field_type=field.type,
            required=ref.required,
            constraints=member_constraints(field, ref.tightenings),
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
            value_names=dict(field.value_names or {}),
            group=block.presentation.group,
            source_tag=ref.source_tag,
        )
        existing = resolved.get(ref.name)
        if existing is not None and existing.field_id != candidate.field_id:
            raise SchemaValidationError(
                f"field collision at {ref.name!r}: {existing.field_id} and "
                f"{candidate.field_id} in {token}. Two fields cannot share one name: the "
                "name is the JSON property, the mapping path and the query key.",
                field="path",
            )
        resolved[ref.name] = candidate
    return [resolved[name] for name in sorted(resolved)]
