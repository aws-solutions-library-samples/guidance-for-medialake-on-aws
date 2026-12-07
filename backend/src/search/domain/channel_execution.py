"""Per-channel execution outcomes — the vocabulary of a partial answer.

Fan-out turns one search into N retrievals, and that changes what "no rows" means.
With a single index, an empty result set has exactly one reading: nothing matched.
With several channels it has two, and they are opposites:

* every channel ran and matched nothing — an empty corpus, an honest empty page;
* one channel could not be reached — recall silently halved, while the response still
  looks healthy because the *other* channels returned rows.

This module exists so the second case can never be spelled as the first. Every channel
returns an outcome, an outcome is either ``OK`` or names why it is not, and a caller
cannot read hits out of a channel that failed — there are none to read, and the reason
travels with the row count.

**Why not just let a failed channel contribute an empty list?** Because that is
indistinguishable, at every layer above, from a channel that matched nothing. Fusion
would happily fuse two lists where one is empty for a bad reason, the counts would be
lower and plausible, and the page would render. The entity domain hit the identical
problem one domain over and answered it the same way (``SearchUnavailableError``,
"distinct from *nothing matched*"): identity dedup told "no match" by an unreachable
index mints a duplicate person on every run, silently, and the more content is
processed the worse it gets. A search that quietly loses a channel is the same failure
with a softer blast radius.

**Structural skips are reported, not absent.** A channel with no usable keyword field,
no bound namespace, or an unavailable semantic half never reaches OpenSearch — but it
is still a lane the profile declared and the caller is still owed the fact that it did
not run. The reason differs (configuration, not infrastructure) and the state records
which, because the two have different fixes and different owners.

**If no channel produced a result set, the request errors.** Not an empty page: a page
implies the question was answered. See :func:`require_any_searched`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from domain.profile import Degradation, DegradationKind

# ---------------------------------------------------------------------------
# States and reasons
# ---------------------------------------------------------------------------


class ChannelState(StrEnum):
    """What became of one channel's retrieval.

    ``SKIPPED`` and ``UNAVAILABLE`` are separate states rather than one "did not run"
    because they have different owners: a skip is a profile the tenant's administrator
    must change, an unavailability is an environment an operator must fix. Collapsing
    them would route every report to the wrong person half the time.
    """

    OK = "ok"
    #: Never dispatched — the channel is not structurally runnable.
    SKIPPED = "skipped"
    #: Dispatched (or attempted) and did not return a usable result set.
    UNAVAILABLE = "unavailable"


class ChannelSkipReason(StrEnum):
    """Why a channel was never dispatched. Decided ABOVE the gateway."""

    #: Every keyword field the channel names was dropped by the binding projection.
    NO_USABLE_KEYWORD_FIELD = "noUsableKeywordField"
    #: The channel restricts to namespaces, none of which resolve in this projection.
    NO_BOUND_NAMESPACE = "noBoundNamespace"
    #: A vector channel whose embedding half cannot be resolved or executed.
    SEMANTIC_RETRIEVAL_UNAVAILABLE = "semanticRetrievalUnavailable"
    #: Semantic retrieval was not asked for (the Semantic switch is off), so the vector
    #: lanes did not run. Nothing is wrong; distinct from the reason above, which is.
    SEMANTIC_NOT_REQUESTED = "semanticNotRequested"
    #: The profile retrieves through a provider, so this channel produced no relevance.
    #:
    #: Distinct from the reasons above because nothing is wrong: the operator chose this.
    #: Collapsing it into ``semanticRetrievalUnavailable`` would send an administrator
    #: looking for a broken route or a missing encoder behind a lane that is working
    #: exactly as configured.
    PROVIDER_EXCLUSIVE = "providerExclusive"
    #: A lexical channel kept only to decide which documents the user's filters admit.
    #:
    #: It DID run — the facet counts and the admitted set both come from it — so it is
    #: not "unavailable"; its rows were simply never eligible for ranking.
    CONSTRAINT_ONLY = "constraintOnly"
    #: The request's ``types`` excluded the kind this channel's projection holds.
    #:
    #: Nothing is wrong and the operator configured nothing: the CALLER narrowed the
    #: request (an assets-only browse page asks for ``types: ["asset"]``).
    TYPE_NOT_REQUESTED = "typeNotRequested"


class ChannelFailureReason(StrEnum):
    """Why a dispatched channel produced no usable result set."""

    #: The channel's index or alias does not exist. Under fan-out this is a
    #: provisioning fault, NOT an empty corpus — which is exactly why it is a failure
    #: here and a tolerated empty page in the single-index path.
    INDEX_MISSING = "indexMissing"
    #: OpenSearch returned a per-channel error inside an otherwise successful
    #: multi-search.
    CHANNEL_ERRORED = "channelErrored"
    #: FGAC refused this channel's index while permitting the request as a whole.
    CHANNEL_FORBIDDEN = "channelForbidden"
    #: The multi-search returned fewer responses than requests. Reported rather than
    #: truncated: responses are matched to channels POSITIONALLY, so a short array
    #: means alignment is unproven, and consuming it would attribute one channel's
    #: hits to another — a wrong answer that looks entirely normal.
    RESPONSE_MISSING = "responseMissing"
    #: The whole round trip failed, so no channel has per-channel facts to report.
    TRANSPORT_FAILED = "transportFailed"


#: Reason recorded when a request declares no channel at all.
#:
#: Its own reason because "the profile has no lane to search" is not the same finding as
#: "the lane could not be reached", and a caller that gets a 503 deserves to know which.
NO_CHANNEL_DECLARED = "noChannelDeclared"


# ---------------------------------------------------------------------------
# The outcome
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChannelOutcome:
    """One channel's retrieval: its rows, or the named reason there are none.

    ``documents`` is only ever populated for :attr:`ChannelState.OK`. The constructors
    below are the only sanctioned way to build one, so a failed channel cannot be
    handed rows and an OK channel cannot be handed a reason.
    """

    channel_id: str
    #: The read alias or index this channel targets. Carried for reporting: "which
    #: index was missing" is the first question an operator asks.
    index: str
    state: ChannelState
    reason: str = ""
    detail: str = ""
    #: Rows in the channel's OWN ranked order. Position is rank; nothing else is.
    documents: tuple[dict, ...] = ()
    #: Per-document ``_score``, positionally aligned with :attr:`documents`.
    scores: tuple[float | None, ...] = ()
    #: Per-document sort tuple, positionally aligned with :attr:`documents`. Needed for
    #: field-sort paging, which is per channel because a ``search_after`` cursor is.
    sort_values: tuple[Any, ...] = ()
    aggregations: dict[str, Any] = field(default_factory=dict)
    total: int = 0

    @property
    def searched(self) -> bool:
        """Whether this channel produced a result set — empty or not."""
        return self.state is ChannelState.OK

    def as_plan_entry(self) -> dict[str, Any]:
        """The channel's entry in the search plan.

        ``searched`` is stated as well as ``state`` because it is the question a plan
        reader actually has, and deriving it from a string comparison in every consumer
        is how one consumer gets it backwards.
        """
        return {
            "channelId": self.channel_id,
            "index": self.index,
            "state": self.state.value,
            "searched": self.searched,
            "reason": self.reason or None,
            "detail": self.detail or None,
            "documents": len(self.documents),
            "total": self.total,
        }


def channel_ok(
    channel_id: str,
    index: str,
    *,
    documents: Sequence[dict],
    scores: Sequence[float | None] | None = None,
    sort_values: Sequence[Any] | None = None,
    aggregations: dict[str, Any] | None = None,
    total: int = 0,
) -> ChannelOutcome:
    """A channel that returned a result set. Zero rows is a valid result set."""
    docs = tuple(documents)
    return ChannelOutcome(
        channel_id=channel_id,
        index=index,
        state=ChannelState.OK,
        documents=docs,
        # Padded to the document count so a caller may index either list by position
        # without length-checking both. A ragged pair is the kind of thing that raises
        # IndexError on page 3 of one tenant's corpus and nowhere else.
        scores=_padded(scores, len(docs)),
        sort_values=_padded(sort_values, len(docs)),
        aggregations=dict(aggregations or {}),
        total=total,
    )


def channel_skipped(
    channel_id: str, index: str, *, reason: str, detail: str = ""
) -> ChannelOutcome:
    """A channel that was never dispatched, for a structural reason."""
    return ChannelOutcome(
        channel_id=channel_id,
        index=index,
        state=ChannelState.SKIPPED,
        reason=reason,
        detail=detail,
    )


def channel_unavailable(
    channel_id: str, index: str, *, reason: str, detail: str = ""
) -> ChannelOutcome:
    """A channel that was dispatched and did not come back usable."""
    return ChannelOutcome(
        channel_id=channel_id,
        index=index,
        state=ChannelState.UNAVAILABLE,
        reason=reason,
        detail=detail,
    )


def _padded(values: Sequence[Any] | None, size: int) -> tuple[Any, ...]:
    """``values`` truncated or ``None``-padded to exactly ``size`` entries."""
    items = list(values or ())
    if len(items) < size:
        items.extend([None] * (size - len(items)))
    return tuple(items[:size])


# ---------------------------------------------------------------------------
# Reading a set of outcomes
# ---------------------------------------------------------------------------


class AllChannelsUnavailable(Exception):
    """No channel produced a result set, so the request cannot be answered.

    Raised rather than returning an empty page. An empty page asserts that the question
    was answered and the answer was "nothing" — which is precisely the claim that cannot
    be made when nothing was searched. The distinction is worth an exception type
    because the two responses are byte-identical otherwise, and the wrong one is the
    kind of bug that is only ever noticed by someone wondering why a search that used to
    work now returns nothing.

    Carries every outcome so the response can name each channel and its cause: "search
    is unavailable" alone leaves an operator with nothing to check.
    """

    def __init__(self, outcomes: Sequence[ChannelOutcome]) -> None:
        self.outcomes = tuple(outcomes)
        self.reasons = tuple(o.reason for o in self.outcomes if o.reason)
        detail = (
            ", ".join(f"{o.channel_id}={o.reason or o.state.value}" for o in self.outcomes)
            or NO_CHANNEL_DECLARED
        )
        super().__init__(f"no search channel produced a result set ({detail})")

    def as_dict(self) -> dict[str, Any]:
        """The per-channel breakdown, for the error response body."""
        return {"channels": [o.as_plan_entry() for o in self.outcomes]}


def require_any_searched(outcomes: Sequence[ChannelOutcome]) -> tuple[ChannelOutcome, ...]:
    """Return ``outcomes`` unchanged, or raise if not one of them was searched.

    Also raises on an EMPTY set. A request that resolved no channel has asked a question
    with no possible answer, and answering it with an empty page would report a
    misconfigured profile as an empty corpus.
    """
    resolved = tuple(outcomes)
    if not any(o.searched for o in resolved):
        raise AllChannelsUnavailable(resolved)
    return resolved


def searched_channels(outcomes: Iterable[ChannelOutcome]) -> tuple[ChannelOutcome, ...]:
    """Only the channels that produced a result set, in the order given."""
    return tuple(o for o in outcomes if o.searched)


def is_partial(outcomes: Iterable[ChannelOutcome]) -> bool:
    """Whether any declared channel did not contribute.

    The response says so explicitly. A partial result that does not announce itself is
    the failure this whole module exists to prevent.
    """
    return any(not o.searched for o in outcomes)


#: Skips that follow from what the request ASKED for or how the operator configured the
#: profile. Still reported in the plan, but not shown to the reader as "part of this search
#: could not run": nothing failed, and the zero state used to list "semantic retrieval was
#: not requested" three times under a search the reader had deliberately run keyword-only.
_EXPECTED_SKIPS: frozenset[str] = frozenset(
    {
        ChannelSkipReason.TYPE_NOT_REQUESTED.value,
        ChannelSkipReason.SEMANTIC_NOT_REQUESTED.value,
        ChannelSkipReason.PROVIDER_EXCLUSIVE.value,
        ChannelSkipReason.CONSTRAINT_ONLY.value,
    }
)


def channel_degradations(outcomes: Iterable[ChannelOutcome]) -> tuple[Degradation, ...]:
    """One degradation per channel that did not contribute.

    User-visible, not admin-only, when something actually went wrong: the person reading the
    results is the one drawing conclusions from them, and "some of your library was not
    searched" changes what those conclusions are worth. A skip the request itself asked for
    (:data:`_EXPECTED_SKIPS`) is recorded but not shown.
    """
    return tuple(
        Degradation(
            kind=DegradationKind.CHANNEL_UNAVAILABLE,
            reason=outcome.reason or outcome.state.value,
            channel_id=outcome.channel_id,
            feature="channel",
            detail=outcome.detail
            or (
                f"channel {outcome.channel_id!r} over {outcome.index!r} did not "
                "contribute; these results are partial"
            ),
            user_visible=not (
                outcome.state is ChannelState.SKIPPED and outcome.reason in _EXPECTED_SKIPS
            ),
        )
        for outcome in outcomes
        if not outcome.searched
    )
