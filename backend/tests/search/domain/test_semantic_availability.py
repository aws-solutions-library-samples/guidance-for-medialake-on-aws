"""Semantic availability is derived from the profile, not from a constant.

This replaces a module-level ``SEMANTIC_RETRIEVAL_AVAILABLE = False``. That
constant was an honest statement of platform capability while no vector read path
existed. It is the wrong SHAPE now that one does: whether semantic retrieval can
run is a property of the profile — which channels it declares, and whether those
channels are complete enough to query — not a platform-wide boolean.

The distinction matters because the failure it prevents is silent. A profile
declaring a vector channel it cannot reach would report ``hybrid``, offer the
Semantic toggle, and return lexical-only results, with nothing anywhere saying the
semantic half never ran.
"""

from __future__ import annotations

from domain.profile import (
    ChannelKind,
    SearchChannel,
    SearchMode,
    derive_search_mode,
    semantic_is_executable,
    vector_channels_are_executable,
)

MARENGO = "twelvelabs.marengo-embed-3-0-v1:0"


def _vector(
    channel_id: str = "video-visual",
    *,
    route_alias: str | None = "video-visual-segment",
    model_id: str | None = MARENGO,
    dimensions: int | None = 512,
) -> SearchChannel:
    return SearchChannel(
        channel_id=channel_id,
        projection="segment",
        kind=ChannelKind.VECTOR,
        route_alias=route_alias,
        model_id=model_id,
        model_version="3.0",
        dimensions=dimensions,
        modalities=("video",),
    )


def _lexical(channel_id: str = "asset") -> SearchChannel:
    return SearchChannel(
        channel_id=channel_id,
        projection="asset",
        kind=ChannelKind.LEXICAL,
    )


class _Profile:
    """The minimum a caller passes: a mode and its channels.

    ``semantic_is_executable`` reads both off the object rather than taking a bare
    mode, because the mode alone cannot answer the question — it is DERIVED from the
    channel set, so it says a vector channel was declared, not that it is usable.
    """

    def __init__(self, channels: tuple[SearchChannel, ...]) -> None:
        self.channels = channels
        self.search_mode = derive_search_mode(channels)


class TestVectorChannelsAreExecutable:
    def test_a_complete_vector_channel_is_executable(self) -> None:
        assert vector_channels_are_executable((_vector(),)) is True

    def test_no_vector_channel_is_not_executable(self) -> None:
        """Not vacuously true: a lexical-only profile has no semantic half at all,
        and reporting one as runnable would offer a toggle over nothing."""
        assert vector_channels_are_executable((_lexical(),)) is False
        assert vector_channels_are_executable(()) is False

    def test_a_channel_with_no_route_is_not_executable(self) -> None:
        """Nothing to query. The route alias is the only address a channel has."""
        assert vector_channels_are_executable((_vector(route_alias=None),)) is False

    def test_a_channel_with_no_model_is_not_executable(self) -> None:
        """Without the encoder there is no way to embed the query into the same
        space. Embedding with a different model does not error — it yields cosine
        scores that are numbers without being distances, and ranks confidently and
        wrongly — so an unstated model is refused rather than guessed."""
        assert vector_channels_are_executable((_vector(model_id=None),)) is False

    def test_a_channel_with_no_dimension_is_not_executable(self) -> None:
        """A width mismatch is a well-formed k-NN query that matches nothing, with no
        error at any layer — the "semantic search returns no results" failure that is
        indistinguishable from an empty corpus."""
        assert vector_channels_are_executable((_vector(dimensions=None),)) is False

    def test_all_channels_must_be_executable_not_merely_one(self) -> None:
        """ALL rather than ANY, deliberately.

        A profile that declares three families and can reach two would silently
        return a subset of the moments it promised — and a partial semantic result is
        indistinguishable from a complete one. Reporting the whole semantic half
        unavailable is the honest degradation.
        """
        channels = (
            _vector("video-visual"),
            _vector("video-audio", route_alias="video-audio-segment"),
            _vector("video-text", route_alias=None),  # unreachable
        )
        assert vector_channels_are_executable(channels) is False


class TestSemanticIsExecutable:
    def test_hybrid_with_a_complete_vector_channel_runs(self) -> None:
        profile = _Profile((_lexical(), _vector()))
        assert profile.search_mode is SearchMode.HYBRID
        assert semantic_is_executable(profile) is True

    def test_embedding_only_with_a_complete_vector_channel_runs(self) -> None:
        profile = _Profile((_vector(),))
        assert profile.search_mode is SearchMode.EMBEDDING
        assert semantic_is_executable(profile) is True

    def test_keyword_mode_never_runs_semantic(self) -> None:
        profile = _Profile((_lexical(),))
        assert profile.search_mode is SearchMode.KEYWORD
        assert semantic_is_executable(profile) is False

    def test_a_declared_but_unreachable_channel_does_not_run(self) -> None:
        """The case the old constant could not express.

        The mode still derives to `hybrid` — a vector channel WAS declared — but the
        channel cannot be queried. Returning True here is what would produce a
        Semantic toggle over nothing and a lexical-only result claiming to be hybrid.
        """
        profile = _Profile((_lexical(), _vector(route_alias=None)))
        assert profile.search_mode is SearchMode.HYBRID
        assert semantic_is_executable(profile) is False

    def test_it_still_accepts_a_bare_mode_with_channels(self) -> None:
        """The mode-plus-channels form is kept for callers that hold them
        separately; the profile form is preferred because it cannot disagree."""
        assert semantic_is_executable(SearchMode.HYBRID, (_vector(),)) is True
        assert semantic_is_executable(SearchMode.HYBRID, ()) is False
        assert semantic_is_executable(SearchMode.KEYWORD, (_vector(),)) is False
