"""The per-asset row cap — stopping page 1 from being one asset twenty times.

Flat moment rows have a characteristic failure, and **moment merge does not prevent it**.
Merge collapses segments covering *one* instant; this is one asset matching at twenty
*different* instants. Nothing about that is a defect in the data — a documentary really
does say "climate" forty times — but a first page made of it answers "which asset" when
the user asked "which assets".

**The cap is applied when the result set is MATERIALIZED, never per page**.
Per page, the counter resets at every page boundary, so page 2 shows precisely the rows
page 1 suppressed — the suppression becomes a reordering, which is worse than not capping
at all because it looks deliberate. That is why this function takes the whole ordered set
rather than a page of it, and why the caller must not reach for it inside a page loop.

**Deterministic, not MMR.** MMR trades relevance against novelty through one `diversity`
parameter with no judged data behind it, and its manual parameter is known to cause
optimization fluctuation. A cap is explainable — "at most three rows per asset" is a
sentence an operator can hold — and it is enough until relevance judgments exist.

Pure domain: ordered rows in, ordered rows out, no AWS and no field knowledge beyond the
asset id the caller points it at.

"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "DEFAULT_MAX_ROWS_PER_ASSET",
    "DiversityOutcome",
    "apply_diversity_cap",
    "asset_id_of_document",
]

#: Restated from the profile model so this module has no import back into it. The mirror
#: test pins them equal by value.
DEFAULT_MAX_ROWS_PER_ASSET = 3

_ASSET_ID = "asset_id"


@dataclass(frozen=True)
class DiversityOutcome:
    """The capped ordering, plus what the cap did.

    ``rows_suppressed`` and ``assets_capped`` exist so the cap is FALSIFIABLE. A cap that
    reports nothing is indistinguishable from a corpus that happened to be diverse, and
    the difference decides whether an operator should raise the cap or go look at their
    ingest.
    """

    rows: list[Any]
    #: How many rows the cap removed.
    rows_suppressed: int
    #: Assets that hit the cap, in first-seen order — stable so two identical requests
    #: produce byte-identical plans.
    assets_capped: tuple[str, ...]

    def as_plan_entry(self, *, max_rows_per_asset: int) -> dict[str, Any]:
        return {
            "maxRowsPerAsset": max_rows_per_asset,
            "rowsSuppressed": self.rows_suppressed,
            "assetsCapped": list(self.assets_capped),
        }


def asset_id_of_document(row: Any) -> str | None:
    """The asset id of a search document, or of a fused row carrying one.

    Handles both shapes because the cap runs after fusion, where a row may still be a
    ``FusedRow`` wrapping its document rather than the document itself.
    """
    if isinstance(row, dict):
        value = row.get(_ASSET_ID)
    else:
        document = getattr(row, "document", None)
        value = document.get(_ASSET_ID) if isinstance(document, dict) else None
    if value is None:
        return None
    text = str(value)
    return text or None


def apply_diversity_cap(
    rows: Sequence[Any],
    *,
    max_rows_per_asset: int = DEFAULT_MAX_ROWS_PER_ASSET,
    asset_id_of: Callable[[Any], str | None] = asset_id_of_document,
) -> DiversityOutcome:
    """Keep at most ``max_rows_per_asset`` rows per asset, preserving order.

    Args:
        rows: The whole ordered result set — fused, merged and reranked. NOT a page.
        max_rows_per_asset: The cap. Must be at least 1.
        asset_id_of: How to read a row's asset id. ``None`` means the row belongs to no
            asset and is never suppressed.

    Returns:
        The capped rows in their original relative order, plus what was removed.

    Raises:
        ValueError: when the cap is below 1. The publish gate refuses that value, so
            reaching here means it came from somewhere the gate does not cover — and
            silently suppressing every row would return an empty result set while
            reporting a diversity policy that appeared to work.

    **The rows kept are the FIRST ones in the given order**, which under a relevance sort
    are the highest-scoring. Choosing "the best N" would need a second comparison and
    would let the cap reorder rows relative to each other; keeping a prefix cannot.

    **A row with no asset id is never suppressed.** Entities and anything else without an
    asset have no asset to be diverse across, and bucketing them together under a missing
    key would let one unrelated row suppress another.

    **An asset's own row counts toward its cap.** "At most three rows about this asset" is
    the sentence the setting makes; excluding the asset row would make the real ceiling
    ``N + 1`` and quietly differ from what the operator set. Under a relevance sort the
    asset row usually outranks its own moments, so it survives and the moments fill the
    remainder.
    """
    if max_rows_per_asset < 1:
        raise ValueError(
            f"max_rows_per_asset must be at least 1, got {max_rows_per_asset}: a cap below "
            "one suppresses every row, returning nothing while reporting a working policy"
        )

    kept: list[Any] = []
    seen: dict[str, int] = {}
    capped: list[str] = []
    suppressed = 0

    for row in rows:
        asset_id = asset_id_of(row)
        if asset_id is None:
            kept.append(row)
            continue
        count = seen.get(asset_id, 0)
        if count >= max_rows_per_asset:
            suppressed += 1
            if asset_id not in capped:
                capped.append(asset_id)
            continue
        seen[asset_id] = count + 1
        kept.append(row)

    return DiversityOutcome(rows=kept, rows_suppressed=suppressed, assets_capped=tuple(capped))


def rows_per_asset(rows: Iterable[Any], *, asset_id_of=asset_id_of_document) -> dict[str, int]:
    """How many rows each asset contributes. For tests and for explaining a cap."""
    counts: dict[str, int] = {}
    for row in rows:
        asset_id = asset_id_of(row)
        if asset_id is not None:
            counts[asset_id] = counts.get(asset_id, 0) + 1
    return counts
