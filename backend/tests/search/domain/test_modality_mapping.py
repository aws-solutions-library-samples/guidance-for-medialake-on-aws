"""Mapping the router's four modalities onto a profile's own channels.

This module is where profile-awareness lives, and the reason it exists is a measurement: the
router cannot be profile-aware itself. Its vocabulary is fixed by the adapter's training data,
so an iteration that passed a profile's channels and their descriptions into the prompt scored
at CHANCE over 12 queries. Splitting the problem is what makes both halves tractable — the
model answers a fixed question it was trained on, and this module answers the tenant-specific
one with no model at all.

What is worth asserting here is the three things that fail silently:

* **Derivation from existing fields.** ``SearchChannel`` already carries ``representation_ids``
  and ``projection``; a stored ``modality`` would be a second source of truth that could
  disagree with what a channel actually searches.
* **An unmappable channel is NEUTRAL, not zero.** Dropping it to zero would remove a working
  channel from the ordering because a lookup table is incomplete — turning a gap in this file
  into missing results.
* **``speech`` is ``transcription``, and ``segment`` is too.** The router's axis is what
  the CONTENT is, not how it is matched, so a lexical channel over transcript phrases belongs
  with spoken words and not with titles.

"""

from __future__ import annotations

import pytest
from domain.modality_mapping import (
    MODALITY_AUDIO,
    MODALITY_METADATA,
    MODALITY_TRANSCRIPTION,
    MODALITY_VISUAL,
    ROUTER_MODALITIES,
    channel_modalities,
    channel_weights_from_modalities,
)
from domain.profile import ChannelKind, SearchChannel

#: A router answer favouring the visual modality, in the shape the measured model emits —
#: including NOT summing to 1.0, which is what real generations do (observed 0.70 to 1.00).
VISUAL_QUERY = {"visual": 0.7, "audio": 0.0, "transcription": 0.0, "metadata": 0.2}
SPOKEN_QUERY = {"visual": 0.2, "audio": 0.1, "transcription": 0.5, "metadata": 0.2}


def _lexical(channel_id: str, projection: str) -> SearchChannel:
    return SearchChannel(channel_id=channel_id, projection=projection)


def _vector(
    channel_id: str, *representations: str, modalities: tuple[str, ...] = ()
) -> SearchChannel:
    return SearchChannel(
        channel_id=channel_id,
        projection="asset",
        kind=ChannelKind.VECTOR,
        representation_ids=representations,
        modalities=modalities,
    )


class TestTheVocabularyMatchesTheRouters:
    def test_it_is_the_four_the_adapter_was_trained_on(self) -> None:
        assert ROUTER_MODALITIES == ("visual", "audio", "transcription", "metadata")

    def test_the_router_image_agrees(self) -> None:
        import ast
        from pathlib import Path

        repo = Path(__file__).resolve().parents[4]
        source = (repo / "extensions/images/intent-router/1.0.0/src/routing.py").read_text(
            encoding="utf-8"
        )
        tree = ast.parse(source)
        found = None
        for node in ast.walk(tree):
            targets = (
                [node.target]
                if isinstance(node, ast.AnnAssign)
                else node.targets
                if isinstance(node, ast.Assign)
                else []
            )
            if any(isinstance(t, ast.Name) and t.id == "MODALITIES" for t in targets):
                found = ast.literal_eval(node.value)
        assert found == ROUTER_MODALITIES


class TestDerivingAVectorChannelsModality:
    @pytest.mark.parametrize(
        ("representation", "expected"),
        [
            ("visual", MODALITY_VISUAL),
            ("audio", MODALITY_AUDIO),
            ("speech", MODALITY_TRANSCRIPTION),
            ("text", MODALITY_METADATA),
        ],
    )
    def test_each_representation_maps(self, representation: str, expected: str) -> None:
        assert channel_modalities(_vector("c", representation)) == (expected,)

    def test_speech_is_transcription_and_not_audio(self) -> None:
        """The taxonomy separates them because "a speech encoder discards timbre that an audio
        encoder keeps", which is exactly the router's distinction between what was said and
        what it sounded like. Collapsing them would weight a spoken-word channel by a query's
        interest in ambience."""
        assert channel_modalities(_vector("c", "speech")) == (MODALITY_TRANSCRIPTION,)
        assert channel_modalities(_vector("c", "audio")) == (MODALITY_AUDIO,)

    def test_several_representations_yield_several_modalities_in_canonical_order(self) -> None:
        """A joint index is one channel serving two modalities. Canonical order so the result
        reads the same regardless of how the profile happened to list them."""
        assert channel_modalities(_vector("c", "text", "visual")) == (
            MODALITY_VISUAL,
            MODALITY_METADATA,
        )

    def test_an_unknown_representation_is_ignored_not_guessed(self) -> None:
        assert channel_modalities(_vector("c", "olfactory")) == ()

    def test_a_vector_channel_ignores_its_projection(self) -> None:
        """A vector channel's projection says where its documents live, not what was embedded.
        Reading it here would classify every vector channel as metadata."""
        channel = SearchChannel(
            channel_id="c",
            projection="segment",
            kind=ChannelKind.VECTOR,
            representation_ids=("visual",),
        )
        assert channel_modalities(channel) == (MODALITY_VISUAL,)


class TestTextIsResolvedWithTheIndexsModality:
    """``representation: text`` alone is ambiguous, and resolving it as metadata was a real bug.

    The index taxonomy defines ``TEXT`` as "transcript text, captions, metadata, description" —
    four things spanning TWO router modalities. The vector index registry declares the
    disambiguator on every index: ``modality``, what the source media IS.

    * ``vidx-video-text-segment`` — "Video · Transcript · Segment", ``video`` + ``text``: the
      words SPOKEN in a video. Transcription.
    * ``vidx-text-asset`` — ``text`` + ``text``: a text document's own language content.
      Metadata.

    Same representation, opposite answer. Before this, both resolved to metadata, so a query
    the router scored as transcription-heavy weighted the spoken-word lane as titles and tags.
    """

    def test_a_videos_text_vectors_are_transcription(self) -> None:
        assert channel_modalities(_vector("video-text", "text", modalities=("video",))) == (
            MODALITY_TRANSCRIPTION,
        )

    def test_an_audio_assets_text_vectors_are_transcription(self) -> None:
        """``vidx-audio-text-segment`` — "Audio · Transcript · Segment". A podcast's words are
        no less spoken for arriving without pictures."""
        assert channel_modalities(_vector("audio-text", "text", modalities=("audio",))) == (
            MODALITY_TRANSCRIPTION,
        )

    def test_a_text_documents_text_vectors_are_metadata(self) -> None:
        """The other half of the distinction, and the reason the modality is consulted rather
        than the representation simply remapped."""
        assert channel_modalities(_vector("text-asset", "text", modalities=("text",))) == (
            MODALITY_METADATA,
        )

    def test_an_image_assets_text_vectors_are_metadata(self) -> None:
        """An image has no speech, so its text vectors are captions and descriptions."""
        assert channel_modalities(_vector("image-text", "text", modalities=("image",))) == (
            MODALITY_METADATA,
        )

    def test_a_declared_modality_does_not_disturb_a_non_text_representation(self) -> None:
        """The modality is consulted for ``text`` ONLY. A video's VISUAL vectors are visual;
        if the modality leaked into every branch, an AV index would turn every lane into
        transcription and the three video lanes would become indistinguishable again."""
        assert channel_modalities(_vector("video-visual", "visual", modalities=("video",))) == (
            MODALITY_VISUAL,
        )
        assert channel_modalities(_vector("video-audio", "audio", modalities=("video",))) == (
            MODALITY_AUDIO,
        )

    def test_text_with_no_declared_modality_stays_metadata(self) -> None:
        """The conservative default, and it keeps an un-migrated profile behaving exactly as it
        did. A channel that declares no modality has not told us the words are spoken, and
        promoting it to transcription on a guess would move weight onto a lane on no evidence.
        """
        assert channel_modalities(_vector("c", "text")) == (MODALITY_METADATA,)

    def test_the_three_seeded_video_lanes_resolve_to_three_different_modalities(self) -> None:
        """The end-to-end point of the whole change, asserted as the set.

        These are exactly the seeded profile's semantic channels. They previously declared no
        representation at all, so all three were unmappable, all three fused at the neutral
        weight, and the router — which ran on every query — could not move any of them.
        """
        lanes = {
            "video-visual": _vector("video-visual", "visual", modalities=("video",)),
            "video-audio": _vector("video-audio", "audio", modalities=("video",)),
            "video-text": _vector("video-text", "text", modalities=("video",)),
        }
        resolved = {name: channel_modalities(c) for name, c in lanes.items()}

        assert resolved == {
            "video-visual": (MODALITY_VISUAL,),
            "video-audio": (MODALITY_AUDIO,),
            "video-text": (MODALITY_TRANSCRIPTION,),
        }
        assert len(set(resolved.values())) == 3, (
            "three lanes collapsing to fewer modalities cannot be weighted apart"
        )


class TestAJointSpaceAnswersEveryContentModality:
    """``multimodal`` is a joint space — a text query retrieves visual content directly.

    It resolves to visual + audio + transcription, and the caller takes the MAX, which is the
    documented rule for a multi-modality channel: "it can answer any of them, so it is as
    useful as its best".
    """

    def test_it_covers_the_three_content_modalities(self) -> None:
        assert channel_modalities(_vector("fused", "multimodal", modalities=("video",))) == (
            MODALITY_VISUAL,
            MODALITY_AUDIO,
            MODALITY_TRANSCRIPTION,
        )

    def test_it_deliberately_does_not_claim_metadata(self) -> None:
        """A fused clip vector encodes what is IN the media, never the asset's title, tags or
        description. Letting it claim metadata would make it the maximum of all four weights —
        immune to a router answer that asked for titles, and permanently the top-weighted
        lane in any profile that declares it."""
        assert MODALITY_METADATA not in channel_modalities(
            _vector("fused", "multimodal", modalities=("video",))
        )

    def test_it_was_previously_unmappable(self) -> None:
        """Recorded because the registry has declared ``vidx-video-multimodal-segment`` all
        along while the mapping had no entry for it — a channel pointed at it would have
        degraded to neutral. Not a regression fixed under duress; a gap closed while the
        neighbouring one was open."""
        assert channel_modalities(_vector("fused", "multimodal")) != ()


class TestDerivingALexicalChannelsModality:
    @pytest.mark.parametrize(
        ("projection", "expected"),
        [
            ("asset", MODALITY_METADATA),
            ("segment", MODALITY_TRANSCRIPTION),
            ("entity", MODALITY_METADATA),
        ],
    )
    def test_each_projection_maps(self, projection: str, expected: str) -> None:
        assert channel_modalities(_lexical("c", projection)) == (expected,)

    def test_segment_search_is_transcription_even_though_retrieval_is_lexical(self) -> None:
        """The router's axis is what the CONTENT is, not how it is matched. A BM25 query over
        transcript phrases is still answering "what was said", and weighting it as metadata
        would put the spoken-word channel on the same footing as titles for a query that
        quotes speech."""
        assert channel_modalities(_lexical("segments", "segment")) == (MODALITY_TRANSCRIPTION,)

    def test_entity_search_is_metadata_because_the_prompt_places_people_there(self) -> None:
        """A property of the adapter's training, not a judgement available to change here: the
        prompt lists "titles, tags, people, descriptions" under metadata, so an entity channel
        weighted as anything else would be weighted against a modality the model never
        associates with names."""
        assert channel_modalities(_lexical("entities", "entity")) == (MODALITY_METADATA,)

    def test_an_unknown_projection_yields_nothing(self) -> None:
        assert channel_modalities(_lexical("c", "future-search")) == ()

    def test_a_stored_modality_field_does_not_exist_on_the_channel(self) -> None:
        """Locks the derivation in.

        A stored field would be a second source of truth for something both kinds of channel
        already determine, and the failure mode is the bad one: a profile whose stored modality
        disagreed with its projection would be weighted against content it does not search,
        silently.
        """
        import dataclasses

        names = {f.name for f in dataclasses.fields(SearchChannel)}
        assert "modality" not in names
        # The fields the derivation actually reads must still be there.
        assert {"projection", "representation_ids", "kind"} <= names


class TestMappingModalityWeightsOntoChannels:
    def test_each_channel_takes_its_modalitys_weight(self) -> None:
        channels = [
            _lexical("assets", "asset"),
            _lexical("segments", "segment"),
            _vector("visual", "visual"),
        ]
        mapping = channel_weights_from_modalities(VISUAL_QUERY, channels)
        assert mapping.weights == {"assets": 0.2, "segments": 0.0, "visual": 0.7}

    def test_a_spoken_query_favours_the_transcript_channel(self) -> None:
        """The end-to-end point of the whole feature, at the mapping layer."""
        channels = [_lexical("assets", "asset"), _lexical("segments", "segment")]
        mapping = channel_weights_from_modalities(SPOKEN_QUERY, channels)
        assert mapping.weights["segments"] > mapping.weights["assets"]

    def test_a_multi_modality_channel_takes_the_MAXIMUM_not_the_sum(self) -> None:
        """It can answer any of its modalities, so it is as useful as its best. Summing would
        make a two-representation channel out-weigh two single-representation ones that
        together cover the same ground, purely for being packaged as one index."""
        mapping = channel_weights_from_modalities(
            VISUAL_QUERY, [_vector("joint", "visual", "text")]
        )
        assert mapping.weights == {"joint": 0.7}

    def test_weights_are_not_rescaled_here(self) -> None:
        """``resolve_channel_weights`` normalises to a mean of 1.0, and that decision belongs in
        exactly one place. A mapping that pre-normalised would be normalising over a set it only
        believes is complete."""
        channels = [_lexical("assets", "asset"), _vector("visual", "visual")]
        weights = channel_weights_from_modalities(VISUAL_QUERY, channels).weights
        assert sum(weights.values()) == pytest.approx(0.9)

    def test_the_order_is_the_channels_fusion_order(self) -> None:
        channels = [_vector("visual", "visual"), _lexical("assets", "asset")]
        assert list(channel_weights_from_modalities(VISUAL_QUERY, channels).weights) == [
            "visual",
            "assets",
        ]

    def test_reasoning_is_carried_through_untouched(self) -> None:
        """Transparency for the search plan. Nothing branches on it."""
        mapping = channel_weights_from_modalities(
            VISUAL_QUERY, [_vector("v", "visual")], reasoning="on-screen action"
        )
        assert mapping.reasoning == "on-screen action"

    def test_no_channels_yields_no_weights_and_no_degradations(self) -> None:
        mapping = channel_weights_from_modalities(VISUAL_QUERY, [])
        assert mapping.weights == {}
        assert mapping.degradations == ()


class TestAnUnmappableChannelIsNeutralNotSuppressed:
    def test_it_keeps_the_neutral_weight(self) -> None:
        """Dropping it to zero would remove a working channel from the ordering because THIS
        lookup table is incomplete — turning a gap in a mapping into missing results. Left
        neutral, it fuses exactly as it would have without a router."""
        mapping = channel_weights_from_modalities(VISUAL_QUERY, [_lexical("odd", "future-search")])
        assert mapping.weights == {"odd": 1.0}

    def test_it_reports_a_degradation_naming_the_channel(self) -> None:
        mapping = channel_weights_from_modalities(VISUAL_QUERY, [_lexical("odd", "future-search")])
        reasons = [d.reason for d in mapping.degradations]
        assert "channelModalityUnknown" in reasons
        per_channel = next(d for d in mapping.degradations if d.reason == "channelModalityUnknown")
        assert per_channel.channel_id == "odd"
        assert per_channel.feature == "fusion"

    def test_it_also_reports_one_aggregate_line(self) -> None:
        """An operator reading a plan wants "which channels went unweighted" as a set, not as a
        scan of per-channel entries."""
        channels = [_lexical("a", "future-search"), _lexical("b", "another-search")]
        mapping = channel_weights_from_modalities(VISUAL_QUERY, channels)
        aggregate = [d for d in mapping.degradations if d.reason == "modalityMappingIncomplete"]
        assert len(aggregate) == 1
        assert "'a'" in aggregate[0].detail and "'b'" in aggregate[0].detail

    def test_a_fully_mapped_set_reports_nothing(self) -> None:
        """So a degradation in a plan always means something actually degraded."""
        channels = [_lexical("assets", "asset"), _vector("visual", "visual")]
        assert channel_weights_from_modalities(VISUAL_QUERY, channels).degradations == ()

    def test_the_degradations_are_not_user_visible(self) -> None:
        """An incomplete internal lookup table is an operator's problem. A searcher cannot act
        on it, and surfacing it would put a mapping gap in front of someone looking for
        footage."""
        mapping = channel_weights_from_modalities(VISUAL_QUERY, [_lexical("odd", "future-search")])
        assert all(d.user_visible is False for d in mapping.degradations)


class TestAPartialRouterAnswerCannotSuppressAChannel:
    def test_a_modality_the_router_omitted_leaves_its_channel_neutral(self) -> None:
        """Missing is not zero. The router's parser already refuses a partial answer, so this is
        defence in depth — and the safe direction is neutral: a channel whose modality was not
        mentioned is a channel the answer did not cover, not one it suppressed."""
        mapping = channel_weights_from_modalities(
            {"visual": 0.9}, [_lexical("segments", "segment")]
        )
        assert mapping.weights == {"segments": 1.0}

    def test_an_empty_answer_leaves_every_channel_neutral(self) -> None:
        channels = [_lexical("assets", "asset"), _vector("visual", "visual")]
        mapping = channel_weights_from_modalities({}, channels)
        assert mapping.weights == {"assets": 1.0, "visual": 1.0}

    def test_an_explicit_zero_IS_honoured(self) -> None:
        """The distinction that makes the above safe: the router saying 0.0 is a decision, and
        the router saying nothing is not. Only the first suppresses."""
        mapping = channel_weights_from_modalities(
            {"transcription": 0.0}, [_lexical("segments", "segment")]
        )
        assert mapping.weights == {"segments": 0.0}
