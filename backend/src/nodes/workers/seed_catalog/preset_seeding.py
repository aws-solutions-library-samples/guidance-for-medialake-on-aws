"""System preset seeding for the catalog seeder.

Discovers ``presets/*.json`` manifests co-located with each seeded node
version (``extensions/nodes/{nodeId}/{version}/presets/*.json``),
validates each preset's ``configuration`` against that node version's
``configSchema``, and seeds ``origin=system`` latest-pointer + immutable
version records on ``SYSTEM#NODES``.

Manifest convention (a ``NodePresetVersion``-shaped body)::

    {
      "preset_id": "web-proxy-720p-h264",
      "name": "Web Proxy 720p (H.264)",
      "description": "Single H.264 720p proxy tuned for web playback.",
      "icon": "video",
      "tags": ["proxy", "web", "h264"],
      "version": "1.0.0",
      "node_version_range": "^2.0.0",
      "partial": false,
      "configuration": { ... }
    }

``node_id`` and ``target_node_version`` are always taken from the
co-located node manifest, never from the preset JSON.

Posture (fail closed): an invalid preset **fails the seed loudly**,
naming the file — same posture as node-manifest validation. Re-running
is idempotent: unchanged presets are no-ops (the ``#VERSION#`` put fails
conditionally and matching content is tolerated), changed presets must
ship a new SemVer ``version``; no ``#VERSION#`` record is ever
overwritten.

"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from aws_lambda_powertools import Logger
from domain.presets import NodePreset, NodePresetVersion, PresetOrigin
from domain.validation import validate_config_against_schema, validate_config_partial
from infra.preset_repository import PresetConflictError, PresetRepository
from pydantic import BaseModel, Field

logger = Logger(child=True)


class PresetSeedError(Exception):
    """Raised when a preset manifest is invalid — fails the seed loudly."""


class PresetManifest(BaseModel):
    """Pydantic shape of a ``presets/*.json`` file."""

    preset_id: str = Field(..., min_length=1, max_length=100)
    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    icon: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list, max_length=20)
    version: str = Field(default="1.0.0", min_length=5, max_length=20)
    node_version_range: str = Field(default="", max_length=50)
    partial: bool = False
    configuration: dict[str, Any] = Field(default_factory=dict)
    # Retire a shipped preset from the catalog without deleting it: the pointer stays
    # resolvable for every pipeline that carries it as provenance, but the picker and
    # library stop offering it. ONE-DIRECTIONAL — `true` sets the flag, `false` (the
    # default) leaves whatever a platform admin decided alone. A manifest that could
    # un-deprecate would undo an operator's governance call on the next deploy.
    deprecated: bool = False


def find_preset_files(manifest_path: Path) -> list[Path]:
    """Preset JSON files co-located with a node manifest."""
    presets_dir = manifest_path.parent / "presets"
    if not presets_dir.is_dir():
        return []
    return sorted(presets_dir.glob("*.json"))


def preset_translations(
    translations: dict[str, dict[str, str]], preset_id: str
) -> dict[str, dict[str, str]]:
    """One preset's ``{locale: {"name"|"description": text}}`` from a version's locales."""
    prefix = f"presets.{preset_id}."
    out: dict[str, dict[str, str]] = {}
    for locale, entries in translations.items():
        mine = {k[len(prefix) :]: v for k, v in entries.items() if k.startswith(prefix)}
        if mine:
            out[locale] = mine
    return out


def seed_presets_for_node(
    manifest_path: Path,
    node_id: str,
    node_version: str,
    config_schema: dict[str, Any],
    repo: PresetRepository,
    translations: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Seed all system presets co-located with one node version.

    ``translations`` is the version's ``locales/*.json`` (``{locale: {path: text}}``);
    each preset takes its own ``presets.<preset_id>.name|description`` keys.

    Returns counters plus the ids that changed:
    ``{"seeded": n, "unchanged": n, "metadata_refreshed": n, "seeded_ids": [...],
    "refreshed_ids": [...]}``.

    ``metadata_refreshed`` counts presets whose immutable body was already correct
    but whose pointer carried stale display metadata (a rename, a retagged preset, a
    widened ``node_version_range``) — those used to report as ``unchanged`` and never
    reach the catalog.

    The two id lists exist so the caller can emit a domain event per preset it
    actually changed. Counts alone cannot do that: a consumer of
    ``NodePresetCreated`` needs the preset id, and "3 presets were seeded" is not an
    event anyone can act on.

    Raises:
        PresetSeedError: when a preset file fails JSON parsing, Pydantic
            validation, or configSchema validation. The caller collects these and
            FAILS THE DEPLOY — a green deploy that quietly serves an incomplete
            preset set is worse than a red one.

    Note this writes only to DynamoDB. The ``nodes-presets`` search index is
    populated from the table's stream by ``workers/nodes_search_indexer``, so seeded
    presets become searchable without this module knowing that search exists. That is
    deliberate — a second write path here would be one more place for the projection
    to diverge, and the indexer's ``TRIM_HORIZON`` start position means it catches up
    with seeding that ran before its event source existed.
    """
    seeded_ids: list[str] = []
    refreshed_ids: list[str] = []
    unchanged = 0

    for preset_file in find_preset_files(manifest_path):
        outcome = _seed_one_preset(
            preset_file,
            node_id,
            node_version,
            config_schema,
            repo,
            preset_translations(translations or {}, preset_file.stem),
        )
        # The stem is the preset id by construction — `_seed_one_preset` validates
        # the file's `preset_id` against it (see the model), so reading it here does
        # not re-parse the JSON just to learn a name it already checked.
        preset_id = preset_file.stem
        if outcome == "seeded":
            seeded_ids.append(preset_id)
        elif outcome == "metadata_refreshed":
            refreshed_ids.append(preset_id)
        else:
            unchanged += 1

    return {
        "seeded": len(seeded_ids),
        "unchanged": unchanged,
        "metadata_refreshed": len(refreshed_ids),
        "seeded_ids": seeded_ids,
        "refreshed_ids": refreshed_ids,
    }


def _seed_one_preset(
    preset_file: Path,
    node_id: str,
    node_version: str,
    config_schema: dict[str, Any],
    repo: PresetRepository,
    translations: dict[str, dict[str, str]] | None = None,
) -> str:
    """Validate + upsert one preset manifest. Returns ``seeded`` | ``unchanged``."""
    # 1. Parse + validate the manifest shape (fail closed, name the file)
    try:
        data = json.loads(preset_file.read_text(encoding="utf-8"))
        manifest = PresetManifest.model_validate(data)
    except Exception as exc:
        raise PresetSeedError(f"Invalid preset manifest {preset_file}: {exc}") from exc

    # 2. Validate configuration against the co-located node version's schema
    if manifest.partial:
        result = validate_config_partial(manifest.configuration, config_schema)
    else:
        result = validate_config_against_schema(manifest.configuration, config_schema)
    if not result.valid:
        details = "; ".join(f"{e.field}: {e.message}" for e in result.errors)
        raise PresetSeedError(
            f"Preset {preset_file} configuration does not validate against "
            f"node {node_id}@{node_version} configSchema: {details}"
        )

    node_version_range = manifest.node_version_range or f"^{node_version}"

    version_record = NodePresetVersion(
        preset_id=manifest.preset_id,
        node_id=node_id,
        node_version_range=node_version_range,
        target_node_version=node_version,
        version=manifest.version,
        origin=PresetOrigin.SYSTEM,
        partial=manifest.partial,
        configuration=manifest.configuration,
        created_by="medialake",
    )
    pointer = NodePreset(
        preset_id=manifest.preset_id,
        node_id=node_id,
        node_version_range=node_version_range,
        target_node_version=node_version,
        name=manifest.name,
        description=manifest.description,
        translations=translations or {},
        icon=manifest.icon,
        origin=PresetOrigin.SYSTEM,
        tags=manifest.tags,
        partial=manifest.partial,
        configuration=manifest.configuration,
        latest_version=manifest.version,
        created_by="medialake",
        deprecated=manifest.deprecated,
    )

    # 3. Idempotent upsert: the immutable #VERSION# put is conditional.
    #    - New version → seeded (pointer moves).
    #    - Existing version with identical content → unchanged no-op.
    #    - Existing version with DIFFERENT content → hard failure: the
    #      author must bump the preset's SemVer (immutability is
    #      structural, never overwritten).
    try:
        repo.publish_version(pointer, version_record)
        logger.info(
            "Seeded system preset",
            extra={
                "preset_id": manifest.preset_id,
                "node_id": node_id,
                "preset_version": manifest.version,
            },
        )
        return "seeded"
    except PresetConflictError:
        existing = repo.get_version(node_id, manifest.preset_id, manifest.version)
        if existing is not None and existing.configuration == manifest.configuration:
            # The immutable body is unchanged, so the version legitimately stays put.
            # But the POINTER carries display metadata that is NOT part of the frozen
            # version record — name, description, icon, tags, node_version_range —
            # and comparing only `configuration` meant editing any of those without a
            # version bump reported "unchanged" and never reached the catalog. A
            # rename simply did not take, with no error to explain why.
            refreshed = _refresh_pointer_metadata(pointer, node_id, repo)
            logger.debug(
                "System preset unchanged — no-op",
                extra={
                    "preset_id": manifest.preset_id,
                    "preset_version": manifest.version,
                    "metadata_refreshed": refreshed,
                },
            )
            return "metadata_refreshed" if refreshed else "unchanged"
        raise PresetSeedError(
            f"Preset {preset_file}: version {manifest.version} already seeded with "
            f"different content — bump the preset version (immutable #VERSION# "
            f"records are never overwritten)"
        ) from None


_POINTER_METADATA_FIELDS = (
    "name",
    "description",
    "icon",
    "tags",
    "node_version_range",
    "partial",
    "translations",
)


def _refresh_pointer_metadata(
    pointer: NodePreset,
    node_id: str,
    repo: PresetRepository,
) -> bool:
    """Update the latest pointer's display metadata in place. True when it changed.

    Only reached when the immutable ``#VERSION#`` body is byte-identical, so this
    cannot smuggle a configuration change past the version-bump requirement — the
    fields it touches are exactly those the frozen version record does NOT carry.

    Returns False (and writes nothing) when the stored pointer already matches, so a
    re-run of an unchanged catalog stays a pure read.
    """
    stored = repo.get_preset(node_id, pointer.preset_id)
    if stored is None:
        # No pointer at all: the version record exists without one, which means an
        # earlier run wrote the version and then failed. Write the pointer.
        repo.put_system_pointer(pointer)
        return True

    changes = {
        field: getattr(pointer, field)
        for field in _POINTER_METADATA_FIELDS
        if getattr(stored, field) != getattr(pointer, field)
    }
    # Manifest deprecation is one-directional (see `PresetManifest.deprecated`): a
    # `true` retires the preset even on a refresh, a `false` says nothing. Resolved
    # here so it participates in the "did anything change" decision below.
    retire = pointer.deprecated and not stored.deprecated
    if retire:
        changes["deprecated"] = True

    # Self-heal a pointer written before `put_system_pointer` stamped the field. An
    # empty `updated_at` reaches the search index as `null`, which the library read
    # cannot validate back into a `NodePreset` — one such row used to fail the whole
    # page. The write is fixed, but rows already stored that way only get rewritten if
    # something else about them changes, so treat the empty value as a change itself.
    backfill_updated_at = not stored.updated_at
    if backfill_updated_at:
        changes["updated_at"] = "(backfilled)"
    if not changes:
        return False

    logger.info(
        "Refreshing system preset pointer metadata",
        extra={
            "preset_id": pointer.preset_id,
            "node_id": node_id,
            "fields": sorted(changes),
        },
    )
    # Preserve the pointer's existing latest_version: a metadata-only refresh must
    # never move it (this branch may be running for an older version than the one
    # currently advertised, when several node versions ship the same preset id).
    pointer.latest_version = stored.latest_version
    pointer.created_at = stored.created_at
    # Preserve GOVERNANCE state too. `pointer` is rebuilt from the manifest on every
    # run, so it always carries the defaults (`deprecated=False`, no sunset) — and
    # this path is a full `put_system_pointer`, so anything not copied across is
    # erased. A platform admin who deprecated a system preset or announced its
    # sunset would have had that silently undone by the next deploy that touched the
    # preset's description, with no event and nothing in the log to explain it.
    #
    # Only this path preserves them. A genuine new-version publish DOES reset the
    # flags, which is the right answer there: the announcement was about the version
    # that just got superseded.
    pointer.deprecated = stored.deprecated or retire
    pointer.sunset_at = stored.sunset_at
    pointer.sunset_note = stored.sunset_note
    repo.put_system_pointer(pointer)
    return True
