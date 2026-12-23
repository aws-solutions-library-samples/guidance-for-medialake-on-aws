"""Pydantic models for the Me (preferences) service.

Me owns what a person chooses about how they use the product: settings,
favorites, recent assets, search history and saved searches. Identity, account and
tenant membership are the Users domain's (``backend/src/users/api/me_models.py``).
"""

import json
import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from shared_utilities.models import BaseRequest, BaseResponse
from shared_utilities.space_manifest import (
    SPACE_ID_MAX_LENGTH,
    SPACE_ID_MIN_LENGTH,
    SPACE_ID_SHAPE_RE,
)

# =============================================================================
# Constants
# =============================================================================

VALID_ITEM_TYPES = {"asset", "collection", "workflow", "entity", "search"}
VALID_NAMESPACES = {"appearance", "localization", "onboarding"}
#: Namespaces that follow the person across tenants (stored once per user); the
#: rest are per user per tenant.
PERSONAL_NAMESPACES = ("appearance", "localization")
APPEARANCE_KEYS = {"mode", "theme", "tier", "reduceEffects", "showAgentDock"}
#: Built-in theme slugs and custom/admin theme UUIDs.
THEME_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
#: Upper bound on a stored search's facet selections, serialized.
MAX_FILTERS_BYTES = 8 * 1024
#: UI languages the frontend ships translations for (frontend/src/i18n/index.ts).
SUPPORTED_LANGUAGES = ("en", "fr")
LOCALIZATION_KEYS = {"language", "timezone"}

# Onboarding v2 keyed maps (tours / checklists / offered). Ids are defined in the
# frontend tour registry: kebab-case, short. The caps keep a client from growing
# the user's single settings item without bound.
ONBOARDING_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ONBOARDING_MAX_KEYS = 100
ONBOARDING_MAX_TIMESTAMP_LEN = 40
ONBOARDING_PATCH_KEYS = {
    "version",
    "tours",
    "checklists",
    "sampleData",
    "welcomeSeenAt",
    "offered",
    "promptsDisabled",
}
# Required fields a PATCH may omit, filled only to type-check the rest. (sampleData
# is always written whole, so it gets no placeholder.)
ONBOARDING_PATCH_PLACEHOLDERS: dict[str, dict[str, Any]] = {
    "OnboardingTourProgress": {"status": "in_progress"},
}
SampleId = Annotated[str, StringConstraints(min_length=1, max_length=128)]


# =============================================================================
# Settings Models
# =============================================================================


class AppearanceSettings(BaseModel):
    """Appearance namespace: exactly what the theme store saves (stores/theme-sync.ts)."""

    mode: Literal["dark", "light"] = "dark"
    # Must track the frontend's DEFAULT_THEME_ID (stores/themeStore.ts). The
    # client fetches this namespace on boot and applies whatever it returns, so
    # a stale default here silently overrides the product default for every
    # user who has never touched the theme picker.
    theme: str = "slate"
    #: Which catalogue ``theme`` comes from; None on records saved before it was.
    tier: Literal["builtin", "custom", "admin"] | None = None
    # Accessibility/performance: flatter surfaces, less blur, no glow.
    reduceEffects: bool = False
    # The "Ask the assistant" box docked at the bottom of most pages. Off hides it; the
    # assistant stays one click (or ⌘I / Ctrl+I) away in the top bar.
    showAgentDock: bool = True


class LocalizationSettings(BaseModel):
    """Localization settings namespace.

    Dates are formatted from ``language`` (the locale decides the order and month
    names), so there is no separate date-format setting. ``timezone`` is an IANA
    zone the UI shows times in; ``None`` means the device's own zone.
    """

    language: Literal["en", "fr"] = "en"
    timezone: str | None = None


class OnboardingTourProgress(BaseModel):
    """Per-user progress through one guided tour (onboarding v2, keyed by tour id)."""

    status: Literal["in_progress", "completed", "dismissed"]
    # Tour content version the status applies to; a newer tour re-offers itself.
    version: int = Field(default=1, ge=1, le=10_000)
    # Resume point when a run was interrupted mid-tour (a step id).
    stepId: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    updatedAt: str | None = Field(default=None, max_length=40)


class OnboardingChecklistState(BaseModel):
    """Per-user state of one getting-started checklist (keyed by checklist id)."""

    dismissed: bool = False
    collapsed: bool = False
    # Items the user ticked by hand — those with no live signal to read.
    manual: dict[str, bool] = Field(default_factory=dict)
    updatedAt: str | None = Field(default=None, max_length=40)


class OnboardingSampleData(BaseModel):
    """Ids of the sample records a user loaded, so removal deletes exactly those."""

    loadedAt: str = Field(max_length=40)
    assetIds: list[SampleId] = Field(default_factory=list, max_length=50)
    collectionIds: list[SampleId] = Field(default_factory=list, max_length=50)
    entityIds: list[SampleId] = Field(default_factory=list, max_length=50)


class OnboardingSettings(BaseModel):
    """Onboarding settings namespace — per-user walkthrough progress.

    The settings record is keyed ``TENANT#{tenant}#USER#{user}``, so all of this
    is per user *per tenant*: a user who joins a second tenant is onboarded there
    again, which is correct — the setup state differs per tenant.

    Progress lives in keyed maps (``tours`` / ``checklists`` / ``offered``), so
    writing one tour's state never clobbers another's.
    """

    version: int = 2
    tours: dict[str, OnboardingTourProgress] = Field(default_factory=dict)
    checklists: dict[str, OnboardingChecklistState] = Field(default_factory=dict)
    sampleData: OnboardingSampleData | None = None
    welcomeSeenAt: str | None = None
    # Section tours already offered on first visit (so the prompt shows once).
    offered: dict[str, bool] = Field(default_factory=dict)
    # The user's own "never show me onboarding prompts" switch (welcome dialog and
    # first-visit tour offers). Tours stay available on request.
    promptsDisabled: bool = False


class SettingsResponse(BaseResponse):
    """Response model for user settings.

    Contains all settings namespaces with defaults applied.
    """

    appearance: AppearanceSettings = Field(default_factory=AppearanceSettings)
    localization: LocalizationSettings = Field(default_factory=LocalizationSettings)
    onboarding: OnboardingSettings = Field(default_factory=OnboardingSettings)


class UpdateSettingsRequest(BaseRequest):
    """Request model for updating user settings.

    Supports partial updates - only provided namespaces/keys are updated.
    """

    appearance: dict[str, Any] | None = None
    localization: dict[str, Any] | None = None
    onboarding: dict[str, Any] | None = None

    @field_validator("onboarding")
    @classmethod
    def validate_onboarding(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        """Validate an onboarding patch strictly at the API edge.

        The namespace is a partial update that is deep-merged into the user's single
        settings item, so anything accepted here is persisted. Unbounded, a client
        could grow that item toward DynamoDB's 400 KB limit (an unknown key, a long
        string, or many map entries) and break every settings read for the user.
        So: only known keys; map keys in the tour registry's id shape, capped in
        count; and every PRESENT field type- and length-checked against its model
        (missing fields are fine: it is a patch).
        """
        if value is None:
            return value
        unknown = set(value) - ONBOARDING_PATCH_KEYS
        if unknown:
            raise ValueError(f"onboarding has unknown keys: {sorted(unknown)}")

        def check_map(name: str, entries: Any) -> dict:
            if not isinstance(entries, dict):
                raise ValueError(f"onboarding.{name} must be an object")
            if len(entries) > ONBOARDING_MAX_KEYS:
                raise ValueError(f"onboarding.{name} has too many entries")
            for key in entries:
                if not isinstance(key, str) or not ONBOARDING_KEY_PATTERN.match(key):
                    raise ValueError(f"onboarding.{name} has an invalid id: {key!r}")
            return entries

        def check_patch(name: str, model: type[BaseModel], patch: Any) -> None:
            if not isinstance(patch, dict):
                raise ValueError(f"onboarding.{name} must be an object")
            extra = set(patch) - set(model.model_fields)
            if extra:
                raise ValueError(f"onboarding.{name} has unknown fields: {sorted(extra)}")
            # Fill required fields the patch omits with a placeholder, so the model
            # checks the types and bounds of the values that ARE supplied.
            filled = {**ONBOARDING_PATCH_PLACEHOLDERS.get(model.__name__, {}), **patch}
            try:
                # Strict: no "yes" -> True or "2" -> 2 coercion into stored state.
                model.model_validate(filled, strict=True)
            except ValidationError as exc:
                msg = exc.errors()[0]["msg"]
                raise ValueError(f"onboarding.{name} is invalid: {msg}") from exc

        if "tours" in value:
            for key, entry in check_map("tours", value["tours"]).items():
                check_patch(f"tours.{key}", OnboardingTourProgress, entry)
        if "checklists" in value:
            for key, entry in check_map("checklists", value["checklists"]).items():
                check_patch(f"checklists.{key}", OnboardingChecklistState, entry)
                if entry.get("manual") is not None:
                    check_map(f"checklists.{key}.manual", entry["manual"])
        if "offered" in value:
            for key, flag in check_map("offered", value["offered"]).items():
                if not isinstance(flag, bool):
                    raise ValueError(f"onboarding.offered.{key} must be a boolean")
        if value.get("sampleData") is not None:
            check_patch("sampleData", OnboardingSampleData, value["sampleData"])
        welcome = value.get("welcomeSeenAt")
        if welcome is not None and (
            not isinstance(welcome, str) or len(welcome) > ONBOARDING_MAX_TIMESTAMP_LEN
        ):
            raise ValueError("onboarding.welcomeSeenAt is invalid")
        version = value.get("version")
        if "version" in value and (not isinstance(version, int) or isinstance(version, bool)):
            raise ValueError("onboarding.version must be an integer")
        if "promptsDisabled" in value and not isinstance(value["promptsDisabled"], bool):
            raise ValueError("onboarding.promptsDisabled must be a boolean")
        return value

    @field_validator("appearance")
    @classmethod
    def validate_appearance(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        """Only the fields the theme store and the assistant-box switch save, each type-checked.

        The namespace is deep-merged into the stored item, so an untyped dict let a
        client store anything (and grow the item toward DynamoDB's 400 KB limit).
        """
        if value is None:
            return value
        unknown = set(value) - APPEARANCE_KEYS
        if unknown:
            raise ValueError(f"appearance has unknown keys: {sorted(unknown)}")
        if "mode" in value and value["mode"] not in ("dark", "light"):
            raise ValueError("appearance.mode must be dark or light")
        if "theme" in value and (
            not isinstance(value["theme"], str) or not THEME_ID_PATTERN.match(value["theme"])
        ):
            raise ValueError("appearance.theme is not a theme id")
        if value.get("tier") is not None and value["tier"] not in ("builtin", "custom", "admin"):
            raise ValueError("appearance.tier must be builtin, custom or admin")
        for switch in ("reduceEffects", "showAgentDock"):
            if switch in value and not isinstance(value[switch], bool):
                raise ValueError(f"appearance.{switch} must be a boolean")
        return value

    @field_validator("localization")
    @classmethod
    def validate_localization(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        """Only known keys, and a language the frontend has translations for.

        The language is applied on every sign-in, so storing one the UI cannot load
        would put the user in a broken state on every device.
        """
        if value is None:
            return value
        unknown = set(value) - LOCALIZATION_KEYS
        if unknown:
            raise ValueError(f"localization has unknown keys: {sorted(unknown)}")
        if "language" in value and value["language"] not in SUPPORTED_LANGUAGES:
            raise ValueError(f"localization.language must be one of {list(SUPPORTED_LANGUAGES)}")
        if value.get("timezone") is not None:
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

            tz = value["timezone"]
            try:
                if not isinstance(tz, str) or not tz:
                    raise ZoneInfoNotFoundError(tz)
                ZoneInfo(tz)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError("localization.timezone must be an IANA time zone") from None
        return value

    @model_validator(mode="after")
    def check_at_least_one_namespace(self) -> "UpdateSettingsRequest":
        """Ensure at least one namespace is provided."""
        if all(
            v is None
            for v in [
                self.appearance,
                self.localization,
                self.onboarding,
            ]
        ):
            raise ValueError("At least one settings namespace must be provided")
        return self


# =============================================================================
# Favorites Models
# =============================================================================


class FavoriteMetadata(BaseModel):
    """Optional metadata for a favorite."""

    note: str | None = None
    tags: list[str] = Field(default_factory=list)


class FavoriteResponse(BaseResponse):
    """Response model for a user favorite."""

    favoriteId: str
    itemId: str
    itemType: str
    addedAt: datetime
    metadata: FavoriteMetadata | None = None


class CreateFavoriteRequest(BaseRequest):
    """Request model for creating a favorite."""

    itemId: str = Field(..., min_length=1, max_length=100, description="ID of the item to favorite")
    itemType: str = Field(
        ..., description="Type of item (asset, collection, workflow, entity, search)"
    )
    metadata: FavoriteMetadata | None = None

    @field_validator("itemType")
    @classmethod
    def validate_item_type(cls, v: str) -> str:
        """Validate itemType is one of the allowed values."""
        v = v.lower().strip()
        if v not in VALID_ITEM_TYPES:
            raise ValueError(f"itemType must be one of: {', '.join(sorted(VALID_ITEM_TYPES))}")
        return v


# =============================================================================
# Recent Assets Models
# =============================================================================

VALID_RECENT_ASSET_ACTIONS = {"viewed", "edited"}


class RecentAssetResponse(BaseResponse):
    """Response model for a recently touched asset.

    ``name`` and ``assetType`` are a denormalized snapshot captured at record
    time so the widget renders without per-item lookups; thumbnails are
    enriched client-side (stored URLs would expire).
    """

    assetId: str
    name: str = ""
    assetType: str = ""
    action: str = "viewed"
    viewedAt: datetime


class RecordRecentAssetRequest(BaseRequest):
    """Request model for recording an asset touch (view/edit)."""

    assetId: str = Field(..., min_length=1, max_length=100, description="ID of the touched asset")
    action: str = Field(default="viewed", description="How the asset was touched (viewed, edited)")
    name: str = Field(default="", max_length=255, description="Asset display name snapshot")
    assetType: str = Field(default="", max_length=50, description="Asset media type snapshot")

    @field_validator("action")
    @classmethod
    def validate_action(cls, v: str) -> str:
        """Validate action is one of the allowed values."""
        v = v.lower().strip()
        if v not in VALID_RECENT_ASSET_ACTIONS:
            raise ValueError(
                f"action must be one of: {', '.join(sorted(VALID_RECENT_ASSET_ACTIONS))}"
            )
        return v


# =============================================================================
# Error Models (imported from shared)
# =============================================================================

from shared_utilities.models import ErrorDetail, ErrorResponse  # noqa: F401, E402

# =============================================================================
# Settings Defaults
# =============================================================================

SETTINGS_DEFAULTS: dict[str, dict[str, Any]] = {
    "appearance": {
        "mode": "dark",
        "theme": "slate",
        "tier": None,
        "reduceEffects": False,
        "showAgentDock": True,
    },
    "localization": {
        "language": "en",
        "timezone": None,
    },
    "onboarding": {
        "version": 2,
        # v2: keyed maps deep-merge per key, so writing one tour's progress never
        # clobbers another's.
        "tours": {},
        "checklists": {},
        "sampleData": None,
        "welcomeSeenAt": None,
        "offered": {},
        "promptsDisabled": False,
    },
}


def get_settings_with_defaults(
    stored_settings: dict[str, Any] | None,
    namespaces: list[str] | None = None,
) -> dict[str, Any]:
    """Merge stored settings with defaults.

    Args:
        stored_settings: Settings from DynamoDB (may be None or partial)
        namespaces: Optional list of namespaces to include (None = all)

    Returns:
        Complete settings with defaults applied for missing values
    """
    stored = stored_settings or {}
    result = {}

    for ns, defaults in SETTINGS_DEFAULTS.items():
        if namespaces and ns not in namespaces:
            continue
        # Deep merge defaults with stored values
        result[ns] = _deep_merge(defaults, stored.get(ns, {}))

    return result


def _deep_merge(defaults: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    """Deep merge updates into defaults."""
    result = dict(defaults)
    for key, value in updates.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


# =============================================================================
# Search State Models (C.8)
# =============================================================================

#: A history entry is capped so one pathological query cannot dominate the
#: partition, and so the list stays renderable. The query text is stored as the
#: user typed it — normalizing it here would make the history lie about what was
#: actually run.
_MAX_QUERY_TEXT = 500


def _bounded_filters(value: dict[str, Any] | None) -> dict[str, Any] | None:
    """Facet selections are replayed as given, but bounded: one stored search must not
    approach DynamoDB's 400 KB item limit or carry an arbitrary document."""
    if value is not None and len(json.dumps(value, default=str)) > MAX_FILTERS_BYTES:
        raise ValueError(f"filters must be at most {MAX_FILTERS_BYTES} bytes as JSON")
    return value


class SearchHistoryEntryResponse(BaseResponse):
    """One executed search (``SK=SEARCHHIST#{reverse_ts}``).

    ``resultCount`` is what the user actually saw, so re-running an entry that now
    returns a different count is visible rather than silently confusing.
    """

    historyId: str
    query: str
    profileId: str | None = None
    resultCount: int | None = None
    #: Facet selections active when the search ran, so an entry replays exactly.
    filters: dict[str, Any] = Field(default_factory=dict)
    executedAt: datetime


class RecordSearchHistoryRequest(BaseRequest):
    """Record an executed search."""

    query: str = Field(..., max_length=_MAX_QUERY_TEXT)
    profileId: str | None = Field(default=None, max_length=100)
    resultCount: int | None = Field(default=None, ge=0)
    filters: dict[str, Any] | None = None

    @field_validator("filters")
    @classmethod
    def validate_filters(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        return _bounded_filters(v)

    @field_validator("query")
    @classmethod
    def validate_query(cls, v: str) -> str:
        """An all-whitespace query is not a search worth remembering."""
        if not v.strip():
            raise ValueError("query must not be empty")
        return v


class SavedSearchResponse(BaseResponse):
    """A named, re-runnable search (``SK=SAVEDSEARCH#{id}``)."""

    savedSearchId: str
    name: str
    query: str
    profileId: str | None = None
    filters: dict[str, Any] = Field(default_factory=dict)
    createdAt: datetime
    updatedAt: datetime | None = None


class CreateSavedSearchRequest(BaseRequest):
    """Create a saved search. Personal only in V1 — no sharing axis."""

    name: str = Field(..., min_length=1, max_length=120)
    query: str = Field(..., max_length=_MAX_QUERY_TEXT)
    profileId: str | None = Field(default=None, max_length=100)
    filters: dict[str, Any] | None = None

    @field_validator("filters")
    @classmethod
    def validate_filters(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        return _bounded_filters(v)

    @field_validator("query")
    @classmethod
    def validate_query(cls, v: str) -> str:
        """An empty query is a browse, not a search (the save button agrees)."""
        if not v.strip():
            raise ValueError("query must not be empty")
        return v


# =============================================================================
# Space preferences (``SK=SPACEPREF#{spaceId}#{key}``)
# =============================================================================

#: One item holds at most 16 KB of JSON (compact UTF-8), and a person at most 200 items
#: per Space (requirement 35).
SPACE_PREF_MAX_BYTES = 16 * 1024
SPACE_PREF_MAX_ITEMS = 200
#: A preference key. No ``#`` (the sort key's separator), so ``SPACEPREF#a#`` can never
#: match the items of Space ``a-b``; no slash (it is a path segment).
SPACE_PREF_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
#: A list prefix: the same characters, and empty means every key.
SPACE_PREF_PREFIX_RE = re.compile(r"^[A-Za-z0-9_.:-]{0,128}$")


def check_space_id(space_id: str) -> str:
    """A Space id by shape. The reserved id ``shell`` is allowed here: the shell stores
    its own items under it. Only a customer Space is barred from it (the manifest)."""
    if not (
        SPACE_ID_MIN_LENGTH <= len(space_id) <= SPACE_ID_MAX_LENGTH
        and SPACE_ID_SHAPE_RE.fullmatch(space_id)
    ):
        raise ValueError("Invalid Space id")
    return space_id


def check_space_pref_key(key: str) -> str:
    if not SPACE_PREF_KEY_RE.fullmatch(key):
        raise ValueError("Invalid preference key")
    return key


def check_space_pref_prefix(prefix: str) -> str:
    if not SPACE_PREF_PREFIX_RE.fullmatch(prefix):
        raise ValueError("Invalid preference prefix")
    return prefix


class PutSpacePreferenceRequest(BaseRequest):
    """The body of ``PUT /me/spaces/{spaceId}/prefs/{key}``: any JSON value."""

    value: Any
