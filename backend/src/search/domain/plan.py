"""The Search Plan — the explainable, editable account of what a query did.

Every response carries a plan. Its job is to make the system's interpretation
*visible*, because the failure mode this whole feature exists to remove is a
query that looks like it worked: a facet rendered against nothing, a sort option
silently ignored, a hybrid profile quietly returning keyword-only results.

The plan therefore separates three things:

* what the user typed and how it was interpreted (``original_text``,
  ``keyword_plan.parsed_query.display``),
* what filters are active, each tagged with whether the USER may edit or remove
  it (``applied_filters``) — tenant and lifecycle filters are neither,
* what was DROPPED and why (``degradations``), each naming a field.

Counts are computed AFTER the authorization filter, so ``total``
and facet bucket counts never leak the cardinality of documents the caller
cannot see.

This module is pure: no AWS imports, no I/O.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from domain.grammar import ParsedQuery
from domain.profile import Degradation

__all__ = [
    "FilterSource",
    "AppliedFilter",
    "KeywordPlan",
    "SearchPlan",
]


class FilterSource(StrEnum):
    """Where a filter came from — decides whether the user may touch it."""

    #: The caller explicitly selected it (a facet chip).
    USER = "user"
    #: Parsed out of the query text (a natural-language date, say).
    INTERPRETED = "interpreted"
    #: Fixed by the profile's configuration.
    PROFILE = "profile"
    #: Tenant isolation / lifecycle. NEVER user-editable.
    SYSTEM = "system"


@dataclass(frozen=True)
class AppliedFilter:
    """One active filter, with its editability contract.

    ``editable``/``removable`` default to False so a filter is locked unless it
    is explicitly opened up. Getting this backwards would let a user strip the
    tenant filter from the UI.
    """

    filter_id: str
    field_id: str
    label: str
    operator: str
    value: object
    display_value: str = ""
    source: FilterSource = FilterSource.SYSTEM
    editable: bool = False
    removable: bool = False

    def as_dict(self) -> dict:
        return {
            "filterId": self.filter_id,
            "fieldId": self.field_id,
            "label": self.label,
            "operator": self.operator,
            "value": self.value,
            "displayValue": self.display_value or str(self.value),
            "source": self.source.value,
            "editable": self.editable,
            "removable": self.removable,
        }


@dataclass(frozen=True)
class KeywordPlan:
    """How the free-text half of the query was built."""

    parsed_query: ParsedQuery
    field_boosts: tuple[tuple[str, float], ...] = ()

    def as_dict(self) -> dict:
        return {
            "parsedQuery": self.parsed_query.as_dict(),
            "fieldBoosts": [
                {"fieldId": field_id, "boost": boost} for field_id, boost in self.field_boosts
            ],
        }


@dataclass
class SearchPlan:
    """The complete, user-facing account of one search.

    Mutable by construction: the gateway builds it incrementally while
    assembling the query, then freezes it into the response.
    """

    profile_id: str
    profile_revision: int
    profile_status: str
    #: The profile's retrieval mode (``keyword`` | ``hybrid`` | ``embedding``).
    search_mode: str
    #: Whether the CALLER asked for semantic retrieval (the search bar's toggle).
    semantic_requested: bool = False
    #: Whether it actually ran. The pair is reported rather than just the outcome,
    #: because "I turned Semantic on and the results are the same" has no other
    #: evidence anywhere in the response — and a request that silently degrades to
    #: keyword while the switch reads ON is the exact deception this plan exists to
    #: prevent. The accompanying degradation says WHY.
    semantic_applied: bool = False
    original_text: str = ""
    keyword_plan: KeywordPlan | None = None
    applied_filters: list[AppliedFilter] = field(default_factory=list)
    degradations: list[Degradation] = field(default_factory=list)
    #: Physical projection actually queried — recorded for support, and NOT
    #: user-editable (physical index selection is never exposed as a
    #: control, but hiding it entirely makes incidents unexplainable).
    projection: str = ""
    projection_revision: int = 0
    #: One entry per declared retrieval channel, in the profile's channel order —
    #: ``ChannelOutcome.as_plan_entry()``. Every declared channel appears, including the
    #: ones that did not run: a channel absent from the plan is indistinguishable from a
    #: channel that was never declared, so a lane silently dropping out of retrieval
    #: would look like a profile that never had it.
    channels: list[dict] = field(default_factory=list)
    #: The ranked keys each channel contributed to fusion, when an operator has turned
    #: capture on. One entry per FUSING channel: ``channelId``, ``kind``, ``projection``,
    #: ``representationIds`` and ``rankedKeys`` in rank order.
    #:
    #: Empty by default, and OMITTED from ``as_dict()`` when empty rather than emitted as
    #: an empty list — so with capture off the response is byte-identical to one from
    #: before this field existed, and no consumer has to be taught about it.
    #:
    #: This is the one thing fusion computes that nothing else keeps. ``FusedRow.ranks``
    #: holds it transiently and ``ResultRow`` drops it, so without capture the per-channel
    #: ordering cannot be recovered from the response, the cached result set, or a replay —
    #: which is what made an offline evaluation of a fusion change impossible to assemble.
    #:
    #: Safe to expose because these keys come from hits already retrieved through
    #: ``_access_filters``: tenant- and lifecycle-filtered at the OpenSearch query, not
    #: after fusion. What it does reveal is retrieval DEPTH and per-channel ORDER, which
    #: is the diagnostic intent and the reason it is operator-gated rather than a request
    #: parameter.
    channel_ranks: list[dict] = field(default_factory=list)
    #: The fused order before the diversity cap, rendered like ``channel_ranks`` keys and
    #: captured alongside them — the served answer a replay must reproduce.
    fused_keys: list[str] = field(default_factory=list)
    #: What the per-asset diversity cap did, or why it did not run.
    #:
    #: Reported even when it did NOT run. A cap the operator configured that silently
    #: suppresses nothing is indistinguishable from a corpus that happened to be diverse,
    #: and the two lead to opposite next actions.
    diversity: dict = field(default_factory=dict)
    #: The fusion settings that produced this ordering, and how many rows it produced.
    #:
    #: The SETTINGS travel with the result, not just the outcome. A hybrid ordering is
    #: otherwise unfalsifiable: two profiles with different `rrf_k` or different channel
    #: weights return differently-ordered rows that are equally plausible, and nothing in
    #: the response says which numbers were in force. `rowsFused` is the count BEFORE the
    #: diversity cap, so `rowsFused` minus `diversity.rowsSuppressed` accounts for the
    #: ordering's length rather than leaving it to be inferred.
    fusion: dict = field(default_factory=dict)
    #: What the request's ``filters.entities`` did, or why it did nothing (2).
    #: ``{"ids", "typeIds", "assetCombination", "linkDepth", "appliedToChannels"}``.
    #: Reported whenever a selection was sent, including under ``assetCombination: none`` —
    #: a selection that changed nothing must say so, or the reader cannot tell "no linked
    #: media" from "this profile does not narrow media".
    entity_filter: dict = field(default_factory=dict)
    #: What the rerank stage did, or why it did not run.
    #:
    #: Reported as a STAGE — the model, the depth, and each row's pre/post position — because
    #: a cross-encoder score does not decompose into field boosts the way everything else in
    #: this plan does. "Reranked from #14 to #2 by model X" is checkable against the page; a
    #: synthesized field-boost breakdown would be a fiction in the shape of an explanation.
    rerank: dict = field(default_factory=dict)
    #: What a post-fusion FIELD ORDER did, or why it did not run.
    #:
    #: Set only on the semantic + field-sort path, where the requested order cannot be
    #: delegated to the index (a vector lane has no sort value to merge on) and is applied to
    #: the fused window instead — see :mod:`domain.field_order`.
    #:
    #: ``boundedAt`` is the part a caller must be able to read: this is a correct order over
    #: the ``fusion.depth`` most relevant rows, not over the corpus. Reporting the order
    #: without its bound would let "oldest first" be mistaken for the oldest asset that
    #: matched, which it is not.
    field_order: dict = field(default_factory=dict)
    #: Which pagination regime served this page, and its regime-specific facts.
    #:
    #: Named because the two regimes have genuinely different guarantees and a caller
    #: cannot tell them apart from a page of rows: one is bounded, cached and reorders
    #: nothing between pages; the other is unbounded, uncached, and cannot run the merge or
    #: the diversity cap at all. A client that treats a bounded set as unbounded pages into
    #: a named refusal it did not expect.
    pagination: dict = field(default_factory=dict)
    #: Whether some declared channel did not contribute, so these results are a SUBSET
    #: of what the profile describes. Stated as its own fact rather than left to be
    #: inferred from the channel list, because the inference ("did any entry say
    #: skipped?") is the kind every consumer has to redo and one gets backwards.
    partial: bool = False
    #: Wall time per phase (``domain.phase_timings``), set just before the response is built.
    #: Absent when not recorded, like the other additive fields.
    timings: dict = field(default_factory=dict)

    def add_filter(self, applied: AppliedFilter) -> None:
        self.applied_filters.append(applied)

    def add_degradation(self, degradation: Degradation) -> None:
        self.degradations.append(degradation)

    def extend_degradations(self, degradations) -> None:
        self.degradations.extend(degradations)

    @property
    def remaining_text(self) -> str:
        """The query text left after interpreted filters were extracted.

        No filters are extracted from text yet, so this equals the original. It
        exists in the contract now so the frontend need not change shape when
        inline interpretation lands.
        """
        return self.original_text

    @property
    def is_degraded(self) -> bool:
        return bool(self.degradations)

    def user_visible_degradations(self) -> list[Degradation]:
        """Only degradations a normal user should be shown.

        Admins get the full list via the coverage/dependency report; a normal
        user sees a concise signal ONLY when it affects a selected filter, a
        visible command, or otherwise-expected behaviour.
        """
        return [d for d in self.degradations if d.user_visible]

    def as_dict(self) -> dict:
        payload = {
            "profile": {
                "profileId": self.profile_id,
                "revision": self.profile_revision,
                "status": self.profile_status,
            },
            "searchMode": self.search_mode,
            "semantic": {
                "requested": self.semantic_requested,
                "applied": self.semantic_applied,
            },
            "originalText": self.original_text,
            "remainingText": self.remaining_text,
            "keywordPlan": self.keyword_plan.as_dict() if self.keyword_plan else None,
            "appliedFilters": [f.as_dict() for f in self.applied_filters],
            "degradations": [d.as_dict() for d in self.degradations],
            "projection": {
                "projectionId": self.projection,
                "revision": self.projection_revision,
            },
            "channels": list(self.channels),
            "diversity": dict(self.diversity),
            "fusion": dict(self.fusion),
            "rerank": dict(self.rerank),
            "pagination": dict(self.pagination),
            "partial": self.partial,
        }
        if self.entity_filter:
            payload["entityFilter"] = dict(self.entity_filter)
        # Additive ONLY when populated. An always-present empty list would change the
        # response shape for every existing consumer to carry a field that is almost
        # always empty; absent-when-off keeps capture invisible until an operator asks.
        if self.channel_ranks:
            payload["channelRanks"] = [dict(entry) for entry in self.channel_ranks]
        if self.fused_keys:
            payload["fusedKeys"] = list(self.fused_keys)
        # Same additive rule: only the semantic + field-sort path sets this, and every other
        # search would otherwise gain an empty object describing a stage that did not run.
        if self.field_order:
            payload["fieldOrder"] = dict(self.field_order)
        if self.timings:
            payload["timings"] = dict(self.timings)
        return payload
