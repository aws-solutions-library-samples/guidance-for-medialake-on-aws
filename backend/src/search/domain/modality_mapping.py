"""Map the intent router's modality weights onto a profile's own channels.

This module is where profile-awareness lives, and it exists because the router cannot be
profile-aware itself. The model is a LoRA fine-tune distilled to emit weights over exactly
four modalities — ``visual``, ``audio``, ``transcription``, ``metadata`` — so its vocabulary
is fixed by its training data. Channel ids vary per tenant, per profile. You cannot fine-tune
against those.

An earlier iteration tried: it passed a profile's channels and their operator-authored
descriptions into the prompt and asked for a weight per channel. Measured over 12 queries it
scored at CHANCE, and it could not have been otherwise — the model was being asked to reason
about arbitrary prose it had never been trained on. Splitting the problem is what makes both
halves tractable: the model answers a fixed question it was trained on, and this module
answers the tenant-specific one, deterministically, with no model at all.

HOW A CHANNEL'S MODALITY IS DERIVED
-----------------------------------
Derived, never configured. ``SearchChannel`` already carries everything needed, so there is no
new profile field to author and no migration:

* A **vector** channel declares ``representation_ids`` — the repo's existing vocabulary for
  "which aspect of the source was embedded" (``indexes.domain.taxonomy.Representation``).
  That axis is already almost exactly the router's: ``visual``, ``audio``, ``speech``,
  ``text``. The only translation is ``speech`` → ``transcription``.
* A **lexical** channel declares a ``projection``, and a projection determines what text it
  searches: segment text is transcript phrases, asset text is titles and tags, entity text is
  names.

Adding a stored ``modality`` field to ``SearchChannel`` was rejected. It would be a second
source of truth for something both kinds of channel already determine, and the failure mode is
the bad one: a profile whose stored modality disagreed with its projection would be weighted
against content it does not search, silently.

WHY AN UNMAPPABLE CHANNEL IS NEUTRAL, NOT ZERO
----------------------------------------------
A channel this module cannot classify keeps a weight of 1.0 and produces a degradation. The
alternative — dropping it to 0 — would remove a working channel from the ordering because
*this mapping table* is incomplete, which turns a gap in a lookup into missing results. Left
neutral, an unmapped channel fuses exactly as it would have without a router.

"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from domain.profile import Degradation, DegradationKind, SearchChannel

__all__ = [
    "MODALITY_AUDIO",
    "MODALITY_METADATA",
    "MODALITY_TRANSCRIPTION",
    "MODALITY_VISUAL",
    "ROUTER_MODALITIES",
    "ModalityMapping",
    "channel_modalities",
    "channel_weights_from_modalities",
]

MODALITY_VISUAL: Final = "visual"
MODALITY_AUDIO: Final = "audio"
MODALITY_TRANSCRIPTION: Final = "transcription"
MODALITY_METADATA: Final = "metadata"

#: The router's vocabulary. Mirrors ``constants.ROUTER_MODALITIES`` in the CDK layer and
#: ``routing.MODALITIES`` in the router image; a test asserts the three agree. Three copies
#: because none of the layers can import the others — CDK cannot import a Lambda layer, and
#: the container image is built from a separate source tree.
ROUTER_MODALITIES: Final[tuple[str, ...]] = (
    MODALITY_VISUAL,
    MODALITY_AUDIO,
    MODALITY_TRANSCRIPTION,
    MODALITY_METADATA,
)

#: ``Representation`` → router modality, for VECTOR channels.
#:
#: ``speech`` → ``transcription`` is the only rename, and the distinction it preserves is real:
#: the taxonomy separates ``speech`` from ``audio`` because "a speech encoder discards timbre
#: that an audio encoder keeps", which is exactly the difference between the router's
#: "what was said" and "what it sounded like".
#:
#: ``text`` is DELIBERATELY ABSENT, and that is the whole reason this table is no longer
#: consulted alone — see :data:`_TEXT_REPRESENTATION` and :func:`channel_modalities`. A
#: ``text`` vector means "language content", which the index taxonomy defines as covering
#: "transcript text, captions, metadata, description" — four things that split across two
#: DIFFERENT router modalities. Resolving it needs the index's ``modality`` as well.
_REPRESENTATION_TO_MODALITY: Final[dict[str, str]] = {
    "visual": MODALITY_VISUAL,
    "audio": MODALITY_AUDIO,
    "speech": MODALITY_TRANSCRIPTION,
}

#: The representation whose router modality depends on WHAT WAS EMBEDDED, not just how.
_TEXT_REPRESENTATION: Final = "text"

#: A joint space, where a text query retrieves visual/audio content directly.
_MULTIMODAL_REPRESENTATION: Final = "multimodal"

#: Source modalities whose ``text`` vectors are a TRANSCRIPT OF THE MEDIA.
#:
#: This is the distinction that a representation-only lookup could not make, and getting it
#: wrong is not cosmetic. The registry declares ``vidx-video-text-segment`` as
#: "Video · Transcript · Segment" with ``modality: video, representation: text`` — a Marengo
#: clip vector of what was SAID in the video. Mapped on representation alone it landed on
#: ``metadata``, so a query the router scored as transcription-heavy ("who said we should
#: delay the launch") weighted the spoken-word lane as though it were titles and tags.
#:
#: Meanwhile ``vidx-text-asset`` is ``modality: text, representation: text`` — a text
#: DOCUMENT's own language content, which really is metadata. Same representation, opposite
#: answer, and the modality is the only thing that separates them.
#:
#: Note this is NOT the same judgement as ``speech`` → ``transcription``: that one is about
#: the ENCODER (a speech encoder's space), this one is about the SUBJECT (whose words these
#: are). An AV asset's text vectors are its transcript however they were encoded.
_TRANSCRIBED_SOURCE_MODALITIES: Final[frozenset[str]] = frozenset({"video", "audio"})

#: Projection → router modality, for LEXICAL channels.
#:
#: ``segment`` is ``transcription`` and not ``metadata`` even though the retrieval is
#: lexical: the router's axis is what the CONTENT is, not how it is matched. A BM25 query over
#: transcript phrases is still answering "what was said", and weighting it as metadata would
#: put the spoken-word channel on the same footing as titles for a query that quotes speech.
#:
#: ``entity`` is ``metadata`` because the router's prompt places people explicitly
#: under that key ("titles, tags, people, descriptions"). That is a property of the adapter's
#: training, not a judgement available to change here — an entity channel weighted as
#: something else would be weighted against a modality the model never associates with names.
_PROJECTION_TO_MODALITY: Final[dict[str, str]] = {
    "asset": MODALITY_METADATA,
    "segment": MODALITY_TRANSCRIPTION,
    "entity": MODALITY_METADATA,
}


class ModalityMapping:
    """The result of mapping modality weights onto channels."""

    __slots__ = ("degradations", "reasoning", "weights")

    def __init__(
        self,
        weights: dict[str, float],
        degradations: tuple[Degradation, ...] = (),
        reasoning: str | None = None,
    ) -> None:
        self.weights = weights
        self.degradations = degradations
        #: The router's own free-text explanation, carried through for the search plan.
        self.reasoning = reasoning

    def __repr__(self) -> str:  # pragma: no cover — debugging aid
        return f"ModalityMapping(weights={self.weights!r}, reasoning={self.reasoning!r})"


def channel_modalities(channel: SearchChannel) -> tuple[str, ...]:
    """The router modalities a channel can answer, in canonical order.

    A vector channel may declare several representations, so it can answer several
    modalities — a joint visual+text index is one channel serving two. Returns an empty tuple
    when nothing about the channel identifies a modality, which the caller treats as neutral
    rather than as zero.

    **A vector channel is resolved from the INDEX it is pinned to**, using the two facts the
    index registry declares about every vector index: its ``modality`` (what the source media
    is) and its ``representation`` (which aspect of it was embedded). Neither alone is
    sufficient — ``representation: text`` is a transcript on a video index and metadata on a
    text index, and ``modality: video`` covers the visual, audio and transcript lanes
    simultaneously. The pair is what identifies a vector space, which is also exactly why the
    registry keys indexes on it.
    """
    if channel.is_vector:
        mapped: set[str] = set()
        transcribed_source = bool(_TRANSCRIBED_SOURCE_MODALITIES.intersection(channel.modalities))

        for representation in channel.representation_ids:
            if representation == _TEXT_REPRESENTATION:
                # The one representation that needs the modality to disambiguate.
                mapped.add(MODALITY_TRANSCRIPTION if transcribed_source else MODALITY_METADATA)
            elif representation == _MULTIMODAL_REPRESENTATION:
                # A joint space answers any of the CONTENT modalities, and the caller takes
                # the MAX of them — "it can answer any of them, so it is as useful as its
                # best". ``metadata`` is excluded deliberately: a fused clip vector encodes
                # what is in the media, never the asset's title, tags or description, so
                # letting it claim metadata would make it immune to a router answer that
                # asked for titles.
                mapped.update((MODALITY_VISUAL, MODALITY_AUDIO, MODALITY_TRANSCRIPTION))
            elif representation in _REPRESENTATION_TO_MODALITY:
                mapped.add(_REPRESENTATION_TO_MODALITY[representation])

        return tuple(m for m in ROUTER_MODALITIES if m in mapped)

    if channel.is_provider:
        # A Bedrock managed KB over Marengo is one joint space across what is IN the
        # media — visual, audio, speech — never the asset's title or tags, so metadata is
        # excluded for the same reason as the multimodal representation above. A channel
        # that narrows its `modalities` (the KB-side file-type filter) narrows here too.
        declared = {m.lower() for m in channel.modalities}
        if not declared:
            return (MODALITY_VISUAL, MODALITY_AUDIO, MODALITY_TRANSCRIPTION)
        mapped: set[str] = set()
        if declared & {"video", "image"}:
            mapped.add(MODALITY_VISUAL)
        if "video" in declared:
            mapped.update((MODALITY_AUDIO, MODALITY_TRANSCRIPTION))
        if "audio" in declared:
            mapped.update((MODALITY_AUDIO, MODALITY_TRANSCRIPTION))
        return tuple(m for m in ROUTER_MODALITIES if m in mapped)

    modality = _PROJECTION_TO_MODALITY.get(channel.projection)
    return (modality,) if modality else ()


def channel_weights_from_modalities(
    modality_weights: Mapping[str, float],
    channels: Sequence[SearchChannel],
    *,
    reasoning: str | None = None,
) -> ModalityMapping:
    """Turn four modality weights into a weight per channel.

    Args:
        modality_weights: The router's answer. Missing keys are treated as unweighted rather
            than as zero, so a partial answer cannot silently suppress a channel.
        channels: The channels that are FUSING, in fusion order. Not the profile's declared
            channels — a channel that retrieved nothing must not be weighted, because the
            weight would be attached to a ranked list that was never received.
        reasoning: The router's explanation, carried through to the plan.

    Returns:
        A weight per channel plus any degradations. The weights are NOT rescaled here;
        ``channel_weighting.resolve_channel_weights`` normalises them to a mean of 1.0, which
        is the one place that decision belongs.

    A channel serving several modalities takes the MAXIMUM of their weights, not the sum or
    the mean. It can answer any of them, so it is as useful as its best — summing would make a
    two-representation channel out-weigh two single-representation ones that together cover
    the same ground, purely for being packaged as one index.
    """
    weights: dict[str, float] = {}
    degradations: list[Degradation] = []
    unmapped: list[str] = []

    for channel in channels:
        modalities = channel_modalities(channel)
        if not modalities:
            unmapped.append(channel.channel_id)
            # Neutral, not zero — see the module docstring.
            weights[channel.channel_id] = 1.0
            degradations.append(
                Degradation(
                    kind=DegradationKind.STRATEGY_UNAVAILABLE,
                    reason="channelModalityUnknown",
                    channel_id=channel.channel_id,
                    feature="fusion",
                    detail=(
                        f"channel {channel.channel_id!r} declares neither a known "
                        f"representation nor a known projection ({channel.projection!r}), so "
                        "the router's modality weights could not be applied to it; it fuses "
                        "at the neutral weight instead of being suppressed"
                    ),
                    user_visible=False,
                )
            )
            continue

        applicable = [modality_weights[m] for m in modalities if m in modality_weights]
        if not applicable:
            # The router answered, but not about any modality this channel serves. Neutral for
            # the same reason as above: the channel is fine, the answer just did not cover it.
            weights[channel.channel_id] = 1.0
            continue
        weights[channel.channel_id] = max(applicable)

    if unmapped:
        # One aggregate line as well as the per-channel degradations, because an operator
        # reading a plan wants "which channels went unweighted" as a set, not as a scan.
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="modalityMappingIncomplete",
                feature="fusion",
                detail=(
                    f"{len(unmapped)} of {len(channels)} fusing channels could not be mapped "
                    f"to a router modality ({sorted(unmapped)}); they fuse at the neutral "
                    "weight, so the router's answer ordered only the channels it could reach"
                ),
                user_visible=False,
            )
        )

    return ModalityMapping(
        weights=weights,
        degradations=tuple(degradations),
        reasoning=reasoning,
    )
