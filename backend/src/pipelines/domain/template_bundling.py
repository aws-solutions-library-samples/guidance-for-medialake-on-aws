"""Template bundling data model.

The enabling data model for workflow-template preset bundling.
Ships with the presets work so bundling lands as a small
incremental add with no migration. Includes:

- Preset provenance (``source_preset_id``/``source_preset_version`` for
  system/platform origins, ``source_preset_revision`` for tenant origin)
  mirroring the optional fields on the pipelines ``NodeConfig``.
- Config snapshotting for self-contained, reproducible template bodies —
  snapshot + reference, never a live dependency. A tenant importing a template never takes
  a runtime dependency on a preset that may not exist in their tenant.

Provenance is lineage only: deploy, validation, digest computation
(``resolvedStepConfigDigest``), and execution ignore it entirely
(AR-P2-1). "Materialize as tenant preset on import" and bundling UX are
explicitly out of scope here.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class PresetProvenance:
    """Tracks which preset (if any) a node instance was configured from.

    Written at design time when a builder applies a preset to a node
    ("Start from preset"). Read by the template bundler
    to record per-node ``preset_provenance`` blocks in template bodies.

    Version semantics follow origin-driven mutability:
    - ``source_preset_version`` — SemVer of the immutable version applied
      (``system``/``platform`` origins).
    - ``source_preset_revision`` — the tenant preset's revision counter
      at apply time (``tenant`` origin; tenant presets are mutable).
    """

    source_preset_id: str | None = None
    source_preset_version: str | None = None
    source_preset_revision: int | None = None
    source_preset_origin: str | None = None  # system | platform | tenant
    target_node_version: str | None = None
    applied_at: str | None = None
    customized: bool = False

    @property
    def is_present(self) -> bool:
        """Whether this instance carries any provenance at all."""
        return self.source_preset_id is not None

    def to_bundle_block(self) -> dict[str, Any] | None:
        """The per-node ``preset_provenance`` block stored in a template
        body, or ``None`` when no provenance exists.
        """
        if not self.is_present:
            return None
        block: dict[str, Any] = {
            "preset_id": self.source_preset_id,
            "origin": self.source_preset_origin,
        }
        if self.source_preset_version is not None:
            block["preset_version"] = self.source_preset_version
        if self.source_preset_revision is not None:
            block["preset_revision"] = self.source_preset_revision
        if self.target_node_version is not None:
            block["target_node_version"] = self.target_node_version
        return block


@dataclass
class ConfigSnapshot:
    """Immutable snapshot of a node instance's resolved config.

    Captured at template-publish time so the bundle contains the exact
    config values used, independent of the source preset's current
    state (snapshot + reference — the template is self-contained and
    importable by a tenant that has never seen the source preset).
    """

    instance_id: str
    node_type: str
    node_version: str  # resolved EXACT node version (ranges resolved at publish)
    configuration: dict[str, Any] = field(default_factory=dict)
    provenance: PresetProvenance = field(default_factory=PresetProvenance)
    snapshot_at: str = ""


@dataclass
class PresetDependency:
    """A preset a bundled template records as lineage (never a hard dep)."""

    preset_id: str
    origin: str
    node_type: str
    preset_version: str | None = None  # system/platform SemVer
    preset_revision: int | None = None  # tenant revision
    required: bool = False  # snapshot semantics: lineage only, never required


@dataclass
class TemplateBundleManifest:
    """Manifest for a bundled template (the template bundler consumes this model).

    Lists the config snapshots (the authoritative, self-contained
    configuration) plus the preset lineage so a template imports into a
    new tenant with all node configurations intact and provenance
    carried onto each created ``NodeConfig``.
    """

    template_id: str
    template_version: str
    preset_lineage: list[PresetDependency] = field(default_factory=list)
    config_snapshots: list[ConfigSnapshot] = field(default_factory=list)
    bundled_at: str = ""
    bundled_by: str = ""


def snapshot_node_config(
    *,
    instance_id: str,
    node_type: str,
    node_version: str,
    configuration: dict[str, Any],
    source_preset_id: str | None = None,
    source_preset_version: str | None = None,
    source_preset_revision: int | None = None,
    source_preset_origin: str | None = None,
    target_node_version: str | None = None,
    snapshot_at: str = "",
) -> ConfigSnapshot:
    """Build a :class:`ConfigSnapshot` from a pipeline ``NodeConfig``'s fields.

    Deep-copies the configuration so later edits to the live pipeline
    never mutate the published snapshot.
    """
    import copy

    return ConfigSnapshot(
        instance_id=instance_id,
        node_type=node_type,
        node_version=node_version,
        configuration=copy.deepcopy(configuration),
        provenance=PresetProvenance(
            source_preset_id=source_preset_id,
            source_preset_version=source_preset_version,
            source_preset_revision=source_preset_revision,
            source_preset_origin=source_preset_origin,
            target_node_version=target_node_version,
        ),
        snapshot_at=snapshot_at,
    )
