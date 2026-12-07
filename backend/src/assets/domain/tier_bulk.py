"""Bulk placement requests — pure.

A bulk is one request over many assets or representations. Its META row carries the
target and the counts; one row per item carries that item's outcome. Items are decided
by a worker through the same function the single route uses, so guards and outcomes are
identical; an item that was ``queued`` becomes ``completed``, ``failed`` or ``stalled``
when its representation's placement request does (derived by the sweep). The bulk is
``completed`` when every item is terminal.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

#: The most items one bulk may hold.
MAX_BULK_ITEMS = 10_000
#: Items per fan-out message.
FANOUT_CHUNK = 25

PENDING = "pending"
QUEUED = "queued"
ALREADY_IN_CLASS = "already_in_class"
REFUSED = "refused"
COMPLETED = "completed"
FAILED = "failed"
STALLED = "stalled"

TERMINAL = frozenset({ALREADY_IN_CLASS, REFUSED, COMPLETED, FAILED, STALLED})


class BulkRequestError(ValueError):
    """A bulk request that cannot be accepted (400)."""


def normalise_items(raw: list[dict]) -> list[dict]:
    """``{asset_id, representation_id?}`` rows, deduplicated, in request order.

    Raises :class:`BulkRequestError` on an empty list, too many items, or an item
    without an asset id.
    """
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for entry in raw or []:
        if not isinstance(entry, dict):
            raise BulkRequestError("every item must be an object with assetId")
        asset_id = str(entry.get("asset_id") or entry.get("assetId") or "").strip()
        if not asset_id:
            raise BulkRequestError("every item needs an assetId")
        rep_id = str(entry.get("representation_id") or entry.get("representationId") or "").strip()
        key = (asset_id, rep_id)
        if key in seen:
            continue
        seen.add(key)
        row = {"asset_id": asset_id, "status": PENDING}
        if rep_id:
            row["representation_id"] = rep_id
        out.append(row)
    if not out:
        raise BulkRequestError("items must name at least one asset")
    if len(out) > MAX_BULK_ITEMS:
        raise BulkRequestError(f"a bulk may hold at most {MAX_BULK_ITEMS} items; got {len(out)}")
    return out


def chunks(count: int, size: int = FANOUT_CHUNK) -> list[list[int]]:
    """Item indexes grouped for fan-out."""
    return [list(range(start, min(start + size, count))) for start in range(0, count, size)]


@dataclass(frozen=True)
class BulkSummary:
    total: int
    counts: dict[str, int]

    @property
    def completed(self) -> bool:
        return (
            self.total > 0
            and all(status in TERMINAL for status in self.counts)
            and sum(self.counts.values()) == self.total
        )

    def as_dict(self) -> dict:
        return {
            "total": self.total,
            "pending": self.counts.get(PENDING, 0),
            "queued": self.counts.get(QUEUED, 0),
            "already_in_class": self.counts.get(ALREADY_IN_CLASS, 0),
            "refused": self.counts.get(REFUSED, 0),
            "completed": self.counts.get(COMPLETED, 0),
            "failed": self.counts.get(FAILED, 0),
            "stalled": self.counts.get(STALLED, 0),
        }


def summarise(items: list[dict]) -> BulkSummary:
    counts = Counter(str(item.get("status") or PENDING) for item in items)
    return BulkSummary(total=len(items), counts=dict(counts))


def item_status_from_request(view_status: str | None) -> str | None:
    """The terminal item status a placement request's derived status implies, or ``None``
    while it is still in flight."""
    if view_status == "completed":
        return COMPLETED
    if view_status == "failed":
        return FAILED
    # A superseded request (the object was moved by someone else, to a class the request
    # cannot account for) did not happen as asked and never will: the same answer to the
    # person reading the bulk as a request the provider never acted on.
    if view_status in ("stalled", "superseded"):
        return STALLED
    return None
