"""The rerank stage: what it does to an ordering, and what it reports.

Pure. No AWS imports, no I/O, no clock — the gateway supplies scores and elapsed time, and
this module decides what the ordering becomes and what the plan says. That split is the point:
the interesting failures here are about ORDER and REPORTING, and both are testable without a
model in the loop.

WHAT RERANK MAY AND MAY NOT CHANGE
----------------------------------
It changes the ORDER of rows. It does not change which rows there are, how many there are,
the counts, or the facets. That is not a convention — it is what lets the stage sit after
every stage that decides membership without disturbing any of them, and it is why a rerank
failure can always fall back to the fused order rather than failing the request.

**Only the reranked WINDOW is reordered.** Rows past ``depth`` keep their fused positions and
stay behind every reranked row. Sorting the whole set by a score only the window has would
put an unscored row at an arbitrary position; interleaving on a default score would let an
unscored row outrank a scored one, which reads as the model preferring it.

A ROW THE MODEL DID NOT SCORE KEEPS ITS PLACE
---------------------------------------------
A row inside the window with no score — no renderable text, or a batch that failed — is
neither promoted nor dropped. It holds its fused rank relative to the other unscored rows and
sits after the scored ones. Dropping it would make rerank change the row SET; giving it a
default score would make the renderer's silence look like the model's judgement.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "RERANK_NOT_ATTEMPTED",
    "RerankOutcome",
    "RerankSkipReason",
    "apply_rerank",
    "rerank_skipped",
]


class RerankSkipReason:
    """Named reasons the stage did not run, or ran and could not finish.

    A class of constants rather than a ``StrEnum`` because these travel straight into the
    plan's ``reason`` field alongside the degradation vocabulary, which is strings — and an
    enum would have to be unwrapped at every use.
    """

    #: The profile does not enable it. Not a fault: the shipped default.
    NOT_ENABLED = "rerankNotEnabled"
    #: A field sort was requested, so the user already stated the order they want.
    NOT_RELEVANCE_SORT = "rerankRequiresRelevanceSort"
    #: The stage ran out of its budget. The fused order is returned.
    TIMED_OUT = "rerankTimedOut"
    #: The model or the transport failed.
    MODEL_ERROR = "rerankModelError"
    #: Nothing in the window rendered to text, so there was nothing to score.
    NO_RENDERABLE_ROWS = "rerankNoRenderableRows"


#: The plan block for a request where rerank was never asked for.
#:
#: A CONSTANT rather than an omitted key, because a reader cannot tell an absent block from a
#: forgotten one — and "was rerank on?" is the first question anyone debugging relevance asks.
RERANK_NOT_ATTEMPTED: dict[str, Any] = {
    "requested": False,
    "applied": False,
    "reason": RerankSkipReason.NOT_ENABLED,
}


@dataclass(frozen=True)
class RerankOutcome:
    """The reordered rows plus the account of what the stage did."""

    rows: tuple[Any, ...] = ()
    #: The plan's ``rerank`` block.
    stage: dict[str, Any] = field(default_factory=lambda: dict(RERANK_NOT_ATTEMPTED))
    #: Set when the stage was requested and did not complete, for a degradation.
    failure_reason: str | None = None
    failure_detail: str = ""

    @property
    def applied(self) -> bool:
        return bool(self.stage.get("applied"))


def rerank_skipped(rows, *, requested: bool, reason: str, detail: str = "") -> RerankOutcome:
    """The ordering untouched, with the skip NAMED.

    ``requested`` separates "the profile never asked" from "the profile asked and it could
    not run" — the same distinction the semantic toggle draws, and for the same reason: a
    control reading ON while its stage no-ops is the deception the plan exists to prevent.

    Only a REQUESTED skip produces a failure reason. A profile that does not enable reranking
    is not degraded; reporting it as one would put a permanent warning on every search a
    tenant runs with the shipped defaults.
    """
    return RerankOutcome(
        rows=tuple(rows),
        stage={"requested": requested, "applied": False, "reason": reason},
        failure_reason=reason if requested else None,
        failure_detail=detail,
    )


def apply_rerank(
    rows,
    *,
    scores: dict[int, float],
    depth: int,
    model_ref: str,
    elapsed_ms: int | None = None,
    row_id: Any = None,
) -> RerankOutcome:
    """Reorder the top ``depth`` rows by score, and report the move of every row.

    Args:
        rows: The fused, capped ordering.
        scores: Model scores keyed by INDEX INTO ``rows``. Higher is more relevant. Absent
            keys are rows the model did not score.
        depth: How many rows from the head form the reranked window.
        model_ref: Recorded in the stage so the ordering is attributable.
        elapsed_ms: Wall time the stage took, for the plan.
        row_id: Callable mapping a row to the id reported in the position deltas. Defaults to
            reading ``doc_id``, which is what every other stage keys on.

    Returns:
        The reordered rows and the stage report, including ``positionDeltas`` for rows that
        MOVED. A cross-encoder score does not decompose into field boosts the way everything
        else here does, so the explanation is the move itself: "reranked from #14 to #2 by
        model X" is checkable against the page, and a synthesized boost breakdown would be a
        fiction.
    """
    if depth < 1:
        raise ValueError(f"depth must be at least 1, got {depth}")

    ordered = list(rows)
    window = ordered[:depth]
    tail = ordered[depth:]

    def _identity(row: Any) -> str:
        if row_id is not None:
            return str(row_id(row))
        getter = getattr(row, "doc_id", None)
        if getter is not None:
            return str(getter)
        return str(row.get("doc_id", "")) if isinstance(row, dict) else ""

    # A STABLE sort on (has a score, the score), so:
    #  * scored rows lead unscored ones — an unscored row must not outrank a scored one, or
    #    the renderer's silence reads as the model's judgement;
    #  * ties and unscored rows keep their FUSED relative order, because `sorted` is stable
    #    and the window is already in fused order. Without that, two rows the model scored
    #    equally would order arbitrarily and two identical requests would paginate
    #    differently.
    reranked = sorted(
        range(len(window)),
        key=lambda i: (0 if i in scores else 1, -scores[i] if i in scores else 0),
    )

    deltas = []
    for new_position, old_position in enumerate(reranked):
        if new_position == old_position:
            continue
        deltas.append(
            {
                "id": _identity(window[old_position]),
                # 1-based, because these are positions a person reads off a page, and the
                # sentence the plan is for is "reranked from #14 to #2".
                "from": old_position + 1,
                "to": new_position + 1,
            }
        )

    stage: dict[str, Any] = {
        "requested": True,
        "applied": True,
        "model": model_ref,
        "depth": depth,
        # How far the rerank actually REACHED, which is not the same as the depth: a set
        # shorter than the depth is reranked to its end, and reporting the configured depth
        # would claim rows that do not exist were considered.
        "rerankedThrough": len(window),
        "rowsScored": len(scores),
        "positionDeltas": deltas,
    }
    if elapsed_ms is not None:
        stage["elapsedMs"] = elapsed_ms

    return RerankOutcome(
        rows=tuple([window[i] for i in reranked] + tail),
        stage=stage,
    )
