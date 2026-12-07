"""Rollup logic — turn an identity lane into contributions and aggregates.

The arithmetic and the idempotency rules live here, separate from the Lambda
plumbing, because this is the part with a claim to prove: **a rerun replaces
rather than doubles**. That is not a property of an aggregate row — an aggregate
alone has nothing to subtract a prior run's contribution from. It is a property of
the per-run ledger plus a delete-superseded write, and this module is where the
first half is computed.

Two properties the design turns on, both implemented here:

- **The fold reads the ledger, not the event.** Duplicate delivery re-folds to the
  same total; out-of-order delivery is absorbed because order never enters the
  arithmetic. So the worker needs no dedup table and no ordering guarantee from
  EventBridge, neither of which it could get.
- **Only resolved identities are aggregated.** Rows with no ``personId`` are
  appearances of somebody nobody has identified. Counting them would require a
  grouping key the lane deliberately does not carry, so they are skipped —
  an appearance-only pipeline produces no rollups at all, which is correct.

"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: The lane this worker aggregates. Named rather than inferred: the worker is
#: subscribed to every segment write, and folding an arbitrary lane whose payload
#: happens to contain a ``personId``-shaped field would be a guess.
IDENTITY_LANE = "appearances.people"

#: The dimensions an appearance contributes to. ``asset`` is the per-asset row the
#: reverse view is built from; ``tenant`` is the "everything we know about this
#: person" total.
#:
#: Deliberately NOT a ``global`` dimension: the partition key is already
#: ``TENANT#{tenant_id}``, so a cross-tenant aggregate is unrepresentable — and a
#: dimension called ``global`` would be an invitation for somebody to try.
DIMENSION_ASSET = "asset"
DIMENSION_TENANT = "tenant"


class SegmentAppearance:
    """One identity-bearing lane row, reduced to what an aggregate needs."""

    __slots__ = ("person_id", "start_ms", "end_ms", "created_at", "measured_ms")

    def __init__(
        self,
        person_id: str,
        start_ms: int,
        end_ms: int,
        created_at: str,
        measured_ms: int | None = None,
    ) -> None:
        self.person_id = person_id
        self.start_ms = start_ms
        self.end_ms = end_ms
        self.created_at = created_at
        self.measured_ms = measured_ms

    @property
    def duration_ms(self) -> int:
        """Screen time for this appearance.

        The row's own measured screen time (``payload.screenTimeMs``) when it carries
        one, and the span otherwise. The face pipeline writes ONE row per cluster whose
        time range runs from the cluster's first frame to its last — so the span of a
        person seen in the opening and the closing minutes of a program is the whole
        program. Measured on a dev environment: a 4 s appearance counted as 14 s, and a single
        cluster as 48 minutes. ``screenTimeMs`` is the sum of that cluster's track
        durations, which is what "screen time" means.

        Clamped at zero rather than trusted either way: a zero-duration row is a legal
        instantaneous marker on this plane, and a negative one would silently subtract
        from a person's total.
        """
        if self.measured_ms is not None:
            return max(0, self.measured_ms)
        return max(0, self.end_ms - self.start_ms)


def _num(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def extract_appearances(rows: list[dict[str, Any]]) -> list[SegmentAppearance]:
    """Keep the rows that name a person; drop the rest.

    A row whose ``personId`` was redacted by erasure also lands here as unnamed,
    which is the behaviour that makes re-running the rollup after an erasure
    correct rather than merely tolerable: the person simply stops contributing.
    """
    appearances: list[SegmentAppearance] = []
    for row in rows:
        payload = row.get("payload") or {}
        person_id = payload.get("personId")
        if not person_id:
            continue
        appearances.append(
            SegmentAppearance(
                person_id=str(person_id),
                start_ms=_num(row.get("startMs") or row.get("start_ms")),
                end_ms=_num(row.get("endMs") or row.get("end_ms")),
                created_at=str(row.get("createdAt") or row.get("created_at") or ""),
                measured_ms=_measured_ms(payload),
            )
        )
    return appearances


def _measured_ms(payload: dict[str, Any]) -> int | None:
    """``payload.screenTimeMs`` as an int, or ``None`` when absent or unusable.

    ``None`` rather than 0 for a malformed value: zero is a real measurement, and
    reporting it for a row whose field was garbage would erase that row's time instead
    of falling back to its span.
    """
    value = payload.get("screenTimeMs")
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def summarize_by_person(
    appearances: list[SegmentAppearance], *, fallback_timestamp: str
) -> dict[str, dict[str, Any]]:
    """Collapse one asset's appearances into a per-person contribution.

    ``first_seen_at`` / ``last_seen_at`` are wall-clock timestamps, not lane
    offsets. "First seen" for an identity means the earliest asset it was observed
    in, so an offset within one asset is the wrong unit — and a lane row does not
    always carry a creation time (a redacted or migrated row may not), which is why
    the caller supplies a fallback.
    """
    summary: dict[str, dict[str, Any]] = {}
    for appearance in appearances:
        entry = summary.setdefault(
            appearance.person_id,
            {
                "appearance_count": 0,
                "screen_time_ms": 0,
                "first_seen_at": None,
                "last_seen_at": None,
            },
        )
        entry["appearance_count"] += 1
        entry["screen_time_ms"] += appearance.duration_ms
        stamp = appearance.created_at or fallback_timestamp
        if entry["first_seen_at"] is None or stamp < entry["first_seen_at"]:
            entry["first_seen_at"] = stamp
        if entry["last_seen_at"] is None or stamp > entry["last_seen_at"]:
            entry["last_seen_at"] = stamp
    return summary


def superseded_run_ids(
    contributions: list[dict[str, Any]], *, asset_id: str, run_id: str
) -> list[str]:
    """Prior runs whose contribution for THIS asset this run replaces.

    Keyed on the asset, not on the entity: a person appears in many assets and each
    asset's contribution is independent, so replacing "everything this person ever
    contributed" would delete the other assets' rows. This is the half of
    "rerun replaces rather than doubles" that lives outside the fold, and getting
    its scope wrong is how a rollup silently loses data instead of doubling it.
    """
    return sorted(
        {
            str(row.get("run_id"))
            for row in contributions
            if str(row.get("asset_id") or "") == asset_id
            and str(row.get("run_id") or "") != run_id
            and row.get("run_id")
        }
    )


def should_process(detail: dict[str, Any]) -> bool:
    """Is this segment event one this worker aggregates?

    Filtered here rather than only on the EventBridge rule because the rule matches
    on ``detail-type`` and cannot see the namespace: every committed lane in the
    deployment arrives, and the worker aggregates exactly one of them.

    A staged (uncommitted) write emits nothing at all, so anything that arrives has
    been published — but the alias still matters: a ``candidate`` commit is held for
    review and is not what the platform serves, so aggregating it would report
    screen time nobody can see.
    """
    if detail.get("grain") != "segment":
        return False
    if detail.get("namespace") != IDENTITY_LANE:
        return False
    alias = detail.get("alias")
    if alias not in (None, "production"):
        logger.info(
            "Skipping non-production segment commit",
            extra={"alias": alias, "namespace": detail.get("namespace")},
        )
        return False
    return True
