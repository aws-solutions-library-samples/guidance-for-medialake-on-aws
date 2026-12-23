"""Where an asset's bytes came from in another system, and what that system says about it.

A connector that copies a file out of a file-sharing service or drive into a bucket an S3
connector watches does not own the asset: the S3 connector registers it. The copying
connector later reports what the source knows (the file's name, path, owner, dates and
description, and whether the file was removed or restored there). Those reports are the
asset's ``source_facts``: one map on ``META#CORE``, written under its own revision
(``source_facts_rev``) so a report never contends with a person's edit, like the media
timeline. Nothing here names one source system; ``system`` is a value.

Two writers fill it:

* **Registration** records ``system``, ``connector_id``, ``file_id`` and ``version_id``
  from the ``contracts/source-copy-tags`` object tags the S3 worker forwards
  (:func:`registered_source_facts`). ``connector_id`` is the one connector allowed to
  report facts for the asset.
* **``PUT /assets/{id}/source-facts``** merges the reported fields
  (:func:`merge_source_facts`) and the service applies the lifecycle effects
  (:mod:`domain.source_facts_service`).

Pure functions only: no AWS imports.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from domain.original_location import merged_location

from shared_utilities.source_copy_tags import parse_source_copy_tags

#: The core attribute holding the map, and the revision its writes are guarded by.
CORE_KEY = "source_facts"
REVISION_KEY = "source_facts_rev"

#: What happens to the asset when the source removes the file.
ON_REMOVED_KEEP = "keep"
ON_REMOVED_TRASH = "trash"
ON_REMOVED_CHOICES = (ON_REMOVED_KEEP, ON_REMOVED_TRASH)

#: Where the file is in the source: ``{key, version_id?, state}``. The asset's Original
#: location (``domain.original_location``) is built from it.
LOCATION_KEY = "location"

#: Identity: written at registration, never by the route (except ``version_id``).
_IDENTITY = ("system", "connector_id", "file_id", "version_id")
#: Reported values the route may set; ``None`` in a request means "not reported".
_REPORTED = ("name", "path", "owner", "created_at", "modified_at", "description", "sequence")


class SourceFactsIdentityMismatch(ValueError):
    """The report names another file than the one the asset was copied from."""


class SourceFactsStale(ValueError):
    """The report is older than what is stored."""


def registered_source_facts(object_tags: Mapping[str, str] | None) -> dict[str, str] | None:
    """The identity fields the copy tags carry, or ``None`` when they carry no valid set."""
    tags = parse_source_copy_tags(object_tags)
    if tags is None:
        return None
    return {
        "system": tags.source_system,
        "connector_id": tags.connector_id,
        "file_id": tags.file_id,
        "version_id": tags.version_id,
    }


def merge_registered(stored: dict | None, registered: dict[str, str]) -> dict:
    """``stored`` with a registration's identity applied.

    A later copy of the same file moves ``version_id``. A copy whose connector or file
    differs from the recorded one changes nothing: the asset keeps the source it was
    first tied to, so a tag cannot hand an asset to another connector.
    """
    if not stored:
        return dict(registered)
    if (
        stored.get("connector_id") != registered["connector_id"]
        or stored.get("file_id") != registered["file_id"]
    ):
        return dict(stored)
    return {**stored, "version_id": registered["version_id"]}


def source_connector_id(core: Mapping[str, Any] | None) -> str | None:
    """The connector that may report facts for the asset, or ``None``."""
    facts = (core or {}).get(CORE_KEY)
    value = facts.get("connector_id") if isinstance(facts, dict) else None
    return value if isinstance(value, str) and value else None


def _instant(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def is_stale(stored: dict | None, report: Mapping[str, Any]) -> bool:
    """Whether ``report`` is older than ``stored``. Equal is not stale (a retry).

    A ``sequence`` the caller sends decides when both sides have one; otherwise the
    source's modified time does. A report with neither is never stale: a removal event
    carries no modified time and is always the newest thing the caller knows.
    """
    if not stored:
        return False
    new_seq, old_seq = report.get("sequence"), stored.get("sequence")
    if new_seq is not None and old_seq is not None:
        return int(new_seq) < int(old_seq)
    new_at, old_at = _instant(report.get("modified_at")), _instant(stored.get("modified_at"))
    if new_at is not None and old_at is not None:
        return new_at < old_at
    return False


def merge_source_facts(
    stored: dict | None,
    report: Mapping[str, Any],
    *,
    now_iso: str,
) -> tuple[dict, bool]:
    """``(facts, changed)``: ``stored`` with the report applied.

    ``report`` holds snake_case keys, a key present only when the caller reported it:
    the ``_REPORTED`` values, ``version_id``, ``file_id`` (checked, never changed),
    ``removed_at_source``, ``on_removed``, ``follow_name`` and ``location``
    (``{key, version_id?, state}``). ``removed_at`` is stamped
    here when a removal is first reported and cleared on a restore. Raises
    :class:`SourceFactsStale` for an older report and
    :class:`SourceFactsIdentityMismatch` for another file.
    """
    current = dict(stored or {})
    if report.get("file_id") and current.get("file_id") not in (None, report["file_id"]):
        raise SourceFactsIdentityMismatch(current.get("file_id"))
    if is_stale(stored, report):
        raise SourceFactsStale()
    merged = dict(current)
    for key in _REPORTED:
        if report.get(key) is not None:
            merged[key] = report[key]
    if report.get("version_id"):
        merged["version_id"] = report["version_id"]
    if report.get("on_removed") is not None:
        merged["on_removed"] = report["on_removed"]
    if report.get("follow_name") is not None:
        merged["follow_name"] = bool(report["follow_name"])
    if report.get("location") is not None:
        merged[LOCATION_KEY] = merged_location(current.get(LOCATION_KEY), report["location"])
    removed = report.get("removed_at_source")
    if removed is True and not merged.get("removed_at_source"):
        merged["removed_at_source"] = True
        merged["removed_at"] = now_iso
    elif removed is False and merged.get("removed_at_source"):
        merged["removed_at_source"] = False
        merged.pop("removed_at", None)
    changed = merged != current
    if changed:
        merged["updated_at"] = now_iso
    return merged, changed


def wire(core: Mapping[str, Any] | None) -> dict | None:
    """The asset read's ``sourceFacts`` (camelCase), or ``None`` for an asset without."""
    facts = (core or {}).get(CORE_KEY)
    if not isinstance(facts, dict) or not facts:
        return None
    out: dict[str, Any] = {
        "system": facts.get("system"),
        "connectorId": facts.get("connector_id"),
        "fileId": facts.get("file_id"),
        "versionId": facts.get("version_id"),
        "removedAtSource": bool(facts.get("removed_at_source")),
        "followName": bool(facts.get("follow_name")),
    }
    for wire_key, key in (
        ("name", "name"),
        ("path", "path"),
        ("owner", "owner"),
        ("createdAt", "created_at"),
        ("modifiedAt", "modified_at"),
        ("description", "description"),
        ("removedAt", "removed_at"),
        ("onRemoved", "on_removed"),
    ):
        if facts.get(key) is not None:
            out[wire_key] = facts[key]
    return out


def search_projection(core: Mapping[str, Any] | None) -> dict | None:
    """The asset document's ``source`` object: what a card or filter shows. The same
    values as :func:`wire` less the connector id, which is not for display."""
    shown = wire(core)
    if shown is None:
        return None
    shown.pop("connectorId", None)
    return shown
