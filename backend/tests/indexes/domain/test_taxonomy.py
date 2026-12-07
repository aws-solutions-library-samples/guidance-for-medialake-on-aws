"""Unit tests for the vector taxonomy.

Every lookup in ``domain.taxonomy`` is total and raises on an unknown or missing
value. That is the property under test here, and it is worth testing directly
because the alternative — a defaulted lookup — fails *silently*: it routes an
unknown embedding family into whichever index happened to match, producing
neighbours nobody can explain, discovered months later, and indistinguishable from
a bad model.

A defaulted lookup such as ``space_type_map.get(metric, "l2")`` builds an L2 index
whenever it is asked for something it does not recognise.
"""

from __future__ import annotations

import pytest
from domain.taxonomy import (
    GRANULARITY_BY_MARENGO_SCOPE,
    REPRESENTATION_BY_MARENGO_OPTION,
    S3_DISTANCE_BY_METRIC,
    SPACE_TYPE_BY_METRIC,
    Granularity,
    Modality,
    Representation,
    SegmentationMethod,
    SimilarityMetric,
    TaxonomyError,
    granularity_for_marengo_scope,
    representation_for_marengo_option,
    s3_distance_for,
    slug_for,
    slug_is_valid,
    space_type_for,
)


class TestTheClosedVocabularies:
    def test_granularity_has_no_shot_value(self) -> None:
        """A shot IS a time range.

        A shot-level vector is ``SEGMENT`` + ``SegmentationMethod.SHOT``. Adding
        ``shot`` here to make a shot-centroid index uniquely resolvable would be a
        taxonomy fudge in service of a routing problem — and the routing problem is
        solved properly by putting ``dimension`` in the route selector.
        """
        assert "shot" not in {g.value for g in Granularity}
        assert SegmentationMethod.SHOT.value == "shot"

    def test_representation_separates_speech_from_audio(self) -> None:
        """A speech encoder discards timbre an audio encoder keeps.

        The two spaces are not comparable even at the same width, so they cannot
        be one value.
        """
        assert Representation.SPEECH != Representation.AUDIO

    def test_modality_and_representation_are_different_axes(self) -> None:
        """A video's transcript is modality=video, representation=text.

        Collapsing the two would make "the transcript of a video" and "a text
        asset" the same corpus.
        """
        assert Modality.TEXT.value == Representation.TEXT.value
        assert Modality is not Representation

    def test_similarity_metric_carries_no_storage_spellings(self) -> None:
        """``cosinesimil``/``innerproduct`` are storage vocabulary.

        They must never reach an API contract, a document, or a registry record —
        only the two translation tables produce them.
        """
        values = {m.value for m in SimilarityMetric}
        assert "cosinesimil" not in values
        assert "innerproduct" not in values
        assert values == {"cosine", "l2", "inner_product"}


class TestSpaceTypeTranslation:
    def test_cosine_becomes_cosinesimil(self) -> None:
        assert space_type_for(SimilarityMetric.COSINE) == "cosinesimil"

    def test_accepts_a_bare_string(self) -> None:
        """Callers hydrate declarations from JSON, so the string form must work."""
        assert space_type_for("cosine") == "cosinesimil"

    @pytest.mark.parametrize("metric", sorted(m.value for m in SimilarityMetric))
    def test_every_metric_translates(self, metric: str) -> None:
        """A metric in the enum with no space type would fail only at index create."""
        assert space_type_for(metric)

    def test_an_unknown_metric_raises_rather_than_defaulting_to_l2(self) -> None:
        """THE regression this module exists for.

        ``.get(metric, "l2")`` produced an index that works and ranks wrongly,
        with no error at any point.
        """
        with pytest.raises(TaxonomyError, match="unknown similarity metric"):
            space_type_for("cosinesimil")  # storage spelling, not a registry value

    def test_the_error_names_the_legal_values(self) -> None:
        with pytest.raises(TaxonomyError, match="cosine"):
            space_type_for("dot_product")


class TestS3DistanceTranslation:
    def test_cosine_stays_cosine(self) -> None:
        assert s3_distance_for("cosine") == "cosine"

    def test_l2_becomes_euclidean(self) -> None:
        assert s3_distance_for("l2") == "euclidean"

    def test_inner_product_is_refused_not_approximated(self) -> None:
        """S3 Vectors has no inner-product metric.

        Mapping it to euclidean would store the corpus under a metric that returns
        plausible, wrongly ordered results — so the declaration is refused and the
        message says what to do instead.
        """
        assert SimilarityMetric.INNER_PRODUCT not in S3_DISTANCE_BY_METRIC
        with pytest.raises(TaxonomyError, match="does not support"):
            s3_distance_for("inner_product")

    def test_an_unknown_metric_raises(self) -> None:
        with pytest.raises(TaxonomyError, match="unknown similarity metric"):
            s3_distance_for("hamming")


class TestMarengoRepresentationMapping:
    @pytest.mark.parametrize(
        ("option", "expected"),
        [
            ("visual", Representation.VISUAL),
            ("audio", Representation.AUDIO),
            ("transcription", Representation.TEXT),
            ("fused", Representation.MULTIMODAL),
        ],
    )
    def test_every_documented_option_maps(self, option: str, expected: Representation) -> None:
        """These four are Marengo 3.0's documented ``embeddingOption`` vocabulary."""
        assert representation_for_marengo_option(option) == expected

    def test_transcription_is_text_not_speech(self) -> None:
        """Marengo embeds the transcript TEXT, not the waveform.

        Its own text encoder produces it, in the same joint space as the visual
        embedding — so it belongs with text, not with speech.
        """
        assert representation_for_marengo_option("transcription") == Representation.TEXT

    def test_case_and_whitespace_are_normalized(self) -> None:
        assert representation_for_marengo_option("  VISUAL ") == Representation.VISUAL

    @pytest.mark.parametrize("missing", [None, "", "   "])
    def test_a_missing_option_is_refused(self, missing: str | None) -> None:
        """Not a default — a refusal.

        Every family Marengo returns for one clip shares that clip's time range,
        so the document id differentiates them by representation alone. Untagged
        vectors collide on one id and all but one are silently overwritten.
        """
        with pytest.raises(TaxonomyError, match="no embeddingOption"):
            representation_for_marengo_option(missing)

    def test_an_unknown_option_is_refused(self) -> None:
        """2.7's vocabulary is not 3.0's — `visual-text` must not silently pass."""
        with pytest.raises(TaxonomyError, match="unknown Marengo embeddingOption"):
            representation_for_marengo_option("visual-text")


class TestMarengoGranularityMapping:
    def test_clip_is_a_segment(self) -> None:
        assert granularity_for_marengo_scope("clip") == Granularity.SEGMENT

    def test_asset_is_an_asset(self) -> None:
        assert granularity_for_marengo_scope("asset") == Granularity.ASSET

    def test_the_map_covers_marengos_whole_scope_vocabulary(self) -> None:
        assert set(GRANULARITY_BY_MARENGO_SCOPE) == {"clip", "asset"}

    @pytest.mark.parametrize("missing", [None, ""])
    def test_a_missing_scope_is_refused_rather_than_inferred_from_bounds(
        self, missing: str | None
    ) -> None:
        """Granularity comes from the echoed scope, never from "are there bounds?".

        Inferring ``asset`` from a missing time range would misclassify a clip
        vector whose timing failed to parse as a whole-asset embedding — quietly,
        and in the one index where nobody would look for it.
        """
        with pytest.raises(TaxonomyError, match="no embeddingScope"):
            granularity_for_marengo_scope(missing)

    def test_an_unknown_scope_is_refused(self) -> None:
        with pytest.raises(TaxonomyError, match="unknown Marengo embeddingScope"):
            granularity_for_marengo_scope("shot")


class TestSlugRules:
    def test_the_three_part_case(self) -> None:
        assert slug_for("video", "visual", "segment") == "video-visual-segment"

    def test_a_duplicate_leading_segment_collapses(self) -> None:
        """This collapse is the whole reason slugs are declared, not derived.

        Pure derivation yields ``text-text-asset``.
        """
        assert slug_for("text", "text", "asset") == "text-asset"

    def test_accepts_enum_members(self) -> None:
        assert (
            slug_for(Modality.VIDEO, Representation.VISUAL, Granularity.SEGMENT)
            == "video-visual-segment"
        )

    def test_the_exact_prefix_is_valid(self) -> None:
        assert slug_is_valid("video-visual-segment", "video", "visual", "segment")

    def test_a_discriminator_suffix_is_valid(self) -> None:
        """How two indexes sharing a 3-tuple and differing only by dimension get names."""
        assert slug_is_valid("video-visual-segment-shot", "video", "visual", "segment")

    def test_the_collapsed_form_is_valid(self) -> None:
        assert slug_is_valid("text-asset", "text", "text", "asset")
        assert slug_is_valid("text-asset-caption", "text", "text", "asset")

    def test_a_slug_disagreeing_with_its_taxonomy_is_invalid(self) -> None:
        """The drift protection derivation would have given.

        A route named ``text-asset`` must not be able to point at a video index.
        """
        assert not slug_is_valid("text-asset", "video", "visual", "segment")

    def test_a_prefix_that_only_looks_right_is_invalid(self) -> None:
        """``-`` is required before a discriminator, or ``video-visual-segmentXYZ``
        would pass as a segment index."""
        assert not slug_is_valid("video-visual-segmentation", "video", "visual", "segment")


class TestTranslationTablesAreTotalOverTheEnums:
    """A table missing an enum member fails only when that member is first used.

    These two assertions are what make the enums and the tables one fact rather
    than two that happen to agree today.
    """

    def test_space_type_covers_every_metric(self) -> None:
        assert set(SPACE_TYPE_BY_METRIC) == set(SimilarityMetric)

    def test_s3_distance_covers_every_metric_it_claims_to(self) -> None:
        """S3 Vectors genuinely lacks inner product, so this table is deliberately
        partial — but it must be partial in exactly one known way."""
        assert set(S3_DISTANCE_BY_METRIC) == set(SimilarityMetric) - {
            SimilarityMetric.INNER_PRODUCT
        }

    def test_marengo_options_all_map_to_real_representations(self) -> None:
        assert set(REPRESENTATION_BY_MARENGO_OPTION.values()) <= set(Representation)

    def test_marengo_scopes_all_map_to_real_granularities(self) -> None:
        assert set(GRANULARITY_BY_MARENGO_SCOPE.values()) <= set(Granularity)
