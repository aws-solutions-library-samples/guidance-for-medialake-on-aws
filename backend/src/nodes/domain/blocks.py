"""Blocks — named subgraphs that accomplish one logical thing.

A block is authoring vocabulary, not a runtime construct. Mining the 90 newest
shipped pipelines: `*-submit → wait-for-async-job → *-collect` recurs for every
one of the ten async nodes, `voice-embed → cluster-speakers →
build-diarization-output` four times, `presign-url → transcribe-audio →
update-asset-metadata` five. Each is several nodes that MEAN one thing, and each
is currently rebuilt by hand, edge by edge, reference by reference.

A block captures that subgraph once — members, the edges between them, and the
`{{nodes.<alias>.output.…}}` references that cross those edges — so it can be
dropped whole. Dropping one changes nothing about execution: the members are
ordinary nodes on the canvas and the Step Function compiles them exactly as if
they had been placed one at a time. What the block adds is the ability to see,
name, and re-use the shape.

Sibling of `NodePreset`, and deliberately shaped like it:
system/tenant origin, the same partition boundary, the same tombstone rule.
Provenance runs the other way too — every member a block places records
`source_block_id` / `source_block_version`, as a preset-applied node records
`source_preset_id`.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

from pydantic import ConfigDict, Field, field_validator, model_validator
from pydantic.alias_generators import to_camel

from shared_utilities.models import InternalModel

_ALIAS = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_REFERENCE = re.compile(r"\{\{\s*nodes\.([A-Za-z0-9_-]+)\.")
_NAME_MAX = 80
_DESCRIPTION_MAX = 400
_MEMBERS_MIN = 2
_MEMBERS_MAX = 40


class _BlockModel(InternalModel):
    """Every block model accepts BOTH spellings of a field.

    The canvas sends camelCase (`memberId`, `sourceHandle`); the catalog files and
    the stored rows are snake_case (`member_id`). The plain storage base accepted
    only the latter, and with `extra="ignore"` a camelCase key was not even an
    error — it vanished, and the missing required field was reported instead, so
    "Save as block" from the browser answered 400 "members.0.member_id: Field
    required" on every attempt. `populate_by_name` keeps snake_case working for
    storage and files; the alias adds camelCase for the API. Dumps stay
    snake_case (no `by_alias`), so the stored shape does not change.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class BlockOrigin(StrEnum):
    """Who authored the block. Mirrors ``PresetOrigin`` minus PLATFORM: a block is
    either shipped with the product or saved by a tenant; there is no third tier
    until something needs one."""

    SYSTEM = "system"
    TENANT = "tenant"


class BlockMember(_BlockModel):
    """One node inside a block, positioned RELATIVE to the block's origin.

    ``alias`` is what the other members' parameters name it by, so it is part of
    the contract: the references inside the block are only meaningful against
    these aliases. On placement every alias is made unique on the target canvas
    and the references are rewritten to follow (frontend ``reAlias``).
    """

    member_id: str  # stable within the block; edges refer to it
    node_type: str
    version: str  # exact pin — a block is a snapshot, not a range
    alias: str
    label: str = ""
    position: dict[str, float] = Field(default_factory=lambda: {"x": 0.0, "y": 0.0})
    configuration: dict[str, Any] = Field(default_factory=dict)
    # Which parameters are pinned to the node face. Carried because a block that
    # loses its face chips on drop is not the block the author saved.
    face_overrides: dict[str, Any] | None = None

    @field_validator("alias")
    @classmethod
    def _alias_shape(cls, v: str) -> str:
        if not _ALIAS.match(v):
            raise ValueError(f"alias {v!r} must be lower-snake, start with a letter, ≤32 chars")
        return v


class BlockEdge(_BlockModel):
    """An edge BETWEEN two members. Edges to nodes outside the block are not part
    of it — those are what the user connects after dropping."""

    source: str  # member_id
    source_handle: str
    target: str  # member_id
    target_handle: str


class BlockPort(_BlockModel):
    """A member handle left unconnected inside the block — what the block Needs
    (an input) or Gives (an output) when viewed as one unit. Derived from the
    members and edges, never authored: see ``derive_ports``."""

    member_id: str
    handle: str
    kinds: list[str] = Field(default_factory=list)
    label: str = ""


class NodePresetRef(_BlockModel):
    """A pointer to an existing NODE preset, so a block preset reuses it rather
    than copying its values. ``version`` pins a system preset's immutable version;
    omitted, the preset's latest applies. Tenant presets are not versioned."""

    preset_id: str
    version: str | None = None


class BlockPresetMember(_BlockModel):
    """What one member gets when the block preset is applied.

    Applied in order: the referenced node preset first, then ``configuration`` on
    top as a partial overlay. Either may be absent. ``configuration`` may not hold
    a ``{{nodes.…}}`` reference — a block preset changes SETTINGS, never wiring —
    and at apply time any reference a node preset carries to a node outside the
    block is skipped for the same reason, so the member keeps its connection.
    """

    node_preset: NodePresetRef | None = None
    configuration: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _settings_not_wiring(self) -> BlockPresetMember:
        wired = sorted(k for k, v in self.configuration.items() if _REFERENCE.search(_flatten(v)))
        if wired:
            raise ValueError(
                f"block preset values may not be node references (wiring is not a setting): {wired}"
            )
        return self


class BlockPreset(_BlockModel):
    """A named set of settings for a block's members, keyed by ``member_id``."""

    preset_id: str
    name: str
    description: str = ""
    members: dict[str, BlockPresetMember] = Field(default_factory=dict)

    @field_validator("preset_id")
    @classmethod
    def _id_shape(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", v):
            raise ValueError(f"preset_id {v!r} must be kebab-case")
        return v


class Block(_BlockModel):
    """Latest-pointer record for a block."""

    block_id: str
    name: str
    description: str = ""
    icon: str = "boxes"
    origin: BlockOrigin = BlockOrigin.TENANT
    owner_tenant_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    category: str = ""
    members: list[BlockMember]
    edges: list[BlockEdge] = Field(default_factory=list)
    # Derived from members+edges at save time so a list read never has to walk
    # the graph to say what a block needs and gives.
    inputs: list[BlockPort] = Field(default_factory=list)
    outputs: list[BlockPort] = Field(default_factory=list)
    presets: list[BlockPreset] = Field(default_factory=list)
    #: A system block's authored text by locale, from its newest version's
    #: ``locales/*.json``: ``name``, ``description``,
    #: ``members.<member_id>.label`` and ``presets.<preset_id>.name|description``.
    #: Tenant blocks carry none; their text is the tenant's own.
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)
    revision: int = 0
    version: str = "1.0.0"  # system blocks are versioned like nodes; tenant blocks stay 1.0.0
    deprecated: bool = False
    deleted: bool = False
    deleted_at: str | None = None
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("a block needs a name")
        if len(v) > _NAME_MAX:
            raise ValueError(f"name is {len(v)} chars; cap {_NAME_MAX}")
        return v

    @field_validator("description")
    @classmethod
    def _description(cls, v: str) -> str:
        if len(v) > _DESCRIPTION_MAX:
            raise ValueError(f"description is {len(v)} chars; cap {_DESCRIPTION_MAX}")
        return v

    @model_validator(mode="after")
    def _coherent_subgraph(self) -> Block:
        """The invariants that make a block PLACEABLE.

        - at least two members: one node is a preset, not a block
        - member ids and aliases unique
        - every edge joins two members

        A `{{nodes.<alias>…}}` reference inside a member may name another member
        (rewritten on drop) or something outside the block (what the user connects
        after dropping). The two are not distinguishable here, so the reference
        rule lives in the gate, which can see the whole tree.
        """
        n = len(self.members)
        if n < _MEMBERS_MIN:
            raise ValueError(f"a block needs at least {_MEMBERS_MIN} members; got {n}")
        if n > _MEMBERS_MAX:
            raise ValueError(f"a block has at most {_MEMBERS_MAX} members; got {n}")
        ids = [m.member_id for m in self.members]
        if len(set(ids)) != n:
            raise ValueError("member ids must be unique within a block")
        aliases = [m.alias for m in self.members]
        if len(set(aliases)) != n:
            dupes = sorted({a for a in aliases if aliases.count(a) > 1})
            raise ValueError(f"member aliases must be unique within a block; duplicated: {dupes}")
        id_set = set(ids)
        preset_ids = [p.preset_id for p in self.presets]
        if len(set(preset_ids)) != len(preset_ids):
            raise ValueError("preset ids must be unique within a block")
        for preset in self.presets:
            unknown = sorted(set(preset.members) - id_set)
            if unknown:
                raise ValueError(
                    f"preset {preset.preset_id!r} names members not in the block: {unknown}"
                )
        for e in self.edges:
            if e.source not in id_set or e.target not in id_set:
                raise ValueError(
                    f"edge {e.source}→{e.target} leaves the block; only edges between members belong"
                )
        return self

    @property
    def is_mutable(self) -> bool:
        return self.origin == BlockOrigin.TENANT

    def member_aliases(self) -> set[str]:
        return {m.alias for m in self.members}

    def internal_references(self) -> set[str]:
        """Aliases referenced from inside the block that ARE members — the
        coupling the block exists to carry."""
        members = self.member_aliases()
        return {a for a in self._referenced_aliases() if a in members}

    def external_references(self) -> set[str]:
        """Aliases referenced from inside the block that are NOT members — what the
        block expects to find upstream once dropped."""
        members = self.member_aliases()
        return {a for a in self._referenced_aliases() if a not in members}

    def _referenced_aliases(self) -> set[str]:
        found: set[str] = set()
        for m in self.members:
            found.update(_REFERENCE.findall(_flatten(m.configuration)))
        return found


def _flatten(value: Any) -> str:
    """Every string in a configuration, joined — enough for reference scanning."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return " ".join(_flatten(v) for v in value.values())
    if isinstance(value, list):
        return " ".join(_flatten(v) for v in value)
    return ""


def derive_ports(
    members: list[BlockMember],
    edges: list[BlockEdge],
    handles_for: Any,
) -> tuple[list[BlockPort], list[BlockPort]]:
    """What the block Needs and Gives when read as one unit.

    An input handle with no internal edge into it is something the block needs
    from outside; an output handle with no internal edge out of it is something
    the block gives. Error outputs are never a block's Gives — a failure path is
    not a result, exactly as on a single node — and trigger inputs are never a
    Need, because a block does not start a pipeline.

    ``handles_for(node_type, version) -> (inputs, outputs)`` where each is a list
    of ``{"name", "kinds", "label"}`` dicts; injected so the domain stays free of
    the catalog.
    """
    connected_in = {(e.target, e.target_handle) for e in edges}
    connected_out = {(e.source, e.source_handle) for e in edges}
    needs: list[BlockPort] = []
    gives: list[BlockPort] = []
    for m in members:
        ins, outs = handles_for(m.node_type, m.version)
        for h in ins:
            kinds = list(h.get("kinds") or [])
            if "trigger" in kinds or (m.member_id, h["name"]) in connected_in:
                continue
            needs.append(_port(m, h, kinds))
        for h in outs:
            kinds = list(h.get("kinds") or [])
            if "error" in kinds or (m.member_id, h["name"]) in connected_out:
                continue
            gives.append(_port(m, h, kinds))
    return needs, gives


def _port(member: BlockMember, handle: dict[str, Any], kinds: list[str]) -> BlockPort:
    return BlockPort(
        member_id=member.member_id,
        handle=handle["name"],
        kinds=kinds,
        label=handle.get("label") or handle["name"],
    )


class SaveBlockRequest(_BlockModel):
    """Body of ``POST /nodes/blocks`` — a selection the user wants to keep.

    Members arrive with their CANVAS positions; the route re-bases them so the
    top-left member sits at (0, 0), which is what makes a block droppable at any
    point. ``inputs``/``outputs`` are never accepted from the client: they are
    derived from the members and edges against the catalog.
    """

    name: str
    description: str = ""
    icon: str = "boxes"
    tags: list[str] = Field(default_factory=list)
    category: str = ""
    members: list[BlockMember]
    edges: list[BlockEdge] = Field(default_factory=list)


def rebase_positions(members: list[BlockMember]) -> list[BlockMember]:
    """Translate members so their bounding box's top-left is the origin."""
    if not members:
        return members
    min_x = min(m.position.get("x", 0.0) for m in members)
    min_y = min(m.position.get("y", 0.0) for m in members)
    return [
        m.model_copy(
            update={
                "position": {
                    "x": m.position.get("x", 0.0) - min_x,
                    "y": m.position.get("y", 0.0) - min_y,
                }
            }
        )
        for m in members
    ]


class UpdateBlockRequest(_BlockModel):
    """Body of ``PATCH /nodes/blocks/<id>``. Every field optional.

    Supplying ``members`` REPLACES the block's contents — "save over this block
    with my current selection" — and then ``edges`` must come with it, since an
    edge names members. ``presets`` replaces the preset list wholesale.
    ``expected_revision`` makes the write conditional, as for tenant presets.
    """

    name: str | None = None
    description: str | None = None
    icon: str | None = None
    tags: list[str] | None = None
    category: str | None = None
    members: list[BlockMember] | None = None
    edges: list[BlockEdge] | None = None
    presets: list[BlockPreset] | None = None
    expected_revision: int | None = None

    @model_validator(mode="after")
    def _edges_travel_with_members(self) -> UpdateBlockRequest:
        if self.edges is not None and self.members is None:
            raise ValueError("edges can only be replaced together with members")
        return self
