"""Storage classification — pure, and the only one readers use.

Answers two questions per object: which **storage tier** (``online`` / ``nearline`` /
``offline``) its storage class puts it in, and whether its bytes can be read right now
(and if not, what it takes to get them back). The inputs are what S3 says
(``HeadObject``'s ``StorageClass``, ``Restore`` and ``ArchiveStatus``) with the asset
tree's stored Location (``storage_class``, ``storage_status``, ``access_tier``,
``restore_expiry``) as the fallback when no HEAD is available. Resolve, downloads, the
storage read model and the search document all read this module, so an offline file
is offline everywhere.

Two classes are commonly mis-sorted and are handled explicitly:

* ``GLACIER_IR`` (Instant Retrieval) is NOT archived. Its bytes are readable with a
  plain GET in milliseconds, and ``RestoreObject`` on it is rejected by S3. The
  connectors explorer's ``ARCHIVE_CLASSES`` treats it as archived; this module does not.
* ``INTELLIGENT_TIERING`` is hot UNLESS ``ArchiveStatus`` says the object moved to the
  opt-in Archive Access or Deep Archive Access tier. Those need a restore with no
  ``Days`` (the object returns to the frequent tier) and have their own wait times.

Wait times are AWS's documented ranges, shown to the user before they confirm.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum


class Tier(StrEnum):
    """What the user sees as the file's storage state."""

    HOT = "hot"  # STANDARD, IA, ONEZONE_IA, INTELLIGENT_TIERING (non-archive)
    INSTANT = "instant"  # GLACIER_IR — cold storage, instant reads
    ARCHIVED = "archived"  # needs a restore before it can be read
    RESTORING = "restoring"  # restore requested, not yet complete
    RESTORED = "restored"  # temporary copy readable until restore_expiry


class StorageTier(StrEnum):
    """Where the bytes sit on the cost / readability scale, as a user sees it.

    Derived from the storage class (and, for Intelligent-Tiering, the access tier);
    never stored. Readability (``restoring`` / ``restored``) layers on top via :class:`Tier`.
    """

    ONLINE = "online"
    NEARLINE = "nearline"
    OFFLINE = "offline"


#: The storage classes a user may select, and the storage tier each one is read as.
#: ``INTELLIGENT_TIERING`` is ``online`` unless its access tier says otherwise.
STORAGE_TIER_OF_CLASS: dict[str, StorageTier] = {
    "STANDARD": StorageTier.ONLINE,
    "INTELLIGENT_TIERING": StorageTier.ONLINE,
    "STANDARD_IA": StorageTier.NEARLINE,
    "ONEZONE_IA": StorageTier.NEARLINE,
    "GLACIER_IR": StorageTier.NEARLINE,
    "GLACIER": StorageTier.OFFLINE,
    "DEEP_ARCHIVE": StorageTier.OFFLINE,
}

#: Intelligent-Tiering access tiers whose bytes need a restore before a GET.
OFFLINE_ACCESS_TIERS = frozenset({"ARCHIVE_ACCESS", "DEEP_ARCHIVE_ACCESS"})


def storage_tier_for(storage_class: str | None, access_tier: str | None = None) -> StorageTier:
    """The storage tier a class (and Intelligent-Tiering access tier) is read as.

    Unknown classes read as ``online``: everything S3 serves with a plain GET that this
    module has not been taught about is, by definition, readable.
    """
    cls = (storage_class or "STANDARD").upper()
    if cls == "INTELLIGENT_TIERING" and (access_tier or "").upper() in OFFLINE_ACCESS_TIERS:
        return StorageTier.OFFLINE
    return STORAGE_TIER_OF_CLASS.get(cls, StorageTier.ONLINE)


class RetrievalTier(StrEnum):
    """``RestoreObject`` retrieval tiers (the API's own spelling)."""

    EXPEDITED = "Expedited"
    STANDARD = "Standard"
    BULK = "Bulk"


#: Documented wait ranges in minutes, ``(storage family, retrieval tier) -> (low, high)``.
_WAITS: dict[tuple[str, RetrievalTier], tuple[int, int]] = {
    ("GLACIER", RetrievalTier.EXPEDITED): (1, 5),
    ("GLACIER", RetrievalTier.STANDARD): (180, 300),
    ("GLACIER", RetrievalTier.BULK): (300, 720),
    ("DEEP_ARCHIVE", RetrievalTier.STANDARD): (60, 720),
    ("DEEP_ARCHIVE", RetrievalTier.BULK): (60, 2880),
    ("IT_ARCHIVE", RetrievalTier.EXPEDITED): (1, 5),
    ("IT_ARCHIVE", RetrievalTier.STANDARD): (180, 300),
    ("IT_ARCHIVE", RetrievalTier.BULK): (300, 720),
    ("IT_DEEP_ARCHIVE", RetrievalTier.STANDARD): (60, 720),
    ("IT_DEEP_ARCHIVE", RetrievalTier.BULK): (60, 2880),
}

#: How often the restore sweep re-checks an object, per retrieval tier, in seconds.
#: Roughly a tenth of the low end of the documented wait, floored at one minute.
RECHECK_SECONDS: dict[RetrievalTier, int] = {
    RetrievalTier.EXPEDITED: 60,
    RetrievalTier.STANDARD: 15 * 60,
    RetrievalTier.BULK: 30 * 60,
}


@dataclass(frozen=True)
class TierInfo:
    """Classification of one object."""

    tier: Tier
    storage_class: str
    #: Storage family used for wait estimates (``GLACIER``, ``DEEP_ARCHIVE``,
    #: ``IT_ARCHIVE``, ``IT_DEEP_ARCHIVE``) — ``None`` when no restore is involved.
    family: str | None = None
    #: ISO-ish expiry string from the ``Restore`` header, when restored.
    restore_expiry: str | None = None
    #: Intelligent-Tiering access tier (``ARCHIVE_ACCESS`` …) when known.
    access_tier: str | None = None

    @property
    def storage_tier(self) -> StorageTier:
        return storage_tier_for(self.storage_class, self.access_tier)

    @property
    def readable(self) -> bool:
        return self.tier in (Tier.HOT, Tier.INSTANT, Tier.RESTORED)

    @property
    def needs_restore(self) -> bool:
        return self.tier is Tier.ARCHIVED

    @property
    def restore_takes_days(self) -> bool:
        """Intelligent-Tiering archive restores take no ``Days``; Glacier ones require it."""
        return self.family in ("GLACIER", "DEEP_ARCHIVE")

    def retrieval_options(self) -> list[RetrievalTier]:
        if self.family is None:
            return []
        return [tier for tier in RetrievalTier if (self.family, tier) in _WAITS]

    def wait_minutes(self, retrieval: RetrievalTier) -> tuple[int, int] | None:
        if self.family is None:
            return None
        return _WAITS.get((self.family, retrieval))


def _parse_restore_header(header: str | None) -> tuple[bool, bool, str | None]:
    """``(requested, completed, expiry)`` from S3's ``x-amz-restore`` header."""
    if not header:
        return False, False, None
    ongoing = 'ongoing-request="true"' in header
    done = 'ongoing-request="false"' in header
    expiry = None
    marker = 'expiry-date="'
    if marker in header:
        start = header.index(marker) + len(marker)
        end = header.find('"', start)
        expiry = header[start:end] if end > start else None
    return ongoing or done, done, expiry


def _family_for(cls: str, access_tier: str | None) -> str | None:
    if cls in ("GLACIER", "DEEP_ARCHIVE"):
        return cls
    if cls == "INTELLIGENT_TIERING" and access_tier:
        status = access_tier.upper()
        if status == "ARCHIVE_ACCESS":
            return "IT_ARCHIVE"
        if status == "DEEP_ARCHIVE_ACCESS":
            return "IT_DEEP_ARCHIVE"
    return None


def classify_head(
    storage_class: str | None,
    *,
    restore_header: str | None = None,
    archive_status: str | None = None,
) -> TierInfo:
    """Classify from ``HeadObject`` output."""
    cls = (storage_class or "STANDARD").upper()
    requested, done, expiry = _parse_restore_header(restore_header)
    access = archive_status.upper() if archive_status else None

    if cls == "GLACIER_IR":
        return TierInfo(Tier.INSTANT, cls)

    family = _family_for(cls, access)
    if family is None:
        # Every other class (STANDARD, the IA classes, non-archived Intelligent-Tiering,
        # and classes this module does not know) is readable with a plain GET.
        return TierInfo(Tier.HOT, cls, access_tier=access)

    if done:
        return TierInfo(
            Tier.RESTORED, cls, family=family, restore_expiry=expiry, access_tier=access
        )
    if requested:
        return TierInfo(Tier.RESTORING, cls, family=family, access_tier=access)
    return TierInfo(Tier.ARCHIVED, cls, family=family, access_tier=access)


def restore_expired(expiry: str | None, now_iso: str | None) -> bool:
    """True when a restored copy's ``expiry`` is known and lies before ``now_iso``.

    Both ISO 8601 (what the catalog stores) and the RFC 1123 form S3 puts in the
    ``x-amz-restore`` header are understood; an unparseable expiry never counts as
    expired, so a malformed value cannot make readable bytes vanish from the catalog.
    """
    if not expiry or not now_iso:
        return False
    when = _parse_when(expiry)
    now = _parse_when(now_iso)
    return when is not None and now is not None and when < now


def _parse_when(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def classify_location(location: dict, *, now_iso: str | None = None) -> TierInfo:
    """Classify from a stored Location row (no HEAD available).

    The stored row is the fallback, not the authority: it records the class at
    registration, and S3 lifecycle rules move objects without telling anyone. Two
    reconciliations follow from that:

    * A restore status (``restore_initiated`` / ``restore_completed`` /
      ``restore_expired``) on a class this module reads as online means the stored
      class is stale (S3 only restores archived objects), so the status wins.
    * A ``restore_completed`` whose ``restore_expiry`` is before ``now_iso`` is
      offline again: S3 drops the readable copy at expiry whether or not the
      ``ObjectRestore:Delete`` event ever reached the catalog.
    """
    cls = str(location.get("storage_class") or "STANDARD").upper()
    status = str(location.get("storage_status") or "available")
    access = str(location.get("access_tier") or "").upper() or None
    base = classify_head(cls, archive_status=access)
    family = base.family
    if family is None:
        if status not in ("restore_initiated", "restore_completed", "restore_expired"):
            return base
        family = "IT_ARCHIVE" if cls == "INTELLIGENT_TIERING" else "GLACIER"
    if status == "restore_completed":
        expiry = location.get("restore_expiry")
        if restore_expired(expiry, now_iso):
            return TierInfo(Tier.ARCHIVED, cls, family=family, access_tier=access)
        return TierInfo(
            Tier.RESTORED,
            cls,
            family=family,
            restore_expiry=expiry,
            access_tier=access,
        )
    if status == "restore_initiated":
        return TierInfo(Tier.RESTORING, cls, family=family, access_tier=access)
    return TierInfo(Tier.ARCHIVED, cls, family=family, access_tier=access)


def parse_retrieval_tier(value: str | None, *, default: RetrievalTier) -> RetrievalTier:
    """Case-insensitive parse; ``ValueError`` for an unknown tier."""
    if not value:
        return default
    for tier in RetrievalTier:
        if tier.value.lower() == str(value).lower():
            return tier
    raise ValueError(f"unknown retrieval tier {value!r}; expected Expedited, Standard or Bulk")
