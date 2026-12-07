"""Resolve the per-channel fusion weights ONE query will use.

Fusion already accepts per-channel weights — ``rrf(weights=…)`` multiplies a channel's
reciprocal-rank contribution, and ``FusionSettings.channel_weights`` is the profile's
static answer. This module decides which weights a single request actually fuses with,
so that a per-request source (a query-understanding router) can override the profile's
static tuning without either side reaching into the other.

WHY RANK SPACE IS THE ONLY SPACE THIS WORKS IN
----------------------------------------------
``FusionSettings`` already argues it: a weight in score space "would depend on how the
two channels' scores happen to be scaled, which is exactly what fusion exists to stop
mattering." A lexical channel's BM25 score has no theoretical ceiling while a vector
channel's cosine similarity does, so score-space weighting has to normalize BM25
against the *observed* maximum — which is page-dependent, so the same document
normalizes differently depending on what else came back. Rank space has no such
problem: a rank is a rank. Everything here therefore produces multipliers for
``rrf()`` and nothing else.

WHAT THIS DELIBERATELY DOES NOT DO
----------------------------------
**No floor.** An earlier design dropped any weight below 0.05 as "the model saying not
this channel with rounding noise". That reasoning is about a *model's* calibration, not
about fusion, and it does not survive the move to rank space: a small multiplier still
contributes a real, bounded amount, so discarding it throws away usable signal to
protect against a problem rank space does not have. A zero is honoured as written —
explicit suppression — and only a NEGATIVE weight is refused, because it would invert
the contribution and silently reorder the whole list.

**No retrieval gating.** Weights order results; they never decide what was retrieved.
A down-weighted channel keeps its full ``retrieve_depth``. Coupling the two would let a
mistaken weight lose documents rather than merely rank them badly, and nothing
downstream could recover them.

"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from domain.profile import Degradation, DegradationKind

__all__ = [
    "MIN_ROUTABLE_CHANNELS",
    "WEIGHT_SOURCE_EVEN",
    "WEIGHT_SOURCE_PROFILE",
    "WEIGHT_SOURCE_ROUTER",
    "WEIGHT_SOURCE_ROUTER_PRIOR",
    "ChannelWeighting",
    "is_routable",
    "resolve_channel_weights",
]

#: Per-request weights came from a query-understanding source and were applied.
WEIGHT_SOURCE_ROUTER = "router"
#: The router's weights multiplied by the profile's ``channel_weights`` prior
#: (``fusion.routingMode: multiply``), rescaled to mean 1.0.
WEIGHT_SOURCE_ROUTER_PRIOR = "router×profile"
#: The profile's own static ``channel_weights`` were applied.
WEIGHT_SOURCE_PROFILE = "profile"
#: Nothing weighted anything — every channel contributes equally.
WEIGHT_SOURCE_EVEN = "even"

#: Below this many channels, weighting cannot change the ordering, so a per-request
#: source is not consulted at all.
#:
#: RRF over one ranked list IS that list: a single channel's multiplier scales every
#: row by the same factor and cancels out of the comparison. So a one-channel profile
#: must not pay for routing — not as an optimization, but because the answer is
#: knowable without asking.
MIN_ROUTABLE_CHANNELS = 2

#: Reported when routing was skipped because the profile cannot benefit from it.
SKIPPED_SINGLE_CHANNEL = "singleChannel"
#: Reported when a per-request source was consulted and returned nothing usable.
SKIPPED_NO_USABLE_WEIGHTS = "noUsableWeights"


@dataclass(frozen=True)
class ChannelWeighting:
    """The weights one query fuses with, and where they came from."""

    #: Channel id → multiplier, for every channel that is fusing. Complete rather than
    #: sparse: ``rrf`` treats an absent key as 1.0, and a reader comparing two requests
    #: cannot tell "unweighted" from "not considered" unless every channel is present.
    weights: dict[str, float]
    source: str
    degradations: tuple[Degradation, ...] = ()
    #: Why a per-request source was not applied, when it was not. ``None`` when it was.
    skipped_reason: str | None = None
    #: Weights naming a channel this profile does not fuse. Kept for the plan even
    #: though each also produces a degradation, so the report is readable without
    #: cross-referencing.
    unknown_channels: tuple[str, ...] = field(default_factory=tuple)

    def as_plan_entry(self) -> dict[str, Any]:
        """The fusion-plan fragment describing this decision.

        Merged over ``FusionSettings.as_dict()`` by the caller, so ``channelWeights``
        reports what was USED rather than what the profile stored — two profiles whose
        stored weights match can still fuse differently, and a plan that showed only
        the stored value would make that undiagnosable.
        """
        entry: dict[str, Any] = {
            "channelWeights": dict(self.weights),
            "weightSource": self.source,
        }
        if self.skipped_reason is not None:
            entry["weightSkippedReason"] = self.skipped_reason
        if self.unknown_channels:
            entry["weightUnknownChannels"] = list(self.unknown_channels)
        return entry


def is_routable(channel_ids: Sequence[str]) -> bool:
    """Whether weighting can change this request's ordering at all.

    The caller uses this to decide whether to CONSULT a per-request source, which is
    the expensive part — an intent router is a model invocation. :func:`resolve_channel_weights`
    applies the same test again so a caller that skips the check cannot produce a
    weighting the ordering will not reflect.
    """
    return len(set(channel_ids)) >= MIN_ROUTABLE_CHANNELS


def _profile_weighting(
    declared: list[str],
    profile_weights: Mapping[str, float],
    *,
    degradations: tuple[Degradation, ...] = (),
    unknown: tuple[str, ...] = (),
    skipped_reason: str | None = None,
) -> ChannelWeighting:
    """Fall back to the profile's static weights, or to even when it has none."""
    weights = {cid: float(profile_weights.get(cid, 1.0)) for cid in declared}
    source = WEIGHT_SOURCE_PROFILE if profile_weights else WEIGHT_SOURCE_EVEN
    return ChannelWeighting(
        weights=weights,
        source=source,
        degradations=degradations,
        skipped_reason=skipped_reason,
        unknown_channels=unknown,
    )


def resolve_channel_weights(
    *,
    channel_ids: Sequence[str],
    profile_weights: Mapping[str, float] | None = None,
    router_weights: Mapping[str, float] | None = None,
    multiply_prior: bool = False,
) -> ChannelWeighting:
    """Decide the multipliers for ``rrf(weights=…)``.

    Args:
        channel_ids: The channels that are fusing, in profile order. Order is not used
            here, but it is the caller's fusion order and passing the same sequence
            keeps the plan's weight map readable against the channel report.
        profile_weights: ``FusionSettings.channel_weights`` — the static tuning, and
            the fallback for any channel a per-request source did not weight.
        router_weights: Per-request weights, or ``None`` for "nothing to apply".
        multiply_prior: ``fusion.routingMode: multiply``. The router's (rescaled) weights
            are multiplied by ``profile_weights`` — the prior — and rescaled again to mean
            1.0 over the routed channels. Without it the router's weights REPLACE the
            profile's for every channel the router weighted.

    Returns:
        A complete weight map plus the provenance the plan reports.

    Never raises: an unusable per-request weight set degrades to the profile's static
    weights, which is a correct hybrid search rather than an error.
    """
    profile_weights = profile_weights or {}
    # Dedupe while preserving the caller's order — two channels cannot share an id, but
    # a caller assembling the list from several sources could repeat one, and a repeat
    # would otherwise be silently counted twice in the mean below.
    declared = list(dict.fromkeys(channel_ids))

    if not router_weights:
        return _profile_weighting(declared, profile_weights)

    if not is_routable(declared):
        return _profile_weighting(declared, profile_weights, skipped_reason=SKIPPED_SINGLE_CHANNEL)

    known = set(declared)
    usable: dict[str, float] = {}
    unknown: list[str] = []
    degradations: list[Degradation] = []

    for channel_id, raw in router_weights.items():
        if channel_id not in known:
            # Mirrors the publish-time `channelWeightUnknownChannel` gate, but degrades
            # instead of blocking: this arrives per request, and refusing the whole
            # search over one stale channel name would trade a good ordering for none.
            unknown.append(channel_id)
            degradations.append(
                Degradation(
                    kind=DegradationKind.STRATEGY_UNAVAILABLE,
                    reason="channelWeightUnknownChannel",
                    channel_id=channel_id,
                    feature="fusion",
                    detail=(
                        f"a per-request weight names channel {channel_id!r}, which this "
                        "profile does not fuse, so the weight was dropped rather than "
                        "applied to a channel it was not measured against"
                    ),
                )
            )
            continue
        weight = _finite_non_negative(raw)
        if weight is None:
            degradations.append(
                Degradation(
                    kind=DegradationKind.STRATEGY_UNAVAILABLE,
                    reason="channelWeightNotUsable",
                    channel_id=channel_id,
                    feature="fusion",
                    detail=(
                        f"a per-request weight for channel {channel_id!r} was not a "
                        "finite non-negative number, so it was dropped; a negative "
                        "multiplier would invert that channel's contribution"
                    ),
                )
            )
            continue
        usable[channel_id] = weight

    if not usable:
        return _profile_weighting(
            declared,
            profile_weights,
            degradations=tuple(degradations),
            unknown=tuple(unknown),
            skipped_reason=SKIPPED_NO_USABLE_WEIGHTS,
        )

    total = sum(usable.values())
    if total <= 0:
        # Every usable weight is zero. Honouring that would flatten the weighted
        # channels to no contribution while unweighted ones kept 1.0 — an ordering the
        # source did not ask for. "Suppress everything I weighted" is not a ranking.
        return _profile_weighting(
            declared,
            profile_weights,
            degradations=tuple(degradations),
            unknown=tuple(unknown),
            skipped_reason=SKIPPED_NO_USABLE_WEIGHTS,
        )

    # Rescale so the weighted channels average 1.0.
    #
    # This is what keeps "a channel the source did not weight is UNWEIGHTED" true. A
    # router answering {prose: 0.7, identifier: 0.3} alongside a third channel it said
    # nothing about would, taken literally, leave that third channel on 1.0 —
    # out-weighing both channels the router actually ranked. Centring the weighted set
    # on 1.0 puts the unweighted channel where it belongs: neutral, between them.
    #
    # Ordering within the weighted set is untouched, because RRF is invariant to a
    # positive scale applied to every weight.
    scale = len(usable) / total
    weights = {cid: value * scale for cid, value in usable.items()}
    source = WEIGHT_SOURCE_ROUTER
    if multiply_prior:
        # The prior multiplies every ROUTED channel, then the routed set is centred on 1.0
        # again, so an unrouted channel stays where the profile put it and the prior can
        # only reshape the router's answer, never inflate the routed set as a whole.
        prior = {cid: weights[cid] * float(profile_weights.get(cid, 1.0)) for cid in weights}
        prior_total = sum(prior.values())
        if prior_total > 0:
            rescale = len(prior) / prior_total
            weights = {cid: value * rescale for cid, value in prior.items()}
            source = WEIGHT_SOURCE_ROUTER_PRIOR
    for channel_id in declared:
        if channel_id not in weights:
            weights[channel_id] = float(profile_weights.get(channel_id, 1.0))

    return ChannelWeighting(
        weights={cid: weights[cid] for cid in declared},
        source=source,
        degradations=tuple(degradations),
        unknown_channels=tuple(unknown),
    )


def _finite_non_negative(value: Any) -> float | None:
    """``value`` as a usable multiplier, or ``None``.

    ``bool`` is rejected explicitly: it is an ``int`` in Python, so a stray ``True``
    would otherwise read as the weight 1.0 — a plausible value that silently means
    something the source never said.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")) or number < 0:
        return None
    return number
