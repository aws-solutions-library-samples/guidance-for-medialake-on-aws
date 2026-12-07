"""Storage tiering decisions — pure.

Everything the routes need to decide *whether* and *what* to ask the connector Worker
for, without touching AWS: the placement guards, the per-item outcome and warning
vocabulary shared by the dry-run and the real request, the retrieval validation
(speed, days, Intelligent-Tiering semantics) and the storage read model one
representation at a time. Routes read the tree, call in here, and only then claim the
request row and send the command.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from domain.lifecycle import LifecycleState, state_of
from domain.placement_requests import RequestView, current_locations, request_view
from domain.restore_requests import request_view as restore_request_view
from domain.storage_roots import MANAGED_ROOT_IDS, StorageRoot
from domain.storage_tier import (
    STORAGE_TIER_OF_CLASS,
    RetrievalTier,
    StorageTier,
    Tier,
    TierInfo,
    classify_location,
    parse_retrieval_tier,
    storage_tier_for,
)

from shared_utilities.exceptions import MediaLakeError

#: The classes a request may name (the seven ``STORAGE_CLASS_COLDNESS`` ranks).
SELECTABLE_CLASSES: tuple[str, ...] = tuple(STORAGE_TIER_OF_CLASS)

#: Platform defaults for a connector's tier → class mapping.
DEFAULT_TIER_CLASSES: dict[str, str] = {
    StorageTier.ONLINE.value: "STANDARD",
    StorageTier.NEARLINE.value: "GLACIER_IR",
    StorageTier.OFFLINE.value: "DEEP_ARCHIVE",
}

#: Minimum storage durations S3 bills for, in days (a warning, never a refusal).
MINIMUM_STORAGE_DAYS: dict[str, int] = {
    "STANDARD_IA": 30,
    "ONEZONE_IA": 30,
    "GLACIER_IR": 90,
    "GLACIER": 90,
    "DEEP_ARCHIVE": 180,
}
#: Classes that bill small objects as 128 KB (a warning, never a refusal).
SMALL_OBJECT_CLASSES = frozenset({"STANDARD_IA", "ONEZONE_IA", "INTELLIGENT_TIERING"})
SMALL_OBJECT_BYTES = 128 * 1024

#: Retrieval days: S3 accepts 1..365; the product caps at 30 so a "temporary" copy is one.
DEFAULT_RETRIEVAL_DAYS = 7
MAX_RETRIEVAL_DAYS = 30


class Outcome(StrEnum):
    QUEUED = "queued"
    ALREADY_IN_CLASS = "already_in_class"
    ALREADY_READABLE = "already_readable"
    REFUSED = "refused"


class Direction(StrEnum):
    COLDER = "colder"
    WARMER = "warmer"


def tiering_error(code: str, message: str, status: int, **details) -> MediaLakeError:
    return MediaLakeError(message, error_code=code, status_code=status, details=details or None)


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


def guard_asset(core: dict | None, asset_id: str) -> None:
    """404 when the asset is unknown; 409 ``INVALID_STATE`` while it is purging.

    Trashed and held assets pass: holds and trash govern deletion, not placement.
    """
    if core is None:
        raise tiering_error("ASSET_NOT_FOUND", f"asset {asset_id} not found", 404)
    if state_of(core) is LifecycleState.PURGING:
        raise tiering_error(
            "INVALID_STATE",
            "this asset is being purged; its bytes cannot be moved or retrieved",
            409,
            assetId=asset_id,
            state=LifecycleState.PURGING.value,
        )


def guard_root(root: StorageRoot | None, root_id: str, *, writes_bytes: bool) -> None:
    """422 for a managed root, an unknown root, or a ``read_only`` connector asked to write.

    A retrieval writes no bytes (``RestoreObject`` creates a temporary copy S3 owns), so
    it is allowed on a ``read_only`` connector; tagging and copying are not.
    """
    if root_id in MANAGED_ROOT_IDS:
        raise tiering_error(
            "MANAGED_ROOT_NOT_TIERABLE",
            "a platform-managed bucket's lifecycle is defined by the deployment, not per asset",
            422,
            rootId=root_id,
        )
    if root is None:
        raise tiering_error("ROOT_NOT_FOUND", f"no storage root {root_id!r}", 422, rootId=root_id)
    if writes_bytes and root.upload_permission != "read_write":
        raise tiering_error(
            "CONNECTOR_READ_ONLY",
            "this connector cannot write to its bucket (uploadPermission is read_only)",
            422,
            connectorId=root_id,
        )


def guard_no_conflict(
    *,
    placement: dict | None,
    restore: dict | None,
    rep_id: str,
    locations: list[dict],
    versions: list[dict],
    current: dict | None,
    now_iso: str,
) -> RequestView | None:
    """409 ``TIER_CHANGE_CONFLICT`` while a version restore is in flight on the rep.

    An in-flight placement/retrieval is NOT raised here: ``placement_requests.claim``
    decides between "same wish, answer from it" and "different wish, conflict", because
    only it can do so atomically. The in-flight view is returned so callers can report it.
    """
    restore_view = restore_request_view(restore, versions, now_iso=now_iso, current=current)
    if restore_view is not None and restore_view.in_flight:
        raise tiering_error(
            "TIER_CHANGE_CONFLICT",
            "a version of this file is being restored; wait for it to finish",
            409,
            representationId=rep_id,
            versionId=restore_view.version_id,
            requestedAt=restore_view.requested_at,
        )
    return request_view(placement, current_locations(rep_id, locations), now_iso=now_iso)


def download_restore_in_flight(locations: list[dict], *, now_iso: str) -> bool:
    """Whether some Location of the representation is mid-restore (any requester)."""
    return any(classify_location(loc, now_iso=now_iso).tier is Tier.RESTORING for loc in locations)


# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RetrievalPlan:
    """A validated retrieval of one representation."""

    info: TierInfo
    retrieval_tier: RetrievalTier
    #: ``None`` for an Intelligent-Tiering archive tier (S3 takes no ``Days`` there).
    days: int | None
    wait_minutes: tuple[int, int] | None
    #: Set when the bytes are already readable: nothing to send.
    already_readable: bool = False


def plan_retrieval(
    locations: list[dict],
    *,
    retrieval_tier: str | None,
    days: int | None,
    now_iso: str,
) -> RetrievalPlan:
    """Validate a retrieval against what the Locations say (400 on a bad choice).

    * Already readable (online, nearline, or restored and unexpired): nothing to send.
    * A restore already in progress: answered as the same wish (the claim decides).
    * ``retrieval_tier`` must be one S3 offers for the class (no ``Expedited`` on
      DEEP_ARCHIVE); ``days`` is 1..30 and defaults to 7, and is rejected for an
      Intelligent-Tiering archive tier, where S3 returns the object to Frequent Access
      for good and a duration would be a lie.
    """
    if not locations:
        raise tiering_error(
            "REPRESENTATION_UNAVAILABLE", "this representation has no current bytes", 404
        )
    infos = [classify_location(loc, now_iso=now_iso) for loc in locations]
    offline = next((i for i in infos if i.tier in (Tier.ARCHIVED, Tier.RESTORING)), None)
    if offline is None:
        try:
            speed = parse_retrieval_tier(retrieval_tier, default=RetrievalTier.STANDARD)
        except ValueError as exc:
            raise tiering_error("INVALID_RETRIEVAL_TIER", str(exc), 400) from exc
        return RetrievalPlan(infos[0], speed, None, None, already_readable=True)
    try:
        speed = parse_retrieval_tier(retrieval_tier, default=RetrievalTier.STANDARD)
    except ValueError as exc:
        raise tiering_error("INVALID_RETRIEVAL_TIER", str(exc), 400) from exc
    options = offline.retrieval_options()
    if speed not in options:
        raise tiering_error(
            "INVALID_RETRIEVAL_TIER",
            f"{speed.value} retrieval is not offered for {offline.storage_class}",
            400,
            offered=[o.value for o in options],
        )
    if offline.restore_takes_days:
        chosen = DEFAULT_RETRIEVAL_DAYS if days is None else int(days)
        if chosen < 1 or chosen > MAX_RETRIEVAL_DAYS:
            raise tiering_error(
                "INVALID_RETRIEVAL_DAYS",
                f"days must be between 1 and {MAX_RETRIEVAL_DAYS}",
                400,
                maxDays=MAX_RETRIEVAL_DAYS,
            )
    else:
        if days is not None:
            raise tiering_error(
                "INVALID_RETRIEVAL_DAYS",
                "an Intelligent-Tiering archive retrieval takes no duration: S3 returns the "
                "object to Frequent Access permanently",
                400,
            )
        chosen = None
    return RetrievalPlan(offline, speed, chosen, offline.wait_minutes(speed))


def retrieval_options_for(info: TierInfo) -> list[dict]:
    """The speeds S3 offers for ``info``'s class, each with its documented wait."""
    out = []
    for speed in info.retrieval_options():
        low, high = info.wait_minutes(speed) or (0, 0)
        out.append(
            {
                "retrieval_tier": speed.value,
                "wait_minutes": {"low": low, "high": high},
                "takes_days": info.restore_takes_days,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Placement: the per-item decision shared by dry-run, single and bulk
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TierMapping:
    """A connector's tier → class choice."""

    enabled: bool = False
    classes: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TIER_CLASSES))

    def class_for(self, tier: str) -> str:
        return str(self.classes.get(tier) or DEFAULT_TIER_CLASSES[tier]).upper()

    @classmethod
    def from_root(cls, root: StorageRoot | None) -> TierMapping:
        block = dict(root.tiering or {}) if root is not None else {}
        classes = dict(DEFAULT_TIER_CLASSES)
        for tier, value in (block.get("classes") or {}).items():
            if tier in classes and value:
                classes[tier] = str(value).upper()
        return cls(enabled=bool(block.get("enabled")), classes=classes)


def resolve_target_class(
    *, tier: str | None, storage_class: str | None, mapping: TierMapping
) -> str:
    """The exact class a request names: ``storageClass`` directly, else the tier mapping.

    400 when both or neither are given, or the class is not one of the seven.
    """
    if bool(tier) == bool(storage_class):
        raise tiering_error("INVALID_TIER_REQUEST", "name exactly one of tier or storageClass", 400)
    if storage_class:
        cls = str(storage_class).upper()
        if cls not in SELECTABLE_CLASSES:
            raise tiering_error(
                "INVALID_STORAGE_CLASS",
                f"{storage_class!r} is not a selectable storage class",
                400,
                selectable=list(SELECTABLE_CLASSES),
            )
        return cls
    if str(tier) not in DEFAULT_TIER_CLASSES:
        raise tiering_error(
            "INVALID_STORAGE_TIER",
            f"{tier!r} is not a storage tier",
            400,
            tiers=list(DEFAULT_TIER_CLASSES),
        )
    return mapping.class_for(str(tier))


def direction_of(current_class: str, target_class: str) -> Direction:
    """Colder when the target ranks colder than the current class, else warmer."""
    from domain.models import STORAGE_CLASS_COLDNESS  # noqa: PLC0415 — pure table

    cur = STORAGE_CLASS_COLDNESS.get(current_class.upper(), 99)
    tgt = STORAGE_CLASS_COLDNESS.get(target_class.upper(), 99)
    return Direction.COLDER if tgt < cur else Direction.WARMER


def warnings_for(
    *, target_class: str, locations: list[dict], components: list[dict] | None = None
) -> list[dict]:
    """Cost warnings a user should read before confirming (never a refusal).

    Sizes live on the Component rows (``size_bytes``), not on the Locations; a
    Location only names where one Component's bytes sit. Found live: the small-object
    warning read ``size_bytes`` off the Locations and so never fired. ``components``
    carries the representation's Component rows; a Location that happens to carry a
    size is still honoured.
    """
    out: list[dict] = []
    minimum = MINIMUM_STORAGE_DAYS.get(target_class)
    if minimum:
        out.append(
            {
                "code": "MINIMUM_STORAGE_DURATION",
                "message": f"{target_class} bills at least {minimum} days of storage, even if "
                "the object is moved or deleted sooner",
                "days": minimum,
            }
        )
    if target_class in SMALL_OBJECT_CLASSES:
        sized = list(components or []) + [loc for loc in locations if loc.get("size_bytes")]
        small = [
            row
            for row in sized
            if row.get("size_bytes") is not None and int(row["size_bytes"]) < SMALL_OBJECT_BYTES
        ]
        if small:
            out.append(
                {
                    "code": "SMALL_OBJECT",
                    "message": f"{len(small)} object(s) under 128 KB are billed as 128 KB in "
                    f"{target_class}; moving them saves nothing",
                    "count": len(small),
                }
            )
    return out


@dataclass(frozen=True)
class ItemDecision:
    """What happens to one representation in a placement request."""

    asset_id: str
    representation_id: str
    outcome: Outcome
    current_class: str
    target_class: str
    direction: Direction | None = None
    reason: str | None = None
    message: str | None = None
    warnings: list[dict] = field(default_factory=list)
    #: The connector root and object the command addresses (``queued`` only).
    root_id: str | None = None
    key: str | None = None
    object_version_id: str | None = None
    in_flight: RequestView | None = None

    def as_dict(self) -> dict:
        out = {
            "asset_id": self.asset_id,
            "representation_id": self.representation_id,
            "outcome": self.outcome.value,
            "current_storage_class": self.current_class,
            "current_tier": storage_tier_for(self.current_class).value,
            "target_storage_class": self.target_class,
            "target_tier": storage_tier_for(self.target_class).value,
            "direction": self.direction.value if self.direction else None,
            "reason": self.reason,
            "message": self.message,
            "warnings": self.warnings,
            "connector_id": self.root_id,
            "request": self.in_flight.as_dict() if self.in_flight else None,
        }
        return {k: v for k, v in out.items() if v is not None}


def refused(
    asset_id: str, rep_id: str, *, current: str, target: str, exc: MediaLakeError
) -> ItemDecision:
    return ItemDecision(
        asset_id,
        rep_id,
        Outcome.REFUSED,
        current,
        target,
        reason=exc.error_code,
        message=exc.message,
    )


def decide_item(
    *,
    asset_id: str,
    rep_id: str,
    target_class: str,
    locations: list[dict],
    root: StorageRoot | None,
    mapping: TierMapping,
    placement: dict | None,
    restore: dict | None,
    versions: list[dict],
    current: dict | None,
    now_iso: str,
    components: list[dict] | None = None,
) -> ItemDecision:
    """Decide one representation's fate for a placement to ``target_class``.

    The order is the order a user would want to hear about: nothing to do first
    (``already_in_class``), then the refusals, then the warnings on a ``queued`` item.
    """
    reps_locations = current_locations(rep_id, locations)
    if not reps_locations:
        return ItemDecision(
            asset_id,
            rep_id,
            Outcome.REFUSED,
            "STANDARD",
            target_class,
            reason="REPRESENTATION_UNAVAILABLE",
            message="this representation has no current bytes",
        )
    current_class = str(reps_locations[0].get("storage_class") or "STANDARD").upper()
    if all(
        str(loc.get("storage_class") or "STANDARD").upper() == target_class
        for loc in reps_locations
    ):
        return ItemDecision(asset_id, rep_id, Outcome.ALREADY_IN_CLASS, current_class, target_class)
    direction = direction_of(current_class, target_class)
    root_id = str(reps_locations[0].get("root_id") or "")
    try:
        guard_root(root, root_id, writes_bytes=True)
        if direction is Direction.COLDER and not mapping.enabled:
            raise tiering_error(
                "TIERING_NOT_ENABLED",
                "this connector has not opted into Media Lake-managed lifecycle rules; "
                "enable tiering in the connector's settings",
                422,
                connectorId=root_id,
            )
        if download_restore_in_flight(reps_locations, now_iso=now_iso):
            raise tiering_error(
                "TIER_CHANGE_CONFLICT",
                "a restore of this file is in progress; wait for it to finish",
                409,
                representationId=rep_id,
            )
        in_flight = guard_no_conflict(
            placement=placement,
            restore=restore,
            rep_id=rep_id,
            locations=locations,
            versions=versions,
            current=current,
            now_iso=now_iso,
        )
        if (
            in_flight is not None
            and in_flight.in_flight
            and (in_flight.kind != "tier" or (in_flight.target_class or "").upper() != target_class)
        ):
            raise tiering_error(
                "TIER_CHANGE_CONFLICT",
                f"a {in_flight.kind} request is in progress on this representation",
                409,
                representationId=rep_id,
                requestId=in_flight.request_id,
                requestedAt=in_flight.requested_at,
            )
    except MediaLakeError as exc:
        return refused(asset_id, rep_id, current=current_class, target=target_class, exc=exc)
    return ItemDecision(
        asset_id,
        rep_id,
        Outcome.QUEUED,
        current_class,
        target_class,
        direction=direction,
        warnings=warnings_for(
            target_class=target_class, locations=reps_locations, components=components
        ),
        root_id=root_id,
        key=str(reps_locations[0].get("key") or ""),
        object_version_id=reps_locations[0].get("object_version_id") or None,
        in_flight=in_flight if (in_flight is not None and in_flight.in_flight) else None,
    )


def select_representations(reps: list[dict], *, include_derived: bool) -> list[dict]:
    """Asset-level selection: source representations by default, everything with
    ``includeDerived``. Keeps the catalog order."""
    if include_derived:
        return list(reps)
    return [
        rep
        for rep in reps
        if any(str(p).startswith("source/") for p in (rep.get("purposes") or []))
    ]


# ---------------------------------------------------------------------------
# Storage read model: GET /assets/{id}/storage
# ---------------------------------------------------------------------------


def representation_storage(
    rep: dict,
    *,
    locations: list[dict],
    placement: dict | None,
    now_iso: str,
) -> dict:
    """One representation's storage facts: class, tier, readability, request, options."""
    rep_id = str(rep.get("representation_id") or "")
    current = current_locations(rep_id, locations)
    infos = [classify_location(loc, now_iso=now_iso) for loc in current]
    coldest = min(
        infos,
        key=lambda i: {StorageTier.OFFLINE: 0, StorageTier.NEARLINE: 1, StorageTier.ONLINE: 2}[
            i.storage_tier
        ],
        default=None,
    )
    readability = "readable"
    restore_expiry = None
    if coldest is not None:
        if coldest.tier is Tier.ARCHIVED:
            readability = "offline"
        elif coldest.tier is Tier.RESTORING:
            readability = "retrieving"
        elif coldest.tier is Tier.RESTORED:
            readability = "retrieved"
            restore_expiry = coldest.restore_expiry
    view = request_view(placement, current, now_iso=now_iso)
    return {
        "representation_id": rep_id,
        "purposes": list(rep.get("purposes") or []),
        "storage_class": coldest.storage_class if coldest else "STANDARD",
        "access_tier": coldest.access_tier if coldest else None,
        "storage_tier": (coldest.storage_tier if coldest else StorageTier.ONLINE).value,
        "readability": readability,
        "restore_expiry": restore_expiry,
        "request": view.as_dict() if view else None,
        "retrieval_options": retrieval_options_for(coldest)
        if coldest is not None and coldest.tier in (Tier.ARCHIVED, Tier.RESTORING, Tier.RESTORED)
        else [],
        "locations": [
            {
                "location_id": loc.get("location_id"),
                "component_id": loc.get("component_id"),
                "storage_class": info.storage_class,
                "access_tier": info.access_tier,
                "storage_tier": info.storage_tier.value,
                "storage_status": loc.get("storage_status") or "available",
                "restore_expiry": info.restore_expiry,
                "tier_tag": loc.get("tier_tag"),
            }
            for loc, info in zip(current, infos, strict=True)
        ],
    }
