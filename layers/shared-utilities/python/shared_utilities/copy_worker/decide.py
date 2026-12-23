"""The one rule for what to do about an object. Pure: no I/O.

Every road ends here: a listing (design 4.9), a hint (design 6.4), the failure list's retry
and a copy that found its object changed. Each looks at the object and calls :func:`decide`
with the object's row and the facts the store gave *just now*.

=================================  ==========================  ==========================
Store says                         Row                         Decision
=================================  ==========================  ==========================
present, passes the patterns       none                        ``COPY_NEW``
present, version differs           copied (or failed, or       ``COPY_VERSION``
                                   queued for an older one)
present, same version as copied    copied                      ``NOTHING``
present, same version as copied    removed                     ``RESTORED``
present, version differs, same     copied, or removed          ``SAME_BYTES`` (no copy: the
content hash and size as the copy                              row takes the new version)
present, queued for this version   queued, not stale           ``NOTHING``
present, failed for this version   failed (without ``force``)  ``NOTHING``
absent                             a row that is not removed   ``REMOVED``
absent                             none, or removed            ``IGNORED``
present, store gives a             any, unless this version    ``SKIPPED`` (recorded, counted
``skip_reason``                    was copied                  as skipped, never retried)
present, fails the patterns        any                         ``IGNORED``
a name ending in ``/``             any                         ``IGNORED``
=================================  ==========================  ==========================

A name the patterns exclude is left alone even when it has a row (the settings changed): its
asset stays as it is. A new object with no earlier copy is ``COPY_NEW``; one whose name was
copied before is ``COPY_VERSION``.

``SAME_BYTES`` (E48): a store may give an object a new version for a change that leaves its
bytes alone (a metadata change, a delete and put back, a restored version). When the
new version's content hash and size are the copy's own, the copy in the landing bucket is
already right: nothing is copied, the row takes the new version and the asset is told it.
Only a content hash counts (:data:`CONTENT_HASHES`): CRC-32C is a transfer check, and a
changed object of the same size matches it once in four billion.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .patterns import matches_filter
from .state import COPIED, FAILED, QUEUED, REMOVED, parse_time
from .store import ObjectFacts

COPY_NEW = "copy_new"
COPY_VERSION = "copy_version"
NOTHING = "nothing"
RESTORED = "restored"
SAME_BYTES = "same_bytes"
REMOVED_AT_SOURCE = "removed"
IGNORED = "ignored"
SKIPPED = "skipped"

#: A queued copy that has not ended after this long is queued again (its message was lost).
QUEUED_STALE_AFTER = timedelta(hours=1)

COPYING = frozenset({COPY_NEW, COPY_VERSION})

#: The checksums that say "the same bytes" on their own.
CONTENT_HASHES = frozenset({"md5", "sha1"})


def same_bytes(row: Mapping[str, Any], facts: ObjectFacts) -> bool:
    """Whether ``facts``, a version that was not copied, holds exactly the bytes of the
    row's copy: the same content hash and the same size. Only a row whose copy is its last
    word (``copied`` or ``removed``) is compared: its ``size`` is then the copy's size."""
    checksum = facts.checksum
    if checksum is None or checksum.algorithm not in CONTENT_HASHES:
        return False
    if row.get("status") not in (COPIED, REMOVED):
        return False
    try:
        size = int(row.get("size"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return row.get("copied_checksum") == checksum.encode() and size == facts.size


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str = ""


def is_stale(row: Mapping[str, Any], now: datetime) -> bool:
    """Whether a queued row has waited longer than :data:`QUEUED_STALE_AFTER`."""
    queued_at = parse_time(row.get("queued_at"))
    return queued_at is None or now - queued_at >= QUEUED_STALE_AFTER


def decide(
    row: Mapping[str, Any] | None,
    facts: ObjectFacts | None,
    *,
    name: str,
    name_filter: Mapping[str, Any] | None,
    now: datetime,
    force: bool = False,
) -> Decision:
    """What to do about ``name``. ``facts`` is ``None`` when the store says it is not there.
    ``force`` copies a version that failed before (a sync, a retry)."""
    if name.endswith("/"):
        return Decision(IGNORED, "folder_marker")
    if facts is None:
        if row is None or row.get("status") == REMOVED:
            return Decision(IGNORED, "not_there")
        return Decision(REMOVED_AT_SOURCE)
    if not matches_filter(name, name_filter):
        return Decision(IGNORED, "excluded")
    if facts.skip_reason and not (row and row.get("copied_version_id") == facts.version):
        # The store named why it cannot be copied. A version already copied is left as it is.
        return Decision(SKIPPED, facts.skip_reason)
    if row is None:
        return Decision(COPY_NEW)
    copied = row.get("copied_version_id")
    if copied == facts.version:
        if row.get("status") == REMOVED:
            return Decision(RESTORED)
        return Decision(NOTHING, "copied")
    if copied and same_bytes(row, facts):
        return Decision(SAME_BYTES)
    status = row.get("status")
    if (
        status == QUEUED
        and row.get("queued_version_id") == facts.version
        and not is_stale(row, now)
    ):
        return Decision(NOTHING, "queued")
    if status == FAILED and row.get("failed_version_id") == facts.version and not force:
        return Decision(NOTHING, "failed")
    return Decision(COPY_VERSION if copied else COPY_NEW)
