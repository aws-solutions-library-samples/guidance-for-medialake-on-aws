"""Launch subjects — what the bin, the agent and a run group hand a pipeline.

A launch names SUBJECTS, each a platform ``Ref`` (asset, asset segment
or entity) plus what crosses the boundary with it (provenance, metadata selection) and one
display-only hint — the subject's TYPE (the owning asset's type for an asset or segment,
the entity type for an entity) — that eligibility needs and identity never includes.

Which subjects a pipeline runs on is decided here, once, from its launch trigger node:

* ``accepts_subjects`` — the explicit, typed declaration::

      [
        {"kind": "asset",  "types": ["video", "audio"]},
        {"kind": "asset_segment"},
        {"kind": "entity", "types": ["person", "location"]}
      ]

  ``types`` is optional per entry (``[]`` / ``["any"]`` accepts every type of that kind).
  Malformed entries are skipped, never widened.
* With no declaration, the legacy readings: ``accepts`` (asset types, default ``["any"]``)
  and ``subjectKinds`` (reference kinds). A pipeline that declares neither runs on WHOLE
  ASSETS only — an undeclared pipeline never begins accepting entities, and never
  segments (a node written for whole assets would trim nothing and report success).

An asset segment is type-checked against its OWNING asset's type: it is that asset plus an
extent, never a different file. A trigger that declares its subjects explicitly is
launchable from the Bin whatever its node type (the shipped entity pipelines declare them
on their service-event trigger); a manual trigger always is.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from shared_utilities.refs import RefError, SubjectInput, parse_subject_input, ref_key

__all__ = [
    "ASSET_BEARING_KINDS",
    "DEFAULT_SUBJECT_KINDS",
    "MANUAL_TRIGGER_NODE_TYPES",
    "LaunchSubjectInput",
    "SubjectDeclaration",
    "compatible_subject_keys",
    "dedupe_subjects",
    "declarations_as_dicts",
    "declared_subjects",
    "is_manually_runnable_trigger",
    "legacy_accepts",
    "normalize_launch_subjects",
    "resource_view",
    "trigger_accepts",
    "trigger_subject_declarations",
    "trigger_subject_kinds",
]

#: What a pipeline accepts when its trigger declares nothing: whole assets.
DEFAULT_SUBJECT_KINDS: tuple[str, ...] = ("asset",)
SUBJECT_KINDS: tuple[str, ...] = ("asset", "asset_segment", "entity")
#: Subject kinds that name an asset (whole or a segment of one).
ASSET_BEARING_KINDS = frozenset({"asset", "asset_segment"})
_ASSET_BEARING = ASSET_BEARING_KINDS

#: Trigger node types a user can start from the bin without any declaration.
#: Event-driven triggers (connector-ingest, schedule, service-event) are launchable
#: only when they declare ``accepts_subjects`` explicitly.
MANUAL_TRIGGER_NODE_TYPES = frozenset({"manual-trigger"})


class LaunchSubjectInput(BaseModel):
    """One subject in a launch request: a flattened ``SubjectInput`` plus its type hint.

    The ref fields are validated by the shared parser (``shared_utilities.refs``), so a
    location-shaped subject or a namespace smuggled as identity is refused here with the
    parser's own message rather than three layers down.
    """

    kind: str = Field(..., min_length=1)
    asset_id: str | None = Field(default=None, alias="assetId")
    entity_id: str | None = Field(default=None, alias="entityId")
    extent: dict[str, Any] | None = None
    provenance: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] | None = None
    #: The owning asset's type, for type-eligibility and display. Never identity.
    asset_type: str | None = Field(default=None, alias="assetType")
    #: An entity subject's entity type (``person``, ``location``). Never identity.
    entity_type: str | None = Field(default=None, alias="entityType")

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    @model_validator(mode="after")
    def _validate_ref(self) -> LaunchSubjectInput:
        try:
            self._parsed()
        except RefError as exc:
            raise ValueError(str(exc)) from None
        return self

    @classmethod
    def from_resource(cls, resource: dict[str, Any]) -> LaunchSubjectInput:
        """A typed Bin resource (``{resourceKind, id, resourceType}``) as a subject."""
        kind = resource.get("resourceKind") or resource.get("resource_kind")
        rid = resource.get("id")
        rtype = resource.get("resourceType") or resource.get("resource_type")
        if kind == "entity":
            return cls(kind="entity", entityId=rid, entityType=rtype)
        if kind == "asset":
            return cls(kind="asset", assetId=rid, assetType=rtype)
        raise ValueError(f"unknown resource kind {kind!r}")

    def _parsed(self) -> SubjectInput:
        """The shared typed form: ``{ref, provenance, metadata}``."""
        ref: dict[str, Any] = {"kind": self.kind}
        if self.asset_id is not None:
            ref["assetId"] = self.asset_id
        if self.entity_id is not None:
            ref["entityId"] = self.entity_id
        if self.extent is not None:
            ref["extent"] = self.extent
        nested: dict[str, Any] = {"ref": ref, "provenance": list(self.provenance)}
        if self.metadata is not None:
            nested["metadata"] = self.metadata
        return parse_subject_input(nested)

    def platform_ref(self) -> dict[str, Any]:
        """The bare platform ``Ref`` (kind, ids, extent): what a resolver accepts.

        Unlike :meth:`ref_dict`, no ``provenance`` or ``metadata``: those describe where
        the subject came from and what to pin, not which thing it is, and the Assets
        reference resolver refuses a ref carrying them as invalid.
        """
        return self._parsed().ref.model_dump(mode="json", by_alias=True)

    def ref_dict(self) -> dict[str, Any]:
        """The flattened subject the trigger envelope carries (no type hints)."""
        parsed = self._parsed()
        out: dict[str, Any] = parsed.ref.model_dump(mode="json", by_alias=True)
        if parsed.provenance:
            out["provenance"] = [
                p.model_dump(mode="json", by_alias=True) for p in parsed.provenance
            ]
        if parsed.metadata is not None:
            out["metadata"] = parsed.metadata.model_dump(
                mode="json", by_alias=True, exclude_none=True
            )
        return out

    def key(self) -> str:
        """The canonical reference key (identity: asset/entity id + extent only)."""
        return ref_key(self._parsed().ref)

    @property
    def subject_type(self) -> str | None:
        """The type eligibility checks: the asset type, or the entity type."""
        return self.entity_type if self.kind == "entity" else self.asset_type


def dedupe_subjects(subjects: list[LaunchSubjectInput]) -> list[LaunchSubjectInput]:
    """Drop subjects whose canonical key repeats, keeping first occurrence and order."""
    seen: set[str] = set()
    out: list[LaunchSubjectInput] = []
    for subject in subjects:
        key = subject.key()
        if key in seen:
            continue
        seen.add(key)
        out.append(subject)
    return out


class SubjectDeclaration(BaseModel):
    """One accepted subject kind and the types of it the pipeline runs on."""

    kind: str
    #: Lower-cased. Empty means every type of this kind.
    types: list[str] = Field(default_factory=list)

    def accepts(self, subject: LaunchSubjectInput) -> bool:
        if subject.kind != self.kind:
            return False
        if not self.types or "any" in self.types:
            return True
        subject_type = (subject.subject_type or "").lower()
        return bool(subject_type) and subject_type in self.types


def _config(trigger_node: Any) -> dict[str, Any]:
    return getattr(trigger_node, "configuration", None) or {}


def legacy_accepts(trigger_node: Any) -> list[str]:
    """The asset types the trigger's legacy ``accepts[]`` names (default ``["any"]``)."""
    accepts = _config(trigger_node).get("accepts")
    if isinstance(accepts, list) and accepts:
        return [str(a).lower() for a in accepts]
    return ["any"]


def declared_subjects(trigger_node: Any) -> list[SubjectDeclaration] | None:
    """The trigger's explicit ``accepts_subjects`` declaration, or ``None`` if absent.

    Malformed entries (unknown kind, non-object) are skipped rather than widened: a typo
    must not turn into "accepts everything".
    """
    raw = _config(trigger_node).get("accepts_subjects")
    if not isinstance(raw, list):
        return None
    declarations: list[SubjectDeclaration] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("kind")
        if kind not in SUBJECT_KINDS:
            continue
        types = entry.get("types")
        types_list = (
            [str(t).lower() for t in types if str(t).strip()] if isinstance(types, list) else []
        )
        declarations.append(SubjectDeclaration(kind=kind, types=types_list))
    return declarations or None


def trigger_subject_kinds(trigger_node: Any) -> list[str]:
    """The reference kinds the trigger runs on, in declaration order."""
    seen: dict[str, None] = {}
    for declaration in trigger_subject_declarations(trigger_node):
        seen.setdefault(declaration.kind, None)
    return list(seen)


def trigger_subject_declarations(trigger_node: Any) -> list[SubjectDeclaration]:
    """What this trigger runs on: ``accepts_subjects``, else the legacy readings."""
    declared = declared_subjects(trigger_node)
    if declared is not None:
        return declared
    accepts = legacy_accepts(trigger_node)
    asset_types = [] if "any" in accepts else accepts
    raw_kinds = _config(trigger_node).get("subjectKinds")
    kinds = (
        [str(k) for k in raw_kinds if str(k) in SUBJECT_KINDS]
        if isinstance(raw_kinds, list)
        else []
    ) or list(DEFAULT_SUBJECT_KINDS)
    return [
        SubjectDeclaration(kind=kind, types=asset_types if kind in _ASSET_BEARING else [])
        for kind in kinds
    ]


def trigger_accepts(trigger_node: Any) -> list[str]:
    """The ASSET types the trigger accepts, for asset-only readers.

    A trigger that accepts no asset-bearing kind reports ``[]`` so an asset-only reader
    offers it to nothing.
    """
    declarations = trigger_subject_declarations(trigger_node)
    asset_declarations = [d for d in declarations if d.kind in _ASSET_BEARING]
    if not asset_declarations:
        return []
    if any(not d.types or "any" in d.types for d in asset_declarations):
        return ["any"]
    return sorted({t for d in asset_declarations for t in d.types})


def declarations_as_dicts(declarations: list[SubjectDeclaration]) -> list[dict[str, Any]]:
    return [{"kind": d.kind, "types": list(d.types)} for d in declarations]


def is_manually_runnable_trigger(node: Any) -> bool:
    """A trigger the Bin may start: a manual trigger, or any node that declares its
    subjects explicitly (an explicit manual-launch declaration)."""
    if getattr(node, "node_type", None) in MANUAL_TRIGGER_NODE_TYPES:
        return True
    return declared_subjects(node) is not None


def compatible_subject_keys(
    declarations: list[SubjectDeclaration], subjects: list[LaunchSubjectInput]
) -> list[str]:
    """Per-subject eligibility: the keys this pipeline runs on, in order."""
    return [s.key() for s in subjects if any(d.accepts(s) for d in declarations)]


def resource_view(subject: LaunchSubjectInput | dict[str, Any]) -> dict[str, str] | None:
    """A subject as a typed Bin resource reference (``{resourceKind, id}``), or ``None``.

    An asset segment has no resource form — it is a place on an asset, not a resource —
    so the typed-resource views (``compatibleResources``) leave it out.
    """
    ref = subject.ref_dict() if isinstance(subject, LaunchSubjectInput) else subject
    kind = ref.get("kind")
    if kind == "asset" and ref.get("assetId"):
        return {"resource_kind": "asset", "id": str(ref["assetId"])}
    if kind == "entity" and ref.get("entityId"):
        return {"resource_kind": "entity", "id": str(ref["entityId"])}
    return None


def normalize_launch_subjects(
    subjects: list[LaunchSubjectInput],
    resources: list[dict[str, Any]] = (),
    legacy_assets: list[dict[str, Any]] = (),
) -> list[LaunchSubjectInput]:
    """Union of the three request forms, deduped by canonical ref key, first one kept.

    ``resources`` (``{resourceKind, id, resourceType}``) can name assets and entities;
    ``legacy_assets`` (``{assetId|asset_id, assetType|asset_type}``) only assets. An
    unparseable entry raises ``ValueError`` so the route refuses it with a 400.
    """
    out = list(subjects)
    for resource in resources:
        out.append(LaunchSubjectInput.from_resource(resource))
    for asset in legacy_assets:
        asset_id = asset.get("assetId") or asset.get("asset_id")
        if not asset_id:
            raise ValueError("an asset entry needs an assetId")
        out.append(
            LaunchSubjectInput(
                kind="asset",
                assetId=str(asset_id),
                assetType=asset.get("assetType") or asset.get("asset_type"),
            )
        )
    return dedupe_subjects(out)
