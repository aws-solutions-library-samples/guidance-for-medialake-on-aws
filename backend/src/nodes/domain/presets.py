"""Node Preset domain models.

A preset is a named, validated configuration for a node type, applied at
design time with zero runtime footprint. Three origins:

- ``system`` — seeded from ``extensions/`` at deploy, immutable + versioned,
  visible to all tenants. Seeding is the only writer.
- ``platform`` — platform-admin-published, immutable + SemVer-versioned,
  visible to all tenants.
- ``tenant`` — user-authored, mutable single record with a ``revision``
  optimistic-lock counter, visible only to the owning tenant.

Presets validate against the node version's ``configSchema``; partial
presets (``partial: true``) validate property-by-property without
required-field completeness. Presets bind to node versions via
``node_version_range`` (exact pin or SemVer range) plus
``target_node_version`` (the exact version authored/validated against).

DynamoDB single-table layout (nodes table — no GSI, no OpenSearch):
- Latest pointer: PK=SYSTEM#NODES | TENANT#{tenantId}#NODES,
  SK=PRESET#{nodeId}#{presetId}
- Immutable version (system/platform only): PK=SYSTEM#NODES,
  SK=PRESET#{nodeId}#{presetId}#VERSION#{semver}

"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field, field_validator, model_validator

from shared_utilities.models import BaseRequest, InternalModel

# Reserved id for the synthesized read-only "Default" preset —
# assembled at read time from the node version's ``default_values``,
# never persisted, never editable.
DEFAULT_PRESET_ID = "__default__"

_RANGE_MAX_LEN = 50


class PresetOrigin(StrEnum):
    """The three preset origins."""

    SYSTEM = "system"
    PLATFORM = "platform"
    TENANT = "tenant"


class NodePreset(InternalModel):
    """Latest-pointer record for a node preset."""

    preset_id: str
    node_id: str
    node_version_range: str = "*"  # exact pin (2.0.0) or range (^2.0.0)
    target_node_version: str = ""  # exact node version authored/validated against
    name: str
    description: str = ""
    #: ``{locale: {"name"|"description": text}}`` for a system preset, from the node
    #: version's ``locales/*.json`` ``presets.<preset_id>.*`` keys.
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)
    icon: str = ""
    origin: PresetOrigin = PresetOrigin.TENANT
    owner_tenant_id: str | None = None  # set for origin=tenant only
    tags: list[str] = Field(default_factory=list)
    partial: bool = False
    configuration: dict[str, Any] = Field(default_factory=dict)
    revision: int = 0  # tenant mutable optimistic-lock counter
    latest_version: str | None = None  # system/platform only (immutable, versioned)
    copied_from: dict[str, Any] | None = None  # {origin, preset_id, version}
    deprecated: bool = False
    # --- dated sunset ---
    #
    # ``deprecated`` alone answers "should this still be offered?" and nothing else.
    # It cannot express the thing a catalog owner actually needs to communicate:
    # *when* a preset stops being supported, so the pipelines built on it can be
    # migrated before rather than after.
    #
    # Deliberately DECOUPLED from ``deprecated`` rather than derived from it. A
    # sunset date is an announcement — "this goes away on the 30th" — and is useful
    # precisely while the preset is still selectable, which is the window in which
    # someone can act on it. Auto-deprecating on the date would be a scheduled
    # behaviour change with no actor and no audit trail, and nothing here runs on a
    # schedule; the flag stays a deliberate act.
    #
    # ISO-8601 date or datetime, stored as the string the author supplied. Filtering
    # and badge rendering compare lexicographically, which is valid for ISO-8601 and
    # avoids a parse on every row.
    sunset_at: str | None = None
    # Why it is going away and what to use instead. Free text on purpose: the useful
    # version of this is "superseded by web-proxy-1080p" or "the underlying node
    # dropped QVBR", and a code list would force both into "OTHER".
    sunset_note: str = ""
    # --- soft delete ---
    #
    # A deleted preset is TOMBSTONED, not removed. Delete used to be a hard
    # ``delete_item``, which destroyed the provenance target of every pipeline
    # instance that recorded ``source_preset_id`` — those instances then reported
    # "source no longer available" permanently, with nothing left to name what had
    # been applied. Keeping the record means a provenance read can still resolve the
    # preset and say "Transcode HD (deleted)", a "used by" check has something to
    # count, and a restore is possible.
    #
    # Tombstones are excluded from every LIST path (see the repository) and from
    # apply; only an explicit read by id can surface one, and it carries this flag
    # so the caller renders the deleted state rather than a live preset.
    deleted: bool = False
    deleted_at: str | None = None
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""

    @property
    def is_mutable(self) -> bool:
        """Only tenant presets are mutable."""
        return self.origin == PresetOrigin.TENANT

    @property
    def is_cross_tenant(self) -> bool:
        """System/platform presets are visible to all tenants."""
        return self.origin in (PresetOrigin.SYSTEM, PresetOrigin.PLATFORM)


class NodePresetVersion(InternalModel):
    """Immutable published version of a system/platform preset."""

    preset_id: str
    node_id: str
    node_version_range: str = "*"
    target_node_version: str = ""
    version: str = ""
    origin: PresetOrigin = PresetOrigin.SYSTEM
    partial: bool = False
    configuration: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""
    created_by: str = ""


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------
#
# All of these derive from the shared ``BaseRequest``, which is the repo's
# API-boundary base: ``alias_generator=to_camel`` so the wire contract is camelCase,
# and ``extra="forbid"`` so a misspelled field is a 400 rather than a silent drop.
#
# They were plain ``BaseModel``s, which meant a multi-word field was only settable as
# ``target_node_version`` while every RESPONSE from these same routes is camelCased by
# ``json_response`` — and pydantic's default ``extra="ignore"`` made the mismatch
# invisible. The browser client sends ``targetNodeVersion``, ``nodeVersionRange`` and
# ``expectedRevision``; all three were accepted and discarded. The observable damage
# was a required-field error on create for a field the caller HAD sent, a range edit
# that never took, and — worst — an optimistic-lock guard that never reached the
# conditional write, so two people editing one preset overwrote each other with no 409.
#
# ``extra="forbid"`` is the half that stops it recurring: the next wrong spelling
# fails loudly at the boundary instead of being dropped on the floor.


class CreatePresetRequest(BaseRequest):
    """POST /nodes/{nodeId}/presets request body.

    ``scope`` selects the authoring plane: ``tenant`` (default, any
    caller) or ``platform`` (platform admin only). ``system`` presets
    reject all API writes — seeding is their only writer.
    """

    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    icon: str = Field(default="", max_length=100)
    # ``None``, not ``"*"``. The route falls back to ``^{target_node_version}`` when
    # this is unset, and a ``"*"`` default made that fallback dead
    # code — every API-created preset silently claimed validity for EVERY node
    # version, including a future MAJOR whose configSchema it was never validated
    # against. The builder would then offer it for an incompatible version and the
    # applied config would fail at deploy.
    #
    # ``"*"`` stays expressible: a caller who genuinely means "all versions" sends it.
    # ``SaveAsPresetRequest`` already defaulted to ``None``; these two disagreed.
    node_version_range: str | None = Field(default=None, max_length=_RANGE_MAX_LEN)
    target_node_version: str = Field(..., min_length=5, max_length=20)
    configuration: dict[str, Any] = Field(default_factory=dict)
    partial: bool = False
    tags: list[str] = Field(default_factory=list, max_length=20)
    scope: PresetOrigin = PresetOrigin.TENANT

    @field_validator("scope")
    @classmethod
    def _no_system_scope(cls, v: PresetOrigin) -> PresetOrigin:
        if v == PresetOrigin.SYSTEM:
            raise ValueError("system presets are seeded from extensions/ and reject API writes")
        return v


class UpdatePresetRequest(BaseRequest):
    """PATCH /nodes/{nodeId}/presets/{presetId} request body.

    Tenant presets: metadata AND configuration (bumps ``revision``,
    optimistic-locked via ``expected_revision``). System/platform
    presets: metadata only (``deprecated`` toggle etc.); configuration
    changes require publishing a new immutable version.
    """

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    icon: str | None = Field(default=None, max_length=100)
    node_version_range: str | None = Field(default=None, max_length=_RANGE_MAX_LEN)
    tags: list[str] | None = Field(default=None, max_length=20)
    configuration: dict[str, Any] | None = None
    partial: bool | None = None
    deprecated: bool | None = None
    # Dated sunset. Settable independently of `deprecated`, and clearable:
    # an empty string means "cancel the announcement", which a `None` could not
    # express because `None` already means "leave unchanged" on a PATCH.
    sunset_at: str | None = Field(
        default=None,
        max_length=40,
        description="ISO-8601 date or datetime when this preset stops being "
        "supported, or '' to clear a previously announced sunset.",
    )
    sunset_note: str | None = Field(default=None, max_length=500)
    expected_revision: int | None = Field(
        default=None,
        ge=0,
        description="Optimistic-lock guard for tenant presets: the update "
        "fails with 409 when the stored revision differs.",
    )

    @field_validator("sunset_at")
    @classmethod
    def _sunset_at_is_iso8601(cls, v: str | None) -> str | None:
        """Reject anything that is not an ISO-8601 date or datetime.

        The stored value is compared LEXICOGRAPHICALLY everywhere it is used — the
        badge that decides "is this in the past?", any future ordering — and that is
        only valid for ISO-8601. Without this, ``"next Tuesday"`` is a 200 and the
        comparison silently means nothing, which is worse than a rejected write
        because it reads as a working announcement.

        ``""`` passes through: it is the documented "cancel the announcement" value,
        not a date.
        """
        if v is None or v == "":
            return v
        # `fromisoformat` accepts both a bare date and a full datetime (with an
        # offset or a trailing `Z` on 3.11+), which is exactly the documented range.
        try:
            datetime.fromisoformat(v)
        except ValueError as exc:
            raise ValueError(
                "sunset_at must be an ISO-8601 date (2026-05-01) or datetime (2026-05-01T00:00:00Z)"
            ) from exc
        return v

    @model_validator(mode="after")
    def _sunset_note_needs_a_date(self) -> UpdatePresetRequest:
        """A sunset note with no sunset date is an announcement with no deadline.

        Rejected at the request layer rather than per origin, because it is malformed
        on every plane: the note exists to explain a date, and the write that stores
        it is keyed off the date. Without this the note is accepted and then dropped,
        which is the failure mode this whole model is trying to avoid.

        Clearing both together (``sunset_at=""`` with ``sunset_note=""``) is fine —
        that is cancellation, not an announcement.
        """
        if self.sunset_note and not self.sunset_at:
            raise ValueError("sunset_note requires sunset_at")
        return self


class PublishPresetVersionRequest(BaseRequest):
    """POST /nodes/{nodeId}/presets/{presetId}/versions request body.

    Platform-admin-only: publishes a new immutable version of a
    platform preset and moves the latest pointer.
    """

    version: str = Field(..., min_length=5, max_length=20)
    configuration: dict[str, Any] = Field(default_factory=dict)
    node_version_range: str | None = Field(default=None, max_length=_RANGE_MAX_LEN)
    target_node_version: str | None = Field(default=None, max_length=20)
    partial: bool | None = None


class CopyPresetRequest(BaseRequest):
    """POST /nodes/{nodeId}/presets/{presetId}/copy request body.

    Copies a system/platform preset into a new mutable tenant preset
    (records ``copied_from`` provenance).
    """

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)


class SaveAsPresetRequest(BaseRequest):
    """POST /nodes/{nodeId}/presets/from-instance request body.

    Saves a configured node instance as a new tenant preset. When
    ``node_version_range`` is omitted it defaults to
    ``^{target_node_version}`` (the instance's pinned version) per the
    design doc. ``overwrite_preset_id`` routes an explicit save-over to
    the mutable-update path (revision bump) instead of a create.
    """

    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    icon: str = Field(default="", max_length=100)
    configuration: dict[str, Any] = Field(default_factory=dict)
    target_node_version: str = Field(..., min_length=5, max_length=20)
    node_version_range: str | None = Field(default=None, max_length=_RANGE_MAX_LEN)
    partial: bool = False
    tags: list[str] = Field(default_factory=list, max_length=20)
    overwrite_preset_id: str | None = None
    expected_revision: int | None = Field(
        default=None,
        ge=0,
        description="Optimistic-lock guard for the save-over path: the update fails "
        "with 409 when the stored revision differs. Omitting it is last-write-wins, "
        "so the canvas SHOULD send the revision it loaded.",
    )


# ---------------------------------------------------------------------------
# Synthesized "Default" preset
# ---------------------------------------------------------------------------


def synthesize_default_preset(
    node_id: str,
    node_version: str,
    default_values: dict[str, Any],
) -> NodePreset:
    """Assemble the read-only virtual "Default" preset from a node
    version's ``default_values``.

    Displayed as origin=system, never persisted, never editable or
    deletable — the Default preset's source of truth for both the builder
    picker and the management page.
    """
    return NodePreset(
        preset_id=DEFAULT_PRESET_ID,
        node_id=node_id,
        node_version_range=node_version,
        target_node_version=node_version,
        name="Default",
        description="The node version's built-in default values.",
        icon="settings",
        origin=PresetOrigin.SYSTEM,
        tags=["default"],
        partial=False,
        configuration=dict(default_values),
        latest_version=node_version,
        deprecated=False,
    )
